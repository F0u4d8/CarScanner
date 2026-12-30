"""What the app asked and the car answered since the last Connect, to find out why a car or adapter fails.

Kept in memory only. text() hides the VIN, so the log can be shared.
"""
import ast
import logging
import platform
import re
from collections import deque

import obd  # must load first: it sets its own log level and terminal output

logger = obd.logger  # python-OBD already reports every byte here; the KKL code uses "obd.kkl"
HEAD, TAIL = 2000, 6000  # entries kept: connecting, and what happened last


class _Memory(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.clear()

    def clear(self):
        self.title, self.count, self.head, self.tail = "", 0, [], deque(maxlen=TAIL)

    def emit(self, record):
        entry = record.created, record.getMessage()
        (self.head if len(self.head) < HEAD else self.tail).append(entry)
        self.count += 1


_memory = _Memory()
for _handler in logger.handlers:
    _handler.setLevel(logging.WARNING)  # the terminal stays as quiet as before
logger.addHandler(_memory)
logger.setLevel(logging.DEBUG)


def start(title):
    with _memory.lock:
        _memory.clear()
        _memory.title = title


def note(text):
    logger.info("%s", text)


def _hide(line, vin, asked_vin):
    """A line from the car, cut short if it could hold any of the VIN."""
    compact = re.sub(r"[^0-9A-F]", "", line.upper())
    pieces = {vin[i:i + 3].encode().hex().upper() for i in range(len(vin) - 2)}
    # Every byte of a VIN has a digit in hex, so "NO DATA" and other adapter words stay readable.
    if (asked_vin and re.search(r"\d", line)) or "4902" in compact or any(p in compact for p in pieces):
        return f"{compact[:5]}… (hidden: may contain the VIN, {len(line)} characters)"
    return line


def text(vin=None):
    vin = vin or ""
    with _memory.lock:
        title, head, tail = _memory.title, list(_memory.head), list(_memory.tail)
        lost = _memory.count - len(head) - len(tail)
    lines = ["CarScanner connection log", title, f"{platform.platform()}, Python {platform.python_version()}",
             "The VIN is hidden. Times are seconds since the first line.", ""]
    first = head[0][0] if head else 0
    asked_vin = False
    for number, (when, message) in enumerate(head + tail):
        if number == len(head) and lost:
            lines.append(f"… {lost} lines left out …")
            asked_vin = True  # the question may be among them
        kind, _, rest = message.partition(": ")
        if kind in ("write", "read") and rest.startswith(("b'", 'b"')):
            data = ast.literal_eval(rest).decode("latin-1")
            if kind == "write":
                asked_vin = data.strip().upper().startswith("0902")
                message = f"> {data.strip()}"
            else:
                answer = [_hide(line.strip(), vin, asked_vin) for line in re.split(r"[\r\n>]", data) if line.strip("\0 ")]
                message = "< " + ("\n           ".join(answer) or "(nothing)")
        elif kind == "Sending command":
            continue  # the "write" that follows says the same
        else:
            # The library's warnings can show decoded answers; the raw ones are in the log anyway.
            message = message.partition("bytearray(")[0]
            message = message.replace(vin, "(VIN)") if vin else message
        lines.append(f"{when - first:8.2f} {message}")
    return "\n".join(lines) + "\n"
