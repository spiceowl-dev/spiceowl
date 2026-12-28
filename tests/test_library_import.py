from __future__ import annotations
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from spiceowl.domain.common import DomainError
from spiceowl.onboarding.ssh_import import BROWSE_SCHEMA, IMPORT_SCHEMA, SCHEMATIC_EXPORT_SCHEMA, browse_remote_netlists, export_remote_schematic, fetch_remote_netlist, is_circuit_filename, is_sensitive_name, validate_remote_path, validate_ssh_target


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
            self.assertEqual(exp_with["text"].splitlines()[1], '// @RNL(type="header") { @VERSION("0.4"); @USE-PACKAGE(name="rnl-std-all", version="0.4") }')
            self.assertIn('%pin = (0, 0) @PIN(terminal="p", direction="up")', exp_with["text"])
            self.assertIn('%_pin_1 = (-8, 0) @PIN(terminal=1, direction="left")', exp_with["text"])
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

    def test_virtuoso_circuit_cell_auto_subckt_recursive_includes_and_veriloga_view(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            lib_dir = root / "my_analog_lib"
            cell_dir = lib_dir / "amp_core"
            sch_dir = cell_dir / "schematic"
            va_dir = cell_dir / "veriloga"
            sub_dir = cell_dir / "helpers"
            bin_dir = root / "bin"
            for d in (sch_dir, va_dir, sub_dir, bin_dir):
                d.mkdir(parents=True)
            (root / "cds.lib").write_text(f"DEFINE my_analog_lib {lib_dir}\n", encoding="utf-8")
            (sch_dir / "sch.oa").write_bytes(b"OA")
            (va_dir / "veriloga.va").write_text("module amp_core(IN, OUT);\nendmodule\n", encoding="utf-8")
            (cell_dir / "lvl1.inc").write_text('include "helpers/lvl2.inc"\nparameters r_ext=2k\n', encoding="utf-8")
            (sub_dir / "lvl2.inc").write_text("parameters c_ext=1p\n", encoding="utf-8")

            fake_si = bin_dir / "si"
            fake_si.write_text(
                "#!/bin/sh\n"
                "cat > netlistHeader <<'H'\n"
                "// Generated for: spectre\n"
                "simulator lang=spectre\n"
                "global 0\n"
                'include "/opt/pdk/models.scs" section=tt\n'
                'include "lvl1.inc"\n'
                "H\n"
                "cat > netlist <<'N'\n"
                "R0 (IN OUT) resistor r=r_ext\n"
                "N\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_si.chmod(0o755)

            fake_db = bin_dir / "dbAccess"
            fake_db.write_text(
                "#!/bin/sh\n"
                "cat > oa_geometry.json <<'J'\n"
                "{\"ok\":true,\"top\":{\"lib\":\"my_analog_lib\",\"cell\":\"amp_core\",\"view\":\"schematic\"},"
                "\"cells\":[{\"lib\":\"my_analog_lib\",\"cell\":\"amp_core\",\"view\":\"schematic\",\"dbu\":160.0,"
                "\"instances\":[{\"name\":\"R0\",\"lib\":\"analogLib\",\"cell\":\"res\",\"view\":\"symbol\",\"purpose\":\"\",\"xy\":[0.0,0.0],\"orient\":\"R0\",\"nlAction\":\"\",\"instTerms\":[[\"PLUS\",\"IN\"],[\"MINUS\",\"OUT\"]]}],"
                "\"terminals\":[{\"name\":\"IN\",\"dir\":\"input\",\"xy\":[-1.0,0.0],\"bBox\":null,\"orient\":\"R0\"},{\"name\":\"OUT\",\"dir\":\"output\",\"xy\":[1.0,0.0],\"bBox\":null,\"orient\":\"R0\"}],"
                "\"wires\":[],\"labels\":[]}],\"symbols\":{}}\n"
                "J\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_db.chmod(0o755)

            def runner(argv, *, input=b"", capture_output=True, timeout=25):
                env = dict(os.environ)
                env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
                return subprocess.run(["/bin/sh", "-s"], input=input, capture_output=capture_output, timeout=timeout, env=env)

            res = export_remote_schematic(
                "sim-node-a", None, str(sch_dir), include_maestro=False, preserve_rnl=True, runner=runner
            )
            self.assertTrue(res["wrapped_as_subckt"])
            self.assertEqual(res["top_terminals"], ["IN", "OUT"])
            self.assertIn("subckt amp_core IN OUT", res["text"])
            self.assertIn('$IO_PORT @ATTACH &"IN"', res["text"])
            # Recursive relative support_files (2 levels deep)
            self.assertIn("lvl1.inc", res["support_files"])
            self.assertIn("helpers/lvl2.inc", res["support_files"])
            # Sibling Verilog-A view & external PDK model detection
            self.assertIn("module amp_core", res["veriloga_text"] or "")
            self.assertIn("veriloga", res["sibling_views"])
            self.assertEqual(len(res["external_model_includes"]), 1)
            self.assertEqual(res["external_model_includes"][0]["path"], "/opt/pdk/models.scs")

            # Explicit export_as_subckt=False keeps flat top-level netlist
            flat = export_remote_schematic(
                "sim-node-a", None, str(sch_dir), include_maestro=False, preserve_rnl=True,
                export_as_subckt=False, runner=runner,
            )
            self.assertFalse(flat["wrapped_as_subckt"])
            self.assertNotIn("subckt amp_core", flat["text"])
            self.assertIn('$NET_LABEL @ATTACH &"IN"', flat["text"])
