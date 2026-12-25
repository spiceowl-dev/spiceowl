from __future__ import annotations
import unittest
from spiceowl.domain.common import DomainError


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
