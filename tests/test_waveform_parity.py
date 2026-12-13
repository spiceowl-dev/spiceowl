from pathlib import Path
import tempfile
import unittest

from spiceowl.experiments.waveform_parity import compare_exact


def trace(x, y, axis="s"):
    return dict(exact=True, measurement_safe=True, representation="exact_window",
                x=x, sweep=dict(unit=axis, window_count=len(x)), signals={"out": dict(values=y)})


def compare(a, b, **kwargs):
    return compare_exact(a, b, "out", unit="V", atol=1e-4, rtol=1e-3, **kwargs)


class ParityTests(unittest.TestCase):
    def test_exact_psf_windows_and_preview_rejection(self):
        from spiceowl.integrations.psf_binary import query_waveform, write_psf_binary
        with tempfile.TemporaryDirectory() as temp:
            x = [i * 1e-9 for i in range(32)]
            path = write_psf_binary(Path(temp) / "tran.tran", sweep_name="time",
                                    sweep_values=x, signals={"out": x}, sweep_unit="s")
            a = query_waveform(path, ["out"], mode="exact")
            b = query_waveform(path, ["out"], max_points=16)
            self.assertTrue(compare(a, a)["within_tolerance"])
            with self.assertRaises(ValueError):
                compare(a, b)

    def test_same_magnitude_opposite_phase(self):
        a = trace([1, 2], [1j, 1j], "Hz")
        b = trace([1, 2], [dict(real=0, imag=1), dict(real=0, imag=-1)], "Hz")
        self.assertEqual(compare(a, b)["max_error"], 2)

    def test_extra_knot_and_glitch_on_either_side(self):
        a = trace([0, 1], [0, 1])
        b = trace([0, .5, 1], [0, .5, 1])
        self.assertTrue(compare(a, b, max_gap=1)["within_tolerance"])
        b["signals"]["out"]["values"][1] += .1
        for first, second in [(a, b), (b, a)]:
            result = compare(first, second, max_gap=1)
            self.assertEqual(result["violations"], 1)
            self.assertEqual(result["worst_at"], .5)
        with self.assertRaises(ValueError):
            compare(a, b, max_gap=.6)

    def test_no_extrapolation_or_implicit_alignment(self):
        a = trace([0, 1], [0, 1])
        with self.assertRaises(ValueError):
            compare(a, trace([0, .9], [0, .9]), max_gap=1)
        with self.assertRaises(ValueError):
            compare(a, trace([0, .5, 1], [0, .5, 1]))

    def test_refuse_bad_inputs(self):
        a = trace([0, 1], [0, 1])
        for b in [trace([0, 0], [0, 1]), trace([0, 1], [0, float("nan")]),
                  trace([0, 1], [0, 1], "Hz"), trace([0, 1], [0]),
                  dict(a, exact=False), dict(a, measurement_safe=False)]:
            with self.assertRaises(ValueError):
                compare(a, b)

    def test_near_zero_uses_absolute_budget(self):
        result = compare(trace([0, 1], [0, 1]), trace([0, 1], [.00011, 1.001]))
        self.assertEqual(result["violations"], 1)
        self.assertEqual(result["worst_at"], 0)
