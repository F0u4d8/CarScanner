"""Read-only fault codes from Renault/Dacia modules (11-bit CAN, 500 kbit/s).

Module addresses are the ones used by the open-source tools ddt4all and pyren.
"""
import meanings

# Name, request id, reply id. ddt4all has the same ones for every Renault and Dacia it knows.
MODULES = [
    ("Engine, maker's codes", "7E0", "7E8"), ("Automatic gearbox", "7E1", "7E9"),
    ("ABS", "740", "760"), ("Airbag", "752", "772"), ("Power steering", "742", "762"),
    ("Parking brake", "755", "775"), ("Dashboard", "743", "763"), ("Body computer", "745", "765"),
    ("Fuse and relay box", "74D", "76D"), ("Climate", "744", "764"), ("Tyre pressure", "758", "778"),
    ("Parking sensors", "74E", "76E"), ("Keyless entry", "750", "770"), ("Headlamps", "751", "771"),
    ("4WD", "748", "768"), ("Radio and navigation", "747", "767"), ("Telematics", "7CA", "7DA"),
    ("Electric drive or AdBlue", "7E4", "7EC"), ("Traction battery", "79B", "7BB"), ("Charger", "792", "793"),
]
EXPECTED = ("Engine, maker's codes", "ABS", "Airbag")  # nearly every car has these, so silence is worth a warning
SILENT, WAITING = "No answer", "Not scanned"
# Read fault codes: UDS on newer modules, KWP2000 on older ones. Neither changes anything.
LISTED = "Listed"  # how codes from the older kind of module are marked
READS = (b"1902AF", b"17FF00")
NOT_CLEAR = "This does not mean there are no faults."

# World manufacturer codes at the start of a Renault or Dacia VIN. Not complete.
VIN_STARTS = ("VF1", "VF2", "VF6", "UU1", "8A1", "93Y", "9FB", "X7L", "MEE", "KNM")

FAILURE_TYPES = {
    0x11: "short to ground", 0x12: "short to battery", 0x13: "open circuit",
    0x14: "short to ground or open circuit", 0x15: "short to battery or open circuit",
    0x16: "voltage too low", 0x17: "voltage too high", 0x1A: "resistance too low",
    0x1B: "resistance too high", 0x49: "internal electronic failure",
    0x87: "missing message", 0x96: "component internal failure",
}


def setup(request_id, reply_id, quick=False):
    """Adapter commands that aim it at one module. They configure the adapter, not the car.

    quick: don't wait as long for slow answers. Used for live data.
    """
    return [f"ATSH{request_id}", f"ATCRA{reply_id}", f"ATFCSH{request_id}",
            "ATFCSD300000", "ATFCSM1", *(["ATAT1", "ATST32"] if quick else ["ATAT0", "ATSTFF"])]


RESTORE = ["ATFCSM0", "ATAT1", "ATST32", "ATSH7DF"]
# Clones may not know the first form. Any one of these brings engine replies back.
RESTORE_FILTER = ["ATCRA", "ATAR", "ATCRA7E8"]
ADAPTER_COMMANDS = frozenset(
    c.encode() for c in [*RESTORE, *RESTORE_FILTER,
                         *(c for _, tx, rx in MODULES for c in setup(tx, rx))])


def looks_renault(vin):
    return bool(vin) and vin.startswith(VIN_STARTS)


def assemble(lines, reply_id):
    """Join CAN frames into messages. Returns (messages, was anything damaged?)."""
    messages, damaged = [], False
    buffer, total, sequence = None, 0, 0
    for line in lines:
        text = line.replace(" ", "").upper()
        if text in ("", "NODATA"):
            continue
        try:
            if not text.startswith(reply_id):
                raise ValueError
            frame = bytes.fromhex(text[len(reply_id):])
            kind, low = frame[0] >> 4, frame[0] & 0x0F
            if kind == 0 and 0 < low < len(frame):
                messages.append(frame[1:1 + low])
            elif kind == 1 and buffer is None:
                total, buffer, sequence = low << 8 | frame[1], frame[2:], 1
            elif kind == 2 and buffer is not None and low == sequence & 0x0F:
                buffer, sequence = buffer + frame[1:], sequence + 1
                if len(buffer) >= total:
                    messages.append(buffer[:total])
                    buffer = None
            else:
                raise ValueError
        except (ValueError, IndexError):  # "CAN ERROR", "BUFFER FULL", lost frames...
            damaged = True
    return messages, damaged or buffer is not None


def _name(high, low):
    return "PCBU"[high >> 6] + f"{high >> 4 & 3}{high & 0x0F:X}{low:02X}"


def _possible(code):
    return ("Possibly: " if meanings.lookup(code) else "") + meanings.title(code)


def _uds_status(status):
    if status & 0x01:
        return "Present now"
    if status & 0x08:
        return "Stored, not present now"
    if status & 0x04:
        return "Pending"
    return "Failed earlier"


def decode(message):
    """[(code, status, meaning)] from a positive answer, or None if it makes no sense."""
    if message[:2] == b"\x59\x02" and len(message) >= 3 and (len(message) - 3) % 4 == 0:
        rows = []
        for i in range(3, len(message), 4):
            high, low, failure, status = message[i:i + 4]
            if high or low or failure:
                code = _name(high, low)
                parts = [meanings.title(code), FAILURE_TYPES.get(failure)]
                rows.append((f"{code}-{failure:02X}", _uds_status(status),
                             ", ".join(p for p in parts if p)))
        return rows
    if message[:1] == b"\x57" and len(message) >= 2 and len(message) == 2 + 3 * message[1]:
        # What the status means differs per module here, and some list codes that aren't active.
        return [(_name(high, low), f"{LISTED} (status {status:02X})", _possible(_name(high, low)))
                for high, low, status in zip(message[2::3], message[3::3], message[4::3])
                if high or low]
    return None


def read_module(send, reply_id, wait):
    """(codes, note). codes is None when they could not be read, and note says why."""
    note = f"{SILENT}. {NOT_CLEAR}"
    for request in READS:
        for _ in range(3):
            messages, damaged = assemble(send(request), reply_id)
            waiting = [m for m in messages if m[:1] == b"\x7F" and m[2:3] == b"\x78"]
            answers = [m for m in messages if m not in waiting]
            if answers or not waiting:
                break
            wait(1)  # the module said "still working on it"
        for message in answers:
            if message[0] == int(request[:2], 16) + 0x40:
                codes = decode(message)
                if codes is not None:
                    return codes, ""
                damaged = True
        if damaged:
            return None, f"The answer was damaged or incomplete. Try again. {NOT_CLEAR}"
        if answers:
            note = f"The module refused to give its codes. {NOT_CLEAR}"
        elif waiting:
            note = f"The module was busy. Try again. {NOT_CLEAR}"
    return None, note
