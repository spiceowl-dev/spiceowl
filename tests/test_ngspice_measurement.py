"""Ensure DC data remains queryable without inferring time-domain metrics."""
from pathlib import Path
import tempfile
import unittest

from spiceowl.domain.common import DomainError
from spiceowl.experiments.analog_metrics import measure_waveform_query
from spiceowl.integrations.psf_binary import query_waveform


class NgspiceMeasurementTests(unittest.TestCase):
    def test_dc_divider_does_not_have_a_rise_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dc.raw"
            lines = [
                "Title: synthetic divider", "Plotname: DC transfer characteristic",
                "Flags: real", "No. Variables: 2", "No. Points: 11", "Variables:",
                "0 v(v-sweep) voltage", "1 v(out) voltage", "Values:",
            ]
            for i in range(11):
                lines.extend([f"{i} {i / 10}", str(i / 20)])
            path.write_text("\n".join(lines) + "\n", encoding="ascii")
            q = query_waveform(path, ["v(out)"], mode="exact")
            self.assertEqual(q["signals"]["v(out)"]["values"][-1], 0.5)
            with self.assertRaises(DomainError) as error:
                measure_waveform_query(q, signal="v(out)")
            self.assertEqual(error.exception.code, "invalid_measurement_input")
