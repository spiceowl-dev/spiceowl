"""Tests for live Agent-driven waveform stage, PVT overlays, 10-plot report cap, and 13 skills sync."""

from __future__ import annotations

import json
import math
from pathlib import Path
import threading
import unittest
from urllib.request import Request, urlopen

from spiceowl.report_builder import MAX_REPORT_PLOTS, build_fast_run_report
from spiceowl.skills import BUILTIN_SKILLS, get_skill, list_skills
from spiceowl.standalone_agent import build_standalone_dispatcher
from spiceowl.waveform_stage import (
    MAX_STAGE_VIEWS,
    WaveformStageStore,
    build_waveform_stage_dataset,
)


class _FakeDirectManager:
    """Minimal deterministic direct_manager with real Bode, Noise, and TRAN runs."""

    def __init__(self) -> None:
        self.data_dir = Path("/tmp")
        self._freqs = [10.0 * (10.0 ** (i / 20.0)) for i in range(141)]  # 10 Hz .. 100 MHz
        self._times = [i * 0.2e-9 for i in range(121)]  # 0 .. 24 ns
        self._runs = {
            "ota-tt": {"gain_dc": 100.0, "fp1": 1e5, "fp2": 2.5e7, "noise_floor": 3e-9},
            "ota-ss": {"gain_dc": 115.0, "fp1": 8e4, "fp2": 2.0e7, "noise_floor": 3.4e-9},
            "ota-ff": {"gain_dc": 90.0, "fp1": 1.2e5, "fp2": 3.0e7, "noise_floor": 2.7e-9},
        }

    def read(self, run_id: str) -> dict:
        return {
            "run_id": run_id,
            "state": "simulator_complete_pending_measurements",
            "raw_remote_state": "completed",
            "host_id": "eda-test",
            "simulator": "spectre",
            "backend": "ssh_direct",
            "simulator_exit_code": 0,
            "organization": {"project": "ota5t", "testbench": "ota5t_tb"},
            "limits": {"cpu_count": 2, "memory_bytes": 4 * 1024**3},
        }

    def report(self, run_id: str) -> dict:
        return {"diagnostics": {"diagnostics": []}}

    def waveform_index(self, run_id: str, allow_remote: bool = False) -> dict:
        if run_id not in self._runs:
            from spiceowl.domain.common import DomainError
            raise DomainError(f"Unknown run {run_id}", "not_found")
        return {
            "run_id": run_id,
            "datasets": [
                {
                    "dataset": "stbSim.stb",
                    "analysis": "stb",
                    "sweep": {"name": "freq", "unit": "Hz", "count": len(self._freqs)},
                    "signals": [{"name": "loopGain", "unit": "", "kind": "complex"}],
                },
                {
                    "dataset": "noiseSim.noise",
                    "analysis": "noise",
                    "sweep": {"name": "freq", "unit": "Hz", "count": len(self._freqs)},
                    "signals": [{"name": "in", "unit": "V/sqrt(Hz)", "kind": "real"}],
                },
                {
                    "dataset": "tranSim.tran.tran",
                    "analysis": "tran",
                    "sweep": {"name": "time", "unit": "s", "count": len(self._times)},
                    "signals": [
                        {"name": "vinp", "unit": "V", "kind": "real"},
                        {"name": "vout", "unit": "V", "kind": "real"},
                    ],
                },
            ],
        }

    def waveform_query(
        self,
        run_id: str,
        dataset: str,
        signals: list[str],
        *,
        x_min: float | None = None,
        x_max: float | None = None,
        max_points: int = 1200,
        allow_remote: bool = False,
    ) -> dict:
        cfg = self._runs[run_id]
        if dataset == "stbSim.stb":
            xs = [f for f in self._freqs if (x_min is None or f >= x_min) and (x_max is None or f <= x_max)]
            vals = []
            for f in xs:
                # Two-pole loop gain: H(jw) = A0 / ((1 + j f/fp1)(1 + j f/fp2))
                denom = complex(1.0, f / cfg["fp1"]) * complex(1.0, f / cfg["fp2"])
                h = cfg["gain_dc"] / denom
                vals.append({"real": h.real, "imag": h.imag})
            return {
                "representation": "exact_window",
                "exact": True,
                "x": xs,
                "sweep": {"name": "freq", "unit": "Hz", "window_count": len(xs)},
                "signals": {sig: {"x": xs, "values": vals} for sig in signals},
            }
        if dataset == "noiseSim.noise":
            xs = [f for f in self._freqs if (x_min is None or f >= x_min) and (x_max is None or f <= x_max)]
            vals = [cfg["noise_floor"] * math.sqrt(1.0 + (1e5 / f)) for f in xs]
            return {
                "representation": "exact_window",
                "exact": True,
                "x": xs,
                "sweep": {"name": "freq", "unit": "Hz", "window_count": len(xs)},
                "signals": {sig: {"x": xs, "values": vals} for sig in signals},
            }
        xs = [t for t in self._times if (x_min is None or t >= x_min) and (x_max is None or t <= x_max)]
        sig_out = {}
        for sig in signals:
            if sig == "vinp":
                ys = [0.625 if t < 14e-9 else 0.675 for t in xs]
            else:
                ys = [0.625 if t < 14e-9 else 0.675 - 0.05 * math.exp(-(t - 14e-9) / 2.0e-9) for t in xs]
            sig_out[sig] = {"x": xs, "values": ys}
        return {
            "representation": "exact_window",
            "exact": True,
            "x": xs,
            "sweep": {"name": "time", "unit": "s", "window_count": len(xs)},
            "signals": sig_out,
        }


class WaveformStageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mgr = _FakeDirectManager()

    def test_debug_bode_auto_split_and_auto_pm_markers(self) -> None:
        stage, summary = build_waveform_stage_dataset(
            self.mgr,
            {
                "mode": "debug",
                "run_id": "ota-tt",
                "title": "R2 PM 排查",
                "focus_reason": "检查环路增益与相位裕度",
                "dataset": "stbSim.stb",
                "signals": ["db20(loopGain)", "phase(loopGain)"],
            },
        )
        self.assertEqual(stage["mode"], "debug")
        self.assertEqual(stage["view_count"], 1)
        view = stage["dataset"]["views"][0]
        self.assertEqual(view["x_scale"], "log")
        self.assertEqual(len(view["strips"]), 2)
        self.assertEqual(view["strips"][0]["y_unit"], "dB")
        self.assertEqual(view["strips"][1]["y_unit"], "°")
        mag_labels = [m["label"] for m in view["strips"][0]["markers"]]
        ph_labels = [m["label"] for m in view["strips"][1]["markers"]]
        self.assertTrue(any("UGBW" in lbl for lbl in mag_labels), mag_labels)
        self.assertTrue(any("PM =" in lbl for lbl in ph_labels), ph_labels)
        self.assertTrue(view["strips"][0]["v_lines"])
        self.assertTrue(summary["views_summary"][0]["auto_markers"])

    def test_debug_noise_log_y_and_debug_history_merge(self) -> None:
        s1, _ = build_waveform_stage_dataset(
            self.mgr,
            {
                "mode": "debug",
                "run_id": "ota-tt",
                "title": "R2 PM 排查",
                "dataset": "stbSim.stb",
                "signals": ["db20(loopGain)", "phase(loopGain)"],
            },
        )
        s2, _ = build_waveform_stage_dataset(
            self.mgr,
            {
                "mode": "debug",
                "run_id": "ota-tt",
                "title": "R3 噪声谱排查",
                "focus_reason": "定位 1/f 噪声拐点",
                "dataset": "noiseSim.noise",
                "signals": ["in"],
                "v_lines": [{"x": 1e6, "label": "1 MHz"}],
                "markers": [{"x": 1e6, "y": 3.15e-9, "label": "3.15 nV/√Hz"}],
            },
            previous_stage=s1,
        )
        views = s2["dataset"]["views"]
        self.assertEqual(len(views), 2)
        self.assertEqual(views[0]["title"], "R3 噪声谱排查")
        self.assertEqual(s2["active_view_id"], views[0]["id"])
        self.assertEqual(views[0]["x_scale"], "log")
        self.assertEqual(views[0]["strips"][0]["y_scale"], "log")
        self.assertEqual(views[0]["strips"][0]["v_lines"][0]["label"], "1 MHz")

    def test_multi_run_pvt_overlay(self) -> None:
        stage, _ = build_waveform_stage_dataset(
            self.mgr,
            {
                "mode": "debug",
                "title": "R6 PVT 三角对比",
                "focus_reason": "对比 TT/SS/FF 环路稳定性",
                "dataset": "stbSim.stb",
                "runs": [
                    {"run_id": "ota-tt", "label": "TT"},
                    {"run_id": "ota-ss", "label": "SS"},
                    {"run_id": "ota-ff", "label": "FF"},
                ],
                "signals": ["db20(loopGain)", "phase(loopGain)"],
            },
        )
        view = stage["dataset"]["views"][0]
        self.assertEqual(len(view["strips"]), 2)
        self.assertEqual([t["label"] for t in view["strips"][0]["traces"]], ["TT", "SS", "FF"])
        self.assertEqual([t["label"] for t in view["strips"][1]["traces"]], ["TT", "SS", "FF"])

    def test_gallery_mode_replaces_history_and_caps_at_10(self) -> None:
        many_views = [
            {
                "id": f"v{i}",
                "label": f"View {i}",
                "dataset": "tranSim.tran.tran",
                "signals": ["vinp", "vout"],
                "x_min": 12e-9,
                "x_max": 22e-9,
            }
            for i in range(1, 13)
        ]
        stage, summary = build_waveform_stage_dataset(
            self.mgr,
            {
                "mode": "gallery",
                "run_id": "ota-tt",
                "title": "终版精选波形集",
                "specs": [{"label": "UGBW", "value": "10 MHz", "target": "> 5 MHz", "pass": True}],
                "views": many_views,
            },
        )
        self.assertEqual(stage["mode"], "gallery")
        self.assertEqual(stage["view_count"], MAX_STAGE_VIEWS)
        self.assertEqual(len(stage["dataset"]["views"]), 10)
        self.assertEqual(len(stage["dataset"]["specs"]), 1)
        self.assertTrue(any("超过上限 10" in w for w in summary["warnings"]))

    def test_dispatcher_open_waveforms_stage_and_legacy_modes(self) -> None:
        import tempfile
        from spiceowl.service import Controller
        from spiceowl.web.server import make_server

        with tempfile.TemporaryDirectory() as td:
            ctrl = Controller(Path(td), agent_mode="standalone")
            try:
                patches: list[tuple[str, dict]] = []
                store = WaveformStageStore(Path(td) / "waveform_stage.json")

                def sink(kind: str, payload: dict) -> int:
                    patches.append((kind, payload))
                    return len(patches)

                dispatcher = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=self.mgr,
                    ui_patch_sink=sink,
                    waveform_stage_store=store,
                )
                # Rich live debug call
                res = dispatcher.dispatch(
                    "chipdock_workbench",
                    {
                        "operation": "open_waveforms",
                        "arguments": {
                            "mode": "debug",
                            "run_id": "ota-tt",
                            "title": "STB 稳定性排查",
                            "focus_reason": "检查 PM",
                            "dataset": "stbSim.stb",
                            "signals": ["db20(loopGain)", "phase(loopGain)"],
                        },
                    },
                )
                self.assertTrue(res["applied"])
                self.assertEqual(res["stage_revision"], 1)
                self.assertEqual(patches[-1][0], "chipdock_action")
                self.assertEqual(patches[-1][1]["stage_revision"], 1)
                self.assertTrue(store.get()["active"])

                # Persistence across reload
                reloaded = WaveformStageStore(Path(td) / "waveform_stage.json")
                self.assertTrue(reloaded.get()["active"])
                self.assertEqual(reloaded.get()["revision"], 1)

                # Legacy raw run_id call remains backward-compatible
                raw_res = dispatcher.dispatch(
                    "chipdock_workbench",
                    {"operation": "open_waveforms", "arguments": {"run_id": "ota-tt"}},
                )
                self.assertTrue(raw_res["applied"])
                self.assertNotIn("stage_revision", patches[-1][1])

                # Live HTTP GET /api/chipdock/waveform-stage roundtrip
                server = make_server(ctrl, port=0, enable_direct_exec=True)
                server.waveform_stage_store.update(store.get()["stage"])
                t = threading.Thread(target=server.serve_forever, daemon=True)
                t.start()
                try:
                    url = f"http://127.0.0.1:{server.server_port}/api/chipdock/waveform-stage"
                    with urlopen(Request(url), timeout=5) as resp:
                        body = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(body["active"])
                    self.assertEqual(body["stage"]["title"], "STB 稳定性排查")
                    self.assertEqual(len(body["stage"]["dataset"]["views"]), 1)
                finally:
                    server.shutdown()
                    server.server_close()
                    t.join(timeout=3)
            finally:
                ctrl.close()

    def test_report_builder_10_plot_cap_and_pvt_runs_overlay(self) -> None:
        plots = [
            {
                "title": "PVT 三角环路增益叠加",
                "runs": [
                    {"run_id": "ota-tt", "label": "TT"},
                    {"run_id": "ota-ss", "label": "SS"},
                    {"run_id": "ota-ff", "label": "FF"},
                ],
                "dataset": "stbSim.stb",
                "signals": ["db20(loopGain)"],
                "x_scale": "log",
            },
            *[
                {"title": f"Tran {i}", "dataset": "tranSim.tran.tran", "signals": ["vinp", "vout"]}
                for i in range(11)
            ],
        ]
        built = build_fast_run_report(self.mgr, "ota-tt", plots=plots)
        self.assertEqual(built["plot_count"], MAX_REPORT_PLOTS)
        self.assertEqual(len(built["plot_manifest"]), 10)
        self.assertTrue(built["plot_manifest"][0]["ok"])
        self.assertEqual(built["plot_manifest"][0]["signals"], ["TT", "SS", "FF"])
        self.assertTrue(any("超过上限 10" in w for w in built["warnings"]))

    def test_all_builtin_skills_exist_and_are_byte_identical(self) -> None:
        expected_new = {
            "spiceowl-pdk-profile-cache",
            "spiceowl-analog-measure-templates",
            "spiceowl-pvt-mc-signoff",
            "chipdock-live-waveform-story",
            "spiceowl-circuit-vcs-ci",
        }
        names = {item["name"] for item in list_skills()["skills"]}
        self.assertIn("rnl-syntax", names)
        self.assertEqual(len(names), 15)
        self.assertTrue(expected_new.issubset(names))
        repo_root = Path(__file__).resolve().parents[1]
        for name, meta in BUILTIN_SKILLS.items():
            disk = (repo_root / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
            self.assertEqual(meta["content"], disk, f"Skill {name} drifted from disk SKILL.md")
            loaded = get_skill(name)
            self.assertEqual(loaded["content"], disk)


if __name__ == "__main__":
    unittest.main()
