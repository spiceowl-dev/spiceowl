"""Regression tests for upgraded SpiceOwl fast report engine & skills."""

from __future__ import annotations

import math
from pathlib import Path
import unittest

from spiceowl.report_builder import (
    auto_select_plot_specs,
    build_fast_run_report,
    build_fast_scope_report,
    evaluate_query_expressions,
    parse_signal_expression,
    render_waveform_svg,
)
from spiceowl.skills import BUILTIN_SKILLS


class _FakeReportManager:
    def __init__(self) -> None:
        self._freqs = [10.0 * (10.0 ** (i / 10.0)) for i in range(91)]  # 10 Hz .. 10 GHz
        # Single-pole OTA loopGain: A0 = 150 (~43.52 dB), fp = 2.4 MHz => UGBW ~ 360 MHz
        self._loop_gain = [
            {"real": (-150.0 / (1.0 + 1j * (f / 2.4e6))).real, "imag": (-150.0 / (1.0 + 1j * (f / 2.4e6))).imag}
            for f in self._freqs
        ]
        self._times = [i * 1e-9 for i in range(101)]
        self._vinp = [0.625 if t < 15e-9 or t > 55e-9 else 0.675 for t in self._times]
        self._vout = [0.624 if t < 16e-9 or t > 56e-9 else 0.674 for t in self._times]
        self._vbias = [0.446 for _ in self._times]

    def read(self, run_id: str) -> dict:
        return {
            "run_id": run_id,
            "state": "simulator_complete_pending_measurements",
            "raw_remote_state": "completed",
            "host_id": "thu-qing",
            "simulator": "spectre",
            "backend": "ssh_direct",
            "simulator_exit_code": 0,
            "limits": {"cpu_count": 2, "memory_bytes": 4 * (1024 ** 3)},
            "organization": {"project": "T28_5T_OTA", "library": "t28_ota_lib", "testbench": "ota5t_tb", "view": "schematic"},
            "collection": {"file_count": 12},
            "updated_at": "2026-12-03T15:23:44Z",
        }

    def list(self) -> list[dict]:
        return [self.read("ota5t_tb-152215"), self.read("ota5t_tb-152206")]

    def report(self, run_id: str) -> dict:
        return {
            "run_id": run_id,
            "diagnostics": {
                "observed_context": {"warning_summary": {"reported_errors": 0, "reported_warnings": 0, "reported_notices": 2}},
                "diagnostics": [],
            },
        }

    def waveform_index(self, run_id: str, allow_remote: bool = False) -> dict:
        return {
            "datasets": [
                {
                    "dataset": "stbSim.stb",
                    "format": "psfbin",
                    "sweep": {"name": "freq", "unit": "Hz", "count": len(self._freqs), "min": 10.0, "max": 1e10},
                    "signal_count": 1,
                    "signals": [{"name": "loopGain", "kind": "complex", "unit": None}],
                },
                {
                    "dataset": "tranSim.tran.tran",
                    "format": "psfbin",
                    "sweep": {"name": "time", "unit": "s", "count": len(self._times), "min": 0.0, "max": 1e-7},
                    "signal_count": 4,
                    "signals": [
                        {"name": "vinp", "kind": "real", "unit": "V"},
                        {"name": "vout", "kind": "real", "unit": "V"},
                        {"name": "vbias", "kind": "real", "unit": "V"},
                        {"name": "VDD:p", "kind": "real", "unit": "A"},
                    ],
                },
            ]
        }

    def waveform_query(self, run_id: str, dataset: str, signals: list[str], x_min=None, x_max=None, max_points=1200, allow_remote=False) -> dict:
        if dataset == "stbSim.stb":
            return {
                "representation": "exact_window",
                "sweep": {"name": "freq", "unit": "Hz", "total_count": len(self._freqs), "window_count": len(self._freqs)},
                "x": self._freqs,
                "signals": {"loopGain": {"values": self._loop_gain}},
            }
        sig_map = {
            "vinp": self._vinp,
            "vout": self._vout,
            "vbias": self._vbias,
            "VDD:p": [-5.27e-4 for _ in self._times],
        }
        return {
            "representation": "exact_window",
            "sweep": {"name": "time", "unit": "s", "total_count": len(self._times), "window_count": len(self._times)},
            "x": self._times,
            "signals": {s: {"values": sig_map[s]} for s in signals if s in sig_map},
        }


class FastReportEngineTests(unittest.TestCase):
    def test_complex_bode_expressions_and_log_frequency_svg(self) -> None:
        mgr = _FakeReportManager()
        q = mgr.waveform_query("ota5t_tb-152215", "stbSim.stb", ["loopGain"])
        parsed = [
            parse_signal_expression("db20(loopGain)", {"loopGain"}),
            parse_signal_expression("phase(loopGain)", {"loopGain"}),
        ]
        self.assertEqual(parsed[0]["transform"], "db20")
        self.assertEqual(parsed[1]["transform"], "phase")
        series = evaluate_query_expressions(q, parsed)
        self.assertEqual(series[0]["unit"], "dB")
        self.assertAlmostEqual(series[0]["y"][0], 20.0 * math.log10(150.0), places=2)
        self.assertEqual(series[1]["unit"], "deg")
        # Low-frequency Spectre stb loopGain (-150 + 0j) starts smoothly near 180 deg and rolls down toward 90 deg
        self.assertGreater(series[1]["y"][0], 170.0)
        self.assertLess(series[1]["y"][-1], 100.0)

        svg_card = render_waveform_svg([series[0]], title="STB 幅度", x_label="freq", x_unit="Hz", y_unit="dB", x_scale="log")
        self.assertIn("&quot;xScale&quot;:&quot;log&quot;", svg_card)
        self.assertIn("freq (Hz) [log]", svg_card)
        self.assertIn("UGBW ", svg_card)
        self.assertIn("0 dB", svg_card)

    def test_auto_select_covers_stb_bode_and_isolates_tran_io_from_vbias(self) -> None:
        mgr = _FakeReportManager()
        specs = auto_select_plot_specs(mgr.waveform_index("ota5t_tb-152215"), max_plots=4)
        titles = [s["title"] for s in specs]
        self.assertTrue(any("幅度" in t for t in titles), f"Expected STB magnitude Bode plot in {titles}")
        self.assertTrue(any("相位" in t for t in titles), f"Expected STB phase Bode plot in {titles}")
        io_plot = next((s for s in specs if s.get("dataset") == "tranSim.tran.tran" and "vinp" in s.get("signals", [])), None)
        self.assertIsNotNone(io_plot)
        self.assertIn("vout", io_plot["signals"])
        self.assertNotIn("vbias", io_plot["signals"], "DC bias rail vbias must NEVER be mixed into transient I/O step plot")

    def test_fast_run_report_renders_specs_iterations_tables_dimensions_notes_list_and_direct_series(self) -> None:
        mgr = _FakeReportManager()
        built = build_fast_run_report(
            mgr,
            "ota5t_tb-152215",
            title="T28 五管 OTA 最终验证报告",
            summary="全部硬指标通过。",
            highlights=["UGBW 360.8 MHz", "6/6 MOS 饱和"],
            kpis=[
                {"label": "单位增益带宽", "value": "360.8 MHz", "spec": "> 100 MHz", "margin": "+260.8 MHz", "status": "pass"},
            ],
            spec_table=[
                {"metric": "UGBW", "target": "> 100 MHz", "measured": "360.8 MHz", "margin": "+260.8 MHz", "status": "pass", "note": "TT/SS/FF 全达标"},
                {"metric": "低频增益 A0", "target": "> 10 dB", "measured": "43.45 dB", "margin": "+33.45 dB", "status": "pass", "note": "余量充足"},
            ],
            iterations=[
                {"version": "R1", "title": "首版五管核", "run_id": "ota5t_tb-151412", "bottleneck": "M5 落入线性区", "changes": "增大 M5 宽度与 L", "metrics": {"A0": "33.5 dB"}, "status": "fail"},
                {"version": "R5", "title": "最终签核版", "run_id": "ota5t_tb-152215", "changes": "修正多指宽度", "metrics": {"A0": "43.45 dB", "UGBW": "360.8 MHz"}, "status": "pass"},
            ],
            tables=[
                {"title": "最终器件尺寸", "rows": [{"器件": "M1/M2", "W/L": "180u/0.54u", "工作区": "SAT"}]},
            ],
            sections=[
                {"title": "折衷分析", "body": "增大 L 有效压低 1/f 噪声并提升 ro。", "bullets": ["M1/M2 采用 lvt 管减小过驱动电压"]},
            ],
            dimensions={
                "execution": {"status": "pass", "label": "正常完成", "detail": "exit=0, 0 warnings"},
                "measurement": {"status": "pass", "label": "实测有效", "detail": "STB+TRAN 交叉验证"},
                "performance": {"status": "pass", "label": "全部达标", "detail": "硬指标全部通过"},
                "operating": {"status": "pass", "label": "DC 饱和（未测 SOA）", "detail": "6/6 SAT"},
                "dependencies": {"status": "info", "label": "部分记录", "detail": "记录网表指纹"},
            },
            plots=[
                {"title": "STB 幅度", "dataset": "stbSim.stb", "signals": ["db20(loopGain)"], "x_scale": "log"},
                {"title": "输入等效噪声谱", "series": [{"name": "TT 噪声", "x": [1e3, 1e4, 1e5, 1e6], "y": [51.5, 18.2, 6.4, 3.32], "unit": "nV/√Hz"}], "x_label": "freq", "x_unit": "Hz", "x_scale": "log", "y_scale": "log"},
            ],
            notes=["尚未覆盖全温度 PVT 与 Monte Carlo。", "理想偏置电流源噪声不在本范围。"],
        )
        html_out = built["html"]
        self.assertIn("Spec: &gt; 100 MHz", html_out)
        self.assertIn("余量: +260.8 MHz", html_out)
        self.assertIn("设计需求与实测指标核对", html_out)
        self.assertIn("设计迭代优化历程", html_out)
        self.assertIn("M5 落入线性区", html_out)
        self.assertIn("最终器件尺寸", html_out)
        self.assertIn("折衷分析", html_out)
        self.assertIn("输入等效噪声谱", html_out)
        self.assertIn("尚未覆盖全温度 PVT 与 Monte Carlo。", html_out)
        self.assertNotIn(">unknown<", html_out)
        self.assertEqual(built["plot_count"], 2)
        self.assertEqual(len(built["plot_manifest"]), 2)
        self.assertEqual(built["sections_included"]["spec_table_rows"], 2)
        self.assertEqual(built["sections_included"]["iteration_count"], 2)
        self.assertEqual(built["warnings"], [])

    def test_fast_scope_report_supports_spec_table_iterations_and_notes_list(self) -> None:
        mgr = _FakeReportManager()
        built = build_fast_scope_report(
            mgr,
            scope="testbench",
            project="T28_5T_OTA",
            testbench="ota5t_tb",
            title="TT / SS 工艺角对比",
            spec_table=[{"metric": "UGBW", "target": "> 100 MHz", "measured": "358.6–360.8 MHz", "status": "pass"}],
            iterations=[{"version": "R5", "title": "三角验证", "status": "pass"}],
            notes=["仅覆盖 27°C 典型电源。"],
        )
        self.assertIn("设计需求与实测指标核对", built["html"])
        self.assertIn("设计迭代优化历程", built["html"])
        self.assertIn("仅覆盖 27°C 典型电源。", built["html"])
        self.assertGreaterEqual(built["plot_count"], 2)

    def test_all_builtin_skills_match_skill_markdown_files_byte_for_byte(self) -> None:
        skills_dir = Path(__file__).resolve().parents[1] / "skills"
        self.assertIn("spiceowl-analog-design-loop", BUILTIN_SKILLS)
        for name, meta in BUILTIN_SKILLS.items():
            md_file = skills_dir / name / "SKILL.md"
            self.assertTrue(md_file.is_file(), f"Missing SKILL.md for {name}")
            self.assertEqual(md_file.read_text(encoding="utf-8"), meta["content"], f"Skill drift for {name}")

    def test_psf_ascii_reader_supports_stb_and_noise_with_struct_traces(self) -> None:
        import tempfile
        from spiceowl.integrations.psf_binary import index_waveform_directory, query_waveform

        stb_ascii = (
            'HEADER\n'
            '"PSFversion" "1.00"\n'
            '"simulator" "spectre"\n'
            '"analysis type" "stb"\n'
            '"analysis name" "stbSim"\n'
            'TYPE\n'
            '"sweep" FLOAT DOUBLE PROP(\n"key" "sweep"\n)\n'
            '"LOOPGAIN" COMPLEX DOUBLE PROP(\n"key" "gain"\n)\n'
            'SWEEP\n'
            '"freq" "sweep" PROP(\n"units" "Hz"\n)\n'
            'TRACE\n'
            '"loopGain" "LOOPGAIN"\n'
            'VALUE\n'
            '"freq" 1.0e+01\n'
            '"loopGain" (-100.0 0.0)\n'
            '"freq" 1.0e+08\n'
            '"loopGain" (-0.5 0.8660254)\n'
            'END\n'
        )
        noise_ascii = (
            'HEADER\n'
            '"PSFversion" "1.00"\n'
            '"simulator" "spectre"\n'
            '"analysis type" "noise"\n'
            '"analysis name" "noiseSim"\n'
            'TYPE\n'
            '"sweep" FLOAT DOUBLE PROP(\n"key" "sweep"\n)\n'
            '"V/sqrt(Hz)" FLOAT DOUBLE PROP(\n"units" "V/sqrt(Hz)"\n)\n'
            '"M1.nch" STRUCT(\n'
            '"fn" FLOAT DOUBLE PROP(\n"units" "V^2/Hz"\n)\n'
            '"id" FLOAT DOUBLE PROP(\n"units" "V^2/Hz"\n)\n'
            ')\n'
            'SWEEP\n'
            '"freq" "sweep" PROP(\n"units" "Hz"\n)\n'
            'TRACE\n'
            '"M1" "M1.nch"\n'
            '"in" "V/sqrt(Hz)"\n'
            'VALUE\n'
            '"freq" 1.0e+03\n'
            '"M1" (\n1.5e-16\n2.0e-18\n)\n'
            '"in" 5.0e-08\n'
            '"freq" 1.0e+06\n'
            '"M1" (\n1.5e-19\n2.0e-18\n)\n'
            '"in" 2.8e-09\n'
            'END\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp)
            (raw / "stbSim.stb").write_text(stb_ascii, encoding="utf-8")
            (raw / "noiseSim.noise").write_text(noise_ascii, encoding="utf-8")
            idx = index_waveform_directory(raw)
            by_name = {d["name"]: d for d in idx["datasets"]}
            self.assertEqual(by_name["stbSim.stb"]["analysis"], "stb")
            self.assertEqual(by_name["noiseSim.noise"]["analysis"], "noise")

            q_stb = query_waveform(raw / "stbSim.stb", ["loopGain"], mode="exact")
            self.assertEqual(q_stb["x"], [10.0, 1e8])
            self.assertAlmostEqual(q_stb["signals"]["loopGain"]["values"][0]["real"], -100.0)

            q_noise = query_waveform(raw / "noiseSim.noise", ["in", "M1:fn"], mode="exact")
            self.assertEqual(q_noise["x"], [1e3, 1e6])
            self.assertAlmostEqual(q_noise["signals"]["in"]["values"][1], 2.8e-9)
            self.assertAlmostEqual(q_noise["signals"]["M1:fn"]["values"][0], 1.5e-16)

    def test_netlist_edits_hint_includes_section_lines_and_dc_annotation_accepts_run_id(self) -> None:
        import tempfile
        from spiceowl.codex_bridge.transcript import derive_thread_title
        from spiceowl.domain.common import DomainError
        from spiceowl.service import Controller
        from spiceowl.standalone_agent import _apply_netlist_edits, build_standalone_dispatcher

        netlist = (
            "simulator lang=spectre\n"
            "include \"/pdk/models.scs\" section=ffmacro_mos_moscap\n"
            "parameters VDD=0.9 W1=360u\n"
        )
        with self.assertRaises(DomainError) as ctx:
            _apply_netlist_edits(netlist, [{"find": "section=ttmacro_mos_moscap", "replace": "section=ssmacro_mos_moscap"}])
        self.assertIn("Current include/section lines:", str(ctx.exception))
        self.assertIn("section=ffmacro_mos_moscap", str(ctx.exception))

        recorded = []
        with tempfile.TemporaryDirectory() as tmp:
            controller = Controller(Path(tmp))
            try:
                dispatcher = build_standalone_dispatcher(
                    controller,
                    ui_patch_sink=lambda kind, payload: recorded.append((kind, payload)) or len(recorded),
                )
                res = dispatcher.dispatch("chipdock_workbench", {
                    "operation": "set_dc_annotation",
                    "arguments": {"enabled": True, "preset": "compact", "run_id": "ota5t_final-175526"},
                })
                self.assertTrue(res["applied"])
                self.assertEqual(res["run_id"], "ota5t_final-175526")
            finally:
                controller.close()

        # Single-line [AInalog 工作台上下文] prefix is cleanly stripped from derived thread titles
        title = derive_thread_title("[AInalog 工作台上下文] 当前原理图：5T-OTA · file=five-t-ota.scs\n\n请帮我设计五管 OTA")
        self.assertEqual(title, "请帮我设计五管 OTA")


if __name__ == "__main__":
    unittest.main()
