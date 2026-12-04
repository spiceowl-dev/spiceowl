"""Regression coverage for argparse help interpolation and CLI startup."""
import argparse
from contextlib import redirect_stdout
import io
import unittest

from spiceowl.cli.main import main, parser


class CliHelpTests(unittest.TestCase):
    def test_all_command_help_renders(self):
        pending = [parser()]
        while pending:
            command = pending.pop()
            with self.subTest(command=command.prog):
                self.assertTrue(command.format_help())
            for action in command._actions:
                if isinstance(action, argparse._SubParsersAction):
                    pending.extend(action.choices.values())

    def test_exact_help_displays_literal_percent(self):
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as result:
            main(["direct", "waveform-query", "--help"])
        self.assertEqual(result.exception.code, 0)
        self.assertIn("100% lossless exact samples", output.getvalue())
        self.assertNotIn("100%%", output.getvalue())


if __name__ == "__main__":
    unittest.main()
