"""Decode mode 06: the car's own self-test results and the limits they are judged by."""
from obd.UnitsAndScaling import UAS_IDS
from obd.codes import TEST_IDS

SIZE = 9  # monitor, test, unit, then value, minimum and maximum at two bytes each


def _show(raw, unit_id):
    scale = UAS_IDS.get(unit_id)
    if scale is None:
        return f"{int.from_bytes(raw, 'big', signed=unit_id >= 0x80)} (unit {unit_id:02X} unknown)"
    value = scale(raw)
    if isinstance(value, bool):
        return "yes" if value else "no"
    unit = f"{value.units:~}"
    return f"{value.magnitude:.4g} {'' if unit in ('count', 'ratio') else unit}".strip()


def decode(data):
    """[(test, value, limits, result)] from one reply, or None if it's damaged."""
    body = data[1:]
    if not body or len(body) % SIZE:
        return None
    rows = []
    for i in range(0, len(body), SIZE):
        block = bytes(body[i:i + SIZE])
        if block[0] != body[0]:
            return None
        test, unit = block[1], block[2]
        raw = block[3:5], block[5:7], block[7:9]
        signed = unit >= 0x80
        value, low, high = (int.from_bytes(r, "big", signed=signed) for r in raw)
        no_low = low == (-0x8000 if signed else 0)
        no_high = high == (0x7FFF if signed else 0xFFFF)
        if not any(block[3:]):
            result = "Not run yet"  # the car zeroes all three until the test has run
        elif no_low and no_high:
            result = "No limit set"  # a count to look at, not a pass
        else:
            result = "Within limits" if low <= value <= high else "OUTSIDE LIMITS"
        limits = "none" if no_low and no_high else " to ".join(("any" if no_low else _show(raw[1], unit), "any" if no_high else _show(raw[2], unit)))
        name = TEST_IDS[test][1] if test in TEST_IDS else f"Maker's test {test:02X}"
        rows.append((name, _show(raw[0], unit), limits, result))
    return rows
