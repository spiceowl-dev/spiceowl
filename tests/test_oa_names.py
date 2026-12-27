from __future__ import annotations
import base64
import json
from pathlib import Path
import subprocess
import tempfile
import unittest


class TestOaEscapedCdsLibNames(unittest.TestCase):
    """Verify Cadence OpenAccess #XX name decoding/encoding across browse, find, si export, and shadow check."""

    def _load_remote_ns(self, payload: dict | None = None) -> dict:
        from spiceowl.onboarding import ssh_import

        src = ssh_import._REMOTE_PY
        cutoff = src.index("\naction = PAYLOAD['action']\n")
        body = src[:cutoff]
        default_payload = {
            "action": "browse",
            "path": ".",
            "query": "",
            "max_entries": 200,
            "max_file_bytes": ssh_import.MAX_FILE_BYTES,
            "max_total_bytes": ssh_import.MAX_TOTAL_IMPORT_BYTES,
            "max_support_files": ssh_import.MAX_SUPPORT_FILES,
            "allowed_exts": sorted(ssh_import.ALLOWED_CIRCUIT_EXTS),
            "sensitive_exact": sorted(ssh_import._SENSITIVE_EXACT),
            "sensitive_suffixes": list(ssh_import._SENSITIVE_SUFFIXES),
            "sensitive_substrings": list(ssh_import._SENSITIVE_SUBSTRINGS),
            "include_maestro": False,
            "preserve_rnl": False,
        }
        if payload:
            default_payload.update(payload)
        encoded = base64.b64encode(json.dumps(default_payload).encode("utf-8")).decode("ascii")
        code = body.replace("__PAYLOAD_B64__", encoded)
        ns: dict = {}
        exec(compile(code, "<ssh_import_remote_py>", "exec"), ns)
        return ns

    def test_symbol_read_isolated_from_schematic_and_netlister(self):
        from unittest.mock import patch
        ns = self._load_remote_ns({"action": "oa_symbols", "cds_lib": "/project/cds.lib",
                                   "skill": "write(__OUT_JSON__)"})
        work = []
        def dump(directory, hint, script):
            work.append(Path(directory))
            self.assertEqual((work[0] / "cds.lib").read_text(), "INCLUDE /project/cds.lib\n")
            self.assertIn("oa_geometry.json", script)
            return {"ok": True, "symbols": []}, "dbAccess", None
        ns.update(_run_oa_geometry_dump=dump, _discover_cadence_setup_scripts=lambda: [],
                  resolve_user_path=lambda x: x, _run_si_netlist=lambda *a: self.fail("netlisting"))
        original = ns["os"].path.isfile
        with patch.object(ns["os"].path, "isfile", side_effect=lambda p: p == "/project/cds.lib" or original(p)):
            self.assertEqual(ns["do_symbols"]()["tool"], "dbAccess")
        self.assertFalse(work[0].exists())

    def test_oa_decode_and_encode_roundtrip(self):
        ns = self._load_remote_ns()
        decode = ns["oa_decode_name"]
        encode = ns["oa_encode_cds_name"]

        self.assertEqual(decode("LLM4ADC#2dTest#2d2026#2d10#2d22"), "LLM4ADC-Test-2026-10-22")
        self.assertEqual(decode("my#20lib#23v1"), "my lib#v1")
        self.assertEqual(decode("plain_lib.1"), "plain_lib.1")
        # Non-printable escapes are left intact
        self.assertEqual(decode("bad#0alib"), "bad#0alib")

        self.assertEqual(encode("LLM4ADC-Test-2026-10-22"), "LLM4ADC#2dTest#2d2026#2d10#2d22")
        # Idempotent when given an already OA-escaped disk/cds.lib token
        self.assertEqual(encode("LLM4ADC#2dTest#2d2026#2d10#2d22"), "LLM4ADC#2dTest#2d2026#2d10#2d22")
        self.assertEqual(encode("my lib"), "my#20lib")

    def test_parse_cds_lib_find_and_browse_oa_escaped_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            lib_dir = root / "LLM4ADC#2dTest#2d2026#2d10#2d22"
            sch_dir = lib_dir / "ADC#2dCMP" / "schematic"
            sch_dir.mkdir(parents=True)
            (sch_dir / "sch.oa").write_bytes(b"OA_STUB")
            cds_path = root / "cds.lib"
            cds_path.write_text(
                f"DEFINE LLM4ADC#2dTest#2d2026#2d10#2d22 {lib_dir}\n",
                encoding="utf-8",
            )

            ns = self._load_remote_ns({"action": "browse", "path": str(root)})
            libs = ns["parse_cds_lib"](str(root))
            self.assertEqual(
                libs,
                [{
                    "name": "LLM4ADC-Test-2026-10-22",
                    "cds_name": "LLM4ADC#2dTest#2d2026#2d10#2d22",
                    "path": str(lib_dir),
                }],
            )

            found_cds, found_name, defined = ns["find_cds_lib_for_library"](str(lib_dir))
            self.assertEqual(found_cds, str(cds_path))
            self.assertEqual(found_name, "LLM4ADC-Test-2026-10-22")
            self.assertTrue(defined)

            browse_root = ns["do_browse"]()
            self.assertTrue(browse_root["ok"])
            self.assertEqual(
                browse_root["cds_libraries"],
                [{"name": "LLM4ADC-Test-2026-10-22", "cds_name": "LLM4ADC#2dTest#2d2026#2d10#2d22", "path": str(lib_dir)}],
            )

            ns_cell = self._load_remote_ns({"action": "browse", "path": str(lib_dir / "ADC#2dCMP")})
            browse_cell = ns_cell["do_browse"]()
            vctx = browse_cell["virtuoso_context"]
            self.assertEqual(vctx["lib_name"], "LLM4ADC-Test-2026-10-22")
            self.assertEqual(vctx["cell_name"], "ADC-CMP")
            self.assertEqual(vctx["view_name"], "schematic")

            ns_find = self._load_remote_ns({"action": "find", "path": str(root), "query": "LLM4ADC-Test ADC-CMP"})
            found = ns_find["do_find"]()
            self.assertTrue(found["ok"])
            sch_matches = [m for m in found["matches"] if m["kind"] == "schematic"]
            self.assertEqual(len(sch_matches), 1)
            self.assertEqual(sch_matches[0]["lib_name"], "LLM4ADC-Test-2026-10-22")
            self.assertEqual(sch_matches[0]["cell_name"], "ADC-CMP")

            # Fallback when no cds.lib defines the library directory
            cds_path.unlink()
            fallback_cds, fallback_name, fallback_defined = ns["find_cds_lib_for_library"](str(lib_dir))
            self.assertIsNone(fallback_cds)
            self.assertEqual(fallback_name, "LLM4ADC-Test-2026-10-22")
            self.assertFalse(fallback_defined)

    def test_export_schematic_uses_decoded_si_env_and_encoded_cds_lib(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            lib_dir = root / "LLM4ADC#2dTest#2d2026#2d10#2d22"
            sch_dir = lib_dir / "ADC#2dCMP" / "schematic"
            sch_dir.mkdir(parents=True)
            (sch_dir / "sch.oa").write_bytes(b"OA_STUB")
            cds_path = root / "cds.lib"
            cds_path.write_text(
                f"DEFINE LLM4ADC#2dTest#2d2026#2d10#2d22 {lib_dir}\n",
                encoding="utf-8",
            )

            recorded: list[dict] = []

            def fake_run_si(work_dir, forced_env=None):
                wd = Path(work_dir)
                recorded.append({
                    "cds_lib": (wd / "cds.lib").read_text(encoding="utf-8"),
                    "si_env": (wd / "si.env").read_text(encoding="utf-8"),
                })
                (wd / "netlistHeader").write_text("simulator lang=spectre\nglobal 0\n", encoding="utf-8")
                (wd / "netlist").write_text("R0 (IN OUT) resistor r=1k\n", encoding="utf-8")
                return "si", None, None, ""

            ns = self._load_remote_ns({"action": "export_schematic", "path": str(sch_dir)})
            ns["_run_si_netlist"] = fake_run_si
            res = ns["do_export_schematic"]()
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["lib_name"], "LLM4ADC-Test-2026-10-22")
            self.assertEqual(res["cell_name"], "ADC-CMP")
            self.assertIn('simLibName = "LLM4ADC-Test-2026-10-22"', recorded[0]["si_env"])
            self.assertIn('simCellName = "ADC-CMP"', recorded[0]["si_env"])
            self.assertIn(f"SOFTINCLUDE {cds_path}", recorded[0]["cds_lib"])
            self.assertNotIn("DEFINE ", recorded[0]["cds_lib"])

            # Without cds.lib defining the library, cds.lib must emit OA-encoded DEFINE token
            cds_path.unlink()
            recorded.clear()
            ns2 = self._load_remote_ns({"action": "export_schematic", "path": str(sch_dir)})
            ns2["_run_si_netlist"] = fake_run_si
            res2 = ns2["do_export_schematic"]()
            self.assertTrue(res2["ok"], res2)
            self.assertIn('simLibName = "LLM4ADC-Test-2026-10-22"', recorded[0]["si_env"])
            self.assertIn(f"DEFINE LLM4ADC#2dTest#2d2026#2d10#2d22 {lib_dir}", recorded[0]["cds_lib"])

    def test_shadow_check_and_extract_cadence_error_with_oa_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            lib_dir = root / "LLM4ADC#2dTest#2d2026#2d10#2d22"
            sch_dir = lib_dir / "ADC#2dCMP" / "schematic"
            work_dir = root / "work"
            sch_dir.mkdir(parents=True)
            work_dir.mkdir()
            (sch_dir / "sch.oa").write_bytes(b"OA_STUB")
            cds_path = root / "cds.lib"
            cds_path.write_text(
                f"DEFINE LLM4ADC#2dTest#2d2026#2d10#2d22 {lib_dir}\n",
                encoding="utf-8",
            )

            ns = self._load_remote_ns()
            err_text = ns["_extract_cadence_error"](
                "ERROR (OSSHNL-103): Unable to open the design, library 'LLM4ADC#2dTest#2d2026#2d10#2d22'.\n"
                "*WARNING* (DB-270210): dbOpenCellViewByType: library 'LLM4ADC#2dTest#2d2026#2d10#2d22' does not exist\n",
                "",
                255,
            )
            self.assertIn("OSSHNL-103", err_text)
            self.assertIn("DB-270210", err_text)

            ns["_find_on_path"] = lambda exe: "/fake/virtuoso" if exe == "virtuoso" else None

            class _FakeProc:
                returncode = 0

                def communicate(self):
                    (work_dir / "shadow_check.ok").write_text("OK\n", encoding="utf-8")
                    return b"", b""

            import types

            ns["subprocess"] = types.SimpleNamespace(
                Popen=lambda *a, **kw: _FakeProc(),
                PIPE=subprocess.PIPE,
                DEVNULL=subprocess.DEVNULL,
            )
            ok, msg = ns["_shadow_check_and_save"](
                str(work_dir),
                str(cds_path),
                "LLM4ADC-Test-2026-10-22",
                str(lib_dir),
                [("LLM4ADC-Test-2026-10-22", "ADC-CMP", "schematic")],
                None,
            )
            self.assertTrue(ok, msg)
            shadow_cds = (work_dir / "cds.lib").read_text(encoding="utf-8")
            shadow_il = (work_dir / "shadow_check.il").read_text(encoding="utf-8")
            self.assertIn("UNDEFINE LLM4ADC#2dTest#2d2026#2d10#2d22", shadow_cds)
            self.assertIn("DEFINE LLM4ADC#2dTest#2d2026#2d10#2d22", shadow_cds)
            self.assertIn('list("LLM4ADC-Test-2026-10-22" "ADC-CMP" "schematic")', shadow_il)
            self.assertTrue((work_dir / "shadow_libs" / "LLM4ADC#2dTest#2d2026#2d10#2d22" / "ADC#2dCMP" / "schematic" / "sch.oa").is_file())
