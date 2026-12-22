"""Offline tests for the ngspice ``-r`` rawfile reader.

Fixtures are written by the test itself in the exact byte layout ngspice uses, so
the suite needs no ngspice installation and no proprietary data. ``_write_ascii``
and ``_write_binary`` accept the same logical rows, which lets one test prove that
both decoders return identical values from identical input.

A real-solver check is opt-in: set ``SPICEOWL_NGSPICE_RAWFILE`` to a rawfile that
an authorised ngspice run produced, and the opt-in smoke test reads it.
"""

from __future__ import annotations

import base64
import json
import math
import subprocess
from pathlib import Path
import os
import struct
import sys
import tempfile
import unittest

from spiceowl.integrations import psf_binary
from spiceowl.integrations.ngspice_raw import (
    MAX_POINTS,
    NgspiceRawReader,
    looks_like_ngspice_raw,
    open_ngspice_raw,
    plot_names,
)
from spiceowl.integrations.psf_binary import PsfError

ORDER = "<" if sys.byteorder == "little" else ">"


def _header(plotname, variables, points, complex_values):
    lines = [
        "Title: synthetic rawfile for spiceowl tests",
        "Date: synthetic",
        "Command: ngspice-47 test fixture",
        f"Plotname: {plotname}",
        f"Flags: {'complex' if complex_values else 'real'}",
        f"No. Variables: {len(variables)}",
        f"No. Points: {points}",
        "Variables:",
    ]
    for index, (name, native_type) in enumerate(variables):
        lines.append(f"\t{index}\t{name}\t{native_type}")
    return lines


def _format_value(value, complex_values):
    if complex_values:
        return f"{value.real:.17e},{value.imag:.17e}"
    return f"{value:.17e}"


def _write_ascii(path, plotname, variables, rows, complex_values=False):
    lines = _header(plotname, variables, len(rows), complex_values)
    lines.append("Values:")
    for index, row in enumerate(rows):
        for column, value in enumerate(row):
            prefix = f"{index}\t" if column == 0 else "\t"
            lines.append(prefix + _format_value(value, complex_values))
    Path(path).write_text("\n".join(lines) + "\n", encoding="latin-1")
    return path


def _write_binary(path, plotname, variables, rows, complex_values=False):
    lines = _header(plotname, variables, len(rows), complex_values)
    header = ("\n".join(lines) + "\nBinary:\n").encode("latin-1")
    payload = bytearray()
    for row in rows:
        for value in row:
            if complex_values:
                payload.extend(struct.pack(f"{ORDER}dd", value.real, value.imag))
            else:
                payload.extend(struct.pack(f"{ORDER}d", value))
    Path(path).write_bytes(header + bytes(payload))
    return path


def _rc_rows(points=32, r=1e3, c=1e-9):
    """A 1 V step into an RC load, so the values have an analytic reference."""
    rows = []
    for index in range(points):
        t = index * 5e-8
        vin = 1.0 if t > 0 else 0.0
        vout = 1.0 - math.exp(-t / (r * c))
        rows.append((t, vin, vout))
    return rows


VARIABLES = (("time", "time"), ("v(in)", "voltage"), ("v(out)", "voltage"))


class NgspiceRawAsciiTests(unittest.TestCase):
    def test_ascii_real_roundtrip_matches_analytic_rc(self):
        rows = _rc_rows()
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_ascii(Path(tmp) / "tran.raw", "Transient Analysis", VARIABLES, rows)
            self.assertTrue(looks_like_ngspice_raw(path))
            reader = open_ngspice_raw(path)
            meta = reader.summary()

            self.assertEqual(meta["format"], "ngspiceraw")
            self.assertEqual(meta["encoding"], "values")
            self.assertFalse(meta["complex_values"])
            self.assertFalse(meta["truncated"])
            self.assertEqual(meta["available_points"], len(rows))
            self.assertEqual(meta["sweep"]["name"], "time")
            self.assertEqual(meta["sweep"]["unit"], "s")
            self.assertTrue(meta["sweep"]["monotonic"])
            self.assertAlmostEqual(meta["sweep"]["max"], rows[-1][0])

            captured = {"time": [], "v(in)": [], "v(out)": []}
            for xs, cols in reader.iter_slice(["time", "v(out)", "v(in)"]):
                self.assertEqual(len(xs), len(cols["v(out)"]))
                for name in captured:
                    captured[name].extend(cols[name])

            self.assertEqual(len(captured["v(out)"]), len(rows))
            for (t, vin, vout), got_t, got_vin, got_vout in zip(
                rows, captured["time"], captured["v(in)"], captured["v(out)"]
            ):
                self.assertEqual(got_t, t)
                self.assertEqual(got_vin, vin)
                self.assertAlmostEqual(got_vout, vout, places=15)

    def test_ascii_complex_values_decode_as_complex(self):
        rows = [(1e3, complex(1.0, 0.0), complex(0.5, -0.25)),
                (1e4, complex(1.0, 0.0), complex(0.25, -0.125))]
        variables = (("frequency", "frequency"), ("v(in)", "voltage"), ("v(out)", "voltage"))
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_ascii(Path(tmp) / "ac.raw", "AC Analysis", variables, rows, complex_values=True)
            reader = open_ngspice_raw(path)
            meta = reader.summary()
            self.assertTrue(meta["complex_values"])
            self.assertEqual(meta["sweep"]["unit"], "Hz")
            values = []
            for _xs, cols in reader.iter_slice(["v(out)"]):
                values.extend(cols["v(out)"])
            self.assertEqual(values, [complex(0.5, -0.25), complex(0.25, -0.125)])


class NgspiceRawBinaryTests(unittest.TestCase):
    def test_binary_real_matches_ascii_for_the_same_rows(self):
        rows = _rc_rows()
        with tempfile.TemporaryDirectory() as tmp:
            ascii_path = _write_ascii(Path(tmp) / "a.raw", "Transient Analysis", VARIABLES, rows)
            binary_path = _write_binary(Path(tmp) / "b.raw", "Transient Analysis", VARIABLES, rows)
            from_ascii = open_ngspice_raw(ascii_path)
            from_binary = open_ngspice_raw(binary_path)
            self.assertEqual(from_binary.summary()["encoding"], "binary")

            def collect(reader):
                out = []
                for _xs, cols in reader.iter_slice(["v(out)"]):
                    out.extend(cols["v(out)"])
                return out

            self.assertEqual(collect(from_ascii), collect(from_binary))

    def test_binary_complex_slice_window_and_count_agree(self):
        rows = [(10.0 ** (index / 4), complex(1.0, 0.0), complex(index, -index))
                for index in range(41)]
        variables = (("frequency", "frequency"), ("v(in)", "voltage"), ("v(out)", "voltage"))
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_binary(Path(tmp) / "ac.raw", "AC Analysis", variables, rows, complex_values=True)
            reader = open_ngspice_raw(path)
            self.assertTrue(reader.summary()["complex_values"])
            low, high = rows[10][0], rows[20][0]
            expected = sum(1 for row in rows if low <= row[0] <= high)
            self.assertEqual(reader.count_in_range(x_min=low, x_max=high), expected)

            seen = []
            for _xs, cols in reader.iter_slice(["v(out)"], x_min=low, x_max=high):
                seen.extend(cols["v(out)"])
            self.assertEqual(len(seen), expected)
            self.assertEqual(seen[0], complex(10, -10))
            self.assertEqual(seen[-1], complex(20, -20))


class NgspiceRawPlotTests(unittest.TestCase):
    def test_second_plot_is_addressable_and_first_plot_is_skipped(self):
        constants = [complex(1.0, 0.0), complex(2.0, 0.0)]
        constants_vars = (("yes", "notype"), ("no", "notype"))
        tran = _rc_rows(points=4)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "multi.raw"
            _write_ascii(path, "constants", constants_vars, [tuple(constants)], complex_values=True)
            with path.open("a", encoding="latin-1") as handle:
                handle.write("\n")
            _append_ascii(path, "Transient Analysis", VARIABLES, tran)

            self.assertEqual(plot_names(path), ["constants", "Transient Analysis"])
            first = open_ngspice_raw(path, 0)
            self.assertEqual(first.summary()["plot_name"], "constants")
            second = open_ngspice_raw(path, 1)
            self.assertEqual(second.summary()["plot_name"], "Transient Analysis")
            self.assertEqual(second.summary()["available_points"], len(tran))

            with self.assertRaises(PsfError) as caught:
                open_ngspice_raw(path, 5)
            self.assertEqual(caught.exception.code, "ngspice_raw_plot")


def _append_ascii(path, plotname, variables, rows, complex_values=False):
    """Append a second plot, keeping the file a valid multi-plot rawfile."""
    lines = _header(plotname, variables, len(rows), complex_values)
    lines.append("Values:")
    for index, row in enumerate(rows):
        for column, value in enumerate(row):
            prefix = f"{index}\t" if column == 0 else "\t"
            lines.append(prefix + _format_value(value, complex_values))
    with Path(path).open("a", encoding="latin-1") as handle:
        handle.write("\n".join(lines) + "\n")
    return path


class NgspiceRawFailureTests(unittest.TestCase):
    def test_missing_whole_sample_is_skipped_at_index_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_ascii(Path(tmp) / "cut.raw", "Transient Analysis", VARIABLES, _rc_rows(3))
            path.write_bytes(b"".join(path.read_bytes().splitlines(True)[:-len(VARIABLES)]))
            index = psf_binary.index_waveform_directory(tmp)
            self.assertEqual(index["datasets"], [])
            self.assertEqual(index["skipped"][0]["reason"], "ngspice_raw_truncated")

    def test_invalid_header_or_record_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_ascii(Path(tmp) / "bad.raw", "Transient Analysis", VARIABLES, _rc_rows(3))
            original = path.read_bytes()
            for before, after in [(b"Flags: real", b"Flags: real unpadded"),
                                  (b"No. Points: 3", b"No. Points: 0"),
                                  (b"\t1\tv(in)", b"\t0\tv(in)"),
                                  (b"\n1\t", b"\n2\t")]:
                with self.subTest(before=before):
                    self.assertIn(before, original)
                    path.write_bytes(original.replace(before, after))
                    with self.assertRaises(PsfError):
                        open_ngspice_raw(path)

    def test_nonfinite_axis_and_selected_values_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            for write in (_write_ascii, _write_binary):
                for col in (0, 2):
                    rows = _rc_rows(3)
                    row = list(rows[1])
                    row[col] = math.nan
                    rows[1] = tuple(row)
                    path = write(Path(tmp) / "nan.raw", "Transient Analysis", VARIABLES, rows)
                    with self.assertRaises(PsfError) as err:
                        psf_binary.query_waveform(path, ["v(out)"], mode="exact")
                    self.assertEqual(err.exception.code, "ngspice_raw_values")

    def test_truncated_binary_plot_is_rejected_at_open(self):
        rows = _rc_rows(points=8)
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_binary(Path(tmp) / "cut.raw", "Transient Analysis", VARIABLES, rows)
            data = path.read_bytes()
            path.write_bytes(data[:-8])
            self.assertTrue(looks_like_ngspice_raw(path))
            with self.assertRaises(PsfError) as caught:
                open_ngspice_raw(path)
            self.assertEqual(caught.exception.code, "ngspice_raw_truncated")

    def test_truncated_ascii_plot_is_rejected(self):
        rows = _rc_rows(points=8)
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_ascii(Path(tmp) / "cut.raw", "Transient Analysis", VARIABLES, rows)
            lines = path.read_text(encoding="latin-1").splitlines()
            path.write_text("\n".join(lines[:-4]) + "\n", encoding="latin-1")
            with self.assertRaises(PsfError) as caught:
                open_ngspice_raw(path)
            self.assertEqual(caught.exception.code, "ngspice_raw_truncated")

    def test_non_rawfile_inputs_are_not_claimed(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "ngspice.log"
            log.write_text("ngspice-47 : Circuit level simulation program\n", encoding="ascii")
            self.assertFalse(looks_like_ngspice_raw(log))
            self.assertEqual(psf_binary.detect_waveform_format(log), "unknown")
            with self.assertRaises(PsfError):
                open_ngspice_raw(log)

            binary = Path(tmp) / "noise.bin"
            binary.write_bytes(b"\x00\x01\x02\x03" * 32)
            self.assertFalse(looks_like_ngspice_raw(binary))

    def test_missing_path_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "absent.raw"
            self.assertFalse(looks_like_ngspice_raw(missing))
            with self.assertRaises(PsfError):
                NgspiceRawReader(missing)
            # A directory or device is not a rawfile either.
            self.assertFalse(looks_like_ngspice_raw(Path(tmp)))

    def test_header_point_bound_is_enforced(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "huge.raw"
            path.write_text(
                "Title: t\nPlotname: Transient Analysis\nFlags: real\n"
                f"No. Variables: 2\nNo. Points: {MAX_POINTS + 1}\nVariables:\n"
                "\t0\ttime\ttime\n\t1\tv(1)\tvoltage\nValues:\n",
                encoding="latin-1",
            )
            with self.assertRaises(PsfError) as caught:
                open_ngspice_raw(path)
            self.assertEqual(caught.exception.code, "ngspice_raw_header")

    def test_unknown_signal_is_reported(self):
        rows = _rc_rows(points=4)
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_ascii(Path(tmp) / "tran.raw", "Transient Analysis", VARIABLES, rows)
            reader = open_ngspice_raw(path)
            with self.assertRaises(PsfError) as caught:
                list(reader.iter_slice(["v(nope)"]))
            self.assertEqual(caught.exception.code, "psf_signal_missing")


class NgspiceRawSweepTests(unittest.TestCase):
    def test_non_monotonic_sweep_still_filters_exactly(self):
        rows = [(0.0, 0.0, 0.0), (2.0, 0.0, 2.0), (1.0, 0.0, 1.0), (3.0, 0.0, 3.0)]
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_ascii(Path(tmp) / "dc.raw", "DC transfer characteristic", VARIABLES, rows)
            reader = open_ngspice_raw(path)
            self.assertEqual(reader.summary()["sweep"]["direction"], "?")
            self.assertFalse(reader.summary()["sweep"]["monotonic"])
            self.assertEqual(reader.count_in_range(x_min=1.0, x_max=2.0), 2)
            seen = []
            for _xs, cols in reader.iter_slice(["v(out)"], x_min=1.0, x_max=2.0):
                seen.extend(cols["v(out)"])
            self.assertEqual(seen, [2.0, 1.0])

    def test_falling_sweep_uses_bisect_path(self):
        rows = [(float(10 - index), 0.0, float(index)) for index in range(11)]
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_binary(Path(tmp) / "dc.raw", "DC transfer characteristic", VARIABLES, rows)
            reader = open_ngspice_raw(path, byte_order=ORDER)
            self.assertEqual(reader.summary()["sweep"]["direction"], "-")
            self.assertEqual(reader.count_in_range(x_min=3.0, x_max=7.0), 5)
            seen = []
            for _xs, cols in reader.iter_slice(["v(out)"], x_min=3.0, x_max=7.0):
                seen.extend(cols["v(out)"])
            self.assertEqual(seen, [3.0, 4.0, 5.0, 6.0, 7.0])


class NgspiceRawIntegrationTests(unittest.TestCase):
    def test_standalone_remote_reader_without_installed_package(self):
        from spiceowl.adapters.executors.direct import _REMOTE_WAVEFORM_DRIVER

        folder = Path(psf_binary.__file__).parent
        request = {
            key: base64.b64encode((folder / name).read_bytes()).decode("ascii")
            for key, name in (("psf_module_b64", "psf_binary.py"), ("ngspice_module_b64", "ngspice_raw.py"))
        }
        # Execute the transport's loader in an isolated interpreter. No SSH or host access.
        code = """
import sys, types, json
sys.modules['pwd'] = types.ModuleType('pwd')
driver = {'__name__': 'test_driver'}
exec(json.loads(sys.stdin.readline()), driver)
reader = driver['_load_readers'](json.loads(sys.stdin.read()))
print(json.dumps(reader['index_waveform_directory']('.')))
print(json.dumps(reader['query_waveform']('tran.raw', ['v(out)'], mode='exact')))
"""
        with tempfile.TemporaryDirectory() as tmp:
            rows = _rc_rows(4)
            _write_binary(Path(tmp) / "tran.raw", "Transient Analysis", VARIABLES, rows)
            (Path(tmp) / "solver.log").write_text("simulation log", encoding="ascii")
            short = _write_ascii(Path(tmp) / "short.raw", "Transient Analysis", VARIABLES, rows)
            short.write_bytes(short.read_bytes()[:-10])
            proc = subprocess.run([sys.executable, "-I", "-S", "-c", code], cwd=tmp,
                                  input=json.dumps(_REMOTE_WAVEFORM_DRIVER) + "\n" + json.dumps(request),
                                  text=True, capture_output=True, timeout=20, check=True)
            index, result = map(json.loads, proc.stdout.splitlines())
            self.assertEqual([d["dataset"] for d in index["datasets"]], ["tran.raw"])
            self.assertEqual(index["skipped"][0]["reason"], "ngspice_raw_truncated")
            self.assertEqual(result["signals"]["v(out)"]["values"], [r[2] for r in rows])

    def test_decreasing_sweep_has_ordered_extrema(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = list(reversed(_rc_rows(5)))
            path = _write_binary(Path(tmp) / "dc.raw", "DC transfer characteristic", VARIABLES, rows)
            result = psf_binary.query_waveform(path, ["v(out)"], mode="exact")
            self.assertEqual(result["x"], [r[0] for r in rows])
            self.assertEqual(result["sweep"]["min"], rows[-1][0])
            self.assertEqual(result["sweep"]["max"], rows[0][0])

    def test_detect_index_and_query_treat_rawfile_as_a_dataset(self):
        rows = _rc_rows(points=64)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "results.raw"
            root.mkdir()
            _write_ascii(root / "ngspice.raw", "Transient Analysis", VARIABLES, rows)

            self.assertEqual(psf_binary.detect_waveform_format(root / "ngspice.raw"), "ngspiceraw")
            index = psf_binary.index_waveform_directory(root)
            self.assertEqual(len(index["datasets"]), 1)
            self.assertEqual(index["datasets"][0]["format"], "ngspiceraw")
            self.assertEqual(index["skipped"], [])

            exact = psf_binary.query_waveform(root / "ngspice.raw", ["v(out)"], mode="exact")
            self.assertEqual(exact["representation"], "exact_window")
            self.assertTrue(exact["measurement_safe"])
            self.assertEqual(len(exact["x"]), len(rows))
            self.assertAlmostEqual(exact["signals"]["v(out)"]["values"][-1], rows[-1][2], places=15)

            preview = psf_binary.query_waveform(root / "ngspice.raw", ["v(out)"], max_points=16)
            self.assertEqual(preview["representation"], "downsampled_preview")
            self.assertLessEqual(len(preview["signals"]["v(out)"]["x"]), 32)

    @unittest.skipUnless(
        os.environ.get("SPICEOWL_NGSPICE_RAWFILE") and Path(os.environ["SPICEOWL_NGSPICE_RAWFILE"]).is_file(),
        "set SPICEOWL_NGSPICE_RAWFILE to a rawfile from an authorised ngspice run",
    )
    def test_real_ngspice_rawfile_is_readable(self):
        path = Path(os.environ["SPICEOWL_NGSPICE_RAWFILE"])
        reader = open_ngspice_raw(path)
        meta = reader.summary()
        self.assertGreater(meta["signal_count"], 0)
        self.assertFalse(meta["truncated"])
        first = next(iter(reader.iter_slice([meta["signals"][-1]["name"]])))
        self.assertEqual(len(first[0]), len(first[1][meta["signals"][-1]["name"]]))


if __name__ == "__main__":
    unittest.main()
