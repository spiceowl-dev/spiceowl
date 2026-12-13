"""Compare selected traces from two exact SpiceOwl queries. No run-state changes."""
from bisect import bisect_left
from math import isclose, isfinite


def _number(value):
    if isinstance(value, dict):
        value = complex(_real(value["real"]), _real(value["imag"]))
    if isinstance(value, bool) or not isinstance(value, (int, float, complex)) or not isfinite(abs(value)):
        raise ValueError("Expected a finite numeric sample")
    return value


def _real(value):
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError("Expected a finite real number")
    return value


def _trace(query, name):
    if (query.get("representation") != "exact_window" or query.get("exact") is not True
            or query.get("measurement_safe") is not True):
        raise ValueError("Require exact, measurement-safe windows")
    x = query["x"]
    sig = query["signals"][name]
    y = [_number(v) for v in sig["values"]]
    if len(x) != len(y) or len(x) < 2 or query["sweep"]["window_count"] != len(x):
        raise ValueError("Insufficient or unaligned samples")
    if any(_real(a) >= _real(b) for a, b in zip(x, x[1:])):
        raise ValueError("Require a strictly increasing real sweep")
    return x, y


def _at(x, y, t):
    i = bisect_left(x, t)
    if i < len(x) and x[i] == t:
        return y[i]
    if not 0 < i < len(x):
        raise ValueError("Extrapolation forbidden")
    return _number(y[i-1] + (y[i] - y[i-1]) * ((t - x[i-1]) / (x[i] - x[i-1])))


def compare_exact(reference, candidate, signal, *, unit, atol, rtol, max_gap=None):
    """Compare a named signal on matched grids or a bounded union of TRAN knots.

    The caller declares the signal unit because the generic query can omit it.
    Tolerances are per signal. A pass covers only the supplied samples and window.
    """
    for value in (atol, rtol, max_gap if max_gap is not None else 0):
        if _real(value) < 0:
            raise ValueError("Invalid tolerance or gap")
    x, y = _trace(reference, signal)
    u, v = _trace(candidate, signal)
    axis = reference["sweep"]["unit"]
    if not axis or axis != candidate["sweep"]["unit"] or not isinstance(unit, str) or not unit.strip():
        raise ValueError("Missing or inconsistent units")
    for query in (reference, candidate):
        if query["signals"][signal].get("unit") not in (None, unit):
            raise ValueError("Signal unit mismatch")
    if len({isinstance(value, complex) for values in (y, v) for value in values}) != 1:
        raise ValueError("Cannot mix real traces and complex traces")
    if max_gap is None:
        if len(x) != len(u) or any(not isclose(a, b, rel_tol=1e-10, abs_tol=1e-15)
                                   for a, b in zip(x, u)):
            raise ValueError("Different sweep grids")
        samples = zip(x, y, v)
    else:
        if axis != "s" or x[0] != u[0] or x[-1] != u[-1]:
            raise ValueError("Require matching transient endpoints")
        if any(b-a > max_gap for grid in (x, u) for a, b in zip(grid, grid[1:])):
            raise ValueError("Interpolation gap too large")
        samples = ((t, _at(x, y, t), _at(u, v, t)) for t in sorted(set(x).union(u)))
    violations = 0
    peak = -1
    margin = float("inf")
    for count, (t, ref, got) in enumerate(samples, 1):
        err = _number(abs(got - ref))
        budget = _number(atol + rtol * abs(ref))
        if err > peak:
            peak, peak_at = err, t
        if budget - err < margin:
            margin, worst_at = budget - err, t
        violations += int(err > budget)
    return dict(signal=signal, unit=unit, axis=axis, window=[x[0], x[-1]], samples=count,
                grid="paired" if max_gap is None else "union_linear", max_gap=max_gap,
                atol=atol, rtol=rtol, violations=violations, within_tolerance=violations == 0,
                max_error=peak, peak_at=peak_at, minimum_margin=margin, worst_at=worst_at)
