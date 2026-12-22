"""Tests for CircuitGit-shared SSH Library Manager, netlist import, and entry handoff."""

from __future__ import annotations

import base64
import http.client
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen

from spiceowl.service import Controller
from spiceowl.domain.common import DomainError
from spiceowl.onboarding.ssh_import import (
    BROWSE_SCHEMA,
    CIRCUITGIT_ENTRY_SCHEMA,
    FIND_SCHEMA,
    IMPORT_SCHEMA,
    SCHEMATIC_EXPORT_SCHEMA,
    browse_remote_netlists,
    export_remote_schematic,
    fetch_remote_netlist,
    find_remote_library_targets,
    is_circuit_filename,
    is_sensitive_name,
    validate_circuitgit_entry,
    validate_remote_path,
    validate_ssh_target,
)
from spiceowl.web.server import make_server


def _local_python_runner(argv, *, input=b"", capture_output=True, timeout=25):
    """Execute the framed remote /bin/sh -s script locally to test _REMOTE_PY end-to-end."""
    return subprocess.run(
        ["/bin/sh", "-s"],
        input=input,
        capture_output=capture_output,
        timeout=timeout,
    )


class TestSshImportValidation(unittest.TestCase):
    def test_validates_ssh_target_and_blocks_options(self):
        self.assertEqual(validate_ssh_target("sim-node-a"), "sim-node-a")
        self.assertEqual(validate_ssh_target("alice@sim-node-a.example.invalid"), "alice@sim-node-a.example.invalid")
        for bad in ("", "-oProxyCommand=evil", "host with space", "host;rm -rf /", "a" * 241):
            with self.assertRaises(DomainError):
                validate_ssh_target(bad)

    def test_blocks_sensitive_names_and_paths(self):
        for bad in (".ssh", "id_ed25519", "my.pem", "flexlm.lic", ".env", "api_token.scs", "secret_key.txt"):
            self.assertTrue(is_sensitive_name(bad), bad)
            self.assertFalse(is_circuit_filename(bad), bad)
        for bad_path in ("relative/path.scs", "/tmp/../etc/passwd", "~/.ssh/config", "/work/secret_netlist.scs"):
            with self.assertRaises(DomainError):
                validate_remote_path(bad_path, allow_empty=False)
        self.assertEqual(validate_remote_path("~/projects/top.scs", require_circuit_ext=True), "~/projects/top.scs")
        with self.assertRaises(DomainError):
            validate_remote_path("~/projects/notes.pdf", require_circuit_ext=True)


@unittest.skipIf(sys.platform == "win32", "Local POSIX /bin/sh remote-script execution tests require POSIX")
class TestSshBrowseAndImportExecution(unittest.TestCase):
    def test_browse_lists_dirs_netlists_and_parses_cds_lib(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib_dir = root / "adc_lib"
            lib_dir.mkdir()
            (root / "tb_top.scs").write_text("simulator lang=spectre\n", encoding="utf-8")
            (root / "sub.sp").write_text("* sub\n", encoding="utf-8")
            (root / "ignore.pdf").write_text("pdf", encoding="utf-8")
            (root / "id_rsa").write_text("PRIVATE", encoding="utf-8")
            (root / ".hidden").mkdir()
            (root / "cds.lib").write_text(
                "-- Cadence library list\n"
                f"DEFINE adc_lib {lib_dir}\n"
                "DEFINE missing_lib /nonexistent/path\n",
                encoding="utf-8",
            )

            res = browse_remote_netlists("sim-node-a", None, str(root), runner=_local_python_runner)
            self.assertEqual(res["schema"], BROWSE_SCHEMA)
            self.assertEqual(res["ssh_target"], "sim-node-a")
            self.assertEqual(res["cwd"], str(root.resolve()))
            names = [e["name"] for e in res["entries"]]
            self.assertEqual(names, ["adc_lib", "tb_top.scs", "sub.sp"])
            self.assertNotIn("id_rsa", names)
            self.assertNotIn(".hidden", names)
            self.assertNotIn("ignore.pdf", names)
            self.assertEqual(res["cds_libraries"], [{"name": "adc_lib", "path": str(lib_dir.resolve())}])
            self.assertEqual(res["netlist_count"], 2)

    def test_import_fetches_netlist_and_recursive_relative_includes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub_dir = root / "blocks"
            sub_dir.mkdir()
            (sub_dir / "stage1.scs").write_text(
                "subckt stage1 in out\nR1 (in out) resistor r=1k\nends stage1\n",
                encoding="utf-8",
            )
            (root / "top.scs").write_text(
                'simulator lang=spectre\ninclude "blocks/stage1.scs"\ninclude "/opt/pdk/external.scs"\n',
                encoding="utf-8",
            )

            res = fetch_remote_netlist(
                "sim-node-a", None, str(root / "top.scs"), include_dependencies=True, runner=_local_python_runner
            )
            self.assertEqual(res["schema"], IMPORT_SCHEMA)
            self.assertEqual(res["file_name"], "top.scs")
            self.assertIn("include \"blocks/stage1.scs\"", res["text"])
            self.assertEqual(list(res["support_files"].keys()), ["blocks/stage1.scs"])
            self.assertIn("subckt stage1", res["support_files"]["blocks/stage1.scs"])

    def test_browse_and_export_virtuoso_schematic_with_and_without_maestro(self):
        import os

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib_dir = root / "my_adc_lib"
            cell_dir = lib_dir / "tb_amp"
            sch_dir = cell_dir / "schematic"
            maestro_dir = cell_dir / "maestro"
            bin_dir = root / "fakebin"
            sch_dir.mkdir(parents=True)
            maestro_dir.mkdir(parents=True)
            bin_dir.mkdir()

            (root / "cds.lib").write_text(f"DEFINE my_adc_lib {lib_dir}\n", encoding="utf-8")
            (sch_dir / "sch.oa").write_bytes(b"OA_BINARY_STUB")
            (maestro_dir / "maestro.sdb").write_text(
                """<?xml version="1.0"?>
<setupdb version="6">maestro
  <active>Active Setup
    <corners>
      <corner enabled="1">CTT
        <vars><var>temperature<value>-40 27 125</value></var></vars>
        <models><model enabled="1">m.scs<modelfile>/opt/pdk/models.scs</modelfile><modelsection>"tt"</modelsection></model></models>
      </corner>
      <corner enabled="1">CSS
        <vars><var>temperature<value>-40 27 125</value></var></vars>
      </corner>
    </corners>
    <tests>
      <test enabled="1">tb_amp_test
        <tooloptions>
          <option>sim<value>spectre</value></option>
          <option>cell<value>tb_amp</value></option>
        </tooloptions>
        <vars>
          <var>vdd<value>1.2</value></var>
          <var>vin<value>1m 5m 10m</value></var>
        </vars>
      </test>
    </tests>
  </active>
</setupdb>
""",
                encoding="utf-8",
            )
            (maestro_dir / "active.state").write_text(
                """<?xml version="1.0"?>
<statedb version="5">active
  <Test Name="tb_amp_test">
    <component Name="analyses" Type="skillTable">asiEnvSaveTable
      <analyses Name="analysis">
        <analysis Name="tran">
          <partition Name="fields">
            <field Name="enable" Type="list">(t)</field>
            <field Name="stop" Type="string">"50n"</field>
            <field Name="errpreset" Type="string">"conservative"</field>
          </partition>
        </analysis>
        <analysis Name="dc">
          <partition Name="fields">
            <field Name="enable" Type="list">(t)</field>
            <field Name="saveOppoint" Type="symbol">t</field>
          </partition>
        </analysis>
      </analyses>
    </component>
    <component Name="modelSetup" Type="skillTable">modelSetup
      <field Name="modelFiles" Type="list">(("/opt/pdk/models.scs" "tt_mos"))</field>
    </component>
    <component Name="simulatorOptions" Type="skillTable">asiEnvSaveTable
      <partition Name="opts">
        <field Name="temp" Type="string">"27"</field>
        <field Name="reltol" Type="string">"1e-4"</field>
      </partition>
    </component>
    <component Name="outputs" Type="skillTable">outputs
      <partition Name="outputsCommon">
        <field Name="outputList" Type="skillList">
          <field Name="outputList_0" Type="defstruct">sevOutputStruct
            <field Name="signal" Type="string">"/VOUT"</field>
            <field Name="type" Type="symbol">net</field>
            <field Name="save" Type="symbol">t</field>
          </field>
          <field Name="outputList_1" Type="defstruct">sevOutputStruct
            <field Name="signal" Type="string">"/I0/M1/D"</field>
            <field Name="type" Type="symbol">terminal</field>
            <field Name="save" Type="symbol">t</field>
          </field>
        </field>
      </partition>
    </component>
  </Test>
</statedb>
""",
                encoding="utf-8",
            )

            # Fake headless Cadence `si` executable on PATH
            fake_si = bin_dir / "si"
            fake_si.write_text(
                "#!/bin/sh\n"
                "cat > netlistHeader <<'H'\n"
                "// Generated for: spectre\n"
                "simulator lang=spectre\n"
                "global 0\n"
                "H\n"
                "cat > netlist <<'N'\n"
                "R0 (IN VOUT) resistor r=1k\n"
                "C0 (VOUT 0) capacitor c=1p\n"
                "N\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_si.chmod(0o755)

            # Fake headless Cadence `dbAccess` executable that emits valid OA geometry JSON
            fake_db = bin_dir / "dbAccess"
            fake_db.write_text(
                "#!/bin/sh\n"
                "cat > oa_geometry.json <<'J'\n"
                "{\"ok\":true,\"top\":{\"lib\":\"my_adc_lib\",\"cell\":\"tb_amp\",\"view\":\"schematic\"},"
                "\"cells\":[{\"lib\":\"my_adc_lib\",\"cell\":\"tb_amp\",\"view\":\"schematic\",\"dbu\":160.0,"
                "\"instances\":["
                "{\"name\":\"R0\",\"lib\":\"analogLib\",\"cell\":\"res\",\"view\":\"symbol\",\"purpose\":\"\",\"xy\":[0.0,1.0],\"orient\":\"R0\",\"nlAction\":\"\",\"instTerms\":[[\"PLUS\",\"IN\"],[\"MINUS\",\"VOUT\"]]},"
                "{\"name\":\"C0\",\"lib\":\"analogLib\",\"cell\":\"cap\",\"view\":\"symbol\",\"purpose\":\"\",\"xy\":[2.0,0.0],\"orient\":\"MY\",\"nlAction\":\"\",\"instTerms\":[[\"PLUS\",\"VOUT\"],[\"MINUS\",\"0\"]]},"
                "{\"name\":\"G0\",\"lib\":\"basic\",\"cell\":\"gnd\",\"view\":\"symbol\",\"purpose\":\"\",\"xy\":[2.0,-1.0],\"orient\":\"R0\",\"nlAction\":\"\",\"instTerms\":[[\"gnd!\",\"gnd!\"]]}"
                "],\"terminals\":[{\"name\":\"VOUT\",\"dir\":\"output\",\"xy\":[3.0,1.0],\"bBox\":null,\"orient\":\"R0\"}],"
                "\"wires\":[{\"net\":\"VOUT\",\"pts\":[[0.5,1.0],[2.0,1.0],[2.0,0.5]]}],"
                "\"labels\":[{\"net\":\"VOUT\",\"text\":\"VOUT\",\"xy\":[1.25,1.1],\"orient\":\"R0\"}]}],"
                "\"symbols\":{"
                "\"analogLib/res/symbol\":{\"lib\":\"analogLib\",\"cell\":\"res\",\"view\":\"symbol\",\"dbu\":160.0,\"bBox\":[-0.5,-0.2,0.5,0.2],\"termOrder\":[\"PLUS\",\"MINUS\"],\"terms\":[{\"name\":\"PLUS\",\"dir\":\"inputOutput\",\"bBox\":[-0.55,-0.05,-0.45,0.05]},{\"name\":\"MINUS\",\"dir\":\"inputOutput\",\"bBox\":[0.45,-0.05,0.55,0.05]}],\"shapes\":[{\"type\":\"line\",\"layer\":\"device\",\"purpose\":\"drawing\",\"pts\":[[-0.5,0],[0.5,0]]}]},"
                "\"analogLib/cap/symbol\":{\"lib\":\"analogLib\",\"cell\":\"cap\",\"view\":\"symbol\",\"dbu\":160.0,\"bBox\":[-0.2,-0.5,0.2,0.5],\"termOrder\":[\"PLUS\",\"MINUS\"],\"terms\":[{\"name\":\"PLUS\",\"dir\":\"inputOutput\",\"bBox\":[-0.05,0.45,0.05,0.55]},{\"name\":\"MINUS\",\"dir\":\"inputOutput\",\"bBox\":[-0.05,-0.55,0.05,-0.45]}],\"shapes\":[{\"type\":\"line\",\"layer\":\"device\",\"purpose\":\"drawing\",\"pts\":[[0,0.5],[0,-0.5]]}]},"
                "\"basic/gnd/symbol\":{\"lib\":\"basic\",\"cell\":\"gnd\",\"view\":\"symbol\",\"dbu\":160.0,\"bBox\":[-0.2,-0.3,0.2,0.0],\"termOrder\":[],\"terms\":[{\"name\":\"gnd!\",\"dir\":\"inputOutput\",\"bBox\":[-0.05,-0.05,0.05,0.05]}],\"shapes\":[{\"type\":\"line\",\"layer\":\"device\",\"purpose\":\"drawing\",\"pts\":[[0,0],[0,-0.2]]}]}"
                "}}\n"
                "J\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_db.chmod(0o755)

            def runner_with_fake_si(argv, *, input=b"", capture_output=True, timeout=25):
                env = dict(os.environ)
                env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
                return subprocess.run(
                    ["/bin/sh", "-s"],
                    input=input,
                    capture_output=capture_output,
                    timeout=timeout,
                    env=env,
                )

            # 1. Browse library directory: sees tb_amp cell with schematic + maestro tags
            b_lib = browse_remote_netlists("sim-node-a", None, str(lib_dir), runner=runner_with_fake_si)
            cell_entry = next(e for e in b_lib["entries"] if e["name"] == "tb_amp")
            self.assertEqual(cell_entry["virtuoso_kind"], "cell")
            self.assertTrue(cell_entry["has_schematic"])
            self.assertEqual(cell_entry["maestro_views"], ["maestro"])

            # 2. Browse schematic directory directly: detects virtuoso_context + maestro summary
            b_sch = browse_remote_netlists("sim-node-a", None, str(sch_dir), runner=runner_with_fake_si)
            vctx = b_sch["virtuoso_context"]
            self.assertIsNotNone(vctx)
            self.assertTrue(vctx["is_schematic_view"])
            self.assertEqual(vctx["lib_name"], "my_adc_lib")
            self.assertEqual(vctx["cell_name"], "tb_amp")
            self.assertEqual(len(vctx["maestro_views"]), 1)
            msum = vctx["maestro_views"][0]["summary"]
            self.assertEqual(msum["variables"]["vdd"], "1.2")
            self.assertEqual(msum["variables"]["vin"], "1m")
            self.assertEqual(len(msum["analyses"]), 2)

            # 3. Export WITH Maestro merged AND RNL geometry preserved (default)
            exp_with = export_remote_schematic(
                "sim-node-a", None, str(sch_dir), include_maestro=True, preserve_rnl=True, runner=runner_with_fake_si
            )
            self.assertEqual(exp_with["schema"], SCHEMATIC_EXPORT_SCHEMA)
            self.assertEqual(exp_with["file_name"], "tb_amp.scs")
            self.assertTrue(exp_with["maestro_applied"])
            self.assertTrue(exp_with["rnl_applied"])
            self.assertEqual(exp_with["oa_tool"], "dbAccess")
            self.assertEqual(exp_with["rnl_stats"]["placed"], 2)
            self.assertGreaterEqual(exp_with["rnl_stats"]["wires"], 2)
            self.assertEqual(exp_with["text"].splitlines()[1], '// @RNL(type="header") { @VERSION("0.3") }')
            self.assertIn('#"R0" @PLACE(0, 16) => @ORIENT("R0")', exp_with["text"])
            self.assertIn('#"C0" @PLACE(32, 0) => @ORIENT("MY")', exp_with["text"])
            self.assertIn('include "/opt/pdk/models.scs" section=tt_mos', exp_with["text"])
            self.assertIn("parameters vdd=1.2 vin=1m", exp_with["text"])
            self.assertIn("tran tran stop=50n errpreset=conservative", exp_with["text"])
            self.assertIn("dcOp dc ", exp_with["text"])
            self.assertIn("save VOUT I0.M1:D", exp_with["text"])

            # 4. Export WITHOUT Maestro and WITHOUT RNL (pure schematic netlist)
            exp_pure = export_remote_schematic(
                "sim-node-a", None, str(sch_dir), include_maestro=False, preserve_rnl=False, runner=runner_with_fake_si
            )
            self.assertFalse(exp_pure["maestro_applied"])
            self.assertFalse(exp_pure["rnl_applied"])
            self.assertNotIn("@RNL", exp_pure["text"])
            self.assertIn("R0 (IN VOUT) resistor r=1k", exp_pure["text"])
            self.assertNotIn("tran tran stop=50n", exp_pure["text"])
            self.assertEqual(len(exp_pure["detected_maestro"]), 1)

    def test_osshnl109_auto_shadow_recovery_preserves_original_files(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            lib_dir = root / "my_adc_lib"
            sch_dir = lib_dir / "tb_unchecked" / "schematic"
            bin_dir = root / "bin"
            sch_dir.mkdir(parents=True)
            bin_dir.mkdir(parents=True)
            (root / "cds.lib").write_text(f"DEFINE my_adc_lib {lib_dir}\n", encoding="utf-8")
            (sch_dir / "sch.oa").write_bytes(b"OA_UNTOUCHED")
            (sch_dir / "sch.oa.cdslck").write_text("stale lock", encoding="utf-8")

            # Fake `si` that fails with OSSHNL-109 until cds.lib points to shadow_libs (after shadow check)
            fake_si = bin_dir / "si"
            fake_si.write_text(
                "#!/bin/sh\n"
                "if ! grep -q 'shadow_libs' cds.lib 2>/dev/null; then\n"
                "  echo 'Virtuoso Framework License (111) was checked out successfully.'\n"
                "  echo \"ERROR (OSSHNL-109): The cellview 'my_adc_lib/tb_unchecked/schematic' has been modified since the last extraction.\"\n"
                "  echo 'End netlisting'\n"
                "  exit 255\n"
                "fi\n"
                "cat > netlistHeader <<'H'\n"
                "// Generated for: spectre\n"
                "simulator lang=spectre\n"
                "global 0\n"
                "H\n"
                "cat > netlist <<'N'\n"
                "R0 (IN OUT) resistor r=1k\n"
                "N\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_si.chmod(0o755)

            # Fake `virtuoso` that simulates schCheck+dbSave and writes shadow_check.ok
            fake_virtuoso = bin_dir / "virtuoso"
            fake_virtuoso.write_text(
                "#!/bin/sh\n"
                "echo OK > shadow_check.ok\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_virtuoso.chmod(0o755)

            def runner(argv, *, input=b"", capture_output=True, timeout=25):
                env = dict(os.environ)
                env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
                return subprocess.run(["/bin/sh", "-s"], input=input, capture_output=capture_output, timeout=timeout, env=env)

            res = export_remote_schematic(
                "sim-node-a", None, str(sch_dir), include_maestro=False, preserve_rnl=False, runner=runner
            )
            self.assertIn("R0 (IN OUT) resistor r=1k", res["text"])
            self.assertTrue(any("OSSHNL-109" in w for w in res["warnings"]))
            # Original design directory and even its stale lock file were never modified!
            self.assertEqual((sch_dir / "sch.oa").read_bytes(), b"OA_UNTOUCHED")
            self.assertTrue((sch_dir / "sch.oa.cdslck").exists())


class TestVirtuosoRnlInjection(unittest.TestCase):
    def test_remote_dump_uses_dedicated_master_symbol_handle(self):
        # Accessing an instance's master through inst~>master made the local
        # schematic `cv` in Virtuoso resolve to trans_ulvt_mac/symbol.  Their
        # comparator and calibration mux then lost all wires and schematic
        # terminals.  Keep symbol capture on a separately opened view handle.
        from spiceowl.onboarding.virtuoso_rnl import REMOTE_OA_DUMP_SKILL

        self.assertNotIn("master = inst~>master", REMOTE_OA_DUMP_SKILL)
        self.assertIn(
            'errset(master = dbOpenCellViewByType(ilib icell iview "" "r") nil)',
            REMOTE_OA_DUMP_SKILL,
        )
        self.assertIn("dbClose(master)", REMOTE_OA_DUMP_SKILL)

    def test_multi_level_subckt_bundle_junction_and_line2_header(self):
        from spiceowl.onboarding.virtuoso_rnl import inject_rnl_geometry

        netlist = "\n".join([
            "// Generated for: spectre",
            "simulator lang=spectre",
            "global 0",
            "subckt InvBlock IN OUT VDD VSS",
            "    M0_0 (OUT IN VSS VSS) nch l=40n w=1u",
            "    M0_1 (OUT IN VSS VSS) nch l=40n w=1u",
            "ends InvBlock",
            "I0 (VIN VOUT VDD 0) InvBlock",
            "R0 (VOUT 0) resistor r=1k",
        ]) + "\n"
        oa_geom = {
            "ok": True,
            "top": {"lib": "demo_lib", "cell": "tb_top", "view": "schematic"},
            "cells": [
                {
                    "lib": "demo_lib", "cell": "InvBlock", "view": "schematic", "dbu": 160.0,
                    "instances": [
                        {"name": "M0<1:0>", "lib": "pdk", "cell": "nch", "view": "symbol", "purpose": "",
                         "xy": [1.0, 2.0], "orient": "R90", "nlAction": "",
                         "instTerms": [["D", "OUT"], ["G", "IN"], ["S", "VSS"], ["B", "VSS"]]},
                    ],
                    "terminals": [
                        {"name": "IN", "dir": "input", "xy": [0.0, 2.0], "bBox": None, "orient": "R0"},
                        {"name": "OUT", "dir": "output", "xy": [3.0, 2.0], "bBox": None, "orient": "R0"},
                    ],
                    "wires": [
                        {"net": "OUT", "pts": [[1.0, 2.0], [2.0, 2.0]]},
                        {"net": "OUT", "pts": [[2.0, 2.0], [3.0, 2.0]]},
                        {"net": "OUT", "pts": [[2.0, 2.0], [2.0, 3.0]]},
                    ],
                    "labels": [{"net": "OUT", "text": "OUT", "xy": [2.5, 2.1], "orient": "R0"}],
                },
                {
                    "lib": "demo_lib", "cell": "tb_top", "view": "schematic", "dbu": 160.0,
                    "instances": [
                        {"name": "I0", "lib": "demo_lib", "cell": "InvBlock", "view": "symbol", "purpose": "",
                         "xy": [0.0, 0.0], "orient": "R0", "nlAction": "",
                         "instTerms": [["IN", "VIN"], ["OUT", "VOUT"], ["VDD", "VDD"], ["VSS", "0"]]},
                        {"name": "R0", "lib": "analogLib", "cell": "res", "view": "symbol", "purpose": "",
                         "xy": [2.0, 0.0], "orient": "MX", "nlAction": "",
                         "instTerms": [["PLUS", "VOUT"], ["MINUS", "0"]]},
                    ],
                    "terminals": [],
                    "wires": [{"net": "VOUT", "pts": [[0.5, 0.0], [1.5, 0.0]]}],
                    "labels": [],
                },
            ],
            "symbols": {
                "demo_lib/InvBlock/symbol": {
                    "lib": "demo_lib", "cell": "InvBlock", "view": "symbol", "dbu": 160.0,
                    "bBox": [-0.5, -0.5, 0.5, 0.5], "termOrder": ["IN", "OUT", "VDD", "VSS"],
                    "terms": [
                        {"name": "IN", "dir": "input", "bBox": [-0.55, -0.05, -0.45, 0.05]},
                        {"name": "OUT", "dir": "output", "bBox": [0.45, -0.05, 0.55, 0.05]},
                        {"name": "VDD", "dir": "inputOutput", "bBox": [-0.05, 0.45, 0.05, 0.55]},
                        {"name": "VSS", "dir": "inputOutput", "bBox": [-0.05, -0.55, 0.05, -0.45]},
                    ],
                    "shapes": [
                        {"type": "rect", "layer": "device", "purpose": "drawing", "bBox": [-0.5, -0.5, 0.5, 0.5]},
                        # Virtuoso's symbol selection box is stored on the "instance" layer. It is
                        # invisible in Virtuoso and must not become RNL artwork.
                        {"type": "rect", "layer": "instance", "purpose": "drawing", "bBox": [-0.25, -0.25, 0.75, 0.75]},
                        {"type": "line", "layer": "instance", "purpose": "drawing", "pts": [[-0.25, 0.75], [0.75, 0.75]]},
                        # These metadata labels are not artwork, but they still position the
                        # exported name/model text and must be kept.
                        {"type": "label", "layer": "instance", "purpose": "label", "text": "cdsName", "xy": [-0.75, -0.25]},
                        {"type": "label", "layer": "instance", "purpose": "label", "text": "partName", "xy": [0.0, -0.75]},
                    ],
                },
                "pdk/nch/symbol": {
                    "lib": "pdk", "cell": "nch", "view": "symbol", "dbu": 160.0,
                    "bBox": [0.0, -0.25, 0.25, 0.25], "termOrder": ["D", "G", "S", "B"],
                    "terms": [
                        {"name": "D", "dir": "inputOutput", "bBox": [0.2, 0.2, 0.3, 0.3]},
                        {"name": "G", "dir": "inputOutput", "bBox": [-0.05, -0.05, 0.05, 0.05]},
                    ],
                    "shapes": [{"type": "line", "layer": "device", "purpose": "drawing", "pts": [[0, 0], [0.25, 0]]}],
                },
                "analogLib/res/symbol": {
                    "lib": "analogLib", "cell": "res", "view": "symbol", "dbu": 160.0,
                    "bBox": [-0.5, -0.1, 0.5, 0.1], "termOrder": ["PLUS", "MINUS"],
                    "terms": [
                        {"name": "PLUS", "dir": "inputOutput", "bBox": [-0.55, -0.05, -0.45, 0.05]},
                        {"name": "MINUS", "dir": "inputOutput", "bBox": [0.45, -0.05, 0.55, 0.05]},
                    ],
                    "shapes": [{"type": "line", "layer": "device", "purpose": "drawing", "pts": [[-0.5, 0], [0.5, 0]]}],
                },
            },
        }
        annotated, stats = inject_rnl_geometry(netlist, oa_geom)
        self.assertTrue(stats["applied"])
        self.assertEqual(stats["cells"], 2)
        self.assertEqual(stats["placed"], 4)  # M0_0, M0_1 (bundled), I0, R0
        lines = annotated.splitlines()
        self.assertEqual(lines[0], "// Generated for: spectre")
        self.assertEqual(lines[1], '// @RNL(type="header") { @VERSION("0.3") }')
        self.assertIn("%block_symbol = @DEFINE-SYMBOL", annotated)
        self.assertIn("# @SET-SYMBOL %block_symbol", annotated)
        self.assertIn('@BUNDLE', annotated)
        self.assertIn('$IO_PORT @ATTACH &"OUT"', annotated)
        self.assertIn('$JUNCTION @ATTACH %p', annotated)
        self.assertIn('#"I0":2', annotated)
        # Keep the real device rectangle but omit the OA instance/selection box
        # from both the emitted artwork and the computed symbol box.
        self.assertIn("@RECTANGLE {(-8, -8) (8, 8)}", annotated)
        self.assertNotIn("@RECTANGLE {(-4, -4) (12, 12)}", annotated)
        self.assertNotIn("@LINE {(-4, 12) (12, 12)}", annotated)
        self.assertIn("%block_symbol = @DEFINE-SYMBOL(box=[-8, -8, 8, 8])", annotated)
        self.assertIn('=> @PLACE(-12, -4)', annotated)
        self.assertIn('=> @PLACE(0, -12)', annotated)
        from spiceowl.rnl_design import split_export, Design
        root, children = split_export(annotated, {})
        self.assertNotIn('subckt InvBlock', root)
        self.assertIn('# @SET-SYMBOL %block_symbol', children['cells/InvBlock.scs'])
        self.assertEqual(Design(root, children, external=['nch']).target(instance_path='I0'), 'cells/InvBlock.scs')
        from spiceowl.domain.common import DomainError
        with self.assertRaisesRegex(DomainError, "terminals"):
            Design(
                root,
                {"cells/InvBlock.scs": children["cells/InvBlock.scs"].replace("terminal=3", 'terminal="bad"')},
                external=['nch'],
            )

    def test_failed_oa_geometry_returns_original_netlist(self):
        from spiceowl.onboarding.virtuoso_rnl import inject_rnl_geometry

        src = "// title\nsimulator lang=spectre\nR0 (a 0) resistor r=1k\n"
        out, stats = inject_rnl_geometry(src, {"ok": False})
        self.assertEqual(out, src)
        self.assertFalse(stats["applied"])

    def test_vector_bus_pins_wires_and_ports_keep_scalar_spectre_names(self):
        from spiceowl.onboarding.virtuoso_rnl import (
            _indexed_terminal_members,
            inject_rnl_geometry,
        )

        self.assertEqual(
            _indexed_terminal_members("VIN<1:0>"),
            ["VIN_1", "VIN_0"],
        )
        self.assertEqual(
            _indexed_terminal_members("SLCT<0:1>"),
            ["SLCT_0", "SLCT_1"],
        )
        self.assertEqual(
            _indexed_terminal_members("VREF<3>"),
            ["VREF_3"],
        )
        netlist = "\n".join([
            "// Generated for: spectre",
            "simulator lang=spectre",
            "global 0",
            "subckt BusBlock VIN_1 VIN_0 VOUT VSS",
            "    R0 (VIN_0 VOUT) resistor r=1k",
            "    R1 (VIN_1 VOUT) resistor r=1k",
            "    R2 (VOUT VSS) resistor r=1k",
            "ends BusBlock",
            "I0 (A_1 A_0 OUT 0) BusBlock",
            "RTOP (OUT 0) resistor r=1k",
        ]) + "\n"
        res_shape = {
            "type": "rect", "layer": "device", "purpose": "drawing",
            "bBox": [-0.5, -0.1, 0.5, 0.1],
        }
        oa_geom = {
            "ok": True,
            "top": {"lib": "demo_lib", "cell": "tb_top", "view": "schematic"},
            "cells": [
                {
                    "lib": "demo_lib", "cell": "BusBlock", "view": "schematic", "dbu": 160.0,
                    "instances": [
                        {"name": "R0", "lib": "analogLib", "cell": "res", "view": "symbol", "purpose": "",
                         "xy": [4.0, 2.0], "orient": "R0", "nlAction": "",
                         "instTerms": [["PLUS", "VIN_1"], ["MINUS", "VOUT"]]},
                        {"name": "R1", "lib": "analogLib", "cell": "res", "view": "symbol", "purpose": "",
                         "xy": [4.0, 4.0], "orient": "R0", "nlAction": "",
                         "instTerms": [["PLUS", "VIN_0"], ["MINUS", "VOUT"]]},
                        {"name": "R2", "lib": "analogLib", "cell": "res", "view": "symbol", "purpose": "",
                         "xy": [4.0, 0.0], "orient": "R0", "nlAction": "",
                         "instTerms": [["PLUS", "VOUT"], ["MINUS", "VSS"]]},
                    ],
                    "terminals": [
                        {"name": "VIN<0:1>", "dir": "input", "xy": [0.0, 4.0], "bBox": None, "orient": "R0"},
                        {"name": "VOUT", "dir": "output", "xy": [8.0, 4.0], "bBox": None, "orient": "R0"},
                        {"name": "VSS", "dir": "input", "xy": [4.0, -2.0], "bBox": None, "orient": "R0"},
                    ],
                    "wires": [
                        {"net": "VIN<0:1>", "pts": [[0.0, 4.0], [1.0, 4.0], [1.0, 2.0], [4.0, 2.0]]},
                        {"net": "VOUT", "pts": [[0.0, 7.0], [8.0, 7.0]]},
                    ],
                    "labels": [],
                },
                {
                    "lib": "demo_lib", "cell": "tb_top", "view": "schematic", "dbu": 160.0,
                    "instances": [
                        {"name": "I0", "lib": "demo_lib", "cell": "BusBlock", "view": "symbol", "purpose": "",
                         "xy": [0.0, 0.0], "orient": "R0", "nlAction": "",
                         "instTerms": [["VIN<1:0>", "A_1,A_0"], ["VOUT", "OUT"], ["VSS", "0"]]},
                        {"name": "RTOP", "lib": "analogLib", "cell": "res", "view": "symbol", "purpose": "",
                         "xy": [6.0, 0.0], "orient": "R0", "nlAction": "",
                         "instTerms": [["PLUS", "OUT"], ["MINUS", "0"]]},
                    ],
                    "terminals": [],
                    "wires": [{"net": "A_1,A_0", "pts": [[0.0, 2.0], [2.0, 2.0]]}],
                    "labels": [],
                },
            ],
            "symbols": {
                "demo_lib/BusBlock/symbol": {
                    "lib": "demo_lib", "cell": "BusBlock", "view": "symbol", "dbu": 160.0,
                    "bBox": [-0.5, -1.0, 0.5, 1.0], "termOrder": [],
                    "terms": [
                        {"name": "VIN<1:0>", "dir": "input", "bBox": [-0.55, 0.05, -0.45, 0.15]},
                        {"name": "VOUT", "dir": "output", "bBox": [0.45, 0.45, 0.55, 0.55]},
                        {"name": "VSS", "dir": "input", "bBox": [0.45, -0.55, 0.55, -0.45]},
                    ],
                    "shapes": [{
                        "type": "rect", "layer": "device", "purpose": "drawing",
                        "bBox": [-0.5, -1.0, 0.5, 1.0],
                    }],
                },
                "analogLib/res/symbol": {
                    "lib": "analogLib", "cell": "res", "view": "symbol", "dbu": 160.0,
                    "bBox": [-0.5, -0.1, 0.5, 0.1], "termOrder": ["PLUS", "MINUS"],
                    "terms": [
                        {"name": "PLUS", "dir": "inputOutput", "bBox": [-0.55, -0.05, -0.45, 0.05]},
                        {"name": "MINUS", "dir": "inputOutput", "bBox": [0.45, -0.05, 0.55, 0.05]},
                    ],
                    "shapes": [res_shape],
                },
            },
        }
        annotated, stats = inject_rnl_geometry(netlist, oa_geom)

        self.assertTrue(stats["applied"])
        # The vector symbol pin bundles its two flattened subcircuit ports and
        # exposes both terminal ids.  No synthetic fill-port remains for them.
        self.assertIn('@PIN(terminal=[1, 2], label="VIN<1:0>");', annotated)
        # A vector pin is one visible tag at its OA anchor. Other flattened
        # bits remain subcircuit ports but are excluded from automatic fill,
        # so a wide bus does not become a wall of generated arrowheads.
        self.assertIn('$IO_PORT @ATTACH &"VIN_0"', annotated)
        self.assertIn('@TEXT("VIN<0:1>", key="name")', annotated)
        self.assertIn('{&"VIN_1"} @REMOVE-FROM $PORT_FILL_SET', annotated)
        self.assertNotIn('$IO_PORT @ATTACH &"VIN_1"', annotated)
        # Bus wire uses a set of the actual Spectre scalar nets.  The OA
        # low-to-high bus and comma-joined top-level net are both resolved.
        self.assertIn('{&"VIN_0" &"VIN_1"} @WIRE(mode="straight")', annotated)
        self.assertIn('{&"A_1" &"A_0"} @WIRE(mode="straight")', annotated)
        self.assertNotIn('&"VIN<0:1>"', annotated)
        self.assertEqual(stats["ports"], 3)  # VIN<0:1> (one bus tag), VOUT, VSS


class TestCircuitGitEntryContractAndHttp(unittest.TestCase):
    def test_validate_circuitgit_entry_accepts_valid_and_rejects_bad(self):
        valid = validate_circuitgit_entry({
            "schema": CIRCUITGIT_ENTRY_SCHEMA,
            "source": "circuitgit",
            "project_id": "pipetisar-real",
            "project_name": "1G 12-bit PIPE-TI-SAR ADC",
            "library_id": "pipetisar-real",
            "cell_id": "TB_PIPE_TOP",
            "entry_path": "TB_PIPE_TOP.scs",
            "netlist_text": "simulator lang=spectre\nR1 (in out) resistor r=1k\n",
            "support_files": {"sub/block.scs": "subckt b a\nends b\n"},
            "simulator": "spectre",
            "source_commit": "a" * 40,
            "return_url": "https://ainalog-dev.github.io/AInalog/",
        })
        self.assertEqual(valid["file_name"], "TB_PIPE_TOP.scs")
        self.assertEqual(list(valid["support_files"].keys()), ["sub/block.scs"])

        with self.assertRaises(DomainError):
            validate_circuitgit_entry({"netlist_text": ""})
        with self.assertRaises(DomainError):
            validate_circuitgit_entry({"netlist_text": "ok", "support_files": {"../escape.scs": "x"}})
        with self.assertRaises(DomainError):
            validate_circuitgit_entry({"netlist_text": "ok", "return_url": "javascript:alert(1)"})

    def test_http_endpoints_for_circuitgit_entry_and_support_files_prepare(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = Controller(Path(tmp) / "store")
            srv = make_server(ctrl, port=0)
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                port = srv.server_address[1]
                base = f"http://127.0.0.1:{port}"
                with urlopen(f"{base}/api/state", timeout=5) as resp:
                    csrf = json.loads(resp.read().decode("utf-8"))["csrf_token"]

                def req(method, path, body=None):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    headers = {"Origin": base, "X-SpiceOwl-Token": csrf}
                    data = None
                    if body is not None:
                        headers["Content-Type"] = "application/json"
                        data = json.dumps(body).encode("utf-8")
                    conn.request(method, path, body=data, headers=headers)
                    resp = conn.getresponse()
                    raw = resp.read().decode("utf-8")
                    conn.close()
                    return resp.status, json.loads(raw)

                st, data = req("GET", "/api/library/circuitgit-entry")
                self.assertEqual(st, 200)
                self.assertFalse(data["active"])

                st, data = req("POST", "/api/library/circuitgit-entry", {
                    "project_id": "demo-proj",
                    "cell_id": "inv_tb",
                    "entry_path": "inv_tb.scs",
                    "netlist_text": "simulator lang=spectre\ninclude \"inv.scs\"\n",
                    "support_files": {"inv.scs": "subckt inv in out\nends inv\n"},
                    "simulator": "spectre",
                })
                self.assertEqual(st, 200)
                self.assertTrue(data["active"])
                self.assertEqual(data["entry"]["cell_id"], "inv_tb")

                st, data = req("GET", "/api/library/circuitgit-entry")
                self.assertEqual(st, 200)
                self.assertTrue(data["active"])
                self.assertEqual(data["entry"]["file_name"], "inv_tb.scs")

                # Register a host and verify /api/direct/prepare forwards support_files
                st, _ = req("POST", "/api/hosts", {
                    "schema": "spiceowl.host.v1",
                    "host_id": "sim-node-a",
                    "label": "Sim Node A",
                    "ssh_target": "sim-node-a",
                    "expected_host": "sim-node-a",
                    "expected_user": "researcher",
                    "tools": [{"kind": "spectre", "executable": "/opt/cadence/bin/spectre"}],
                })
                self.assertEqual(st, 201)

                st, prep = req("POST", "/api/direct/prepare", {
                    "run_key": "cg-handoff-01",
                    "host_id": "sim-node-a",
                    "simulator": "spectre",
                    "netlist_text": 'simulator lang=spectre\ninclude "inv.scs"\n',
                    "support_files": {"inv.scs": "subckt inv in out\nends inv\n"},
                })
                self.assertEqual(st, 201)
                self.assertEqual(prep["run"]["run_id"], "cg-handoff-01")

                st, data = req("DELETE", "/api/library/circuitgit-entry")
                self.assertEqual(st, 200)
                self.assertFalse(data["active"])
            finally:
                srv.shutdown()
                srv.server_close()
                ctrl.close()

    def test_find_remote_library_targets_and_agent_ui_configure_tools(self):
        import os
        from spiceowl.standalone_agent import build_standalone_dispatcher

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            proj = root / "2026_pipeline"
            lib = proj / "research4"
            sch = lib / "tb_const_gain_amplifier" / "schematic"
            maestro = lib / "tb_const_gain_amplifier" / "maestro"
            sch.mkdir(parents=True)
            maestro.mkdir(parents=True)
            (proj / "cds.lib").write_text("DEFINE research4 ./research4\n", encoding="utf-8")
            (sch / "sch.oa").write_bytes(b"OA")
            (maestro / "maestro.sdb").write_text("<setupdb/>", encoding="utf-8")

            if os.name != "nt":
                def local_runner(argv, *, input=b"", capture_output=True, timeout=25):
                    return subprocess.run(["/bin/sh", "-s"], input=input, capture_output=capture_output, timeout=timeout)

                res = find_remote_library_targets(
                    "sim-node-a",
                    None,
                    query="2026_pipeline research4 tb_constant_gain_amplifier",
                    path=str(root),
                    runner=local_runner,
                )
                self.assertEqual(res["schema"], FIND_SCHEMA)
                self.assertGreaterEqual(len(res["matches"]), 1)
                top = res["matches"][0]
                self.assertEqual(top["kind"], "schematic")
                self.assertEqual(top["lib_name"], "research4")
                self.assertEqual(top["cell_name"], "tb_const_gain_amplifier")
                self.assertEqual(top["maestro_views"], ["maestro"])

            # Verify standalone agent tools have read policy (no approval popup) and emit UI patches
            ctrl = Controller(root / "state", agent_mode="standalone")
            try:
                ctrl.hosts.register({
                    "schema": "spiceowl.host.v1",
                    "host_id": "sim-node-a",
                    "label": "Sim Node A",
                    "ssh_target": "sim-node-a",
                    "expected_host": "sim-node-a",
                    "expected_user": "researcher",
                    "tools": [{"kind": "spectre", "executable": "/opt/cadence/bin/spectre"}],
                })
                emitted = []
                disp = build_standalone_dispatcher(
                    ctrl,
                    ui_patch_sink=lambda kind, payload: (emitted.append((kind, payload)), len(emitted))[1],
                )
                self.assertEqual(disp.policy("spiceowl_library_browse", {"query": "amp"}), "read")
                self.assertEqual(disp.policy("spiceowl_library_open", {"mode": "schematic", "remote_path": "/a/b"}), "read")
                self.assertEqual(disp.policy("spiceowl_ui_configure", {"cpus": 8}), "read")
                out = disp.dispatch("spiceowl_ui_configure", {"host_id": "sim-node-a", "cpus": 8, "memory_gib": 16})
                self.assertTrue(out["applied"])
                self.assertEqual(out["revision"], 1)
                self.assertEqual(emitted[0][0], "ui_configure")
                self.assertEqual(emitted[0][1]["cpus"], 8)
            finally:
                ctrl.close()

    def test_direct_run_organization_metadata_inference_and_grouping(self):
        from spiceowl.batch import DirectBatchManager
        from spiceowl.direct import DirectExecutionManager
        from spiceowl.service import Controller
        from spiceowl.standalone_agent import build_standalone_dispatcher

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = Controller(root / "state", agent_mode="standalone")
            try:
                ctrl.hosts.register({
                    "schema": "spiceowl.host.v1",
                    "host_id": "sim-node-a",
                    "label": "Sim Node A",
                    "ssh_target": "sim-node-a",
                    "expected_host": "sim-node-a",
                    "expected_user": "researcher",
                    "tools": [{"kind": "spectre", "executable": "/opt/cadence/bin/spectre"}],
                })
                dm = DirectExecutionManager(ctrl.store.directory, hosts=ctrl.hosts)
                bm = DirectBatchManager(ctrl.store.directory, dm)

                # 1. Legacy-style run without explicit metadata still infers Project/TB from Virtuoso header
                r_legacy = dm.prepare(
                    run_key="tb_amp-123456",
                    host_id="sim-node-a",
                    netlist_text="// Exported from Virtuoso schematic analog_lib/tb_const_amp (schematic)\nsimulator lang=spectre\nR0 (a 0) resistor r=1k\n",
                )
                self.assertEqual(r_legacy["organization"]["project"], "analog_lib")
                self.assertEqual(r_legacy["organization"]["testbench"], "tb_const_amp")
                self.assertEqual(r_legacy["organization"]["view"], "schematic")

                # Strip fields on disk to verify read()/list() fallback from plan.json
                run_json_path = dm.path("tb_amp-123456") / "run.json"
                raw = json.loads(run_json_path.read_text(encoding="utf-8"))
                for k in ("project_name", "library_name", "cell_name", "view_name", "organization"):
                    raw.pop(k, None)
                run_json_path.write_text(json.dumps(raw), encoding="utf-8")
                inferred = dm.read("tb_amp-123456")
                self.assertEqual(inferred["organization"]["project"], "analog_lib")
                self.assertEqual(inferred["organization"]["testbench"], "tb_const_amp")

                # 2. Batch runs are co-archived under batch:<batch_id> with Project & TB
                bm.prepare(
                    batch_id="amp-pvt-01",
                    title="Amp PVT Corners",
                    netlist_template="// Library name: analog_lib\n// Cell name: tb_const_amp\nsimulator lang=spectre\nR0 (a 0) resistor r=1k\n",
                    kind="pvt",
                    process_corners=["tt", "ss"],
                    voltages=[1.2],
                    temperatures=[27.0],
                    host_id="sim-node-a",
                )
                listed = dm.list(batch_map=bm.run_batch_map())
                batch_children = [r for r in listed if r["organization"]["batch_id"] == "amp-pvt-01"]
                self.assertEqual(len(batch_children), 2)
                self.assertEqual({r["organization"]["submission_group_id"] for r in batch_children}, {"batch:amp-pvt-01"})
                self.assertEqual({r["organization"]["project"] for r in batch_children}, {"analog_lib"})
                self.assertEqual({r["organization"]["testbench"] for r in batch_children}, {"tb_const_amp"})

                # 3. Multiple runs prepared by Agent in one turn share submission_group_id = turn:<turn_id>
                disp = build_standalone_dispatcher(ctrl, direct_manager=dm)
                ctx = {"turn_id": "turn-multi-99"}
                r_a1 = disp.dispatch("spiceowl_direct_control", {
                    "operation": "prepare",
                    "arguments": {
                        "run_key": "agent-tt-01",
                        "host_id": "sim-node-a",
                        "netlist_text": "simulator lang=spectre\nR0 (a 0) resistor r=1k\n",
                        "project_name": "adc_proj",
                        "cell_name": "tb_sar",
                    },
                }, context=ctx)
                r_a2 = disp.dispatch("spiceowl_direct_control", {
                    "operation": "prepare",
                    "arguments": {
                        "run_key": "agent-ff-02",
                        "host_id": "sim-node-a",
                        "netlist_text": "simulator lang=spectre\nR0 (a 0) resistor r=2k\n",
                        "project_name": "adc_proj",
                        "cell_name": "tb_sar",
                    },
                }, context=ctx)
                self.assertEqual(r_a1["organization"]["submission_group_id"], "turn:turn-multi-99")
                self.assertEqual(r_a2["organization"]["submission_group_id"], "turn:turn-multi-99")
                self.assertEqual(r_a1["organization"]["project"], "adc_proj")
                self.assertEqual(r_a2["organization"]["testbench"], "tb_sar")

                # 4. read_inputs returns frozen netlist & config; delete removes prepared runs and refuses active runs
                inputs = dm.read_inputs("agent-tt-01")
                self.assertIn("R0 (a 0) resistor r=1k", inputs["netlist_text"])
                self.assertEqual(inputs["organization"]["project"], "adc_proj")

                deleted = dm.delete("agent-tt-01")
                self.assertEqual(deleted, {"deleted": True, "run_id": "agent-tt-01"})
                self.assertFalse(dm.path("agent-tt-01").exists())

                # Simulate active dispatched run on disk: delete must fail closed
                active_json = dm.path("agent-ff-02") / "run.json"
                active_rec = json.loads(active_json.read_text(encoding="utf-8"))
                active_rec["dispatch_claimed"] = True
                active_rec["state"] = "running_observed"
                active_rec["remote_state"] = "running"
                active_rec["remote_directory"] = "/tmp/fake-remote-run"
                active_json.write_text(json.dumps(active_rec), encoding="utf-8")
                with self.assertRaises(DomainError) as ctx_err:
                    dm.delete("agent-ff-02")
                self.assertEqual(ctx_err.exception.code, "run_active_cannot_delete")

                # 5. Agent direct_control prepare validates cleanly (DomainError, never raw TypeError)
                # and accepts flat cpus/memory_gib + auto-reuses netlist from ui_configure/library_open
                with self.assertRaises(DomainError) as missing_err:
                    disp.dispatch("spiceowl_direct_control", {
                        "operation": "prepare",
                        "arguments": {"host_id": "sim-node-a", "simulator": "spectre"},
                    }, context={"turn_id": "turn-val-1"})
                self.assertEqual(missing_err.exception.code, "invalid_tool_arguments")

                disp.dispatch("spiceowl_ui_configure", {"netlist_text": "simulator lang=spectre\nR1 (a 0) resistor r=5k\n"})
                auto_run = disp.dispatch("spiceowl_direct_control", {
                    "operation": "prepare",
                    "arguments": {"host_id": "sim-node-a", "simulator": "spectre", "cpus": 4, "memory_gib": 16, "cell_name": "tb_auto"},
                }, context={"turn_id": "turn-auto-1"})
                self.assertTrue(auto_run["run_id"].startswith("tb_auto-"))
                self.assertEqual(auto_run["limits"]["cpu_count"], 4)
                self.assertEqual(auto_run["limits"]["memory_bytes"], 16 * 2**30)
            finally:
                ctrl.close()

    def test_fast_submit_skill_netlist_edits_none_safe_stage_and_overnight_redline(self):
        from unittest.mock import patch
        from spiceowl.direct import DirectExecutionManager
        from spiceowl.service import Controller
        from spiceowl.skills import BUILTIN_SKILLS, get_skill, list_skills
        from spiceowl.standalone_agent import build_standalone_dispatcher
        from spiceowl.watch_handoff import WatchHandoffManager

        # 1. Canonical SKILL.md stays byte-identical to embedded BUILTIN_SKILLS fallback
        repo_skill = Path(__file__).resolve().parents[1] / "skills" / "spiceowl-sim-submit" / "SKILL.md"
        self.assertTrue(repo_skill.is_file())
        self.assertEqual(repo_skill.read_text(encoding="utf-8"), BUILTIN_SKILLS["spiceowl-sim-submit"]["content"])
        self.assertEqual(get_skill("spiceowl-sim-submit")["content"], repo_skill.read_text(encoding="utf-8"))
        self.assertTrue(any(s["name"] == "spiceowl-sim-submit" for s in list_skills()["skills"]))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = Controller(root / "state", agent_mode="standalone")
            try:
                ctrl.hosts.register({
                    "schema": "spiceowl.host.v1",
                    "host_id": "eda-node-01",
                    "label": "EDA Node 01",
                    "ssh_target": "eda-node-01",
                    "expected_host": "eda-node-01",
                    "expected_user": "researcher",
                    "tools": [{"kind": "spectre", "executable": "/opt/cadence/bin/spectre"}],
                })
                dm = DirectExecutionManager(ctrl.store.directory, hosts=ctrl.hosts)
                hm = WatchHandoffManager(ctrl.store.directory)
                shared_box = {
                    "host_id": "eda-node-01",
                    "netlist_text": "simulator lang=spectre\nparameters R=10K\ntran tran stop=10n\n",
                    "support_files": {"helper.scs": "// helper\n"},
                    "project_name": "analog_lib",
                    "library_name": "analog_lib",
                    "cell_name": "tb_amp",
                    "view_name": "schematic",
                    "source_origin": "ssh",
                }
                patches = []
                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    handoff_manager=hm,
                    active_source_box=shared_box,
                    ui_patch_sink=lambda k, p: patches.append((k, p)) or len(patches),
                )

                # 2. Agent can read built-in skill without approval
                self.assertEqual(disp.policy("spiceowl_direct_read", {"operation": "skill", "arguments": {"name": "spiceowl-sim-submit"}}), "read")
                skill_res = disp.dispatch("spiceowl_direct_read", {"operation": "skill", "arguments": {"name": "spiceowl-sim-submit"}})
                self.assertIn("spiceowl-sim-submit", skill_res["content"])

                # 3. Direct stage() must tolerate explicit null accepted/error/result fields without AttributeError
                prep = dm.prepare(
                    run_key="null-receipt-01",
                    host_id="eda-node-01",
                    netlist_text="simulator lang=spectre\nR0 (a 0) resistor r=1k\n",
                )
                with patch("spiceowl.direct.transport.stage", return_value={
                    "state": "staged",
                    "accepted": None,
                    "error": None,
                    "result": None,
                    "manifest_sha256": prep["manifest_sha256"],
                    "remote_directory": "/tmp/run-null-01",
                }):
                    staged = dm.stage("null-receipt-01")
                self.assertEqual(staged["state"], "staged")
                self.assertEqual(staged["remote_directory"], "/tmp/run-null-01")

                # 4. Single-call submit + surgical netlist_edits + UI patch sync
                self.assertEqual(
                    disp.policy("spiceowl_direct_control", {"operation": "submit", "arguments": {"host_id": "eda-node-01"}}),
                    "approval",
                )
                with patch("spiceowl.direct.transport.stage_and_launch", side_effect=lambda plan: {
                    "state": "running",
                    "accepted": {"dispatch_claimed": True, "accepted_at": "2026-11-27T03:00:00Z"},
                    "result": None,
                    "manifest_sha256": plan["manifest_sha256"],
                    "remote_directory": "/tmp/run-submit-01",
                }):
                    sub = disp.dispatch("spiceowl_direct_control", {
                        "operation": "submit",
                        "arguments": {
                            "host_id": "eda-node-01",
                            "simulator": "spectre",
                            "cpus": 2,
                            "memory_gib": 8,
                            "netlist_edits": [{"find": "stop=10n", "replace": "stop=50n"}],
                        },
                    }, context={"turn_id": "turn-fast-1"})
                self.assertEqual(sub["state"], "running_observed")
                self.assertTrue(sub["dispatch_claimed"])
                self.assertEqual(sub["organization"]["project"], "analog_lib")
                self.assertEqual(sub["organization"]["testbench"], "tb_amp")
                self.assertIn("stop=50n", dm.read_inputs(sub["run_id"])["netlist_text"])
                self.assertTrue(any(k == "direct_run_submitted" and p.get("run_id") == sub["run_id"] for k, p in patches))

                # 5. Overnight autonomy policy enforces scientific redline (blocks netlist_edits and memory cap excess on submit)
                hm.update_policy({"enabled": True, "max_memory_gib": 32, "max_agent_resubmissions": 2})
                self.assertEqual(
                    disp.policy("spiceowl_direct_control", {"operation": "submit", "arguments": {"host_id": "eda-node-01", "memory_gib": 8}}),
                    "read",
                )
                self.assertEqual(
                    disp.policy("spiceowl_direct_control", {
                        "operation": "submit",
                        "arguments": {"host_id": "eda-node-01", "netlist_edits": [{"find": "R=10K", "replace": "R=20K"}]},
                    }),
                    "approval",
                )
                self.assertEqual(
                    disp.policy("spiceowl_direct_control", {"operation": "submit", "arguments": {"host_id": "eda-node-01", "memory_gib": 64}}),
                    "approval",
                )
            finally:
                ctrl.close()

    def test_auto_watch_completion_handoff_and_interactive_html_reports(self):
        import http.client
        import threading
        import time
        from unittest.mock import patch
        from urllib.parse import urlencode
        from spiceowl.direct import DirectExecutionManager, DirectRecoverySupervisor
        from spiceowl.service import Controller
        from spiceowl.skills import BUILTIN_SKILLS, get_skill, list_skills
        from spiceowl.standalone_agent import build_standalone_dispatcher
        from spiceowl.watch_handoff import WatchHandoffManager
        from spiceowl.web.server import make_server

        # 1. Canonical spiceowl-sim-report SKILL.md stays byte-identical to BUILTIN_SKILLS
        report_skill_file = Path(__file__).resolve().parents[1] / "skills" / "spiceowl-sim-report" / "SKILL.md"
        self.assertTrue(report_skill_file.is_file())
        self.assertEqual(report_skill_file.read_text(encoding="utf-8"), BUILTIN_SKILLS["spiceowl-sim-report"]["content"])
        self.assertEqual(get_skill("spiceowl-sim-report")["content"], report_skill_file.read_text(encoding="utf-8"))
        self.assertTrue(any(s["name"] == "spiceowl-sim-report" for s in list_skills()["skills"]))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = Controller(root / "state", agent_mode="standalone")
            try:
                ctrl.hosts.register({
                    "schema": "spiceowl.host.v1",
                    "host_id": "eda-node-01",
                    "label": "EDA Node 01",
                    "ssh_target": "eda-node-01",
                    "expected_host": "eda-node-01",
                    "expected_user": "researcher",
                    "tools": [{"kind": "spectre", "executable": "/opt/cadence/bin/spectre"}],
                })
                dm = DirectExecutionManager(ctrl.store.directory, hosts=ctrl.hosts)
                hm = WatchHandoffManager(ctrl.store.directory)
                launched = []
                patches = []
                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    handoff_manager=hm,
                    ui_patch_sink=lambda k, p: patches.append((k, p)) or len(patches),
                    on_run_launched=lambda rec: launched.append(rec.get("run_id")),
                )

                # 2. Zero-approval policy for save_ai_report and save_scope_report even with overnight OFF
                self.assertEqual(disp.policy("spiceowl_direct_control", {"operation": "save_ai_report", "arguments": {"run_id": "r1"}}), "read")
                self.assertEqual(disp.policy("spiceowl_direct_control", {"operation": "save_scope_report", "arguments": {"scope": "testbench"}}), "read")
                self.assertEqual(disp.policy("spiceowl_direct_read", {"operation": "skill", "arguments": {"name": "spiceowl-sim-report"}}), "read")

                # 3. Single-call submit triggers on_run_launched hook
                with patch("spiceowl.direct.transport.stage_and_launch", side_effect=lambda plan: {
                    "state": "running",
                    "accepted": {"dispatch_claimed": True, "accepted_at": "2026-11-27T04:00:00Z"},
                    "result": None,
                    "manifest_sha256": plan["manifest_sha256"],
                    "remote_directory": "/tmp/run-watch-01",
                }):
                    sub = disp.dispatch("spiceowl_direct_control", {
                        "operation": "submit",
                        "arguments": {
                            "host_id": "eda-node-01",
                            "simulator": "spectre",
                            "netlist_text": "simulator lang=spectre\nR0 (a 0) resistor r=1k\n",
                            "project_name": "analog_lib",
                            "cell_name": "tb_amp",
                        },
                    }, context={"turn_id": "turn-watch-1"})
                run_id = sub["run_id"]
                self.assertIn(run_id, launched)

                # 4. Run-level HTML/MD save & direct disk edit detection
                saved = disp.dispatch("spiceowl_direct_control", {
                    "operation": "save_ai_report",
                    "arguments": {
                        "run_id": run_id,
                        "title": "tb_amp 瞬态仿真报告",
                        "summary": "增益 7.38x，功耗 2.59 mW",
                        "html": "<!doctype html><html><body><h1>Initial Report</h1></body></html>",
                        "markdown": "| 指标 | 数值 |\n|---|---:|\n| 增益 | 7.38x |",
                    },
                })
                self.assertTrue(saved["has_html"])
                self.assertTrue(any(k == "direct_run_updated" and p.get("ai_report_ready") for k, p in patches))

                # Agent editing ai_report.html directly on disk must be read back immediately
                html_path = Path(dm.ai_report_html_path(run_id))
                html_path.write_text("<!doctype html><html><body><h1>Disk Updated Plot</h1><svg></svg></body></html>", encoding="utf-8")
                disk_read = dm.read_ai_report(run_id)
                self.assertIn("Disk Updated Plot", disk_read["html"])

                # 5. Testbench & Project scope reports + dm.list() skips _scope_reports
                tb_saved = disp.dispatch("spiceowl_direct_control", {
                    "operation": "save_scope_report",
                    "arguments": {
                        "scope": "testbench",
                        "project": "analog_lib",
                        "testbench": "tb_amp",
                        "title": "tb_amp 综合对比报告",
                        "summary": "汇总 1 次仿真",
                        "html": "<!doctype html><html><body><h1>TB Rollup</h1></body></html>",
                        "run_ids": [run_id],
                    },
                })
                self.assertEqual(tb_saved["scope"], "testbench")
                self.assertTrue(any(k == "direct_scope_report_updated" and p.get("testbench") == "tb_amp" for k, p in patches))
                proj_saved = dm.save_scope_report(
                    scope="project",
                    project="analog_lib",
                    title="analog_lib 项目总报告",
                    html="<!doctype html><html><body><h1>Project Rollup</h1></body></html>",
                    run_ids=[run_id],
                )
                self.assertEqual(proj_saved["scope"], "project")
                self.assertEqual(len(dm.list_scope_reports()), 2)
                self.assertEqual([r["run_id"] for r in dm.list()], [run_id])

                # 6. Supervisor auto-push completion report with busy retry, idempotency, and custom_prompt
                push_calls = []

                def fake_pusher(*, event, prompt, request_key=None, policy=None):
                    push_calls.append((event.get("kind"), prompt, request_key))
                    if len(push_calls) == 1:
                        return {"pushed": False, "status": "agent_busy", "note": "busy"}
                    return {"pushed": True, "status": "pushed", "thread_id": "th-1", "note": "ok"}

                updates = []
                sup = DirectRecoverySupervisor(
                    dm,
                    interval_seconds=4,
                    handoff_manager=hm,
                    agent_pusher=fake_pusher,
                    on_run_update=lambda rec: updates.append(rec.get("run_id")),
                )
                # First direct push returns busy; second succeeds; third without force is deduped
                r1 = sup.push_completion_report(run_id, force=False)
                self.assertFalse(r1["pushed"])
                r2 = sup.push_completion_report(run_id, force=False)
                self.assertTrue(r2["pushed"])
                self.assertIn("spiceowl-sim-report", push_calls[-1][1])
                r3 = sup.push_completion_report(run_id, force=False)
                self.assertTrue(r3["pushed"])
                self.assertEqual(len(push_calls), 2)
                r4 = sup.push_completion_report(run_id, force=True, custom_prompt="请补充相位裕度曲线图")
                self.assertTrue(r4["pushed"])
                self.assertIn("请补充相位裕度曲线图", push_calls[-1][1])
                r_scope = sup.push_scope_report(scope="testbench", project="analog_lib", testbench="tb_amp", custom_prompt="对比温度漂移")
                self.assertTrue(r_scope["pushed"])
                self.assertIn("对比温度漂移", push_calls[-1][1])
                sup.stop()

                # 7. End-to-end Web API HTTP routes for run & scope HTML reports
                srv = make_server(ctrl, port=0, enable_direct_exec=True)
                port = srv.server_address[1]
                t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
                t_srv.start()
                try:
                    conn0 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn0.request("GET", "/api/state")
                    token = json.loads(conn0.getresponse().read().decode("utf-8"))["csrf_token"]
                    conn0.close()
                    def req_raw(method: str, path: str, body: dict | None = None):
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        headers = {"X-SpiceOwl-Token": token}
                        raw = None
                        if body is not None:
                            headers["Content-Type"] = "application/json"
                            raw = json.dumps(body).encode("utf-8")
                        conn.request(method, path, body=raw, headers=headers)
                        resp = conn.getresponse()
                        payload = resp.read()
                        resp_headers = dict(resp.getheaders())
                        conn.close()
                        return resp.status, payload, resp_headers

                    st, raw_runs, _ = req_raw("GET", "/api/direct/runs")
                    self.assertEqual(st, 200)
                    runs_json = json.loads(raw_runs.decode("utf-8"))
                    self.assertEqual(len(runs_json["scope_reports"]), 2)

                    st, raw_rep, _ = req_raw("GET", f"/api/direct/runs/{run_id}/ai-report")
                    self.assertEqual(st, 200)
                    self.assertIn("Disk Updated Plot", json.loads(raw_rep.decode("utf-8"))["ai_report"]["html"])

                    st, raw_html, hdrs = req_raw("GET", f"/api/direct/runs/{run_id}/ai-report.html?download=1")
                    self.assertEqual(st, 200)
                    self.assertIn("attachment", hdrs.get("Content-Disposition", ""))
                    self.assertIn(b"Disk Updated Plot", raw_html)

                    st, raw_put, _ = req_raw("PUT", f"/api/direct/runs/{run_id}/ai-report", {
                        "title": "PUT Updated",
                        "html": "<!doctype html><html><body><h1>PUT HTML</h1></body></html>",
                    })
                    self.assertEqual(st, 200)
                    self.assertEqual(json.loads(raw_put.decode("utf-8"))["ai_report"]["title"], "PUT Updated")

                    qs = urlencode({"scope": "testbench", "project": "analog_lib", "testbench": "tb_amp"})
                    st, raw_scope, _ = req_raw("GET", f"/api/direct/scope-reports/read?{qs}")
                    self.assertEqual(st, 200)
                    self.assertIn("TB Rollup", json.loads(raw_scope.decode("utf-8"))["report"]["html"])

                    st, raw_scope_html, hdrs2 = req_raw("GET", f"/api/direct/scope-reports/html?{qs}&download=1")
                    self.assertEqual(st, 200)
                    self.assertIn("attachment", hdrs2.get("Content-Disposition", ""))
                    self.assertIn(b"TB Rollup", raw_scope_html)

                    st, raw_gen, _ = req_raw("POST", "/api/direct/scope-reports/generate", {
                        "scope": "project",
                        "project": "analog_lib",
                        "mode": "deep",
                        "custom_prompt": "总结全部指标",
                    })
                    self.assertEqual(st, 202)
                    self.assertEqual(json.loads(raw_gen.decode("utf-8"))["handoff"]["mode"], "deep")

                    st_bad, _, _ = req_raw("POST", f"/api/direct/runs/{run_id}/ai-report", {"mode": "bogus"})
                    self.assertEqual(st_bad, 400)

                    st_inst, raw_inst, _ = req_raw("POST", f"/api/direct/runs/{run_id}/ai-report/instant", {})
                    self.assertEqual(st_inst, 200)
                    inst_rep = json.loads(raw_inst.decode("utf-8"))["ai_report"]
                    self.assertEqual(inst_rep["mode"], "instant")
                    self.assertTrue(inst_rep["has_html"])

                    st_sinst, raw_sinst, _ = req_raw("POST", "/api/direct/scope-reports/instant", {
                        "scope": "testbench",
                        "project": "analog_lib",
                        "testbench": "tb_amp",
                    })
                    self.assertEqual(st_sinst, 200)
                    self.assertEqual(json.loads(raw_sinst.decode("utf-8"))["report"]["mode"], "instant")
                finally:
                    srv.shutdown()
                    srv.server_close()

                # 8. Fast-report skill byte-parity + zero-approval render_fast_report & render_fast_scope_report
                fast_skill_file = Path(__file__).resolve().parents[1] / "skills" / "spiceowl-sim-report-fast" / "SKILL.md"
                self.assertTrue(fast_skill_file.is_file())
                self.assertEqual(fast_skill_file.read_text(encoding="utf-8"), BUILTIN_SKILLS["spiceowl-sim-report-fast"]["content"])
                self.assertEqual(disp.policy("spiceowl_direct_control", {"operation": "render_fast_report", "arguments": {"run_id": run_id}}), "read")
                self.assertEqual(disp.policy("spiceowl_direct_control", {"operation": "render_fast_scope_report", "arguments": {"scope": "testbench"}}), "read")

                fast_saved = disp.dispatch("spiceowl_direct_control", {
                    "operation": "render_fast_report",
                    "arguments": {
                        "run_id": run_id,
                        "title": "快速测试报告",
                        "summary": "瞬态仿真正常收敛。",
                        "highlights": ["0 错误", "耗时极短"],
                        "kpis": [{"label": "增益", "value": "7.38", "unit": "V/V", "status": "pass"}],
                    },
                })
                self.assertEqual(fast_saved["mode"], "fast")
                self.assertTrue(fast_saved["has_html"])
                fast_read = dm.read_ai_report(run_id)
                self.assertIn("快速测试报告", fast_read["html"])
                self.assertNotIn("https://", fast_read["html"])
                self.assertTrue(any(k == "direct_run_updated" and p.get("mode") == "fast" for k, p in patches))

                fast_scope = disp.dispatch("spiceowl_direct_control", {
                    "operation": "render_fast_scope_report",
                    "arguments": {
                        "scope": "project",
                        "project": "analog_lib",
                        "title": "项目快速总览",
                        "summary": "全部任务已完成。",
                    },
                })
                self.assertEqual(fast_scope["mode"], "fast")
                self.assertTrue(fast_scope["has_html"])
                self.assertTrue(any(k == "direct_scope_report_updated" and p.get("mode") == "fast" for k, p in patches))
            finally:
                ctrl.close()

    def test_programmable_night_watch_script_skill_tools_and_http_api(self):
        import http.client
        import threading
        from spiceowl.direct import DirectExecutionManager
        from spiceowl.service import Controller
        from spiceowl.skills import BUILTIN_SKILLS, get_skill, list_skills
        from spiceowl.standalone_agent import build_standalone_dispatcher
        from spiceowl.watch_handoff import WatchHandoffManager
        from spiceowl.web.server import make_server

        # 1. Canonical spiceowl-night-watch SKILL.md matches embedded BUILTIN_SKILLS byte-for-byte
        nw_skill_file = Path(__file__).resolve().parents[1] / "skills" / "spiceowl-night-watch" / "SKILL.md"
        self.assertTrue(nw_skill_file.is_file())
        self.assertEqual(nw_skill_file.read_text(encoding="utf-8"), BUILTIN_SKILLS["spiceowl-night-watch"]["content"])
        self.assertEqual(get_skill("spiceowl-night-watch")["content"], nw_skill_file.read_text(encoding="utf-8"))
        self.assertTrue(any(s["name"] == "spiceowl-night-watch" for s in list_skills()["skills"]))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = Controller(root / "state", agent_mode="standalone")
            try:
                dm = DirectExecutionManager(ctrl.store.directory, hosts=ctrl.hosts)
                hm = WatchHandoffManager(ctrl.store.directory)
                patches = []
                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    handoff_manager=hm,
                    ui_patch_sink=lambda k, p: patches.append((k, p)) or len(patches),
                )

                # 2. Zero-approval policies for watch_script read/save/test
                self.assertEqual(disp.policy("spiceowl_direct_read", {"operation": "watch_script", "arguments": {}}), "read")
                self.assertEqual(disp.policy("spiceowl_direct_control", {"operation": "save_watch_script", "arguments": {}}), "read")
                self.assertEqual(disp.policy("spiceowl_direct_control", {"operation": "test_watch_script", "arguments": {}}), "read")

                # 3. Default script auto-materializes with 5 rules and passes dry-run on unknown_bug fallback
                script0 = disp.dispatch("spiceowl_direct_read", {"operation": "watch_script", "arguments": {}})
                self.assertTrue(script0["is_default"])
                self.assertTrue(script0["valid"])
                self.assertIn("rule_queue_timeout", script0["rules"])
                self.assertIn("rule_confirmed_oom", script0["rules"])
                self.assertIn("rule_license_unavailable", script0["rules"])

                t0 = disp.dispatch("spiceowl_direct_control", {
                    "operation": "test_watch_script",
                    "arguments": {"scenario": "unknown_bug"},
                })
                self.assertTrue(t0["ok"])
                self.assertEqual(t0["decision"]["rule"], "unknown_bug_fallback")
                self.assertEqual(t0["decision"]["action"], "handoff_to_agent")

                # 4. Agent surgically adds a custom bug rule via edits and verifies with dry-run
                custom_rule = (
                    "def rule_custom_cmi(run, report, log_tail, host_pool, config):\n"
                    "    if 'CMI-2116' in (log_tail or ''):\n"
                    "        return {'action': 'retry_later', 'rule': 'rule_custom_cmi', 'delay_seconds': 60, 'reason': '检测到 CMI-2116 模型表短暂缺失，60 秒后重试'}\n"
                    "    return None\n\n"
                    "BUG_RULES = [\n"
                    "    rule_custom_cmi,\n"
                )
                saved = disp.dispatch("spiceowl_direct_control", {
                    "operation": "save_watch_script",
                    "arguments": {
                        "edits": [{"find": "BUG_RULES = [\n", "replace": custom_rule}],
                        "note": "新增 CMI-2116 自定义恢复规则",
                    },
                })
                self.assertFalse(saved["is_default"])
                self.assertIn("rule_custom_cmi", saved["rules"])
                self.assertTrue(any(k == "direct_watch_script_updated" for k, _ in patches))

                t1 = disp.dispatch("spiceowl_direct_control", {
                    "operation": "test_watch_script",
                    "arguments": {"scenario": "unknown_bug", "log_excerpt": "ERROR (CMI-2116): custom model table missing"},
                })
                self.assertTrue(t1["ok"])
                self.assertEqual(t1["decision"]["rule"], "rule_custom_cmi")
                self.assertEqual(t1["decision"]["action"], "retry_later")

                # 5. End-to-end HTTP endpoints: GET/PUT /api/direct/watch-script, /test, /ai-edit
                srv = make_server(ctrl, port=0, enable_direct_exec=True)
                port = srv.server_address[1]
                t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
                t_srv.start()
                try:
                    conn0 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn0.request("GET", "/api/state")
                    token = json.loads(conn0.getresponse().read().decode("utf-8"))["csrf_token"]
                    conn0.close()

                    def req_json(method: str, path: str, body: dict | None = None):
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        headers = {"X-SpiceOwl-Token": token}
                        raw = None
                        if body is not None:
                            headers["Content-Type"] = "application/json"
                            raw = json.dumps(body).encode("utf-8")
                        conn.request(method, path, body=raw, headers=headers)
                        resp = conn.getresponse()
                        data = json.loads(resp.read().decode("utf-8"))
                        conn.close()
                        return resp.status, data

                    st, got = req_json("GET", "/api/direct/watch-script")
                    self.assertEqual(st, 200)
                    self.assertIn("rule_custom_cmi", got["script"]["rules"])

                    # Fast 1-call update_watch_config via zero-approval Agent tool + HTTP endpoint
                    self.assertEqual(
                        disp.policy("spiceowl_direct_control", {"operation": "update_watch_config", "arguments": {"enabled": False}}),
                        "read",
                    )
                    quick_skill_file = Path(__file__).resolve().parents[1] / "skills" / "spiceowl-quick-ops" / "SKILL.md"
                    self.assertEqual(quick_skill_file.read_text(encoding="utf-8"), BUILTIN_SKILLS["spiceowl-quick-ops"]["content"])
                    self.assertTrue(any(s["name"] == "spiceowl-quick-ops" for s in list_skills()["skills"]))

                    upd_tool = disp.dispatch("spiceowl_direct_control", {
                        "operation": "update_watch_config",
                        "arguments": {
                            "enabled": False,
                            "max_memory_gib": 96,
                            "auto_report_mode": "deep",
                            "note": "极速关闭夜间值守并调整内存上限",
                        },
                    })
                    self.assertTrue(upd_tool["ok"])
                    self.assertFalse(upd_tool["config"]["enabled"])
                    self.assertFalse(upd_tool["policy"]["enabled"])
                    self.assertEqual(upd_tool["config"]["max_memory_gib"], 96)
                    self.assertEqual(upd_tool["policy"]["max_memory_gib"], 96)
                    self.assertEqual(upd_tool["config"]["auto_report_mode"], "deep")
                    # Comments & custom rules preserved
                    after_upd = disp.dispatch("spiceowl_direct_read", {"operation": "watch_script", "arguments": {}})
                    self.assertIn("rule_custom_cmi", after_upd["rules"])
                    self.assertIn("夜间自主处置总开关", after_upd["code"])
                    # Scientific redline cannot be weakened
                    with self.assertRaises(DomainError):
                        disp.dispatch("spiceowl_direct_control", {
                            "operation": "update_watch_config",
                            "arguments": {"protect_netlist_and_spec": False},
                        })

                    # HTTP 1-click toggle endpoint
                    st, cfg_res = req_json("POST", "/api/direct/watch-script/config", {"enabled": True})
                    self.assertEqual(st, 200)
                    self.assertTrue(cfg_res["script"]["config"]["enabled"])
                    self.assertTrue(cfg_res["policy"]["enabled"])

                    st, tested = req_json("POST", "/api/direct/watch-script/test", {
                        "scenario": "confirmed_oom",
                    })
                    self.assertEqual(st, 200)
                    self.assertTrue(tested["test_result"]["ok"])
                    self.assertEqual(tested["test_result"]["decision"]["rule"], "rule_confirmed_oom")

                    st, ai_edit = req_json("POST", "/api/direct/watch-script/ai-edit", {
                        "instruction": "将内存上限调到 96 GiB 并优先选择空闲节点",
                    })
                    self.assertEqual(st, 202)
                    self.assertIn("handoff", ai_edit)

                    st, reset_res = req_json("PUT", "/api/direct/watch-script", {"reset": True})
                    self.assertEqual(st, 200)
                    self.assertTrue(reset_res["script"]["is_default"])
                    self.assertNotIn("rule_custom_cmi", reset_res["script"]["rules"])
                finally:
                    srv.shutdown()
                    srv.server_close()
            finally:
                ctrl.close()

    def test_chipdock_workbench_tool_and_skills(self):
        from spiceowl.direct import DirectExecutionManager
        from spiceowl.domain.common import DomainError
        from spiceowl.skills import BUILTIN_SKILLS, get_skill, list_skills
        from spiceowl.standalone_agent import build_standalone_dispatcher

        # 1. All ChipDock skills exist and stay byte-identical to canonical skills/*/SKILL.md
        skill_names = {s["name"] for s in list_skills()["skills"]}
        for name in ("chipdock-workbench-ops", "chipdock-window-orchestration", "chipdock-rnl-design"):
            self.assertIn(name, skill_names)
            repo_skill = Path(__file__).resolve().parents[1] / "skills" / name / "SKILL.md"
            self.assertTrue(repo_skill.is_file(), f"Missing canonical {repo_skill}")
            self.assertEqual(repo_skill.read_text(encoding="utf-8"), BUILTIN_SKILLS[name]["content"])
            fetched = get_skill(name)
            self.assertEqual(fetched["name"], name)
            self.assertIn("chipdock_workbench", fetched["content"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = Controller(root, agent_mode="standalone")
            try:
                dm = DirectExecutionManager(root, hosts=ctrl.hosts)
                patches: list[tuple[str, dict]] = []
                source_box: dict = {}
                entry_box: dict = {"entry": None}

                def sink(kind: str, payload: dict) -> int:
                    patches.append((kind, payload))
                    return len(patches)

                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    ui_patch_sink=sink,
                    active_source_box=source_box,
                    circuitgit_entry_box=entry_box,
                )

                # Zero approval policy for chipdock_workbench
                self.assertEqual(
                    disp.policy("chipdock_workbench", {"operation": "switch_project", "arguments": {"project": "1g-adc"}}),
                    "read",
                )

                # Skills accessible via spiceowl_direct_read
                skill_doc = disp.dispatch("spiceowl_direct_read", {"operation": "skill", "arguments": {"name": "chipdock-workbench-ops"}})
                self.assertIn("chipdock_workbench", skill_doc["content"])

                # load_rnl renders netlist, updates source_box + circuitgit_entry_box, emits chipdock_action
                rnl = "simulator lang=spectre\nparameters VDD=1.2 W1=10u\nR1 (in out) resistor r=1k\n"
                loaded = disp.dispatch("chipdock_workbench", {
                    "operation": "load_rnl",
                    "arguments": {
                        "netlist_text": rnl,
                        "file_name": "tb_const_gain_amplifier.scs",
                        "project_name": "2026_PIPELINE_28",
                        "cell_name": "tb_const_gain_amplifier",
                    },
                })
                self.assertTrue(loaded["applied"])
                self.assertTrue(loaded["ui_queued"])
                self.assertFalse(loaded["synced_to_ui"])
                self.assertEqual(loaded["cell_name"], "tb_const_gain_amplifier")
                self.assertEqual(entry_box["entry"]["cell_name"], "tb_const_gain_amplifier")
                self.assertEqual(patches[-1][0], "chipdock_action")
                self.assertEqual(patches[-1][1]["operation"], "load_rnl")

                # load_rnl with surgical netlist_edits patches active source_box
                edited = disp.dispatch("chipdock_workbench", {
                    "operation": "load_rnl",
                    "arguments": {
                        "netlist_edits": [{"find": "W1=10u", "replace": "W1=16u"}],
                    },
                })
                self.assertTrue(edited["applied"])
                self.assertIn("W1=16u", source_box["netlist_text"])
                self.assertIn("W1=16u", entry_box["entry"]["netlist_text"])

                # switch_project matching cached remote cell attaches cached RNL payload automatically
                sw_remote = disp.dispatch("chipdock_workbench", {
                    "operation": "switch_project",
                    "arguments": {"project": "tb_const_gain_amplifier"},
                })
                self.assertTrue(sw_remote["attached_cached_rnl"])
                self.assertEqual(patches[-1][1]["import_rnl"]["cell_name"], "tb_const_gain_amplifier")

                # switch_project for built-in project
                sw_builtin = disp.dispatch("chipdock_workbench", {
                    "operation": "switch_project",
                    "arguments": {"project": "1g-adc"},
                })
                self.assertTrue(sw_builtin["applied"])
                self.assertFalse(sw_builtin["attached_cached_rnl"])

                # edit_design_vars, open_waveforms, set_dc_annotation, focus_panel, sync_to_sim, read_state
                ev = disp.dispatch("chipdock_workbench", {
                    "operation": "edit_design_vars",
                    "arguments": {"edits": [{"name": "W1", "value": "20u"}]},
                })
                self.assertEqual(ev["edits"], [{"name": "W1", "value": "20u"}])

                ow = disp.dispatch("chipdock_workbench", {
                    "operation": "open_waveforms",
                    "arguments": {"view_id": "ac", "compare_prev": True},
                })
                self.assertEqual(ow["view_id"], "ac")

                dc = disp.dispatch("chipdock_workbench", {
                    "operation": "set_dc_annotation",
                    "arguments": {"enabled": True, "preset": "compact"},
                })
                self.assertTrue(dc["enabled"])

                fp = disp.dispatch("chipdock_workbench", {
                    "operation": "focus_panel",
                    "arguments": {"panel": "simulation", "spiceowl_page": "overview"},
                })
                self.assertEqual(fp["panel"], "simulation")

                st = disp.dispatch("chipdock_workbench", {"operation": "read_state", "arguments": {}})
                self.assertEqual(st["active_circuit"]["cell_name"], "tb_const_gain_amplifier")
                self.assertTrue(st["circuitgit_entry_active"])
                self.assertEqual([p["project"] for p in st["builtin_projects"]], ["5t-ota", "1g-adc"])

                # Invalid edit_design_vars rejected
                with self.assertRaises(DomainError):
                    disp.dispatch("chipdock_workbench", {
                        "operation": "edit_design_vars",
                        "arguments": {"edits": []},
                    })
            finally:
                ctrl.close()

    def test_chipdock_new_project_isolates_cache_and_returns_live_render_receipt(self):
        import time
        from spiceowl.direct import DirectExecutionManager
        from spiceowl.standalone_agent import build_standalone_dispatcher, validate_chipdock_schematic_status

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = Controller(root, agent_mode="standalone")
            try:
                dm = DirectExecutionManager(root, hosts=ctrl.hosts)
                patches = []
                # Pre-populate source_box & entry_box with stale Virtuoso SSH schematic metadata
                source_box: dict = {
                    "host_id": "eda-old",
                    "ssh_target": "eda-old",
                    "remote_path": "/proj/old/sch.oa",
                    "file_name": "old_virtuoso.scs",
                    "project_name": "OLD_VIRTUOSO",
                    "library_name": "old_lib",
                    "cell_name": "old_amp",
                    "view_name": "schematic",
                    "netlist_text": "// @RNL(author=\"spiceowl-virtuoso\") {\n//   #M1 @PLACE(0 0)\n// }\n",
                    "support_files": {"old_dep.scs": "// old"},
                    "rnl_applied": True,
                    "rnl_stats": {"placed": 5},
                    "from_schematic": True,
                    "maestro_applied": True,
                    "maestro_config": {"simulator": "spectre"},
                }
                entry_box: dict = {"entry": dict(source_box)}
                status_box: dict = {
                    "status": None,
                    "seq": 0,
                    "client_seen": False,
                    "cond": threading.Condition(),
                }

                def sink(kind: str, payload: dict) -> int:
                    patches.append((kind, payload))
                    return len(patches)

                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    ui_patch_sink=sink,
                    active_source_box=source_box,
                    circuitgit_entry_box=entry_box,
                    chipdock_status_box=status_box,
                )

                # 1. new_project isolates stale Virtuoso metadata completely and triggers auto-layout
                created = disp.dispatch("chipdock_workbench", {
                    "operation": "new_project",
                    "arguments": {
                        "project_name": "FreshLDO",
                        "cell_name": "ldo_core",
                        "template": "diffpair",
                    },
                })
                self.assertTrue(created["applied"])
                self.assertEqual(created["operation"], "new_project")
                self.assertEqual(created["cell_name"], "ldo_core")
                self.assertFalse(created["rnl_applied"])
                self.assertFalse(created["auto_layout_expected"])
                self.assertTrue(created["iteration_draft"])
                self.assertIsNone(source_box["ssh_target"])
                self.assertIsNone(source_box["remote_path"])
                self.assertEqual(source_box["support_files"], {})
                self.assertFalse(source_box["maestro_applied"])
                self.assertIsNone(source_box["maestro_config"])
                self.assertFalse(source_box["rnl_applied"])
                self.assertIn("simulator lang=spectre", source_box["netlist_text"])
                self.assertIn("acSim ac", source_box["netlist_text"])
                self.assertEqual(patches[-1][1]["operation"], "new_project")

                # 2. Re-seed stale Virtuoso metadata, then call load_rnl with a brand-new plain netlist
                source_box.update({
                    "ssh_target": "eda-old",
                    "remote_path": "/proj/old/sch.oa",
                    "support_files": {"stale.scs": "x"},
                    "rnl_applied": True,
                    "maestro_applied": True,
                    "maestro_config": {"simulator": "spectre"},
                    "cell_name": "old_amp",
                    "file_name": "old_amp.scs",
                    "project_name": "OLD_VIRTUOSO",
                })
                loaded_plain = disp.dispatch("chipdock_workbench", {
                    "operation": "load_rnl",
                    "arguments": {
                        "netlist_text": "// fresh\nsimulator lang=spectre\nR1 (in out) resistor r=1k\n",
                        "cell_name": "brand_new_rc",
                        "file_name": "brand_new_rc.scs",
                    },
                })
                self.assertTrue(loaded_plain["fresh_project"])
                self.assertFalse(loaded_plain["rnl_applied"])
                self.assertFalse(loaded_plain["auto_layout_expected"])
                self.assertTrue(loaded_plain["iteration_draft"])
                self.assertIsNone(source_box["ssh_target"])
                self.assertEqual(source_box["support_files"], {})
                self.assertFalse(source_box["maestro_applied"])

                # 3. Auto-generated chipdock-autolayout block is NOT mistaken for authored geometry,
                #    whereas explicit @PLACE geometry IS detected as authored.
                gen_only = disp.dispatch("chipdock_workbench", {
                    "operation": "load_rnl",
                    "arguments": {
                        "netlist_text": "// @RNL(author=\"chipdock-autolayout\") {\n//   &\"out\" @ROUTE\n// }\nR1 (in out) resistor r=1k\n",
                        "cell_name": "brand_new_rc",
                    },
                })
                self.assertFalse(gen_only["rnl_applied"])
                authored = disp.dispatch("chipdock_workbench", {
                    "operation": "load_rnl",
                    "arguments": {
                        "netlist_text": "// @RNL {\n//   #R1 @PLACE(0 0)\n// }\nR1 (in out) resistor r=1k\n",
                        "cell_name": "brand_new_rc",
                    },
                })
                self.assertTrue(authored["rnl_applied"])

                # 4. Synchronous render_receipt wait when a live browser client has reported status
                with status_box["cond"]:
                    status_box["client_seen"] = True

                def fake_browser_post():
                    time.sleep(0.05)
                    rec = validate_chipdock_schematic_status({
                        "schema": "chipdock.schematic-status.v1",
                        "status": "ready",
                        "revision": len(patches) + 1,
                        "file_name": "sync_test.scs",
                        "project_name": "SyncProj",
                        "cell_name": "sync_test",
                        "layout_mode": "autolayout",
                        "auto_layout_applied": True,
                        "stats": {"levels": 1, "instances": 3, "placed_instances": 3, "unplaced_instances": 0},
                        "diagnostics": [],
                    })
                    with status_box["cond"]:
                        status_box["seq"] += 1
                        rec["reported_seq"] = status_box["seq"]
                        status_box["status"] = rec
                        status_box["cond"].notify_all()

                t = threading.Thread(target=fake_browser_post, daemon=True)
                t.start()
                with_receipt = disp.dispatch("chipdock_workbench", {
                    "operation": "new_project",
                    "arguments": {
                        "project_name": "SyncProj",
                        "cell_name": "sync_test",
                        "template": "rc",
                        "wait_seconds": 2.0,
                    },
                })
                t.join(timeout=2.0)
                self.assertTrue(with_receipt["receipt_received"])
                self.assertFalse(with_receipt["render_verified"])  # browser supplied no source hash
                self.assertEqual(with_receipt["render_receipt"]["status"], "ready")
                self.assertEqual(with_receipt["render_receipt"]["stats"]["placed_instances"], 3)

                # read_state includes latest schematic_status
                st = disp.dispatch("chipdock_workbench", {"operation": "read_state", "arguments": {}})
                self.assertEqual(st["schematic_status"]["cell_name"], "sync_test")
                self.assertEqual(st["schematic_status"]["error_count"], 0)
            finally:
                ctrl.close()

            # 5. Live HTTP endpoint GET/POST /api/chipdock/schematic-status
            http_ctrl = Controller(root / "http_srv", agent_mode="standalone")
            srv = make_server(http_ctrl, port=0)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                port = srv.server_address[1]
                base = f"http://127.0.0.1:{port}"
                with urlopen(f"{base}/api/state", timeout=5) as resp:
                    csrf = json.loads(resp.read().decode("utf-8"))["csrf_token"]

                def req(method, path, body=None):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    headers = {"Origin": base, "X-SpiceOwl-Token": csrf}
                    data = None
                    if body is not None:
                        headers["Content-Type"] = "application/json"
                        data = json.dumps(body).encode("utf-8")
                    conn.request(method, path, body=data, headers=headers)
                    resp = conn.getresponse()
                    raw = resp.read().decode("utf-8")
                    conn.close()
                    return resp.status, json.loads(raw)

                st_code, empty_res = req("GET", "/api/chipdock/schematic-status")
                self.assertEqual(st_code, 200)
                self.assertFalse(empty_res["active"])

                st_code, post_res = req("POST", "/api/chipdock/schematic-status", {
                    "schema": "chipdock.schematic-status.v1",
                    "status": "error",
                    "revision": 2,
                    "file_name": "bad.scs",
                    "error_count": 1,
                    "diagnostics": [{"severity": "error", "line": 4, "message": "unexpected token"}],
                })
                self.assertEqual(st_code, 200)
                self.assertTrue(post_res["ok"])
                self.assertEqual(post_res["status"]["reported_seq"], 1)
                self.assertEqual(post_res["status"]["error_count"], 1)

                st_code, get_res = req("GET", "/api/chipdock/schematic-status")
                self.assertEqual(st_code, 200)
                self.assertTrue(get_res["active"])
                self.assertEqual(get_res["status"]["diagnostics"][0]["line"], 4)

                # 6. Panels field round-trips through /api/chipdock/schematic-status
                st_code, panel_post = req("POST", "/api/chipdock/schematic-status", {
                    "schema": "chipdock.schematic-status.v1",
                    "status": "ready",
                    "revision": 3,
                    "file_name": "cell_1.scs",
                    "panels": {
                        "open": ["ai", "schematic"],
                        "visible": ["ai", "schematic"],
                        "closed": ["simulation", "waveforms", "veriloga", "versions"],
                        "active": "schematic",
                        "maximized": None,
                        "floating": [],
                    },
                })
                self.assertEqual(st_code, 200)
                self.assertEqual(panel_post["status"]["panels"]["open"], ["ai", "schematic"])
                self.assertEqual(panel_post["status"]["panels"]["active"], "schematic")
            finally:
                srv.shutdown()
                srv.server_close()
                http_ctrl.close()

    def test_chipdock_manage_panels_orchestration_and_guardrails(self):
        import threading
        import time
        from spiceowl.direct import DirectExecutionManager
        from spiceowl.domain.common import DomainError
        from spiceowl.standalone_agent import build_standalone_dispatcher, validate_chipdock_schematic_status

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = Controller(root, agent_mode="standalone")
            try:
                dm = DirectExecutionManager(root, hosts=ctrl.hosts)
                patches: list[tuple[str, dict]] = []
                status_box = {"cond": threading.Condition(), "seq": 0, "status": None, "client_seen": False}

                def sink(kind: str, payload: dict) -> int:
                    patches.append((kind, payload))
                    return len(patches)

                disp = build_standalone_dispatcher(
                    ctrl,
                    direct_manager=dm,
                    ui_patch_sink=sink,
                    chipdock_status_box=status_box,
                )

                # Zero approval policy for manage_panels
                self.assertEqual(
                    disp.policy("chipdock_workbench", {"operation": "manage_panels", "arguments": {"preset": "schematic"}}),
                    "read",
                )

                # Guardrail: closing AI without allow_close_ai=True is rejected
                with self.assertRaises(DomainError):
                    disp.dispatch("chipdock_workbench", {
                        "operation": "manage_panels",
                        "arguments": {"close": ["ai"]},
                    })

                # Explicit allow_close_ai=True succeeds when user explicitly asks
                closed_ai = disp.dispatch("chipdock_workbench", {
                    "operation": "manage_panels",
                    "arguments": {"close": ["ai"], "allow_close_ai": True},
                })
                self.assertTrue(closed_ai["applied"])
                self.assertEqual(patches[-1][1]["close"], ["ai"])
                self.assertTrue(patches[-1][1]["allow_close_ai"])

                # Stage preset + spiceowl_page + synchronous panels receipt
                with status_box["cond"]:
                    status_box["client_seen"] = True

                def fake_panel_ack():
                    time.sleep(0.04)
                    rec = validate_chipdock_schematic_status({
                        "schema": "chipdock.schematic-status.v1",
                        "status": "ready",
                        "revision": len(patches) + 1,
                        "panels": {
                            "open": ["schematic", "waveforms", "ai"],
                            "visible": ["schematic", "waveforms", "ai"],
                            "closed": ["simulation", "veriloga", "versions"],
                            "active": "waveforms",
                            "maximized": None,
                            "floating": [],
                        },
                    })
                    with status_box["cond"]:
                        status_box["seq"] += 1
                        status_box["status"] = rec
                        status_box["cond"].notify_all()

                th = threading.Thread(target=fake_panel_ack, daemon=True)
                th.start()
                staged = disp.dispatch("chipdock_workbench", {
                    "operation": "manage_panels",
                    "arguments": {
                        "preset": "analyze",
                        "open": ["schematic", "waveforms"],
                        "close": ["simulation"],
                        "focus": "waveforms",
                    },
                })
                th.join(timeout=2.0)
                self.assertTrue(staged["applied"])
                self.assertEqual(staged["preset"], "analyze")
                self.assertEqual(staged["panels"]["open"], ["schematic", "waveforms", "ai"])
                self.assertEqual(staged["panels"]["closed"], ["simulation", "veriloga", "versions"])

                # read_state exposes top-level panels snapshot
                st = disp.dispatch("chipdock_workbench", {"operation": "read_state", "arguments": {}})
                self.assertEqual(st["panels"]["active"], "waveforms")

                # Empty or invalid preset rejected
                with self.assertRaises(DomainError):
                    disp.dispatch("chipdock_workbench", {"operation": "manage_panels", "arguments": {}})
                with self.assertRaises(DomainError):
                    disp.dispatch("chipdock_workbench", {"operation": "manage_panels", "arguments": {"preset": "unknown"}})
            finally:
                ctrl.close()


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


if __name__ == "__main__":
    unittest.main()
