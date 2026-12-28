"""Read-only live data: extra standard sensors, and modules by car make (11-bit CAN, 500 kbit/s).

Works offline.

Data: adapted from the OBDb (https://github.com/OBDb), by OBDb contributors, CC BY-SA 4.0.
"""
import gzip
import json
import time
from collections import deque
from functools import lru_cache
from pathlib import Path

from renault import assemble, setup

CREDIT = "Reading definitions adapted from the OBDb (github.com/OBDb), by OBDb contributors, CC BY-SA 4.0."
ENGINE = "7E0"
# The same address can be a different module on another make. Named after the readings they give.
RENAULT = {
    "740": "ABS", "743": "Dashboard", "744": "Climate", "745": "Body and tyres", "748": "4WD",
    "74D": "12V battery", "79B": "Traction battery", "7E4": "Electric drive",
}
VOLKSWAGEN = {
    "70B": "Tyres", "70E": "Body", "70F": "All-wheel drive", "710": "Gateway", "712": "Steering",
    "713": "ABS", "714": "Dashboard", "715": "Airbag", "71D": "Rear axle drive", "744": "Charger",
    "746": "Climate", "74F": "Front camera", "752": "Parking brake", "767": "Telematics",
    "7E5": "Traction battery", "7E6": "Electric motor",
}
HYUNDAI = {
    "730": "Driver assistance", "740": "4WD", "744": "Charger", "770": "Doors and lights", "7A0": "Body",
    "7B3": "Climate", "7C6": "Dashboard", "7D1": "ABS", "7D4": "Steering", "7D6": "Tyres",
    "7E2": "Hybrid or EV control", "7E3": "Electric motor", "7E4": "Traction battery", "7E5": "Charger",
    "7E7": "ABS",
}
PEUGEOT = {
    "6A2": "Electric drive", "6A6": "Hybrid control", "6A8": "Engine", "6A9": "Gearbox",
    "6B4": "Traction battery", "6B5": "Steering", "74D": "Gear selector", "752": "Body", "7B0": "ABS",
}
MODULES = {
    "Renault": RENAULT, "Dacia": RENAULT,
    "Volkswagen": VOLKSWAGEN, "Audi": VOLKSWAGEN, "Seat": VOLKSWAGEN, "Skoda": VOLKSWAGEN,
    "Hyundai": HYUNDAI, "Kia": HYUNDAI,
    "Peugeot": PEUGEOT, "Citroën": PEUGEOT, "Opel": PEUGEOT,
    "Toyota": {
        "700": "Engine", "701": "Gearbox", "720": "Tyres", "745": "Charging", "747": "Traction battery",
        "7A2": "Engine", "7B0": "ABS", "7B1": "ABS", "7B3": "Steering", "7C0": "Dashboard",
        "7C4": "Climate", "7D2": "Hybrid control", "7E2": "Hybrid control", "7E3": "Traction battery",
    },
    "Ford": {
        "703": "4WD", "720": "Dashboard", "726": "Body", "730": "Steering", "760": "ABS",
        "7E2": "Charger", "7E4": "Traction battery", "7E6": "Hybrid control",
    },
    "Nissan": {
        "740": "ABS", "743": "Dashboard", "744": "Climate", "758": "Tyres", "797": "EV control",
        "79B": "Traction battery",
    },
}
UNITS = {
    "volts": "V", "millivolts": "mV", "amps": "A", "milliamps": "mA", "percent": "%", "celsius": "°C",
    "rpm": "rpm", "kilometers": "km", "miles": "mi", "meters": "m", "millimeters": "mm",
    "kilometersPerHour": "km/h", "newtonMeters": "Nm", "bars": "bar", "kilopascal": "kPa",
    "degrees": "°", "seconds": "s", "milliseconds": "ms", "minutes": "min", "hours": "h",
    "ohms": "Ω", "liters": "L", "watts": "W", "kilowatts": "kW", "kilowattHours": "kWh",
    "gravity": "g", "gramsPerSecond": "g/s", "hertz": "Hz", "psi": "psi", "ampereHours": "Ah",
    "fahrenheit": "°F", "metersPerSecondSquared": "m/s²", "kiloohms": "kΩ", "milliohms": "mΩ",
    "megaohms": "MΩ", "centimeters": "cm", "litersPerHour": "L/h", "gramsPerLiter": "g/L",
    "milesPerHour": "mph", "gallons": "gal", "metersPerSecond": "m/s", "kilogramsPerHour": "kg/h",
    "radians": "rad", "kilowattHoursPer100Miles": "kWh/100 mi", "milligramsPerStroke": "mg/stroke",
}
WORDS = {"offon": ("Off", "On"), "noyes": ("No", "Yes"), "onoff": ("On", "Off"), "yesno": ("Yes", "No")}


# OBDb's names on the left. Sensor 6D gives both pressures at the same moment, so they can be compared.
PLAIN = {
    "Fuel pressure relative to manifold vacuum": "Fuel rail pressure (relative to manifold vacuum)",
    **{old.format(x): new.format(x) for x in "AB" for old, new in (
        ("Commanded Fuel Rail Pressure {}", "Fuel rail pressure {}, target"),
        ("Fuel Rail Pressure {}", "Fuel rail pressure {}, actual"),
        ("Fuel Rail Temperature {}", "Fuel rail temperature {}"))},
}
GAPS = {f"Fuel rail pressure {x}, actual minus target": (
    f"Fuel rail pressure {x}, actual", f"Fuel rail pressure {x}, target") for x in "AB"}


def _in_bar(signal):
    """Mechanics read rail pressure in bar. OBDb mostly has it in kPa."""
    signal["name"] = PLAIN.get(signal["name"], signal["name"])
    if signal.get("unit") == "kilopascal" and "rail" in signal["name"].lower():
        signal["div"] = signal.get("div", 1) * 100
        signal |= {"unit": "bars"} | {k: signal[k] / 100 for k in ("add", "min", "max", "nullmin", "nullmax") if k in signal}


@lru_cache(maxsize=1)
def _data():
    data = json.loads(gzip.decompress(Path(__file__).with_name("brand_live.json.gz").read_bytes()))
    for row in data["standard"] + data["rows"]:
        for signal in row["signals"]:
            _in_bar(signal)
    return data


def makes():
    return sorted(_data()["makes"])


def models(make):
    return sorted(_data()["makes"].get(make, ()))


def requests(make, model):
    return [_data()["rows"][i] for i in _data()["makes"][make][model]]


def modules(make, model):
    """{module name: address} for the modules this model has readings for, engine first."""
    names = {ENGINE: "Engine", "7E1": "Gearbox", **MODULES[make]}
    found = {}
    present = {row["tx"] for row in requests(make, model)}
    for tx in sorted(present, key=lambda tx: (tx not in names, "Engine" not in names.get(tx, ""), tx)):
        name = names.get(tx, "Module")
        found[f"{name} ({tx})" if name in found or tx not in names else name] = tx
    return found


STANDARD = _data()["standard"]
_ROWS = _data()["rows"]
# Services 21 and 22 only: "read data". Neither changes anything.
READS = frozenset(row["ask"].encode() for row in _ROWS)
ADAPTER_COMMANDS = frozenset(
    c.encode() for tx, rx in {(row["tx"], row["rx"]) for row in _ROWS} for c in setup(tx, rx, quick=True))


def bits(data, start, length):
    return int.from_bytes(data, "big") >> max(0, len(data) * 8 - start - length) & ((1 << length) - 1)


def decode(signal, data):
    """The value as a number or a word, or None if it is missing or makes no sense."""
    start, length = signal.get("bix", 0), signal["len"]
    if start + length > len(data) * 8:
        return None
    if signal.get("blsb") and length > 8:
        first, count = start // 8, (length + 7) // 8
        data = data[:first] + data[first:first + count][::-1] + data[first + count:]
    raw = bits(data, start, length)
    if "map" in signal:
        found = signal["map"].get(str(raw))
        return found.get("description") or found["value"] if isinstance(found, dict) else found
    if signal.get("sign") and raw >> (length - 1):
        raw -= 1 << length
    value = raw * signal.get("mul", 1) / signal.get("div", 1) + signal.get("add", 0)
    low, high = signal.get("min", 0), signal["max"]
    margin = abs(signal.get("mul", 1) / signal.get("div", 1))  # limits are often rounded
    if (high > low and not low - margin <= value <= high + margin
            or value <= signal.get("nullmin", float("-inf")) or value >= signal.get("nullmax", float("inf"))):
        return None
    unit = signal.get("unit")
    return WORDS[unit][int(value)] if unit in WORDS and value in (0, 1) else value


def text(signal, value):
    if value is None:
        return "—"
    if isinstance(value, str):
        return value
    unit = signal.get("unit", "")
    return f"{f'{value:.2f}'.rstrip('0').rstrip('.')} {UNITS.get(unit, '')}".strip()


def trust(row, signal):
    """How far OBDb's volunteers have got with this reading."""
    if signal.get("disputed"):
        return "Doubtful: models disagree on scale"
    years = row.get("years", {})
    limits = [f"{word} {years[key]}" for key, word in (("from", "from"), ("to", "up to")) if key in years]
    limits += [", ".join(map(str, years["years"]))] if years.get("years") else []
    return ("Tested by OBDb" if row["tested"] else "Not tested") + (
        f", cars {' or '.join(limits)}" if limits else "")


class Watch:
    """Finds which readings one module gives, then keeps those up to date."""

    def __init__(self, make, model, tx):
        self.todo = deque(row for row in requests(make, model) if row["tx"] == tx)
        self.tx, self.rx, self.total = tx, self.todo[0]["rx"], len(self.todo)
        self.found, self.retried = deque(), set()
        self.answered = False  # has the module said anything at all?
        self.silent = 0

    def step(self, send, seconds):
        """Ask for as many readings as fit in the time. Returns [(row, [value, ...])]."""
        end, results = time.monotonic() + seconds, []
        for _ in range(len(self.todo) or len(self.found)):
            if time.monotonic() >= end:
                break
            searching = bool(self.todo)
            row = (self.todo or self.found).popleft()
            request = bytes.fromhex(row["ask"])
            expected = bytes([request[0] + 0x40]) + request[1:]
            messages, _ = assemble(send(row["ask"].encode()), self.rx)
            answer = next((m for m in messages if m.startswith(expected)), None)
            refused = any(m[:2] == bytes([0x7F, request[0]]) and m[2:3] != b"\x78" for m in messages)
            if answer or refused:
                self.answered, self.silent = True, 0
            if answer:
                data = answer[len(expected):]
                self.found.append(row)
                results.append((row, [decode(s, data) for s in row["signals"]]))
            elif not searching:  # it worked before, so keep trying, but don't show the old value
                self.found.append(row)
                results.append((row, [None] * len(row["signals"])))
            elif not refused:
                self.silent += 1
                if id(row) not in self.retried:
                    self.retried.add(id(row))
                    self.todo.append(row)
                if self.silent >= 5 and not self.answered:
                    self.todo.clear()
                    break
        return results

    def status(self):
        if self.todo:
            return (f"Looking for readings: {self.total - len(self.todo)} of {self.total} tried, "
                    f"{len(self.found)} work so far.")
        if self.found:
            return f"{len(self.found)} of {self.total} requests work on this car. Updating."
        if self.answered:
            return "The module answered, but gave none of these readings. Is the model right?"
        return "No answer from this module. The car may not have it, or may not allow this."
