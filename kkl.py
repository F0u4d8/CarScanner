"""Read-only OBD-II over a KKL cable (K-line: ISO 9141-2 and ISO 14230 / KWP2000).

The cable has no adapter chip, so the wake-up, timing and checksums happen here.
Offers the few methods of obd.OBD that car.py uses.
"""
import logging
import time
from types import SimpleNamespace

import serial
from obd import OBDStatus

logger = logging.getLogger("obd.kkl")  # same place and wording as python-OBD, for connection_log
ADDRESS, TESTER = 0x33, 0xF1  # "any engine computer", and us
START = b"\x81"  # start communication: KWP2000 needs it before it answers anything
BYTE_GAP = 0.005  # between the bytes we send; the standard allows 5 to 20 ms
FIRST_BYTE = 0.3  # cars answer within 50 ms; the rest is for slow USB drivers
SILENCE = 0.1  # this long without a byte ends the answer
BUSY = 5.0  # how long a car may take after saying "still working on it"
SESSION = 4.5  # after 5 s of quiet the car hangs up, so wake it again


class KklError(Exception):
    """Something the user should be told."""


def wait_until(moment):
    """More exact than sleep alone: the wake-up pulse must be within 1 ms."""
    time.sleep(max(0, moment - time.monotonic() - 0.015))
    while time.monotonic() < moment:
        pass


def join(bodies):
    """Merge the messages one computer sent into the CAN layout the decoders expect, or None."""
    kind = bodies[0][0]
    if any(b[0] != kind for b in bodies):
        return None
    if kind in (0x43, 0x47, 0x4A):  # fault codes: CAN has a count byte here
        return bytearray([kind, 0]) + b"".join(b[1:] for b in bodies)
    if len(bodies) == 1:
        return bytearray(bodies[0])
    if kind != 0x49 or any(len(b) < 3 for b in bodies):
        return None
    bodies = sorted(bodies, key=lambda b: b[2])  # vehicle information is numbered from 1
    if [b[2] for b in bodies] != list(range(1, len(bodies) + 1)):
        return None
    return bytearray(bodies[0][:2]) + b"".join(b[3:] for b in bodies)


def group(messages):
    """One joined answer per computer, from (computer, body) pairs."""
    computers = {}
    for source, body in messages:
        computers.setdefault(source, []).append(body)
    joined = [join(bodies) for bodies in computers.values()]
    return [SimpleNamespace(data=data) for data in joined if data]


def from_elm(lines):
    """Same, from the lines an ELM327 shows for an older car.

    python-OBD gets pending and permanent codes wrong on these cars.
    """
    messages = []
    for line in lines:
        text = line.replace(" ", "")
        if text in ("", "NODATA"):
            continue
        try:
            raw = bytes.fromhex(text)
        except ValueError:
            return []
        if len(raw) < 5:
            return []
        messages.append((raw[2], raw[3:-1]))
    return group(messages)


def split(data, kwp):
    """[(computer, body)] from received bytes, or None if any of it is damaged."""
    messages = []
    while data:
        if kwp:
            if len(data) < 4 or not data[0] & 0xC0:
                return None
            start, size = 3, data[0] & 0x3F
            if not size:  # long messages have a separate length byte
                start, size = 4, data[3]
            end = start + size
        else:
            start = 3
            # No length byte: it ends at a good checksum followed by another header or nothing.
            end = next((i for i in range(4, len(data)) if data[:2] == b"\x48\x6B"
                        and sum(data[:i]) & 0xFF == data[i] and data[i + 1:i + 3] in (b"", b"\x48\x6B")), None)
        if end is None or end <= start or end >= len(data) or sum(data[:end]) & 0xFF != data[end]:
            return None
        messages.append((data[2], data[start:end]))
        data = data[end + 1:]
    return messages


class KLine:
    def __init__(self, port, allowed):
        """allowed: the only requests (hex, as bytes) that may be sent."""
        self._allowed = {bytes.fromhex(c.decode()) for c in allowed}
        self._supported = set()
        self._id = None
        try:
            self._port = serial.serial_for_url(port, baudrate=10400, timeout=0.02)
            self._port.dtr, self._port.rts = True, False  # powers most KKL cables
        except Exception as e:  # drivers raise all sorts here
            raise KklError(f"Could not open that connection: {e}") from e
        try:
            self._connect()
            for page in (0x00, 0x20, 0x40):
                answers = self._exchange(bytes([1, page]))
                bits = 0
                for data in answers or []:
                    if data.data[:2] == bytes([0x41, page]):
                        bits |= int.from_bytes(data.data[2:6].ljust(4, b"\0"), "big")
                self._supported |= {page + i for i in range(1, 33) if bits >> (32 - i) & 1}
                if page + 0x20 not in self._supported:
                    break
        except OSError as e:
            self.close()
            raise KklError("The cable was disconnected.") from e
        except KklError:
            self.close()
            raise

    # --- what car.py uses ---

    def query(self, cmd, force=True):
        try:
            if time.monotonic() - self._last > SESSION:
                self._connect()
            answers = self._exchange(bytes.fromhex(cmd.command.decode()))
        except (OSError, KklError):
            self.close()
            answers = []
        return SimpleNamespace(messages=answers)

    def status(self):
        return OBDStatus.CAR_CONNECTED if self._port else OBDStatus.NOT_CONNECTED

    def supports(self, cmd):
        return cmd.command[:2] == b"01" and cmd.pid in self._supported

    def protocol_id(self):
        return self._id

    def protocol_name(self):
        return {"3": "ISO 9141-2", "4": "ISO 14230-4 (KWP, slow start)",
                "5": "ISO 14230-4 (KWP, fast start)"}[self._id] + " over KKL"

    def close(self):
        port, self._port = self._port, None
        if port:
            port.close()

    # --- waking the car ---

    def _connect(self):
        logger.info("waking the car: fast start, then slow start")
        if not self._fast_start() and not self._slow_start():
            raise KklError("The cable works, but the car isn't answering. Is the ignition on? "
                           "Newer cars don't use KKL: try an ELM327 type.")

    def _fast_start(self):
        """KWP2000: 25 ms low, 25 ms high, then a start request."""
        for _ in range(5):
            time.sleep(0.3)  # the line must be quiet first
            begin = time.monotonic()
            self._port.break_condition = True
            wait_until(begin + 0.025)
            self._port.break_condition = False
            low = time.monotonic() - begin
            wait_until(begin + 0.050)
            if low < 0.026 and time.monotonic() - begin < 0.051:
                break  # otherwise the computer was busy and the pulse was off: do it again
        self._port.reset_input_buffer()
        self._id = "5"
        answers = self._exchange(START, tries=1)
        return any(a.data[0] == 0xC1 for a in answers)

    def _slow_start(self):
        """Send the address at 5 bits a second, then swap key bytes. ISO 9141-2 and some KWP."""
        time.sleep(0.3)
        begin = time.monotonic()
        bits = [0, *(ADDRESS >> i & 1 for i in range(8)), 1]
        for i, bit in enumerate(bits):
            self._port.break_condition = not bit
            wait_until(begin + 0.2 * (i + 1))
        self._port.reset_input_buffer()  # our own slow bits, seen as junk
        deadline = time.monotonic() + 0.5
        while self._port.read(1) != b"\x55":
            if time.monotonic() > deadline:
                logger.info("slow start: no answer")
                return False
        keys = self._read_exactly(2)
        logger.info("slow start: key bytes %s", keys.hex(" ") or "missing")
        if len(keys) < 2:
            return False
        time.sleep(0.03)
        self._port.write(bytes([keys[1] ^ 0xFF]))
        if self._read_exactly(2) != bytes([keys[1] ^ 0xFF, ADDRESS ^ 0xFF]):  # echo, then ready
            return False
        self._id = "3" if keys in (b"\x08\x08", b"\x94\x94") else "4"
        self._last = time.monotonic()
        time.sleep(0.06)
        return True

    # --- talking to it ---

    def _read_exactly(self, count):
        data, deadline = b"", time.monotonic() + FIRST_BYTE
        while len(data) < count and time.monotonic() < deadline:
            data += self._port.read(count - len(data))
        return data

    def _read_until_quiet(self, first):
        data, deadline = b"", time.monotonic() + first
        while time.monotonic() < deadline:
            more = self._port.read(self._port.in_waiting or 1)
            if more:
                data += more
                deadline = time.monotonic() + SILENCE
        return data

    def _exchange(self, request, tries=2):
        """The car's answers. [] if there were none, or they were damaged twice."""
        if request != START and request not in self._allowed:
            raise PermissionError(f"Blocked non-read command {request.hex()}")
        kwp = self._id != "3"
        header = bytes([0xC0 | len(request), ADDRESS, TESTER]) if kwp else b"\x68\x6A" + bytes([TESTER])
        message = header + request
        message += bytes([sum(message) & 0xFF])
        for _ in range(tries):
            logger.debug("write: %r", request.hex().upper().encode())
            self._port.reset_input_buffer()
            for byte in message:
                self._port.write(bytes([byte]))
                time.sleep(BYTE_GAP)
            # K-line is one wire, so we hear ourselves. If not, there's no K-line there.
            echo = self._read_exactly(len(message))
            if echo != message:
                self._last = time.monotonic()
                logger.debug("our own bytes didn't come back, so the next line is what did")
                logger.debug("read: %r", echo.hex(" ").upper().encode())
                if request == START:
                    raise KklError("No KKL cable answered there. Is it a KKL type, plugged into the car, "
                                   "with the ignition on?")
                continue
            data = self._read_until_quiet(FIRST_BYTE)
            logger.debug("read: %r", data.hex(" ").upper().encode())
            messages = split(data, kwp)
            while messages and messages[-1][1][:1] == b"\x7F" and messages[-1][1][2:3] == b"\x78":
                data = self._read_until_quiet(BUSY)
                logger.debug("read: %r", data.hex(" ").upper().encode())
                messages = split(data, kwp)
            self._last = time.monotonic()
            if messages is not None:
                return group(messages)
        return []
