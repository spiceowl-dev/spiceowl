"""Streaming reader for ngspice ``-r`` rawfiles (ASCII ``Values:`` and ``Binary:``).

SpiceOwl already dispatches ``ngspice -b -r results.raw/ngspice.raw`` through the
direct executor, but every downstream reader (PSF Binary, PSFXL, PSF ASCII) rejects
that file, so an ngspice run can complete and still yield no dataset, no waveform
query and no measurement. This module supplies the missing ingestion path and uses
only the standard library, keeping the package dependency-free.

File shapes written by ngspice itself:

* ``Flags: real`` + ``Values:``     - ASCII transient and DC sweeps.
* ``Flags: complex`` + ``Values:``  - ASCII AC/noise, ``re,im`` per value.
* ``Flags: real`` + ``Binary:``     - native-endian float64 records.
* ``Flags: complex`` + ``Binary:``  - native-endian float64 complex pairs.

A rawfile can hold several plots. The SDK accepts a zero-based plot_index.
Directory indexing and generic waveform queries use the first plot only.

Values are returned exactly as the solver wrote them. This module performs no
interpolation, no filtering and no unit conversion, because callers compare and
measure the solver's own numbers.

Memory is bounded by chunk size and the point/column limits below, never by the
file size. A truncated file raises :class:`PsfError` with code
``ngspice_raw_truncated`` instead of silently returning a short trace, so a solver
that died mid-write cannot be mistaken for a complete dataset.

Opening a reader scans the sweep column once to report an exact point count,
minimum and maximum, and to prove monotonicity before binary search is used. That
scan is one sequential pass with constant memory; it does not decode unrequested
columns and it does not build a per-point Python list.
"""

from __future__ import annotations

import math
from pathlib import Path
import struct
import sys

# The standalone driver injects these from the PSF reader namespace.
if __package__:
    from .spectre_results import PsfError

__all__ = [
    "NgspiceRawReader",
    "looks_like_ngspice_raw",
    "open_ngspice_raw",
    "plot_names",
]

#: A real header is a few hundred bytes; reject anything that grows past this.
MAX_HEADER_BYTES = 64 * 1024
#: Line bound for the same header guard.
MAX_HEADER_LINES = 4096
#: Column bound, aligned with what the PSF readers tolerate.
MAX_VARIABLES = 4096
#: Point bound per plot: 200M real points is already ~6.4 GB of binary data.
MAX_POINTS = 200_000_000
#: Plot bound so a corrupt tail cannot make plot discovery loop forever.
MAX_PLOTS = 64
#: Bytes read per streaming chunk.
READ_CHUNK = 1 << 16

_ITEM_SIZE = 8
_KIND_UNITS = {
    "time": ("time", "s"),
    "frequency": ("frequency", "Hz"),
    "voltage": ("voltage", "V"),
    "current": ("current", "A"),
}


class _Plot(object):
    """One parsed plot header plus the byte offset where its samples start."""

    __slots__ = (
        "title",
        "date",
        "command",
        "plotname",
        "complex_values",
        "variables",
        "declared_points",
        "encoding",
        "data_offset",
    )

    def __init__(self) -> None:
        self.title = ""
        self.date = ""
        self.command = ""
        self.plotname = ""
        self.complex_values = False
        self.variables: list[tuple[str, str]] = []
        self.declared_points = 0
        self.encoding = ""
        self.data_offset = 0

    @property
    def nvars(self) -> int:
        return len(self.variables)

    @property
    def record_bytes(self) -> int:
        return self.nvars * _ITEM_SIZE * (2 if self.complex_values else 1)


def _decode(raw: bytes) -> str:
    return raw.decode("latin-1", errors="replace").strip()


def _parse_header(fh):
    """Parse the plot header at the current offset; ``None`` on clean end of file."""
    plot = _Plot()
    fields = set()
    consumed = 0
    lines = 0
    seen_title = False
    in_variables = False
    declared_variables = None

    while True:
        raw = fh.readline(MAX_HEADER_BYTES + 1)
        if not raw:
            if not seen_title:
                return None
            raise PsfError("ngspice rawfile ends inside a plot header.", "ngspice_raw_truncated")
        consumed += len(raw)
        lines += 1
        if consumed > MAX_HEADER_BYTES or lines > MAX_HEADER_LINES:
            raise PsfError("ngspice rawfile header exceeds the supported size.", "ngspice_raw_header")
        text = _decode(raw)
        if not text:
            continue
        lowered = text.lower()

        if in_variables:
            if lowered in ("values:", "binary:"):
                if not plot.variables:
                    raise PsfError("ngspice rawfile plot declares no variables.", "ngspice_raw_header")
                if declared_variables is not None and declared_variables != plot.nvars:
                    raise PsfError(
                        "ngspice rawfile variable count disagrees with its Variables block.",
                        "ngspice_raw_header",
                    )
                plot.encoding = "binary" if lowered.startswith("binary") else "values"
                plot.data_offset = fh.tell()
                return plot
            parts = text.split()
            if len(parts) < 3 or parts[0] != str(plot.nvars) or plot.nvars >= MAX_VARIABLES:
                raise PsfError("Unrecognized ngspice rawfile variable entry.", "ngspice_raw_header")
            plot.variables.append((parts[1], parts[2]))
            continue

        if lowered == "variables:":
            if not {"Title", "Plotname", "Flags", "No. Variables", "No. Points"} <= fields:
                raise PsfError("Incomplete ngspice rawfile header.", "ngspice_raw_header")
            in_variables = True
            continue
        if lowered in ("values:", "binary:"):
            raise PsfError("ngspice rawfile plot declares no variables.", "ngspice_raw_header")

        key, separator, value = text.partition(":")
        if not separator:
            raise PsfError("Unrecognized ngspice rawfile header line.", "ngspice_raw_header")
        key = key.strip()
        value = value.strip()
        if key in fields and key in {"Flags", "No. Variables", "No. Points", "Plotname"}:
            raise PsfError("Duplicate ngspice rawfile field.", "ngspice_raw_header")
        fields.add(key)
        if key == "Title":
            if seen_title:
                raise PsfError("Unrecognized ngspice rawfile header line.", "ngspice_raw_header")
            seen_title = True
            plot.title = value
        elif key == "Date":
            plot.date = value
        elif key == "Command":
            plot.command = value
        elif key == "Plotname":
            plot.plotname = value
        elif key == "Flags":
            flags = value.lower()
            if flags == "complex":
                plot.complex_values = True
            elif flags != "real":
                raise PsfError("Unsupported ngspice rawfile value flags.", "ngspice_raw_header")
        elif key == "No. Variables":
            declared_variables = _bounded_int(value, "variable count", MAX_VARIABLES, minimum=1)
        elif key == "No. Points":
            plot.declared_points = _bounded_int(value, "point count", MAX_POINTS, minimum=1)
        # Any other well-formed field is ignored: ngspice has added metadata over
        # time and none of it changes how samples are decoded.


def _bounded_int(text: str, what: str, upper: int, *, minimum: int) -> int:
    try:
        value = int(text)
    except ValueError:
        raise PsfError(f"Invalid ngspice rawfile {what}.", "ngspice_raw_header") from None
    if not minimum <= value <= upper:
        raise PsfError(f"ngspice rawfile {what} is out of range.", "ngspice_raw_header")
    return value


def _iter_ascii_tokens(fh):
    """Yield whitespace-separated ``bytes`` tokens from a bounded read buffer."""
    tail = b""
    while True:
        chunk = fh.read(READ_CHUNK)
        if not chunk:
            break
        parts = (tail + chunk).split()
        if (tail + chunk)[-1:].isspace():
            tail = b""
        else:
            tail = parts.pop() if parts else b""
        if len(tail) > 256 or any(len(token) > 256 for token in parts):
            raise PsfError("Oversized ngspice rawfile token.", "ngspice_raw_values")
        yield from parts
    if tail:
        # A cut exponent may still parse as a completely different valid float.
        raise PsfError("Unterminated ngspice rawfile value.", "ngspice_raw_truncated")


def _iter_ascii_frames(fh, width: int, limit: int | None = None):
    """Yield ``width``-token frames; ``frame[0]`` is the point index.

    ``limit`` bounds the number of frames so a reader decoding one plot of a
    multi-plot file cannot spill into the next plot. A partial trailing frame
    before ``limit`` is reached means the file was cut short.
    """
    frame: list[bytes] = []
    produced = 0
    for token in _iter_ascii_tokens(fh):
        frame.append(token)
        if len(frame) == width:
            if frame[0] != str(produced).encode("ascii"):
                raise PsfError("Invalid ngspice point index.", "ngspice_raw_values")
            yield frame
            frame = []
            produced += 1
            if limit is not None and produced >= limit:
                return
    if frame or (limit is not None and produced < limit):
        raise PsfError("ngspice rawfile is truncated inside an ASCII plot.", "ngspice_raw_truncated")


def _parse_token(token: bytes, complex_values: bool):
    text = token.decode("latin-1")
    if complex_values:
        real, _, imag = text.partition(",")
        if not imag:
            raise PsfError("Missing imaginary part in rawfile.", "ngspice_raw_values")
        try:
            return complex(float(real), float(imag))
        except ValueError:
            raise PsfError("Non-numeric value in ngspice rawfile.", "ngspice_raw_values") from None
    try:
        return float(text)
    except ValueError:
        raise PsfError("Non-numeric value in ngspice rawfile.", "ngspice_raw_values") from None


def _real(value) -> float:
    return value.real if isinstance(value, complex) else value


def _finite(value):
    if not math.isfinite(value.real) or not math.isfinite(value.imag):
        raise PsfError("Non-finite ngspice rawfile sample.", "ngspice_raw_values")
    return value


def _skip_plot_data(fh, plot: _Plot) -> None:
    """Advance the handle past one plot's samples.

    ASCII plots are skipped line by line rather than through the token reader,
    because the token reader buffers ahead and would consume the next plot's
    header. ngspice writes one value per line, with the point index sharing the
    first line, so ``nvars`` lines per point is exact.
    """
    if plot.encoding == "binary":
        span = plot.declared_points * plot.record_bytes
        start = fh.tell()
        fh.seek(0, 2)
        remaining = fh.tell() - start
        if remaining < span:
            raise PsfError(
                "ngspice rawfile is truncated inside a binary plot.",
                "ngspice_raw_truncated",
            )
        fh.seek(start + span)
        return
    for _point in range(plot.declared_points):
        for _column in range(plot.nvars):
            while True:
                raw = fh.readline(1025)
                if len(raw) > 1024:
                    raise PsfError("Oversized ngspice rawfile line.", "ngspice_raw_values")
                if not raw:
                    raise PsfError(
                        "ngspice rawfile is truncated inside an ASCII plot.",
                        "ngspice_raw_truncated",
                    )
                if raw.strip():
                    break


def _header_text(path: Path, limit: int) -> bytes:
    with path.open("rb") as fh:
        return fh.read(limit)


def looks_like_ngspice_raw(path: str | Path, *, limit: int = MAX_HEADER_BYTES) -> bool:
    """Recognize candidate rawfiles before validating their headers.

    The test is deliberately narrow. PSF ASCII files carry ``HEADER``/``TYPE``
    sentinels and no ``No. Points:`` field, and a solver log has no ``Title:``
    line, so neither is mistaken for a rawfile. ``False`` means "not proven to be
    a rawfile", never "not a waveform".
    """
    candidate = Path(path)
    if candidate.is_symlink() or not candidate.is_file():
        return False
    try:
        size = candidate.stat().st_size
        if size < 32:
            return False
        head = _header_text(candidate, max(0, min(limit, MAX_HEADER_BYTES, size))).lstrip()
    except OSError:
        return False
    if not head.startswith(b"Title:"):
        return False
    text = head.decode("latin-1", errors="replace")
    return "No. Variables:" in text and "No. Points:" in text


class NgspiceRawReader:
    """Uniform streaming reader for a single plot of an ngspice rawfile.

    It exposes the same three methods as the PSF readers (:meth:`summary`,
    :meth:`count_in_range`, :meth:`iter_slice`) so it can be returned from
    :func:`spiceowl.integrations.psf_binary.open_waveform_reader` and consumed by
    waveform queries, cycle analysis and measurement recipes.
    """

    def __init__(self, path: str | Path, plot_index: int = 0, *, byte_order: str | None = None):
        candidate = Path(path)
        if candidate.is_symlink() or not candidate.is_file():
            raise PsfError("Waveform path must be an existing regular file.", "psf_missing")
        if type(plot_index) is not int or not 0 <= plot_index < MAX_PLOTS:
            raise PsfError("plot_index must be a small non-negative integer.", "ngspice_raw_plot")
        if byte_order is None:
            byte_order = "<" if sys.byteorder == "little" else ">"
        if byte_order not in ("<", ">"):
            raise PsfError("byte_order must be '<' or '>'.", "ngspice_raw_header")

        self.path = candidate
        self.byte_order = byte_order
        self.plot_index = plot_index
        self.plot = self._locate_plot(plot_index)
        self._signals = {name: index for index, (name, _) in enumerate(self.plot.variables)}
        if len(self._signals) != self.plot.nvars:
            raise PsfError("ngspice rawfile repeats a variable name.", "ngspice_raw_header")
        self._count, self._scale_min, self._scale_max, self._direction = self._scan_scale()

    # -- construction -----------------------------------------------------

    def _locate_plot(self, plot_index: int) -> _Plot:
        with self.path.open("rb") as fh:
            for index in range(MAX_PLOTS):
                plot = _parse_header(fh)
                if plot is None:
                    raise PsfError(
                        f"ngspice rawfile has no plot at index {plot_index}.",
                        "ngspice_raw_plot",
                    )
                if index == plot_index:
                    if plot.encoding == "binary":
                        span = plot.declared_points * plot.record_bytes
                        available = self.path.stat().st_size - plot.data_offset
                        if available < span:
                            raise PsfError(
                                "ngspice rawfile is truncated inside a binary plot.",
                                "ngspice_raw_truncated",
                            )
                    return plot
                _skip_plot_data(fh, plot)
            raise PsfError(
                f"ngspice rawfile has no plot at index {plot_index}.",
                "ngspice_raw_plot",
            )

    def _scan_scale(self):
        """Return ``(count, min, max, direction)`` for the sweep column in one pass.

        ``direction`` is ``"+"`` for a non-decreasing sweep, ``"-"`` for a
        non-increasing one, and ``"?"`` when the column is not monotonic. Only the
        monotonic cases may use binary search later; ``"?"`` streams instead.
        """
        complex_values = self.plot.complex_values
        count = 0
        low = None
        high = None
        previous = None
        rising = True
        falling = True
        if self.plot.encoding == "binary":
            record = self.plot.record_bytes
            decoder = struct.Struct(f"{self.byte_order}d")
            chunk = max(1, READ_CHUNK // record)
            with self.path.open("rb") as fh:
                fh.seek(self.plot.data_offset)
                remaining = self.plot.declared_points
                while remaining > 0:
                    take = min(chunk, remaining)
                    block = fh.read(take * record)
                    if len(block) < take * record:
                        raise PsfError(
                            "ngspice rawfile is truncated inside a binary plot.",
                            "ngspice_raw_truncated",
                        )
                    for row in range(take):
                        value = _finite(decoder.unpack_from(block, row * record)[0])
                        if previous is not None:
                            if value < previous:
                                rising = False
                            if value > previous:
                                falling = False
                        previous = value
                        low = value if low is None or value < low else low
                        high = value if high is None or value > high else high
                    remaining -= take
            count = self.plot.declared_points
        else:
            width = self.plot.nvars + 1
            with self.path.open("rb") as fh:
                fh.seek(self.plot.data_offset)
                for frame in _iter_ascii_frames(fh, width, self.plot.declared_points):
                    value = _real(_finite(_parse_token(frame[1], complex_values)))
                    if previous is not None:
                        if value < previous:
                            rising = False
                        if value > previous:
                            falling = False
                    previous = value
                    low = value if low is None or value < low else low
                    high = value if high is None or value > high else high
                    count += 1
        if count < 2 or (rising and falling):
            direction = "+"
        elif rising:
            direction = "+"
        elif falling:
            direction = "-"
        else:
            direction = "?"
        return count, low, high, direction

    # -- binary helpers ---------------------------------------------------

    def _binary_scale_at(self, fh, index: int) -> float:
        fh.seek(self.plot.data_offset + index * self.plot.record_bytes)
        raw = fh.read(_ITEM_SIZE)
        if len(raw) < _ITEM_SIZE:
            raise PsfError("ngspice rawfile is truncated inside a binary plot.", "ngspice_raw_truncated")
        return struct.unpack(f"{self.byte_order}d", raw)[0]

    def _bisect(self, fh, target: float, *, upper: bool) -> int:
        """First index whose sweep crosses ``target``; only for monotonic sweeps."""
        rising = self._direction == "+"
        low, high = 0, self._count
        while low < high:
            mid = (low + high) // 2
            value = self._binary_scale_at(fh, mid)
            if rising:
                inside = value <= target if upper else value < target
            else:
                inside = value >= target if upper else value > target
            if inside:
                low = mid + 1
            else:
                high = mid
        return low

    def _binary_bounds(self, x_min, x_max) -> tuple[int, int]:
        """Map a value window onto half-open row indices.

        A rising sweep maps ``x_min`` to the first row at or above it and
        ``x_max`` to the first row above it. A falling sweep reverses those
        roles, because the larger value appears earlier in the file.
        """
        if self._direction == "?":
            # A non-monotonic sweep cannot be bisected; the caller streams and
            # filters per row, so every row is a candidate here.
            return 0, self._count
        rising = self._direction == "+"
        with self.path.open("rb") as fh:
            if rising:
                start = 0 if x_min is None else self._bisect(fh, float(x_min), upper=False)
                stop = self._count if x_max is None else self._bisect(fh, float(x_max), upper=True)
            else:
                start = 0 if x_max is None else self._bisect(fh, float(x_max), upper=False)
                stop = self._count if x_min is None else self._bisect(fh, float(x_min), upper=True)
        return start, max(start, stop)

    # -- protocol ---------------------------------------------------------

    def summary(self) -> dict:
        if __package__:
            from .psf_binary import _file_fingerprint as fingerprint
        else:
            fingerprint = _file_fingerprint
        size, digest, scope = fingerprint(self.path)
        scale_name, scale_type = self.plot.variables[0]
        kind, unit = _KIND_UNITS.get(scale_type, ("sweep", None))
        return {
            "name": self.path.name,
            "format": "ngspiceraw",
            "windowed": False,
            "parser_backend": "spiceowl.ngspice_raw.native",
            "bytes": size,
            "fingerprint": digest,
            "fingerprint_scope": scope,
            "plot_index": self.plot_index,
            "plot_name": self.plot.plotname,
            "encoding": self.plot.encoding,
            "complex_values": self.plot.complex_values,
            "declared_points": self.plot.declared_points,
            "available_points": self._count,
            "truncated": self._count != self.plot.declared_points,
            "sweep": {
                "name": scale_name,
                "kind": kind,
                "unit": unit,
                "count": self._count,
                "min": self._scale_min,
                "max": self._scale_max,
                "monotonic": self._direction != "?",
                "direction": self._direction,
            },
            "signal_count": self.plot.nvars,
            "signals": [
                {
                    "name": name,
                    "kind": _KIND_UNITS.get(var_type, ("unknown", None))[0],
                    "unit": _KIND_UNITS.get(var_type, ("unknown", None))[1],
                    "native_type": var_type,
                }
                for name, var_type in self.plot.variables
            ],
        }

    def count_in_range(self, *, x_min: float | None = None, x_max: float | None = None) -> int:
        if x_min is not None and x_max is not None and float(x_min) > float(x_max):
            raise PsfError("x_min must be <= x_max.", "invalid_waveform_query")
        if x_min is None and x_max is None:
            return self._count
        if self._count == 0:
            return 0
        low = None if x_min is None else float(x_min)
        high = None if x_max is None else float(x_max)
        if self.plot.encoding == "binary" and self._direction != "?":
            start, stop = self._binary_bounds(low, high)
            return max(0, stop - start)
        count = 0
        for xs, _cols in self._iter_rows([0], low, high):
            count += len(xs)
        return count

    def _iter_rows(self, indices: list[int], x_min, x_max):
        """Yield ``(xs, {column_index: [values]})`` batches honouring the window."""
        plot = self.plot
        selected = sorted({0, *indices})
        if plot.encoding == "binary":
            start, stop = self._binary_bounds(x_min, x_max)
            if stop <= start:
                return
            complex_values = plot.complex_values
            record = plot.record_bytes
            decoders = {}
            for index in selected:
                if complex_values:
                    decoders[index] = (index * 2 * _ITEM_SIZE, struct.Struct(f"{self.byte_order}dd"))
                else:
                    decoders[index] = (index * _ITEM_SIZE, struct.Struct(f"{self.byte_order}d"))
            chunk = max(1, READ_CHUNK // record)
            with self.path.open("rb") as fh:
                position = start
                while position < stop:
                    take = min(chunk, stop - position)
                    fh.seek(plot.data_offset + position * record)
                    block = fh.read(take * record)
                    if len(block) < take * record:
                        raise PsfError(
                            "ngspice rawfile is truncated inside a binary plot.",
                            "ngspice_raw_truncated",
                        )
                    xs = []
                    cols = {index: [] for index in selected}
                    for row in range(take):
                        base = row * record
                        row_values = {}
                        for index in selected:
                            offset, decoder = decoders[index]
                            if complex_values:
                                real, imag = decoder.unpack_from(block, base + offset)
                                row_values[index] = _finite(complex(real, imag))
                            else:
                                row_values[index] = _finite(decoder.unpack_from(block, base + offset)[0])
                        x = _real(row_values[0])
                        # The window is re-checked per row so a non-monotonic sweep
                        # still returns exactly the samples it contains.
                        if (x_min is not None and x < x_min) or (x_max is not None and x > x_max):
                            continue
                        xs.append(x)
                        for index in selected:
                            cols[index].append(row_values[index])
                    position += take
                    if xs:
                        yield xs, cols
            return

        width = plot.nvars + 1
        complex_values = plot.complex_values
        batch_xs: list[float] = []
        batch_cols = {index: [] for index in selected}
        consumed = 0
        with self.path.open("rb") as fh:
            fh.seek(plot.data_offset)
            for frame in _iter_ascii_frames(fh, width, plot.declared_points):
                consumed += 1
                parsed = {index: _finite(_parse_token(frame[index + 1], complex_values)) for index in selected}
                x = _real(parsed[0])
                if (x_min is not None and x < x_min) or (x_max is not None and x > x_max):
                    continue
                for index in selected:
                    batch_cols[index].append(parsed[index])
                batch_xs.append(x)
                if len(batch_xs) >= 1024:
                    yield batch_xs, batch_cols
                    batch_xs = []
                    batch_cols = {index: [] for index in selected}
        if consumed < plot.declared_points:
            raise PsfError("ngspice rawfile is truncated inside an ASCII plot.", "ngspice_raw_truncated")
        if batch_xs:
            yield batch_xs, batch_cols

    def iter_slice(self, signal_names: list[str], *, x_min=None, x_max=None):
        indices = []
        for name in signal_names:
            if name not in self._signals:
                raise PsfError(
                    f"Requested signal '{name}' was not found in ngspice rawfile.",
                    "psf_signal_missing",
                )
            indices.append(self._signals[name])
        for xs, cols in self._iter_rows(indices, x_min, x_max):
            yield xs, {name: cols[self._signals[name]] for name in signal_names}


def open_ngspice_raw(path: str | Path, plot_index: int = 0, **kwargs) -> NgspiceRawReader:
    """Open one rawfile plot; raises :class:`PsfError` when it is not a rawfile."""
    if not looks_like_ngspice_raw(path):
        raise PsfError("File is not a recognizable ngspice rawfile.", "ngspice_raw_header")
    return NgspiceRawReader(path, plot_index, **kwargs)


def plot_names(path: str | Path) -> list[str]:
    """List ``Plotname`` values in file order without decoding any sample."""
    names = []
    if not looks_like_ngspice_raw(path):
        raise PsfError("Unrecognized ngspice rawfile.", "ngspice_raw_header")
    with Path(path).open("rb") as fh:
        for _ in range(MAX_PLOTS):
            plot = _parse_header(fh)
            if plot is None:
                break
            names.append(plot.plotname)
            _skip_plot_data(fh, plot)
    return names
