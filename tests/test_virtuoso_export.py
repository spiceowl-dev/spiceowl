from __future__ import annotations
import json
import os
import subprocess
import unittest

from spiceowl.domain.common import DomainError


class TestVirtuosoRnlInjection(unittest.TestCase):
    def check_paired_core(self, root, support):
        """Compile raw generated files without the viewer's legacy upgrader."""
        checkout = os.environ.get("CIRCUITGIT_ROOT")
        if not checkout:
            return
        script = """
import {readFileSync} from 'node:fs';
import {loadCore} from './apps/web/vendor/rnl-viewer/core/core.js';
const core = await loadCore(readFileSync('./apps/web/vendor/rnl-viewer/core/rnl_runtime_wasm.wasm'));
const doc = core.build({entry:'/input.scs', dialect:'spectre', files:JSON.parse(readFileSync(0, 'utf8'))});
const errors = doc.diagnostics.filter(d => d.severity === 'error');
if (doc.failed || errors.length) throw Error(JSON.stringify([doc.failed, errors]));
"""
        files = {"/input.scs": root, **{"/" + path: text for path, text in support.items()}}
        result = subprocess.run(["node", "--input-type=module", "-e", script], cwd=checkout,
                                input=json.dumps(files), capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(os.environ.get("CIRCUITGIT_ROOT"), "Set CIRCUITGIT_ROOT for paired RNL compilation")
    def test_starter_and_symbol_compile_in_paired_core(self):
        from spiceowl.local_library_templates import default_cell_netlist, default_view_content

        starter = default_cell_netlist("Stage")
        symbol = default_view_content("demo", "Stage", "Stage", "symbol")
        self.check_paired_core(starter, {})
        root = """// Generated package consumer
// @RNL(type="header") { @VERSION("0.4"); @USE-PACKAGE(name="rnl-std-all", version="0.4");
//   @USE-PACKAGE(name="stage_symbol", version="0.1", path="Stage.rnl") }
simulator lang=spectre
include "Stage.scs"
I0 (in out vdd 0) Stage
// @RNL { #I0 @SET-SYMBOL $STAGE; #I0 @PLACE(0, 0) }
"""
        self.check_paired_core(root, {"Stage.scs": starter, "Stage.rnl": symbol})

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

    def test_remote_dump_collects_pin_text_display_geometry(self):
        from spiceowl.onboarding.virtuoso_rnl import REMOTE_OA_DUMP_SKILL

        self.assertIn("procedure(soPinLabelJson(p0)", REMOTE_OA_DUMP_SKILL)
        self.assertIn("p0~>figs", REMOTE_OA_DUMP_SKILL)
        self.assertIn('ch~>objType == "textDisplay"', REMOTE_OA_DUMP_SKILL)
        self.assertIn('soPinLabelJson(p0)', REMOTE_OA_DUMP_SKILL)

    def test_pin_text_display_anchor_and_orientation_are_exported(self):
        from spiceowl.onboarding.virtuoso_rnl import (
            _rnl_label_text_options,
            inject_rnl_geometry,
        )

        netlist = "\n".join([
            "// Generated for: spectre",
            "simulator lang=spectre",
            "global 0",
            "R0 (VREFP VREFN) resistor r=1k",
            "R1 (PHI2P VREFN) resistor r=1k",
            "R2 (DN VREFN) resistor r=1k",
        ]) + "\n"
        oa_geom = {
            "ok": True,
            "top": {"lib": "demo_lib", "cell": "tb_top", "view": "schematic"},
            "cells": [
                {
                    "lib": "demo_lib", "cell": "tb_top", "view": "schematic", "dbu": 160.0,
                    "instances": [],
                    "terminals": [
                        {
                            "name": "VREFP", "dir": "inputOutput",
                            "xy": [-1.0, -2.9375], "bBox": None, "orient": "R0",
                            "label": {
                                "text": "name", "xy": [-1.15625, -2.9375],
                                "orient": "R0", "justify": "centerRight", "height": 0.0625,
                            },
                        },
                        {
                            "name": "VREFN", "dir": "inputOutput",
                            "xy": [-1.0, -3.0625], "bBox": None, "orient": "R0",
                            "label": {
                                "text": "name", "xy": [-1.15625, -3.0625],
                                "orient": "R0", "justify": "centerRight", "height": 0.0625,
                            },
                        },
                        {
                            "name": "PHI2P", "dir": "input",
                            "xy": [1.375, 1.0], "bBox": None, "orient": "R270",
                            "label": {
                                "text": "name", "xy": [1.375, 1.1875],
                                "orient": "R270", "justify": "centerRight", "height": 0.0625,
                            },
                        },
                        {
                            "name": "DN", "dir": "output",
                            "xy": [2.625, 0.0], "bBox": None, "orient": "R0",
                            "label": {
                                "text": "name", "xy": [2.78125, 0.0],
                                "orient": "R0", "justify": "centerLeft", "height": 0.0625,
                            },
                        },
                    ],
                    "wires": [],
                    "labels": [],
                },
            ],
            "symbols": {},
        }

        annotated, stats = inject_rnl_geometry(netlist, oa_geom)
        self.assertTrue(stats["applied"])
        self.check_paired_core(annotated, {})
        self.assertEqual(stats["ports"], 4)
        self.assertIn(
            '%port_0 @TEXT("VREFP", key="name", halign="end", valign="middle") => @PLACE(-18.5, -47)',
            annotated,
        )
        self.assertIn(
            '%port_1 @TEXT("VREFN", key="name", halign="end", valign="middle") => @PLACE(-18.5, -49)',
            annotated,
        )
        self.assertIn(
            '%port_2 @TEXT("PHI2P", key="name", halign="start", valign="middle", rotate=90) => @PLACE(22, 19)',
            annotated,
        )
        self.assertIn(
            '%port_3 @TEXT("DN", key="name", halign="start", valign="middle") => @PLACE(44.5, 0)',
            annotated,
        )

        # The justification belongs to the text's own OA frame, not to the
        # untouched RNL scene frame: mirroring and rotation can swap its side.
        self.assertEqual(_rnl_label_text_options("centerRight", "R0"), ("end", "middle", 0))
        self.assertEqual(_rnl_label_text_options("centerRight", "R270"), ("start", "middle", 90))
        self.assertEqual(_rnl_label_text_options("centerRight", "R90"), ("end", "middle", 90))
        self.assertEqual(_rnl_label_text_options("centerLeft", "R180"), ("end", "middle", 0))
        self.assertEqual(_rnl_label_text_options("centerRight", "MY"), ("start", "middle", 0))
        self.assertEqual(_rnl_label_text_options("upperLeft", "MX"), ("start", "bottom", 0))
        # Vertical rotations must preserve vs flip upper/lower valign relative to RNL rotate=90 (ay=(-1, 0)).
        self.assertEqual(_rnl_label_text_options("upperLeft", "R90"), ("start", "top", 90))
        self.assertEqual(_rnl_label_text_options("lowerLeft", "R90"), ("start", "bottom", 90))
        self.assertEqual(_rnl_label_text_options("upperLeft", "R270"), ("end", "bottom", 90))
        self.assertEqual(_rnl_label_text_options("lowerLeft", "R270"), ("end", "top", 90))
        self.assertEqual(_rnl_label_text_options("upperLeft", "MXR90"), ("start", "bottom", 90))
        self.assertEqual(_rnl_label_text_options("lowerLeft", "MXR90"), ("start", "top", 90))
        self.assertEqual(_rnl_label_text_options("upperLeft", "MYR90"), ("end", "top", 90))
        self.assertEqual(_rnl_label_text_options("lowerLeft", "MYR90"), ("end", "bottom", 90))

        # Parenthesized subckt port lists and inline `parameters` must parse clean port names.
        from spiceowl.onboarding.virtuoso_rnl import _parse_spectre_scopes
        scopes = _parse_spectre_scopes(
            "subckt Foo (IN OUT VDD VSS)\nR0 (IN OUT) resistor r=1k\nends Foo\n"
            "subckt Bar A B parameters rval=1k\nR1 (A B) resistor r=rval\nends Bar\n"
        )
        self.assertEqual(scopes["Foo"]["ports"], ["IN", "OUT", "VDD", "VSS"])
        self.assertEqual(scopes["Bar"]["ports"], ["A", "B"])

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
        self.assertEqual(lines[1], '// @RNL(type="header") { @VERSION("0.4"); @USE-PACKAGE(name="rnl-std-all", version="0.4") }')
        self.assertIn("%block_symbol = @DEFINE-SYMBOL", annotated)
        self.assertIn("# @SET-SYMBOL %block_symbol", annotated)
        self.assertIn('@BUNDLE', annotated)
        self.assertIn('$IO_PORT @ATTACH &"OUT"', annotated)
        self.assertIn('%pin = (0, 0) @PIN(terminal="p", direction="left")', annotated)
        self.assertIn('%port_1::pin', annotated)
        self.assertIn('%_pin_3 = (0, 8) @PIN(terminal=3, direction="up")', annotated)
        self.assertIn('%_pin_4 = (0, -8) @PIN(terminal=4, direction="down")', annotated)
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
        self.check_paired_core(root, children)
        self.assertNotIn('subckt InvBlock', root)
        child = children['cells/InvBlock.scs']
        self.assertEqual(child.splitlines()[1], lines[1])
        self.assertEqual(root.splitlines()[1], lines[1])
        self.assertIn(child[child.index("subckt InvBlock"):], annotated)
        self.assertIn('# @SET-SYMBOL %block_symbol', children['cells/InvBlock.scs'])
        self.assertEqual(Design(root, children, external=['nch']).target(instance_path='I0'), 'cells/InvBlock.scs')
        from spiceowl.domain.common import DomainError
        with self.assertRaisesRegex(DomainError, "terminals"):
            Design(
                root,
                {"cells/InvBlock.scs": children["cells/InvBlock.scs"].replace("terminal=3", 'terminal="bad"')},
                external=['nch'],
            )

    def test_flat_oa_pins_and_supply_taps_are_not_subckt_ports(self):
        from spiceowl.onboarding.virtuoso_rnl import inject_rnl_geometry

        src = "simulator lang=spectre\nR0 (OUT 0) resistor r=1k\nR1 (VDD OUT) resistor r=1k\n"
        cell = {
            "cell": "Flat",
            "terminals": [{"name": "OUT", "dir": "output", "xy": [1, 0]}],
            "instances": [
                {"lib": "basic", "cell": name, "view": "symbol", "xy": [0, y], "instTerms": [["p", net]]}
                for name, y, net in [("gnd", 0, "0"), ("vdd", 1, "VDD")]
            ],
            "wires": [{"net": "0", "pts": [[0, 0], [0, -1]]}, {"net": "OUT", "pts": [[1, 0], [2, 0]]}],
        }
        symbols = {f"basic/{name}/symbol": {"terms": [{"name": "p", "bBox": [-0.1, -0.1, 0.1, 0.1]}]}
                   for name in ("gnd", "vdd")}
        text, stats = inject_rnl_geometry(src, {
            "ok": True, "top": {"cell": "Flat"}, "cells": [cell], "symbols": symbols,
        })
        self.assertEqual(stats["ports"], 3)
        self.assertIn('@VERSION("0.4")', text.splitlines()[1])
        self.assertIn(src, text)
        self.assertIn('%tap_0 = $GROUND @ATTACH &"0"', text)
        self.assertIn('%tap_1 = $SUPPLY @ATTACH &"VDD"', text)
        self.assertIn('%port_0 = $NET_LABEL @ATTACH &"OUT"', text)
        self.assertNotIn("$IO_PORT", text)
        self.assertIn('%tap_0::pin', text)
        self.assertIn('%port_0::pin', text)
        self.check_paired_core(text, {})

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
        from spiceowl.rnl_design import split_export
        self.check_paired_core(*split_export(annotated, {}))
        # The vector symbol pin bundles its two flattened subcircuit ports and
        # exposes both terminal ids.  No synthetic fill-port remains for them.
        self.assertIn('%_pin_1 = (-8, 1.6) @PIN(terminal=[1, 2], label="VIN<1:0>", direction="left");', annotated)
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

    def test_wrap_top_cell_as_subckt_and_external_model_detection(self):
        from spiceowl.onboarding.virtuoso_rnl import (
            extract_external_model_includes,
            extract_top_oa_ports,
            inject_rnl_geometry,
            should_auto_wrap_as_subckt,
            wrap_top_cell_as_subckt,
        )
        from spiceowl.rnl_design import split_export

        flat_ota = "\n".join([
            "// Generated for: spectre",
            "simulator lang=spectre",
            "global 0",
            'include "/opt/pdk/t28/models.scs" section=tt_mos',
            "subckt BiasGen VDD VSS IBIAS",
            "    R0 (VDD IBIAS) resistor r=10k",
            "ends BiasGen",
            "I0 (VDD VSS NB) BiasGen",
            "M1 (OUT INP VSS VSS) nch l=180n w=2u",
            "M2 (OUT NB VDD VDD) pch l=180n w=4u",
        ]) + "\n"
        oa_geom = {
            "ok": True,
            "top": {"lib": "analog_lib", "cell": "OtaCore", "view": "schematic"},
            "cells": [
                {
                    "lib": "analog_lib", "cell": "BiasGen", "view": "schematic", "dbu": 160.0,
                    "instances": [
                        {"name": "R0", "lib": "analogLib", "cell": "res", "view": "symbol", "purpose": "",
                         "xy": [1.0, 1.0], "orient": "R0", "nlAction": "",
                         "instTerms": [["PLUS", "VDD"], ["MINUS", "IBIAS"]]},
                    ],
                    "terminals": [
                        {"name": "VDD", "dir": "inputOutput", "xy": [0.0, 2.0], "bBox": None, "orient": "R0"},
                        {"name": "VSS", "dir": "inputOutput", "xy": [0.0, 0.0], "bBox": None, "orient": "R0"},
                        {"name": "IBIAS", "dir": "output", "xy": [2.0, 1.0], "bBox": None, "orient": "R0"},
                    ],
                    "wires": [],
                    "labels": [],
                },
                {
                    "lib": "analog_lib", "cell": "OtaCore", "view": "schematic", "dbu": 160.0,
                    "instances": [
                        {"name": "I0", "lib": "analog_lib", "cell": "BiasGen", "view": "symbol", "purpose": "",
                         "xy": [0.0, 0.0], "orient": "R0", "nlAction": "",
                         "instTerms": [["VDD", "VDD"], ["VSS", "VSS"], ["IBIAS", "NB"]]},
                    ],
                    "terminals": [
                        {"name": "INP", "dir": "input", "xy": [-2.0, 0.0], "bBox": None, "orient": "R0"},
                        {"name": "OUT", "dir": "output", "xy": [3.0, 0.0], "bBox": None, "orient": "R0"},
                        {"name": "VDD", "dir": "inputOutput", "xy": [0.0, 2.0], "bBox": None, "orient": "R0"},
                        {"name": "VSS", "dir": "inputOutput", "xy": [0.0, -2.0], "bBox": None, "orient": "R0"},
                        {"name": "gnd!", "dir": "inputOutput", "xy": [1.0, -2.0], "bBox": None, "orient": "R0"},
                    ],
                    "wires": [],
                    "labels": [],
                },
            ],
            "symbols": {
                "analog_lib/OtaCore/symbol": {
                    "lib": "analog_lib", "cell": "OtaCore", "view": "symbol", "dbu": 160.0,
                    "bBox": [-0.5, -0.5, 0.5, 0.5],
                    "termOrder": ["INP", "OUT", "VDD", "VSS"],
                    "terms": [
                        {"name": "INP", "dir": "input", "bBox": [-0.55, -0.05, -0.45, 0.05]},
                        {"name": "OUT", "dir": "output", "bBox": [0.45, -0.05, 0.55, 0.05]},
                        {"name": "VDD", "dir": "inputOutput", "bBox": [-0.05, 0.45, 0.05, 0.55]},
                        {"name": "VSS", "dir": "inputOutput", "bBox": [-0.05, -0.55, 0.05, -0.45]},
                    ],
                    "shapes": [{"type": "rect", "layer": "device", "purpose": "drawing", "bBox": [-0.5, -0.5, 0.5, 0.5]}],
                },
            },
        }

        self.assertTrue(should_auto_wrap_as_subckt(flat_ota, "OtaCore", oa_geom, maestro_applied=False))
        self.assertFalse(should_auto_wrap_as_subckt(flat_ota, "OtaCore", oa_geom, maestro_applied=True))
        self.assertFalse(should_auto_wrap_as_subckt(flat_ota + "tran tran stop=10n\n", "OtaCore", oa_geom))
        self.assertFalse(should_auto_wrap_as_subckt(flat_ota + "V0 (VDD 0) vsource dc=1.2\n", "OtaCore", oa_geom))

        ports = extract_top_oa_ports(oa_geom, "OtaCore", {"INP", "OUT", "VDD", "VSS", "NB", "0"})
        self.assertEqual(ports, ["INP", "OUT", "VDD", "VSS"])
        wrapped, did_wrap = wrap_top_cell_as_subckt(flat_ota, "OtaCore", ports)
        self.assertTrue(did_wrap)
        self.assertIn("subckt OtaCore INP OUT VDD VSS", wrapped)
        self.assertIn("ends OtaCore", wrapped)
        self.assertLess(wrapped.index("ends BiasGen"), wrapped.index("subckt OtaCore"))

        annotated, stats = inject_rnl_geometry(wrapped, oa_geom)
        self.assertTrue(stats["applied"])
        self.assertIn('$IO_PORT @ATTACH &"INP"', annotated)
        self.assertIn('$IO_PORT @ATTACH &"OUT"', annotated)
        self.assertIn("# @SET-SYMBOL %block_symbol", annotated)

        root, children = split_export(annotated, {})
        self.assertIn('include "cells/BiasGen.scs"', root)
        self.assertIn("subckt OtaCore INP OUT VDD VSS", root)
        self.assertIn("cells/BiasGen.scs", children)
        # Strip the external PDK include only for standalone RNL WASM check (file not on local disk)
        root_no_pdk = "\n".join(ln for ln in root.splitlines() if "/opt/pdk/" not in ln) + "\n"
        self.check_paired_core(root_no_pdk, children)

        ext = extract_external_model_includes(flat_ota, {"model_files": [{"path": "/eda/pdk/res.scs", "section": "nom"}]})
        self.assertEqual(len(ext), 2)
        self.assertEqual(ext[0]["path"], "/opt/pdk/t28/models.scs")
        self.assertEqual(ext[0]["section"], "tt_mos")
        self.assertEqual(ext[1]["path"], "/eda/pdk/res.scs")
