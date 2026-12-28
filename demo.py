"""The built-in simulated car: a parked Dacia with its engine running and a few faults. All of it is made up.

Written for CarScanner from the public OBD-II message formats, so it can ship with the app.
It answers on a local network port, as an ELM327 adapter or as an older car on a KKL cable.
"""
import math
import re
import socket
import threading
import time

VIN = b"UU1TESTCAR0000001"
STORED, PENDING, PERMANENT = "0133 0301", "0420", "0301"  # P0133, P0301...

# Saved when P0301 was set.
FREEZE = {0x02: "0301", 0x04: "80", 0x05: "7B", 0x06: "88", 0x07: "78", 0x0B: "26", 0x0C: "1AF8", 0x0D: "32", 0x2F: "80"}

# Self-tests: monitor, then test, unit, value, minimum, maximum.
# The catalyst is just below its minimum and cylinder 1 has 42 misfires, to match the codes.
SELF_TESTS = {
    0x01: ["07 0B 0096 0000 00C8", "08 0B 0320 0258 03E8"], 0x02: ["07 0B 0082 0000 00C8", "08 0B 02E4 0258 03E8"],
    0x21: ["A9 86 0290 02D0 7FFF"], 0x31: ["81 17 05DC 0064 FFFF"],
    **{m: [f"0B 24 {average:04X} 0000 FFFF", f"0C 24 {now:04X} 0000 FFFF"]
       for m, average, now in ((0xA1, 0, 0), (0xA2, 5, 42), (0xA3, 0, 0), (0xA4, 0, 0), (0xA5, 0, 0))},
}

# Requests to one module: address asked, address that answers, {request: answer}.
MODULES = {
    "7E0": ("7E8", {"1902AF": "5902AF0301002F0133002F", "222001": "6220010DF2", "222002": "6220020D48", "222003": "6220030000", "222005": "6220050578"}),
    "740": ("760", {"1902AF": "5902AF403513" "2F40401228", "22012F": "62012F7E",
                    **{f"224B0{i}": f"624B0{i}0000" for i in range(5)}}),
    "752": ("772", {"1902AF": "7F1911", "17FF00": "570190014F"}),  # an older airbag module
    "743": ("763", {"1902AF": "5902AFC1008728"}),  # the dashboard lost contact with the engine computer once
    "745": ("765", {"1902AF": "5902AF"}),  # a body computer without faults
    "744": ("764", {"1902AF": "7F1911", "17FF00": "7F1722"}),  # climate that refuses
    "713": ("77D", {"221800": "6218000000", "221801": "6218010000"}),  # a Volkswagen's ABS
}

SETTINGS = re.compile(r"AT(E[01]|H1|L0|SP\w|TP\w|AT[012]|ST\w\w|FCSH\w{3}|FCSD\w+|FCSM[01])")


scene = "idle"  # what the battery test asked for: "off", "idle" or "load"
VOLTS = {"off": 12.2, "idle": 14.1, "load": 13.6}  # the battery is only partly charged


def sensors(seconds):
    """{sensor number: bytes} at this moment. Every half minute or so, someone presses the accelerator."""
    now = running(seconds)
    if scene == "off":  # nothing turns, burns or flows
        now |= {0x04: b"\0", 0x0B: b"\x64", 0x0C: b"\0\0", 0x10: b"\0\0", 0x23: b"\0\0", 0x43: b"\0\0",
                0x62: b"\x7D", 0x6D: b"\x03" + bytes(10)}
    return now


def running(seconds):
    def percent(value):
        return bytes([round(value * 2.55)])

    def word(value):
        return min(round(value), 0xFFFF).to_bytes(2, "big")

    press = max(0.0, math.sin(seconds / 5)) ** 8
    ripple = math.sin(seconds * 2.1)
    warm = 1 - math.exp(-seconds / 120)
    trim = bytes([round(128 + 4 * math.sin(seconds * 0.9))])
    mix = word(32768 * (1 + 0.02 * ripple))  # lambda
    target = 600 + 1200 * press  # fuel rail, in steps of 10 kPa: 60 bar when idling, 180 when pressed
    rail = word(target * 0.97 + 5 * ripple)
    return {
        0x01: bytes.fromhex("8207A101"),  # warning light on, two codes, catalyst test not finished
        0x03: b"\x02\x00",
        0x04: percent(22 + 30 * press + ripple), 0x05: bytes([round(40 + 82 + 8 * warm)]),
        0x06: trim, 0x07: b"\x87", 0x0B: bytes([round(36 + 30 * press + ripple)]),
        0x0C: word(4 * (830 + 1900 * press + 12 * ripple)), 0x0D: b"\x00",
        0x0E: bytes([round(2 * (64 + 10 + 14 * press + ripple))]), 0x0F: bytes([round(40 + 24 + 3 * warm)]),
        0x10: word(100 * (2.8 + 16 * press + 0.1 * ripple)), 0x11: percent(14 + 22 * press),
        0x13: b"\x03", 0x15: bytes([round(200 * (0.62 + 0.05 * ripple)), 0xFF]), 0x1C: b"\x06",
        0x1F: word(300 + seconds), 0x21: word(38), 0x23: rail,
        0x24: mix + word(8192 * 2.6), 0x2C: percent(5 * press), 0x2D: b"\x80", 0x2E: percent(8),
        0x2F: percent(62), 0x30: b"\x09", 0x31: word(214), 0x32: b"\x00\x00", 0x33: b"\x64",
        0x34: mix + word(256 * (128 + 0.1 * ripple)), 0x3C: word(10 * (40 + 420 + 60 * warm)),
        0x3E: word(10 * (40 + 390 + 50 * warm)), 0x42: word(1000 * (VOLTS[scene] + 0.05 * ripple)),
        0x43: word(2.55 * (20 + 40 * press)), 0x44: b"\x80\x00", 0x45: percent(4 + 22 * press),
        0x47: percent(15 + 22 * press), 0x4C: percent(4 + 22 * press), 0x4D: word(47), 0x4E: word(265),
        0x51: b"\x01", 0x61: b"\xA5", 0x62: b"\x9B", 0x63: b"\x00\xFA",
        0x6D: b"\x03" + word(target) + rail + bytes(6),  # one fuel rail, no temperature
        0x70: bytes.fromhex("0312C012800000000000"),  # one turbo
        0x78: bytes.fromhex("010F3C000000000000"),  # one probe in the exhaust
        0xA6: bytes.fromhex("0012D687"),
    }


def listed(numbers, page):
    """Which of the 32 numbers after page exist, as four bytes. The last one means: ask the next page too."""
    bits = sum(1 << (32 - i) for i in range(1, 32) if page + i in numbers)
    return (bits | any(n >= page + 32 for n in numbers)).to_bytes(4, "big")


def engine(request, seconds, older=False):
    """The engine computer's answers to a standard request, as bytes. An older car has no CAN."""
    mode, rest = request[0], request[1:]
    head = bytes([mode + 0x40]) + rest
    if mode in (0x03, 0x07, 0x0A) and not rest:
        codes = bytes.fromhex({0x03: STORED, 0x07: PENDING, 0x0A: PERMANENT}[mode])
        return [head + codes.ljust(6, b"\0") if older else head + bytes([len(codes) // 2]) + codes]
    if mode == 0x09 and rest == b"\x02":
        if not older:
            return [head + b"\x01" + VIN]
        text = VIN.rjust(20, b"\0")
        return [head + bytes([i + 1]) + text[4 * i:4 * i + 4] for i in range(5)]
    if mode == 0x01 and len(rest) == 1:
        found = {n: data for n, data in sensors(seconds).items() if not (older and n > 0x80)}
    elif mode == 0x02 and len(rest) == 2 and rest[1] == 0:
        found = {n: bytes.fromhex(data) for n, data in FREEZE.items()}
    elif mode == 0x06 and len(rest) == 1 and not older:
        found = {m: bytes([m]).join(bytes.fromhex(t) for t in tests) for m, tests in SELF_TESTS.items()}
    else:
        return []
    if rest[0] in found:
        return [head + found[rest[0]]]
    if rest[0] % 32 == 0 and (rest[0] == 0 or max(found) >= rest[0]):
        return [head + listed(found, rest[0])]
    return []


def frames(sender, answer):
    """One answer as the CAN lines an ELM327 shows."""
    if len(answer) < 8:
        parts = [bytes([len(answer)]) + answer]
    else:
        parts = [bytes([0x10 | len(answer) >> 8, len(answer) & 0xFF]) + answer[:6]]
        parts += [bytes([0x20 | (i // 7 + 1) & 0x0F]) + answer[6 + i:13 + i] for i in range(0, len(answer) - 6, 7)]
    return [f"{sender} {part.ljust(8, b'\0').hex(' ').upper()}" for part in parts]


class Adapter:
    """Just enough of an ELM327 for CarScanner."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.echo, self.target, self.only = True, "7DF", None

    def answer(self, command, seconds):
        """Lines to show for one command."""
        if command == "ATZ":
            self.reset()
            return ["ELM327 v1.5"]
        if command == "ATRV":
            return [f"{VOLTS[scene]}V"]
        if command == "ATDPN":
            return ["A6"]
        if found := re.fullmatch(r"ATSH(\w{3})", command):
            self.target = found[1]
        elif found := re.fullmatch(r"ATCRA(\w{3})?|ATAR", command):
            self.only = found[1]
        elif not SETTINGS.fullmatch(command):
            return self.ask(command, seconds) if re.fullmatch(r"(?:[0-9A-F]{2})+", command) else ["?"]
        elif command.startswith("ATE"):
            self.echo = command == "ATE1"
        return ["OK"]

    def ask(self, command, seconds):
        sender, known = MODULES.get("7E0" if self.target == "7DF" else self.target, (None, {}))
        answers = [bytes.fromhex(known[command])] if command in known else []
        if not answers and sender == "7E8":
            answers = engine(bytes.fromhex(command), seconds)
        if not answers and sender and command[:2] in ("21", "22"):
            answers = [bytes.fromhex(f"7F{command[:2]}31")]  # refused: no such reading
        if self.only not in (None, sender):
            answers = []
        return [line for answer in answers for line in frames(sender, answer)] or ["NO DATA"]


def serve_adapter(link, start):
    adapter, waiting = Adapter(), b""
    while data := link.recv(256):
        *commands, waiting = (waiting + data).split(b"\r")
        for raw in commands:
            command = re.sub(r"[^!-~]", "", raw.decode("ascii", "replace")).upper()
            shown = raw + b"\r" if adapter.echo else b""
            lines = adapter.answer(command, time.monotonic() - start) if command else []
            link.sendall(shown + "".join(line + "\r" for line in lines).encode() + b"\r>")


def serve_kkl(link, start):
    """One wire, so everything the tester sends comes back to it before the answer."""
    waiting = b""
    while data := link.recv(256):
        link.sendall(data)
        waiting += data
        while waiting and (waiting[0] & 0xC0 != 0xC0 or waiting[1:2] not in (b"", b"\x33")):
            waiting = waiting[1:]  # not the start of a message to us
        size = (waiting[0] & 0x3F) + 3 if waiting else 0
        if len(waiting) <= size:
            continue
        message, waiting = waiting[:size + 1], waiting[size + 1:]
        request = message[3:-1]
        if not request or sum(message[:-1]) & 0xFF != message[-1]:
            continue
        if request == b"\x81":
            answers = [b"\xC1\xEF\x8F"]
        else:
            answers = engine(request, time.monotonic() - start, older=True) or [bytes([0x7F, request[0], 0x12])]
        time.sleep(0.03)
        for answer in answers:
            reply = bytes([0x80 | len(answer), 0xF1, 0x10]) + answer
            link.sendall(reply + bytes([sum(reply) & 0xFF]))


def start(use_kkl=False):
    """Start the simulated car and return its address. It ends when its one visitor disconnects."""
    server = socket.create_server(("127.0.0.1", 0))
    server.settimeout(10)  # nobody came

    def run():
        try:
            with server:
                link, _ = server.accept()
            with link:
                (serve_kkl if use_kkl else serve_adapter)(link, time.monotonic())
        except OSError:  # they left
            pass

    threading.Thread(target=run, daemon=True).start()
    return f"socket://127.0.0.1:{server.getsockname()[1]}"
