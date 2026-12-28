"""Read-only link to a car through an ELM327-type adapter or a KKL cable."""
import re
import time
from contextlib import contextmanager

import obd
from obd import ECU, OBDCommand, OBDStatus
from obd.OBDResponse import StatusTest
from obd.decoders import drop, dtc as decode_dtcs
from obd.protocols.protocol import Message

import brand_live
import kkl
import meanings
import renault
import selftest

C = obd.commands
LIVE = [
    ("Engine speed", C.RPM, "rpm", 0, 8000),
    ("Vehicle speed", C.SPEED, "km/h", 0, 240),
    ("Coolant", C.COOLANT_TEMP, "°C", -40, 130),
    ("Intake air", C.INTAKE_TEMP, "°C", -40, 100),
    ("Engine load", C.ENGINE_LOAD, "%", 0, 100),
    ("Throttle", C.THROTTLE_POS, "%", 0, 100),
    ("Short fuel trim", C.SHORT_FUEL_TRIM_1, "%", -30, 30),
    ("Long fuel trim", C.LONG_FUEL_TRIM_1, "%", -30, 30),
]

MORE = [
    ("Fuel level", C.FUEL_LEVEL, "%"),
    ("Control module voltage", C.CONTROL_MODULE_VOLTAGE, "V"),
    ("Oil temperature", C.OIL_TEMP, "°C"),
    ("Outside air", C.AMBIANT_AIR_TEMP, "°C"),
    ("Air flow", C.MAF, "g/s"),
    ("Intake pressure", C.INTAKE_PRESSURE, "kPa"),
    ("Barometric pressure", C.BAROMETRIC_PRESSURE, "kPa"),
    ("Fuel pressure", C.FUEL_PRESSURE, "kPa"),
    ("Fuel rail pressure", C.FUEL_RAIL_PRESSURE_DIRECT, "bar"),
    ("Fuel rate", C.FUEL_RATE, "L/h"),
    ("Timing advance", C.TIMING_ADVANCE, "°"),
    ("Short fuel trim, bank 2", C.SHORT_FUEL_TRIM_2, "%"),
    ("Long fuel trim, bank 2", C.LONG_FUEL_TRIM_2, "%"),
    ("O2 sensor, bank 1 sensor 1", C.O2_B1S1, "V"),
    ("O2 sensor, bank 1 sensor 2", C.O2_B1S2, "V"),
    ("Catalyst temperature, bank 1", C.CATALYST_TEMP_B1S1, "°C"),
    ("Commanded EGR", C.COMMANDED_EGR, "%"),
    ("Accelerator pedal", C.ACCELERATOR_POS_D, "%"),
    ("Engine run time", C.RUN_TIME, "s"),
    ("Distance with warning light on", C.DISTANCE_W_MIL, "km"),
    ("Distance since codes cleared", C.DISTANCE_SINCE_DTC_CLEAR, "km"),
    ("Warm-ups since codes cleared", C.WARMUPS_SINCE_DTC_CLEAR, ""),
]
SENSORS = [row[:3] for row in LIVE] + MORE
# Standard sensors python-OBD doesn't decode, or that CarScanner didn't show before.
EXTRA = [row for row in brand_live.STANDARD if int(row["ask"][2:], 16) not in {c[1].pid for c in SENSORS}]


EXTRA_SIGNALS = {s["name"]: s for row in EXTRA for s in row["signals"]} | {
    name: {"name": name, "unit": "bars"} for name in brand_live.GAPS}


def plain_command(request):
    return OBDCommand(request, request, request.encode(), 0, drop, ECU.ALL, False)


PAGES = [plain_command(f"01{page:02X}") for page in range(0, 0xE0, 0x20)]  # which sensors exist?

READINESS_NAMES = {
    "MISFIRE_MONITORING": "Misfire",
    "FUEL_SYSTEM_MONITORING": "Fuel system",
    "COMPONENT_MONITORING": "Components",
    "CATALYST_MONITORING": "Catalyst",
    "HEATED_CATALYST_MONITORING": "Heated catalyst",
    "EVAPORATIVE_SYSTEM_MONITORING": "Evaporative system",
    "SECONDARY_AIR_SYSTEM_MONITORING": "Secondary air",
    None: "A/C or petrol particulate filter",  # python-OBD leaves this one unnamed
    "OXYGEN_SENSOR_MONITORING": "Oxygen sensors",
    "OXYGEN_SENSOR_HEATER_MONITORING": "Oxygen sensor heaters",
    "EGR_VVT_SYSTEM_MONITORING": "EGR / VVT",
    "NMHC_CATALYST_MONITORING": "NMHC catalyst",
    "NOX_SCR_AFTERTREATMENT_MONITORING": "NOx / SCR",
    "BOOST_PRESSURE_MONITORING": "Boost pressure",
    "EXHAUST_GAS_SENSOR_MONITORING": "Exhaust gas sensor",
    "PM_FILTER_MONITORING": "Particulate filter",
}


def freeze_command(pid):
    """Freeze frame 0 request. python-OBD's own version leaves out the frame number."""
    return OBDCommand(f"FREEZE_{pid:02X}", "Freeze frame", b"02%02X00" % pid, 0, drop, ECU.ALL, False)


# python-OBD has no command for permanent codes (mode 0A).
PERMANENT = OBDCommand("PERMANENT", "Permanent codes", b"0A", 0, drop, ECU.ALL, False)
MONITORS = [
    # Second boost entry: python-OBD calls it bank 1 as well.
    (c.desc.replace("Bank 1", "Bank 2") if c.command == b"0686" else c.desc,
     c, OBDCommand(c.name, c.desc, c.command, 0, drop, ECU.ALL, False))
    for c in C.modes[6] if c and c not in C.pid_getters()
]

# The only requests that may reach the car. All of them are reads.
ALLOWED = frozenset(
    c.command
    for c in [*C.pid_getters(), *(row[1] for row in SENSORS),
              *(freeze_command(p) for p in (0x00, 0x02, 0x20, 0x40)),
              *(freeze_command(row[1].pid) for row in SENSORS),
              C.STATUS, C.GET_DTC, C.GET_CURRENT_DTC, C.VIN, PERMANENT,
              *(ask for _, _, ask in MONITORS), *PAGES]
) | {row["ask"].encode() for row in EXTRA}
MODULE_READS = frozenset(renault.READS) | brand_live.READS  # ELM327 only
ADAPTER_COMMANDS = renault.ADAPTER_COMMANDS | brand_live.ADAPTER_COMMANDS | {b"ATRV"}  # ATRV: voltage at the plug
MIN_GAP = 0.05  # seconds between requests; raise it if a car or adapter struggles
MAX_FAILURES = 5  # unanswered requests in a row before we give up


class CarError(Exception):
    """Something the user should be told."""


class Car:
    def __init__(self, port, use_kkl=False):
        self._failures = 0
        self._last = 0.0
        if use_kkl:
            try:
                self._obd = kkl.KLine(port, ALLOWED)
            except kkl.KklError as e:
                raise CarError(str(e)) from e
        else:
            self._connect_elm(port)
        self.protocol = self._obd.protocol_name()
        self.live = [row for row in LIVE if self._obd.supports(row[1])]
        self.more = [row for row in MORE if self._obd.supports(row[1])]
        self.extra = self._find_extra()

    def _find_extra(self):
        """[(command, readings)] for the extra standard sensors this car has."""
        present = set()
        for start, page in enumerate(PAGES):
            for answer in self._ask(page, optional=True):
                listed = int.from_bytes(answer.data[2:6].ljust(4, b"\0"), "big")
                present |= {start * 0x20 + i for i in range(1, 33) if listed >> (32 - i) & 1}
            if (start + 1) * 0x20 not in present:
                break
        found = []
        for row in EXTRA:
            if int(row["ask"][2:], 16) in present:
                command = plain_command(row["ask"])
                answers = self._ask(command, optional=True)
                # Some answers start with bits that say which of their readings are real.
                real = [s for s in row["signals"] if answers and (
                    "flag" not in s or brand_live.bits(answers[0].data[2:], s["flag"], 1))]
                names = [s["name"] for s in real]
                for gap, (actual, target) in brand_live.GAPS.items():
                    if actual in names and target in names:
                        real.insert(names.index(actual) + 1, EXTRA_SIGNALS[gap])
                        names.insert(names.index(actual) + 1, gap)
                if real:
                    found.append((command, real))
        return found

    def read_extra(self, command, signals):
        """{reading: number, word or None}"""
        answers = self._ask(command, optional=True)
        values = {s["name"]: brand_live.decode(s, answers[0].data[2:]) if answers and "len" in s else None
                  for s in signals}
        for gap in values.keys() & brand_live.GAPS.keys():
            actual, target = (values[name] for name in brand_live.GAPS[gap])
            if None not in (actual, target):
                values[gap] = actual - target
        return values

    def _connect_elm(self, port):
        # fast=False: the speed-up tricks confuse many cheap adapters
        self._obd = obd.OBD(port, fast=False, timeout=2)
        status = self._obd.status()
        if status != OBDStatus.CAR_CONNECTED:
            self.close()
            raise CarError({
                OBDStatus.NOT_CONNECTED: "No adapter answered there. Is it plugged in, and is it an ELM327 type?",
                OBDStatus.ELM_CONNECTED: "Adapter found, but it isn't getting power from the car's OBD port.",
                OBDStatus.OBD_CONNECTED: "Adapter found, but the car isn't answering. Is the ignition on?",
            }.get(status, f"Could not connect ({status})."))
        self._guard()

    def _guard(self):
        """Block anything not listed above at the last step before the adapter."""
        # Private, but it is the one place every request passes through (obd is pinned).
        send = self._obd.interface._ELM327__send

        def guarded(raw, *args, **kwargs):
            if raw not in ALLOWED | MODULE_READS | ADAPTER_COMMANDS:
                raise PermissionError(f"Blocked non-read command {raw!r}")
            time.sleep(max(0, self._last + MIN_GAP - time.monotonic()))
            try:
                return send(raw, *args, **kwargs)
            finally:
                self._last = time.monotonic()

        self._obd.interface._ELM327__send = self._send = guarded

    def _ask(self, cmd, optional=False):
        """Messages that really answer cmd, or [] if the car didn't answer.

        python-OBD turns "NO DATA" into an empty result, so check the reply itself:
        a positive answer starts with mode + 0x40, then repeats the rest of the request.
        optional: the car may well ignore this one, so silence isn't a sign of trouble.
        """
        if (cmd.command in (b"07", b"0A") and self._obd.protocol_id() in ("1", "2", "3", "4", "5")
                and not isinstance(self._obd, kkl.KLine)):
            messages = kkl.from_elm(self._send(cmd.command))  # python-OBD misreads these
        else:
            messages = self._obd.query(cmd, force=True).messages
        if self._obd.status() == OBDStatus.NOT_CONNECTED:
            raise CarError("The adapter was disconnected.")
        request = bytes.fromhex(cmd.command.decode())
        expected = bytes([request[0] + 0x40]) + request[1:]
        answers = [m for m in messages if bytes(m.data).startswith(expected)]
        refused = any(m.data and m.data[0] == 0x7F for m in messages)
        if answers or refused:
            self._failures = 0
        elif not optional:
            self._failures += 1
        if self._failures >= MAX_FAILURES:
            raise CarError("The car stopped answering, so I stopped asking.")
        return answers

    def _codes(self, cmd, optional=False):
        answers = self._ask(cmd, optional)
        return self._named(answers) if answers else None

    @staticmethod
    def _named(answers):
        return [(code, meanings.title(code)) for code in dict.fromkeys(c for c, _ in decode_dtcs(answers))]

    def stored_codes(self):
        """[(code, description)], or None if the car didn't answer. None is not "no faults"."""
        return self._codes(C.GET_DTC)

    def pending_codes(self):
        return self._codes(C.GET_CURRENT_DTC)

    def permanent_codes(self):
        """As stored_codes. None is common: many cars don't have these."""
        return self._codes(PERMANENT, optional=True)

    def self_tests(self):
        """[(monitor, test, value, limits, result)], or None if the car offers none."""
        supported = [(name, ask) for name, listed, ask in MONITORS if self._obd.supports(listed)]
        if self._obd.protocol_id() not in ("6", "7", "8", "9") or not supported:
            return None
        rows, silent = [], 0
        for name, ask in supported:
            answers = self._ask(ask, optional=True)
            silent = 0 if answers else silent + 1
            if not answers:
                rows.append((name, "—", "—", "—", "NOT READ: no answer"))
            for answer in answers:
                tests = selftest.decode(answer.data)
                rows += [(name, *test) for test in tests] if tests else [
                    (name, "—", "—", "—", "NOT READ: damaged answer")]
            if silent == 3:
                rows.append(("Remaining tests", "—", "—", "—", "NOT READ: the car stopped answering"))
                break
        return rows

    def status(self):
        """(warning light on?, [(self-test, finished?)]), or (None, None) if not reported."""
        answers = self._ask(C.STATUS) if self._obd.supports(C.STATUS) else []
        if not answers:
            return None, None
        status = C.STATUS.decode(answers[:1])
        diesel = status.ignition_type == "compression"
        tests = [t for t in vars(status).values() if isinstance(t, StatusTest)
                 and t.available and not (diesel and t.name is None)]
        return status.MIL, [(READINESS_NAMES.get(t.name, t.name), t.complete) for t in tests]

    def engine(self):
        """Fuel and engine type in words, or None if the car doesn't say."""
        for command, signals in self.extra:
            if command.command == b"0151":
                fuel = self.read_extra(command, signals)[signals[0]["name"]]
                if fuel:
                    fuel = fuel.replace("Gasoline/petrol", "Petrol").replace("gasoline/petrol", "petrol").replace("gasoline", "petrol")
                    return f"{fuel} engine" if fuel in ("Petrol", "Diesel") else fuel
        answers = self._ask(C.STATUS, optional=True) if self._obd.supports(C.STATUS) else []
        if not answers:
            return None
        # Only says which kind of self-tests the engine has. LPG and gas engines count as petrol here.
        diesel = C.STATUS.decode(answers[:1]).ignition_type == "compression"
        return "Diesel engine" if diesel else "Petrol or gas engine"

    def freeze_frame(self):
        """Readings saved when a fault was set: {"code": (code, text), "values": [...]}.

        {} means none is saved. None means the car didn't provide it.
        """
        answers = self._ask(freeze_command(0x02), optional=True)
        if not answers or len(answers[0].data) < 5:
            return None
        # Not single_dtc: it reports "nothing saved" as a fault called P0000.
        codes = self._named([self._as_live(answers[0])])
        if not codes:
            return {}
        saved = set()
        for page in (0x00, 0x20, 0x40):
            answers = self._ask(freeze_command(page), optional=True)
            if not answers:
                break
            bits = int.from_bytes(answers[0].data[3:7].ljust(4, b"\0"), "big")
            saved |= {page + i for i in range(1, 33) if bits >> (32 - i) & 1}
            if page + 0x20 not in saved:
                break
        values = []
        for name, cmd, unit in SENSORS:
            if cmd.pid in saved:
                answers = self._ask(freeze_command(cmd.pid), optional=True)
                if answers and len(answers[0].data) > cmd.bytes:  # one longer: frame number
                    values.append((name, self._number(cmd, self._as_live(answers[0])), unit))
        return {"code": codes[0], "values": values}

    @staticmethod
    def _as_live(answer):
        """Drop the frame number, so the normal decoders read the right bytes."""
        message = Message([])
        message.data = answer.data[:2] + answer.data[3:]
        return message

    @staticmethod
    def _number(cmd, message):
        value = cmd.decode([message])
        if value is None:
            return None
        return float(value.magnitude) / (100 if cmd is C.FUEL_RAIL_PRESSURE_DIRECT else 1)  # kPa to bar

    def vin(self):
        # Not response.value: python-OBD strips 0, 1 and 2 from the ends of the VIN.
        for message in self._ask(C.VIN):
            text = bytes(message.data[2:]).decode("ascii", "ignore")
            found = re.search(r"[A-HJ-NPR-Z0-9]{17}", text)
            if found:
                return found[0]
        return None

    def read(self, cmd):
        """One live value as a number, or None."""
        answers = self._ask(cmd)
        return self._number(cmd, answers[0]) if answers else None

    def engine_speed(self):
        return self.read(C.RPM) if self._obd.supports(C.RPM) else None

    def voltage(self):
        """(volts or None, who measured it)"""
        if self._obd.supports(C.CONTROL_MODULE_VOLTAGE):
            return self.read(C.CONTROL_MODULE_VOLTAGE), "engine computer"
        if isinstance(self._obd, kkl.KLine):  # just a wire: it can't measure
            return None, "engine computer"
        found = re.search(r"(\d+\.\d+)\s*V?", " ".join(self._send(b"ATRV")))
        return float(found[1]) if found else None, "adapter, which can be a few tenths of a volt off"

    def renault_modules(self):
        """Gives (module, codes, note) for each module in turn. codes is None if they weren't read."""
        problem = None
        for name, request_id, reply_id in renault.MODULES:
            problem = problem or self._module_problem()  # every time: a scan takes long enough to drive off
            if problem:
                yield name, None, f"{problem} {renault.NOT_CLEAR}"
                continue
            with self._restoring():
                if all(self._adapter(c) for c in renault.setup(request_id, reply_id)):
                    codes, note = renault.read_module(self._send, reply_id, time.sleep)
                else:
                    codes, note = None, f"This adapter can't reach the module. {renault.NOT_CLEAR}"
                if self._obd.status() == OBDStatus.NOT_CONNECTED:
                    raise CarError("The adapter was disconnected.")
            yield name, codes, note

    def _module_problem(self, moving_ok=False):
        """Why the modules must not be asked right now, or None."""
        if self._obd.protocol_id() != "6":
            return "This car's network type isn't supported for these modules."
        if moving_ok:
            return None
        speed = self.read(C.SPEED)
        if speed is None:
            return "Could not confirm the car is standing still, so I didn't ask."
        return "The car is moving. Stop and park first." if speed > 0 else None

    @contextmanager
    def _restoring(self):
        """Aim the adapter back at the engine afterwards, whatever happens."""
        try:
            yield
        finally:
            if self._obd.status() != OBDStatus.NOT_CONNECTED:
                restored = [self._adapter(c) for c in renault.RESTORE]
                if not all(restored) or not any(self._adapter(c) for c in renault.RESTORE_FILTER):
                    raise CarError("The adapter didn't return to normal. Unplug it, then reconnect.")

    def watch(self, watch, seconds=1.5):
        """One turn of live data from one module: (problem or None, [(row, values)])."""
        problem = self._module_problem(moving_ok=watch.tx == brand_live.ENGINE)
        if problem:
            return problem, []
        with self._restoring():
            if not all(self._adapter(c) for c in renault.setup(watch.tx, watch.rx, quick=True)):
                return "This adapter can't reach the module.", []
            results = watch.step(self._send, seconds)
            if self._obd.status() == OBDStatus.NOT_CONNECTED:
                raise CarError("The adapter was disconnected.")
        return None, results

    def _adapter(self, command):
        return "OK" in self._send(command.encode())

    def close(self):
        self._obd.close()
