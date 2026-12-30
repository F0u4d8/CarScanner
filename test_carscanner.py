"""Run: python -m unittest -v   (uses the simulator, no car needed)"""
import csv
import os
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import obd
import serial
from obd import OBDStatus

import app
import battery
import brand_live
import demo
import connection_log
import injectors
import graph
import kkl
import look
import meanings
import renault
import selftest
import simulator
import vin
from car import ALLOWED, EXTRA, EXTRA_SIGNALS, LIVE, MAX_FAILURES, MORE, SENSORS, Car, CarError, plain_command


def fake_car(*replies):
    """A Car whose adapter returns these message payloads (hex) to every request."""
    car = Car.__new__(Car)
    car._failures = 0
    messages = [types.SimpleNamespace(data=bytearray.fromhex(r)) for r in replies]
    car._obd = types.SimpleNamespace(
        query=lambda cmd, force: types.SimpleNamespace(messages=messages, value=None),
        status=lambda: OBDStatus.CAR_CONNECTED, supports=lambda cmd: True,
        protocol_id=lambda: "6")
    return car


class Decoding(unittest.TestCase):
    def test_no_answer_is_not_no_faults(self):
        self.assertIsNone(fake_car("").stored_codes())      # NO DATA
        self.assertIsNone(fake_car("7F0322").stored_codes())  # car refused
        self.assertEqual(fake_car("4300").stored_codes(), [])  # really no faults
        self.assertIn("did not answer", app.codes_text(None)[0])

    def test_codes_from_two_computers(self):
        codes = fake_car("43010133", "43010700", "").stored_codes()
        self.assertEqual([c for c, _ in codes], ["P0133", "P0700"])

    def test_vin_keeps_its_first_and_last_digits(self):
        vin = "1HGCM82633A004012"
        self.assertEqual(fake_car("490201" + vin.encode().hex()).vin(), vin)

    def test_gives_up_when_car_goes_silent(self):
        car = fake_car("")
        with self.assertRaises(CarError):
            for _ in range(MAX_FAILURES):
                car.stored_codes()

    def test_only_reads_are_allowed(self):
        for raw in ALLOWED:
            self.assertIn(raw[:2], {b"01", b"02", b"03", b"06", b"07", b"09", b"0A", b"17", b"19"}, raw)

    def test_engine_type(self):
        fuel = next(r for r in EXTRA if r["ask"] == "0151")
        for replies, asked, expected in (
                (["415101"], True, "Petrol engine"), (["415104"], True, "Diesel engine"),
                (["415111"], True, "Hybrid vehicle using petrol engine for propulsion"),
                (["415100", "4101814F4240"], True, "Diesel engine"),  # fuel "not available", so ask the self-tests
                (["4101814F4240"], False, "Diesel engine"), (["410100071110"], False, "Petrol or gas engine"),
                ([""], False, None)):
            car = fake_car(*replies)
            car.extra = [(plain_command("0151"), fuel["signals"])] if asked else []
            self.assertEqual(car.engine(), expected, replies)

    def test_every_sensor_value(self):
        """Expected values worked out by hand from the SAE J1979 formulas."""
        expected = {
            "0104": ("80", 50.2), "0105": ("7B", 83), "0106": ("88", 6.25), "0107": ("78", -6.25),
            "0108": ("88", 6.25), "0109": ("78", -6.25), "010A": ("64", 300), "010B": ("26", 38),
            "010C": ("1AF8", 1726), "010D": ("32", 50), "010E": ("94", 10), "010F": ("44", 28),
            "0110": ("181F", 61.75), "0111": ("33", 20), "0114": ("5AFF", 0.45), "0115": ("5AFF", 0.45),
            "011F": ("0075", 117), "0121": ("0032", 50), "0123": ("1A0E", 667), "012C": ("80", 50.2),
            "012F": ("80", 50.2), "0130": ("05", 5), "0131": ("0032", 50), "0133": ("61", 97),
            "013C": ("1194", 410), "0142": ("394B", 14.667), "0146": ("43", 27), "0149": ("33", 20),
            "015C": ("82", 90), "015E": ("0064", 5),
        }
        self.assertEqual(set(expected), {row[1].command.decode() for row in SENSORS})
        for name, cmd, _ in SENSORS:
            data, value = expected[cmd.command.decode()]
            reply = "41" + cmd.command.decode()[2:] + data
            self.assertAlmostEqual(fake_car(reply).read(cmd), value, 1, name)
            self.assertIsNone(fake_car("").read(cmd), name)
            self.assertIsNone(fake_car("41FF" + data).read(cmd), name)  # answer to something else

    def test_readiness(self):
        self.assertEqual(fake_car("").status(), (None, None))
        light, tests = fake_car("4101000711" + "10").status()  # petrol
        self.assertFalse(light)
        self.assertEqual(dict(tests), {
            "Misfire": True, "Fuel system": True, "Components": True, "Catalyst": True,
            "A/C or petrol particulate filter": False})
        light, tests = fake_car("4101814F42" + "40").status()  # diesel
        self.assertTrue(light)
        self.assertEqual(dict(tests), {
            "Misfire": True, "Fuel system": True, "Components": False,
            "NOx / SCR": True, "Particulate filter": False})

    def test_no_freeze_frame(self):
        self.assertIsNone(fake_car("").freeze_frame())
        self.assertIsNone(fake_car("7F0212").freeze_frame())
        self.assertEqual(fake_car("4202000000").freeze_frame(), {})

    def test_permanent_codes(self):
        self.assertIsNone(fake_car("").permanent_codes())
        self.assertIsNone(fake_car("7F0A11").permanent_codes())
        self.assertEqual(fake_car("4A00").permanent_codes(), [])
        self.assertEqual(fake_car("4A010301").permanent_codes()[0][0], "P0301")

    def test_optional_silence_does_not_disconnect(self):
        car = fake_car("")
        for _ in range(MAX_FAILURES * 2):
            car.permanent_codes()

    def test_self_test_results(self):
        def one(hex_):
            return selftest.decode(bytes.fromhex("46" + hex_))[0]
        # 0x290 = 656 and 0x2D0 = 720, times 0.000305
        self.assertEqual(one("21A986029002D07FFF"), ("Maker's test A9", "0.2001", "0.2196 to any", "OUTSIDE LIMITS"))
        self.assertEqual(one("A20C24002A0000FFFF")[1:], ("42", "none", "No limit set"))
        self.assertEqual(one("01070B012C00000190")[1:], ("0.3 V", "any to 0.4 V", "Within limits"))
        self.assertEqual(one("01070B0190012C0190")[3], "Within limits")   # exactly on the limit
        self.assertEqual(one("01070B0191012C0190")[3], "OUTSIDE LIMITS")
        self.assertEqual(one("01818BFFF6FFEC0000")[1:], ("-0.01 V", "-0.02 V to 0 V", "Within limits"))  # negative
        self.assertEqual(one("01070B000000000000")[3], "Not run yet")
        self.assertIn("unit 7E unknown", one("01077E000500000009")[1])      # never dropped
        for damaged in ("", "01", "01070B012C0000", "01070B012C0000019002070B012C00000190"):
            self.assertIsNone(selftest.decode(bytes.fromhex("46" + damaged)), damaged)

    def test_silent_self_tests_are_reported(self):
        car = fake_car("")
        car._obd.protocol_id = lambda: "6"
        rows = car.self_tests()
        self.assertEqual(len(rows), 4)  # three tries, then it stops
        self.assertTrue(all("NOT READ" in row[-1] for row in rows))


class Meanings(unittest.TestCase):
    def test_known_codes(self):
        self.assertEqual(meanings.title("P0301"), "Cylinder 1 Misfire Detected")
        self.assertEqual(meanings.lookup("C0035-13"), meanings.lookup("C0035"))
        text = meanings.details("P0301")
        self.assertIn("Common causes, likeliest first: Ignition coil", text)
        self.assertIn("What you may notice: Check engine light", text)

    def test_every_entry_can_be_shown(self):
        self.assertGreater(len(meanings._codes()), 9500)
        for code in meanings._codes():
            self.assertRegex(code, r"^[PCBU][0-3][0-9A-F]{3}$")
            self.assertFalse(meanings.MAKER.match(code), code)
            self.assertTrue(meanings.title(code).strip())
            self.assertNotIn("None", meanings.details(code).split(":")[0])

    def test_unknown_codes_are_not_guessed(self):
        for code in ("P1234", "P3000", "B1001", "C1234-13", "U2100"):
            self.assertEqual(meanings.title(code), "Maker-specific code, no public meaning")
        self.assertEqual(meanings.title("B3000"), "No description available")

    def test_older_modules_only_say_possibly(self):
        message = bytes.fromhex("57 02 40 35 4F 90 01 4F")
        self.assertEqual([row[2] for row in renault.decode(message)], [
            "Possibly: " + meanings.title("C0035"), "Maker-specific code, no public meaning"])
        self.assertIn("possibly", meanings.details("C0035", certain=False))


    def test_risky_repairs_are_left_to_professionals(self):
        for code in ("C0035", "B0001", "P0A1F"):
            if meanings.lookup(code):
                self.assertIn("professional", meanings.details(code))
                self.assertNotIn("easy", meanings.details(code).split("\n")[-1])
        self.assertIn("Repair: usually", meanings.details("P0301"))
        self.assertIn("Related codes: P0", meanings.details("P0301"))


class ExtraSensors(unittest.TestCase):
    def signal(self, ask, name):
        return next(s for r in EXTRA if r["ask"] == ask for s in r["signals"] if s["name"] == name)

    def test_values(self):
        """Expected values worked out by hand from the SAE J1979 formulas."""
        for ask, name, data, expected in (
                ("0162", "Actual engine torque", "9B", 30), ("0163", "Engine reference torque", "00FA", 250),
                ("0144", "Commanded equivalence ratio", "8000", 1), ("015D", "Fuel injection timing", "6900", 0),
                ("01A6", "Odometer", "0012D687", 123456.7),
                ("0170", "Boost pressure sensor A", "0312C0128000000000", 148),
                ("0178", "Exhaust gas temperature bank 1, sensor 1", "010F3C000000000000", 350)):
            self.assertAlmostEqual(brand_live.decode(self.signal(ask, name), bytes.fromhex(data)), expected, 1, name)

    def test_rail_pressure_is_in_bar(self):
        for ask, name, data, expected in (
                ("0122", "Fuel rail pressure (relative to manifold vacuum)", "1000", 3.2),
                ("0159", "Fuel rail pressure (absolute)", "0BB8", 300),
                ("016D", "Fuel rail pressure A, target", "030BB80AF0" + "00" * 6, 300),
                ("016D", "Fuel rail pressure A, actual", "030BB80AF0" + "00" * 6, 280)):
            signal = self.signal(ask, name)
            value = brand_live.decode(signal, bytes.fromhex(data))
            self.assertAlmostEqual(value, expected, 1, name)
            self.assertTrue(brand_live.text(signal, value).endswith(" bar"))
        for row in brand_live.STANDARD + brand_live._ROWS:
            for s in row["signals"]:
                self.assertFalse("rail" in s["name"].lower() and s.get("unit") == "kilopascal", s["name"])

    def test_only_rail_pressure_is_read_every_time(self):
        rows = [r for r in MORE if app.is_rail_pressure(r)] + [
            r["ask"] for r in EXTRA if app.is_rail_pressure((None, r["signals"]))]
        self.assertEqual([r if isinstance(r, str) else r[0] for r in rows],
                         ["Fuel rail pressure", "0122", "0159", "016D", "01AB"])

    def test_rail_gap_needs_both_pressures(self):
        gap = "Fuel rail pressure A, actual minus target"
        row = next(r for r in EXTRA if r["ask"] == "016D")
        for data, expected in (("030BB80AF0", -20), ("030AF00BB8", 20), ("030BB8", None), ("", None)):
            car = fake_car("416D" + data if data else "")
            values = car.read_extra(plain_command("016D"), row["signals"][:2] + [EXTRA_SIGNALS[gap]])
            self.assertEqual(values[gap] if expected is None else round(values[gap], 3), expected, data)

    def test_formulas_fit_their_own_limits(self):
        """Catches typing mistakes in the data, such as the one fixed in build_brands.py."""
        for row in EXTRA:
            for s in row["signals"]:
                if "map" in s or s["len"] < 8 or row["ask"] in ("0132", "0154", "01A5", "01D7"):  # checked by hand
                    continue
                step, bits = s.get("mul", 1) / s.get("div", 1), s["len"] - bool(s.get("sign"))
                top = ((1 << bits) - 1) * step + s.get("add", 0)
                self.assertAlmostEqual(top, s["max"], delta=max(2 * step, 0.02 * (s["max"] - s.get("min", 0))),
                                       msg=(row["ask"], s["name"]))


class Battery(unittest.TestCase):
    def test_limits(self):
        for step, volts, expected in (
                ("off", 12.6, "Good"), ("off", 12.4, "Good"), ("off", 12.2, "Check"), ("off", 11.8, "TOO LOW"),
                ("off", 13.4, "Check"), ("idle", 14.2, "Good"), ("idle", 13.0, "Check"), ("idle", 12.3, "TOO LOW"),
                ("idle", 15.4, "TOO HIGH"), ("load", 13.0, "Good"), ("load", 12.7, "Check"), ("load", 12.1, "TOO LOW"),
                ("load", 15.4, "TOO HIGH"), ("off", 24.8, "Not judged"), ("idle", 28.1, "Not judged"), ("off", 0.0, "Not judged")):
            self.assertEqual(battery.judge(step, volts)[0], expected, (step, volts))

    def measure(self, step, speed, volts):
        ticks = iter(range(100))
        fake = types.SimpleNamespace(engine_speed=lambda: speed, voltage=lambda: (volts, "test"))
        with mock.patch.object(battery.time, "monotonic", lambda: next(ticks)), mock.patch.object(battery.time, "sleep"):
            return battery.measure(fake, step)

    def test_engine_must_be_as_asked(self):
        self.assertIn("is running", self.measure("off", 800, 12.6)["problem"])
        for step in ("idle", "load"):
            self.assertIn("isn't running", self.measure(step, 0, 14.0)["problem"])
        self.assertEqual(self.measure("idle", 800, 14.0)["result"], "Good")
        self.assertIn("check for yourself", self.measure("idle", None, 14.0)["meaning"])

    def test_no_voltage_is_never_good(self):
        self.assertIn("does not mean the battery is fine", self.measure("off", 0, None)["problem"])

    def test_adapter_voltage_when_the_car_gives_none(self):
        car = fake_car()
        car._obd.supports = lambda cmd: False
        for lines, expected in ((["12.3V"], 12.3), (["12.3"], 12.3), (["?"], None), ([], None)):
            car._send = lambda raw: lines
            self.assertEqual(car.voltage()[0], expected)


class Injectors(unittest.TestCase):
    def check(self, *stored, counts=(0, 0, 0, 0), **more):
        info = {"stored": [(c, "") for c in stored], "pending": [], "permanent": None}
        tests = [(f"Misfire Cylinder {n} Data", "Misfire counts for last/current driving cycles", str(c), "none", "No limit set")
                 for n, c in enumerate(counts, 1)]
        return {row[0]: row[1] for row in injectors.check(info, tests, **more)}

    def test_code_numbers(self):
        for cylinder, circuit, balance in ((1, {"P0201", "P0261", "P0262"}, "P0263"), (4, {"P0204", "P0270", "P0271"}, "P0272"),
                                           (12, {"P0212", "P0294", "P0295"}, "P0296")):
            self.assertEqual((injectors.circuit_codes(cylinder), injectors.balance_code(cylinder)), (circuit, balance))
            for code in circuit | {balance}:
                self.assertIn(f"Cylinder {cylinder} ", meanings.title(code))
        for code in injectors.SHARED:
            self.assertIsNotNone(meanings.lookup(code), code)

    def test_results(self):
        quiet = {f"Cylinder {n}": "Nothing found" for n in range(1, 5)}
        self.assertEqual(self.check(), quiet)
        self.assertEqual(self.check("P0203", "P0303"), quiet | {"Cylinder 3": "Electrical fault"})
        self.assertEqual(self.check("P0266"), quiet | {"Cylinder 2": "Uneven fuel or power"})
        self.assertEqual(self.check(counts=(0, 3, 0, 42)), quiet | {"Cylinder 2": "A few misfires", "Cylinder 4": "Misfiring"})
        self.assertEqual(self.check("P0087")["All cylinders"], "Check")
        self.assertEqual(self.check(modules=[("Engine, maker's codes", [("P0204-13", "", "")], "")])["Cylinder 4"], "Electrical fault")

    def test_silence_is_never_good_news(self):
        info = {"stored": None, "pending": None, "permanent": None}
        self.assertEqual([row[1] for row in injectors.check(info)], ["Not known"])
        self.assertEqual(self.check("P0301", counts=()), {"Cylinder 1": "Misfiring"})
        rows = [("Misfire Cylinder 1 Data", "—", "—", "—", "NOT READ: no answer")]
        self.assertEqual([row[1] for row in injectors.check(info | {"stored": []}, rows)], ["Not known"])
        self.assertIsNone(look.mark(("Cylinder 1", "Nothing found", "")))

    def test_advice_fits_the_engine(self):
        self.assertIn("leak-off", injectors.advice("Misfiring", "Diesel engine"))
        self.assertNotIn("leak-off", injectors.advice("Misfiring", "Petrol engine"))
        self.assertIn("On diesel", injectors.advice("Misfiring", None))

    def test_readings_by_make(self):
        info = {"stored": [], "pending": [], "permanent": []}
        tests = [("Misfire Cylinder 1 Data", "Misfire counts for last/current driving cycles", "0", "none", "")]
        rows = injectors.check(info, tests, readings=[("Injection quantity deviation, cylinder 1", "1.2"), ("Fuel, cylinder 12", "9")])
        self.assertIn("deviation, cylinder 1: 1.2", rows[0][2])
        self.assertNotIn("cylinder 12", rows[0][2])


class ConnectionLog(unittest.TestCase):
    VIN = "UU1TESTCAR0000001"

    def setUp(self):
        connection_log.start("a test")

    def say(self, *lines):
        for kind, data in lines:
            connection_log.logger.debug(f"{kind}: %r", data)

    def assertHidden(self, text):
        compact = "".join(text.split()).upper()
        self.assertNotIn(self.VIN, text)
        for i in range(len(self.VIN) - 2):
            self.assertNotIn(self.VIN[i:i + 3].encode().hex().upper(), compact)

    def test_other_answers_stay(self):
        self.say(("write", b"03\r"), ("read", b"7E8 04 43 01 03 01\r\r>"), ("write", b"0902\r"), ("read", b"NO DATA\r\r>"))
        text = connection_log.text()
        for part in ("> 03\n", "< 7E8 04 43 01 03 01\n", "> 0902\n", "< NO DATA\n"):
            self.assertIn(part, text)

    def test_vin_is_hidden_before_it_is_known(self):
        h = self.VIN.encode().hex(" ").upper().split()
        can = f"7E8 10 14 49 02 01 {' '.join(h[:3])}\r7E8 21 {' '.join(h[3:10])}\r7E8 22 {' '.join(h[10:])}\r\r>"
        old = "\r".join(f"48 6B 10 49 02 0{n} {' '.join((['00'] * 3 + h)[4 * n - 4:4 * n])} AA" for n in range(1, 6))
        for answer in (can, can.replace(" ", ""), old, can.replace("7E8 22", "7E8 22 <DATA ERROR ")):
            self.say(("write", b"0902\r"), ("read", answer.encode()))
        connection_log.logger.debug("Padded message: %r", bytearray(b"I\\x02\\x01" + self.VIN.encode()))
        self.assertHidden(connection_log.text())
        self.assertIn("may contain the VIN", connection_log.text())

    def test_a_late_vin_is_hidden_once_known(self):
        h = self.VIN.encode().hex(" ").upper().split()
        self.say(("write", b"010C\r"), ("read", f"7E8 21 {' '.join(h[3:10])}\r7E8 04 41 0C 1A F8\r>".encode()))
        connection_log.note(f"found {self.VIN}")
        self.assertHidden(connection_log.text(self.VIN))
        self.assertIn("7E8 04 41 0C 1A F8", connection_log.text(self.VIN))

    def test_long_logs_keep_the_start_and_the_end(self):
        connection_log.note("the start")
        for _ in range(connection_log.HEAD + connection_log.TAIL + 5):
            connection_log.note("middle")
        self.say(("write", b"0902\r"), ("read", b"7E8 21 55 55 31\r>"))
        connection_log.note("the end")
        text = connection_log.text()
        for part in ("the start", "lines left out", "the end"):
            self.assertIn(part, text)
        self.assertNotIn("55 55 31", text)


class Vins(unittest.TestCase):
    def test_describe(self):
        self.assertIn("Dacia, Romania", vin.describe("UU1TESTCAR0000001"))
        self.assertIn("Germany, model year possibly 2006", vin.describe("WVWZZZ1KZ6W000001"))
        for unreadable in (None, "", "x"):
            self.assertEqual(vin.describe(unreadable), "")

    def test_matches(self):
        for number, make in (("UU1TESTCAR0000001", "Renault"), ("WVWZZZ1KZ6W000001", "Volkswagen"),
                             ("TMBJJ7NE0G0000001", "Skoda"), ("KMHD35LE0EU123456", "Hyundai"),
                             ("VF7LCYHZPFS123456", "Citroën")):
            self.assertTrue(vin.matches(number, make), make)
            self.assertFalse(vin.matches(number, "Ford"))
        for make in brand_live.makes():
            self.assertFalse(vin.matches(None, make))
            self.assertFalse(vin.matches("x", make))


class Graphs(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "drive.csv")
            path.write_text(text, encoding="utf-8")
            return graph.load(path)

    def test_own_recording(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "drive.csv")
            recording = app.Recording(path, ["Coolant", "Fuel system 1 status"], simulated=True)
            now = datetime(2026, 1, 2, 23, 59, 59)
            for i, value in enumerate((83.0, None, 85.0)):
                recording.add(now + timedelta(seconds=i), {"Coolant": value, "Fuel system 1 status": "Closed loop"})
            recording.close()
            simulated, series = graph.load(path)
        self.assertTrue(simulated)
        self.assertEqual(series, {"Coolant (°C)": [(0, 83), (2, 85)]})  # gaps stay gaps, words are left out

    def test_other_recordings(self):
        simulated, series = self.load("Time,Speed [km/h],\n23:59:59.500,1,\n00:00:00.500,2,\nbroken\n")
        self.assertFalse(simulated)
        self.assertEqual(series, {"Speed (km/h)": [(0, 1), (1, 2)]})

    def test_real_drive(self):
        path = next(Path(__file__).with_name("samples").glob("*.csv"))
        simulated, series = graph.load(path)
        self.assertFalse(simulated)
        self.assertEqual(len(series), 10)
        self.assertIn("Engine Coolant Temperature (°C)", series)
        self.assertGreater(max(v for _, v in series["Vehicle Speed Sensor (km/h)"]), 50)

    def test_not_a_recording(self):
        for text in ("", "a,b\n1,2\n", "Time,Speed\n", "Time,Speed\n10:00:00,fast\n10:00:01,slow\n"):
            with self.assertRaises(ValueError):
                self.load(text)

    def test_thinning_keeps_peaks(self):
        points = [(i, 0) for i in range(10000)]
        points[4321] = (4321, 9)
        thinned = graph.thin(points, 100)
        self.assertLess(len(thinned), 500)
        self.assertIn((4321, 9), thinned)


class Window(unittest.TestCase):
    def test_dots_never_say_fine_without_an_answer(self):
        for row, expected in (
                (("Stored", "P0301", "Misfire"), look.RED), (("Pending", "P0420", "Catalyst"), look.AMBER),
                (("Stored", "—", "None"), look.GREEN), (("Stored", "—", app.codes_text(None)[0]), None),
                (("Permanent", "—", app.NO_PERMANENT), None), (("ABS", "—", "No codes", ""), look.GREEN),
                (("ABS", "—", "NOT READ", "No answer."), look.AMBER), (("Catalyst", "NOT finished"), look.AMBER),
                (("Catalyst", "Test", "1", "2", "OUTSIDE LIMITS"), look.RED), (("Airbag", "B1001", "Listed (status 4F)", ""), look.AMBER),
                (("EGR", "—", "—", "—", "NOT READ: no answer"), look.AMBER), (("Coolant", "83 °C"), None)):
            self.assertEqual(look.mark(row), expected, row)

    def run_until(self, window, done):
        deadline = time.monotonic() + 40
        while not done():
            self.assertLess(time.monotonic(), deadline)
            window.update()
            time.sleep(0.01)

    def test_simulated_car_then_a_missing_adapter(self):
        window = app.App()
        self.addCleanup(window.quit_app)
        self.assertTrue(window.welcome.winfo_manager())
        window.try_simulator()
        self.run_until(window, lambda: window.tests is not None)
        self.assertFalse(window.welcome.winfo_manager())
        self.assertTrue(window.cluster.simulated and window.cluster.light)
        self.assertEqual(window.menu[window.codes]["text"], "Engine fault codes (3)")
        self.assertEqual(window.menu[window.test_results]["text"], "Self-test results (1)")
        self.run_until(window, lambda: window.cluster.values.get("Engine speed"))
        self.assertEqual(window.menu[window.injector_table]["text"], "Injectors (1)")
        self.assertEqual(window.injector_table.selection(), ("Cylinder 1",))
        self.assertIn("42 misfires", window.injector_advice["text"])
        self.assertEqual(str(window.log_button["state"]), "normal")
        log = connection_log.text()  # as if the VIN had not been read
        self.assertIn("> 0902", log)
        self.assertIn("not real results", log)
        for text in (log, connection_log.text(window.info["vin"])):
            ConnectionLog.assertHidden(ConnectionLog(), text)
        window.read_modules()
        self.assertIn("20 left", window.modules_button["text"])
        self.run_until(window, lambda: str(window.modules_button["state"]) == "normal")
        self.assertEqual(window.menu[window.module_codes]["text"], "Other modules (6)")
        for step, volts, result in (("off", 12.2, "Check"), ("idle", 14.1, "Good"), ("load", 13.6, "Good")):
            window.battery_table.selection_set(step)
            window.measure_battery()
            self.run_until(window, lambda: step in window.battery)
            self.assertAlmostEqual(window.battery[step]["volts"], volts, delta=0.1)
            self.assertEqual(window.battery[step]["result"], result)
        self.assertIn("Engine off: 12.2 V, Check", app.report_text(window.info, {}, volts=window.battery))
        for number in range(len(window.menu)):
            window.page.set(number)
            window.show_page()
            window.update()  # a long table once made this never return
        window.toggle()
        self.run_until(window, lambda: not window.worker)
        self.assertEqual(set(window.cluster.values.values()), {None})  # no old reading left looking live
        self.assertFalse(window.welcome.winfo_manager())  # the codes stay readable

        window.try_simulator()  # the same car again: starting an engine can cut the connection
        self.run_until(window, lambda: window.info is not None)
        self.assertEqual(set(window.battery), {"off", "idle", "load"})
        window.battery_vin = "ANOTHER CAR"
        window.toggle()
        self.run_until(window, lambda: not window.worker)
        window.try_simulator()
        self.run_until(window, lambda: window.info is not None)
        self.assertEqual(window.battery, {})
        window.toggle()
        self.run_until(window, lambda: not window.worker)

        window.port.set("/dev/cu.nothing")
        window.toggle()
        self.run_until(window, lambda: not window.worker)
        self.assertIn("No adapter answered", window.problem["text"])
        self.assertTrue(window.welcome_log_button.winfo_manager())
        self.assertIn("Closed: No adapter answered", connection_log.text())
        self.assertTrue(window.welcome.winfo_manager())
        self.assertFalse(window.cluster.simulated or window.codes.get_children())


class Ports(unittest.TestCase):
    def test_built_in_mac_ports_are_hidden(self):
        found = [types.SimpleNamespace(device=d) for d in (*app.MAC_PORTS, "/dev/cu.usbserial-110")]
        with mock.patch.object(app.list_ports, "comports", return_value=found):
            self.assertEqual(app.adapter_ports(), ["/dev/cu.usbserial-110"])


class Recordings(unittest.TestCase):
    def test_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "drive.csv")
            recording = app.Recording(path, ["Coolant", "Fuel level"], simulated=True)
            now = datetime(2026, 1, 2, 3, 4, 5, 60000)
            recording.add(now, {"Coolant": 83.0, "Fuel level": 50.196})
            recording.add(now + timedelta(seconds=1.5), {"Coolant": None})
            # readable before it's closed, so a crash doesn't lose it
            rows = list(csv.reader(path.open(encoding="utf-8-sig", newline="")))
            recording.close()
        self.assertEqual(rows, [
            ["Source", "Time", "Seconds", "Coolant (°C)", "Fuel level (%)"],
            ["SIMULATED", "2026-01-02 03:04:05.060", "0.0", "83.0", "50.196"],
            ["SIMULATED", "2026-01-02 03:04:06.560", "1.5", "", ""]])


class RenaultModules(unittest.TestCase):
    def read(self, *replies):
        """Read a module that gives these replies in turn."""
        replies = iter(replies)
        return renault.read_module(lambda request: next(replies), "760", wait=lambda s: None)

    def test_newer_module(self):
        codes, _ = self.read(["760 10 0B 59 02 AF 40 35 13", "760 21 2F 40 40 12 28 00 00"])
        self.assertEqual([c[:2] for c in codes], [
            ("C0035-13", "Present now"), ("C0040-12", "Stored, not present now")])
        self.assertIn("open circuit", codes[0][2])

    def test_older_module(self):
        codes, _ = self.read(["760 03 7F 19 11"], ["760 05 57 01 90 01 4F"])
        self.assertEqual(codes[0][:2], ("B1001", "Listed (status 4F)"))

    def test_no_codes(self):
        self.assertEqual(self.read(["760 03 59 02 AF"])[0], [])
        self.assertEqual(self.read(["760 03 7F 19 11"], ["760 02 57 00"])[0], [])

    def test_module_asks_for_time(self):
        self.assertEqual(self.read(["760 03 7F 19 78"], ["760 03 59 02 AF"])[0], [])
        self.assertEqual(self.read(["760 03 7F 19 78", "760 03 59 02 AF"])[0], [])

    def test_failures_are_never_no_codes(self):
        first = "760 10 0B 59 02 AF 40 35 13"
        for replies in (
            [["NO DATA"], ["NO DATA"]],
            [[], []],
            [["760 03 7F 19 11"], ["760 03 7F 17 22"]],     # refused both
            [["760 03 7F 19 78"]] * 6,                       # busy forever
            [["CAN ERROR"]],
            [[first]],                                       # second frame lost
            [[first, "760 22 2F 40 40 12 28 00 00"]],        # wrong order
            [["760 05 59 02 AF 40 35"]],                     # half a code
            [["760 03 7F 19 11"], ["760 03 57 02 90"]],      # count doesn't match
            [["7E8 03 59 02 AF"]],                           # someone else's answer
        ):
            codes, note = self.read(*replies)
            self.assertIsNone(codes, replies)
            self.assertIn(renault.NOT_CLEAR, note)

    def test_long_reply(self):
        body = bytes([0x59, 2, 0xAF]) + bytes([0x40, 0x35, 0x13, 0x08]) * 40
        frames = [bytes([0x10 | len(body) >> 8, len(body) & 0xFF]) + body[:6]]
        for n, i in enumerate(range(6, len(body), 7), 1):
            frames.append(bytes([0x20 | n & 15]) + body[i:i + 7])
        self.assertEqual(len(self.read(["760" + f.hex() for f in frames])[0]), 40)

    def test_not_asked_while_moving(self):
        for reply in ("410D05", ""):  # moving, speed unknown
            car = fake_car(reply)
            car._obd.protocol_id = lambda: "6"
            car._send = lambda raw: self.fail("must not send")
            self.assertTrue(all(codes is None for _, codes, _ in car.renault_modules()))

    def test_driving_off_ends_the_scan(self):
        car, speeds = fake_car(), iter([None, None, "The car is moving."])
        car._module_problem = lambda: next(speeds)
        car._send = lambda raw: ["OK"] if raw.startswith(b"AT") else ["NO DATA"]
        notes = [note for _, _, note in car.renault_modules()]
        self.assertEqual([n.startswith(renault.SILENT) for n in notes[:3]], [True, True, False])
        self.assertTrue(all(n.startswith("The car is moving.") for n in notes[2:]))

    def test_addresses(self):
        for column in range(3):
            self.assertEqual(len({m[column] for m in renault.MODULES}), len(renault.MODULES))
        for make in ("Renault", "Dacia"):  # OBDb must agree about who answers
            for model in brand_live.models(make):
                for row in brand_live.requests(make, model):
                    self.assertIn((row["tx"], row["rx"]), [m[1:] for m in renault.MODULES])

    def test_silence_is_never_shown_as_fine(self):
        silent, waiting = (f"{word}. {renault.NOT_CLEAR}" for word in (renault.SILENT, renault.WAITING))
        rows = app.module_rows([("Climate", None, silent), ("ABS", None, silent), ("Charger", None, waiting),
                                ("Dashboard", [], ""), ("Airbag", [("B1001", "Present now", "")], "")])
        self.assertEqual([(r[0], r[2], look.mark(r)) for r in rows], [
            ("Airbag", "Present now", look.RED), ("Dashboard", "No codes", look.GREEN),
            ("ABS", "NOT READ", look.AMBER), ("Climate", "No answer", None), ("Charger", "Not scanned", None)])

    def test_vin(self):
        self.assertTrue(renault.looks_renault("UU1TESTCAR0000001"))
        self.assertFalse(renault.looks_renault("WP0ZZZ99ZTS390000"))
        self.assertFalse(renault.looks_renault(None))


def find_row(make, model, tx, ask):
    return next(r for r in brand_live.requests(make, model) if (r["tx"], r["ask"]) == (tx, ask))


class BrandLive(unittest.TestCase):
    def test_real_car_answers(self):
        # Recorded by OBDb volunteers. Values are theirs.
        speed = find_row("Dacia", "Sandero", "740", "224B01")["signals"][0]
        self.assertAlmostEqual(brand_live.decode(speed, bytes.fromhex("03C8")), 9.68)
        coolant = find_row("Dacia", "Duster", "7E0", "222001")["signals"][0]
        self.assertAlmostEqual(brand_live.decode(coolant, bytes.fromhex("0BC5")), 28.3)

    def test_bits(self):
        decode, data = brand_live.decode, bytes.fromhex("12F0")
        self.assertEqual(decode({"bix": 4, "len": 4, "max": 15}, data), 2)
        self.assertEqual(decode({"bix": 8, "len": 8, "max": 0, "min": -128, "sign": True}, data), -16)
        self.assertEqual(decode({"len": 16, "max": 65535, "blsb": True}, data), 0xF012)
        self.assertEqual(decode({"len": 8, "map": {"18": {"value": "ECO"}}}, data), "ECO")

    def test_nonsense_is_not_shown(self):
        decode = brand_live.decode
        self.assertIsNone(decode({"len": 16, "max": 100}, b"\x01"))      # too short
        self.assertIsNone(decode({"len": 8, "max": 100}, b"\xff"))       # out of range
        self.assertIsNone(decode({"len": 8, "max": 255, "nullmax": 255}, b"\xff"))
        self.assertIsNone(decode({"len": 8, "map": {"1": "A"}}, b"\x02"))
        self.assertEqual(brand_live.text({}, None), "—")

    def test_doubtful_scale_is_marked(self):
        for make, model, ask, tx, doubtful in (
                ("Dacia", "Sandero", "224B01", "740", True), ("Renault", "Clio", "224B01", "740", True),
                ("Dacia", "Sandero", "222001", "7E0", False)):
            row = find_row(make, model, tx, ask)
            self.assertEqual("Doubtful" in brand_live.trust(row, row["signals"][0]), doubtful)

    def test_only_reads(self):
        for request in brand_live.READS:
            self.assertRegex(request, rb"^(21[0-9A-F]{2}|22[0-9A-F]{4})$")
        for command in brand_live.ADAPTER_COMMANDS:
            self.assertRegex(command, rb"^AT")

    def test_every_model_can_be_chosen(self):
        self.assertEqual(len(brand_live.makes()), 14)
        for make in brand_live.makes():
            for model in brand_live.models(make):
                modules, rows = brand_live.modules(make, model), brand_live.requests(make, model)
                self.assertTrue(modules, model)
                self.assertEqual(set(modules.values()), {r["tx"] for r in rows})
                self.assertNotIn("7DF", modules.values())  # that would ask every module at once
                for tx in modules.values():  # one module, one reply address
                    self.assertEqual(len({r["rx"] for r in rows if r["tx"] == tx}), 1, (make, model, tx))

    def run_watch(self, reply, steps=1):
        watch, asked = brand_live.Watch("Dacia", "Sandero", "740"), []

        def send(raw):
            asked.append(raw)
            return reply(raw)
        return watch, asked, [watch.step(send, 60) for _ in range(steps)]

    def test_refused_readings_are_dropped(self):
        def reply(raw):
            return ["760 05 62 4B 01 03 C8"] if raw == b"224B01" else ["760 03 7F 22 31"]
        watch, asked, results = self.run_watch(reply, 3)
        self.assertEqual(len(asked), watch.total + 2)
        self.assertEqual([len(r) for r in results], [1, 1, 1])

    def test_silent_module_is_left_alone(self):
        watch, asked, _ = self.run_watch(lambda raw: ["NO DATA"], 3)
        self.assertEqual(len(asked), 5)
        self.assertIn("No answer", watch.status())

    def test_lost_reading_is_blanked(self):
        watch, _, _ = self.run_watch(
            lambda raw: ["760 05 62 4B 01 03 C8"] if raw == b"224B01" else ["760 03 7F 22 31"])
        for lost in (["NO DATA"], ["760 03 7F 22 22"], ["760 05 62 4B 02 03 C8"]):
            self.assertEqual(watch.step(lambda raw: lost, 60)[0][1], [None])

    def test_modules_not_asked_while_moving(self):
        for speed in ("410D05", ""):
            car = fake_car(speed)
            car._obd.protocol_id = lambda: "6"
            car._send = lambda raw: self.fail("must not send")
            problem, results = car.watch(brand_live.Watch("Dacia", "Sandero", "740"))
            self.assertTrue(problem)
            self.assertEqual(results, [])


class Simulated(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.process, address = simulator.start()
        cls.addClassCleanup(simulator.stop, cls.process)
        cls.car = Car(address)
        cls.addClassCleanup(cls.car.close)

    def test_brand_live(self):
        for tx, ask, expected in (("740", "22012F", 12.6), ("7E0", "222001", 84.0)):
            watch, seen = brand_live.Watch("Dacia", "Sandero", tx), {}
            for _ in range(200):
                problem, results = self.car.watch(watch)
                self.assertIsNone(problem)
                seen.update({row["ask"]: values for row, values in results})
                if not watch.todo:
                    break
            self.assertAlmostEqual(seen[ask][0], expected, places=1)
            self.assertIn("work on this car", watch.status())
        self.assertEqual(self.car.read(obd.commands.SPEED), 0)  # the adapter is back to normal

    def test_reads_car(self):
        self.assertEqual([c for c, _ in self.car.stored_codes()], ["P0133", "P0301"])
        self.assertEqual([c for c, _ in self.car.pending_codes()], ["P0420"])
        self.assertEqual(self.car.engine(), "Petrol engine")
        light, tests = self.car.status()
        self.assertTrue(light)
        self.assertEqual([name for name, done in tests if not done], ["Catalyst"])
        self.assertEqual(self.car.vin(), "UU1TESTCAR0000001")
        self.assertEqual(len(self.car.live), 8)
        self.assertGreater(len(self.car.more), 8)
        for name, cmd, *_ in self.car.live + self.car.more:
            self.assertIsNotNone(self.car.read(cmd), name)

    def test_extra_sensors(self):
        found = {}
        for command, signals in self.car.extra:
            found.update(self.car.read_extra(command, signals))
        for name, expected in {
                "Actual engine torque": 30, "Engine reference torque": 250, "Boost pressure sensor A": 148,
                "Exhaust gas temperature bank 1, sensor 1": 350, "Odometer": 123456.7}.items():
            self.assertAlmostEqual(found[name], expected, 1, name)
        actual, target = found["Fuel rail pressure A, actual"], found["Fuel rail pressure A, target"]
        self.assertTrue(50 < actual < target < 200)
        self.assertAlmostEqual(found["Fuel rail pressure A, actual minus target"], actual - target)
        # The car says it doesn't have these, so they must not appear as zero.
        self.assertNotIn("Fuel rail pressure B, actual minus target", found)
        self.assertNotIn("Fuel rail temperature A", found)
        self.assertNotIn("Boost pressure sensor B", found)
        self.assertNotIn("Exhaust gas temperature bank 1, sensor 2", found)

    def test_another_make(self):
        watch, seen = brand_live.Watch("Volkswagen", "Golf", "713"), {}
        for _ in range(200):
            problem, results = self.car.watch(watch)
            self.assertIsNone(problem)
            seen.update({row["ask"]: values for row, values in results})
            if not watch.todo:
                break
        self.assertEqual(seen["221800"][0], 0)
        self.assertEqual(self.car.read(obd.commands.SPEED), 0)

    def test_permanent_and_self_tests(self):
        self.assertEqual([c for c, _ in self.car.permanent_codes()], ["P0301"])
        rows = self.car.self_tests()
        self.assertFalse([r for r in rows if "NOT READ" in r[-1]])
        self.assertEqual([r[0] for r in rows if r[-1] == "OUTSIDE LIMITS"], ["Catalyst Monitor Bank 1"])
        self.assertIn("42", [r[2] for r in rows if r[0] == "Misfire Cylinder 1 Data"])

    def test_freeze_frame(self):
        freeze = self.car.freeze_frame()
        self.assertEqual(freeze["code"][0], "P0301")
        self.assertEqual({name: round(value, 1) for name, value, _ in freeze["values"]}, {
            "Engine load": 50.2, "Coolant": 83, "Short fuel trim": 6.2, "Long fuel trim": -6.2,
            "Intake pressure": 38, "Engine speed": 1726, "Vehicle speed": 50, "Fuel level": 50.2})

    def test_renault_modules_then_engine_still_works(self):
        found = {name: codes and [c[0] for c in codes] for name, codes, _ in self.car.renault_modules()}
        self.assertEqual(list(found), [m[0] for m in renault.MODULES])
        self.assertEqual({name: codes for name, codes in found.items() if codes is not None}, {
            "Engine, maker's codes": ["P0301-00", "P0133-00"], "ABS": ["C0035-13", "C0040-12"], "Airbag": ["B1001"],
            "Dashboard": ["U0100-87"], "Body computer": []})
        self.test_reads_car()
        self.test_freeze_frame()

    def test_writes_to_modules_are_blocked(self):
        for raw in (b"14FFFFFF", b"14FF00", b"1003", b"10C0", b"1101", b"2E0100", b"31010000",
                    b"3B0100", b"2F0100", b"04", b"2701", b"3E00", b"1081", b"22F190", b"ATSH7FF", b"ATSH123", b"ATMA"):
            with self.assertRaises(PermissionError):
                self.car._send(raw)

    def test_clearing_codes_is_blocked(self):
        with self.assertRaises(PermissionError):
            self.car._obd.query(obd.commands.CLEAR_DTC, force=True)
        self.assertEqual(len(self.car.stored_codes()), 2)


class BuiltIn(Simulated):
    """The same tests on the car that ships with the app."""

    @classmethod
    def setUpClass(cls):
        cls.car = Car(demo.start())
        cls.addClassCleanup(cls.car.close)

    def test_same_as_the_other_simulator(self):
        process, address = simulator.start()
        self.addCleanup(simulator.stop, process)
        other = Car(address)
        self.addCleanup(other.close)
        for ask in ("stored_codes", "pending_codes", "permanent_codes", "vin", "status", "freeze_frame", "renault_modules"):
            mine, theirs = getattr(self.car, ask)(), getattr(other, ask)()
            if ask == "renault_modules":  # it gives them one by one
                mine, theirs = list(mine), list(theirs)
            self.assertEqual(mine, theirs, ask)
        for rows in ("live", "more", "extra"):
            self.assertEqual([r[0] for r in getattr(self.car, rows)], [r[0] for r in getattr(other, rows)], rows)
        self.assertEqual({r[0] for r in self.car.self_tests()}, {r[0] for r in other.self_tests()})

    def test_it_only_answers_reads(self):
        adapter = demo.Adapter()
        for command in ("04", "14FFFFFF", "2E0100", "1003", "08"):
            self.assertEqual(adapter.answer(command, 0), ["NO DATA"], command)

    def test_every_reading_stays_sensible(self):
        """An hour of values, all of them inside what the app's own gauges can show."""
        for seconds in range(3600):
            for name, cmd, _, low, high in LIVE:
                message = types.SimpleNamespace(data=bytearray([0x41, cmd.pid]) + demo.sensors(seconds)[cmd.pid])
                self.assertTrue(low <= cmd.decode([message]).magnitude <= high, (name, seconds))


def framed(*parts):
    """Hex messages with their checksums added."""
    out = b""
    for part in parts:
        raw = bytes.fromhex(part)
        out += raw + bytes([sum(raw) & 0xFF])
    return out


class KklDecoding(unittest.TestCase):
    def test_splits_messages(self):
        kwp = framed("87F11043013303010000", "87F11143070000000000")
        self.assertEqual([s for s, _ in kkl.split(kwp, True)], [0x10, 0x11])
        iso = framed("486B1043013303010000", "486B1043042000000000")
        self.assertEqual([b.hex() for _, b in kkl.split(iso, False)], ["43013303010000", "43042000000000"])
        self.assertEqual(kkl.split(framed("80F110064100BE3FA813"), True)[0][1].hex(), "4100be3fa813")
        self.assertEqual(kkl.split(b"", True), [])

    def test_damage_is_noticed(self):
        for kwp, good in ((True, framed("87F11043013303010000")), (False, framed("486B1043013303010000"))):
            for i in range(len(good)):
                self.assertIsNone(kkl.split(good[:i] + bytes([good[i] ^ 0x04]) + good[i + 1:], kwp), (kwp, i))
            self.assertIsNone(kkl.split(good[:-1], kwp))
            self.assertIsNone(kkl.split(good + b"\x00", kwp))

    def test_late_wake_up_pulse_is_repeated(self):
        link, sleeps = kkl.KLine.__new__(kkl.KLine), [0.030, 0.025, 0.025, 0.025]
        link._port = mock.Mock()
        link._exchange = lambda request, tries: [types.SimpleNamespace(data=b"\xC1\x8F\x8F")]
        clock = [0.0]

        def late(moment):
            clock[0] += sleeps.pop(0)

        with mock.patch.object(kkl, "wait_until", late), mock.patch.object(kkl.time, "sleep"), \
                mock.patch.object(kkl.time, "monotonic", lambda: clock[0]):
            self.assertTrue(link._fast_start())
        self.assertEqual(sleeps, [])  # both pulses used: one late, one good

    def test_vin_with_a_missing_part(self):
        parts = [bytes.fromhex(f"49020{n}30303030") for n in (1, 2, 4)]
        self.assertIsNone(kkl.join(parts))

    def test_pending_codes_on_older_cars_with_elm327(self):
        car = fake_car()
        car._obd.protocol_id = lambda: "3"
        for lines, expected in (
            (["48 6B 10 47 04 20 00 00 00 00 2E"], ["P0420"]),
            (["48 6B 10 47 01 33 03 01 04 20 5F", "48 6B 10 47 01 71 00 00 00 00 7C"],
             ["P0133", "P0301", "P0420", "P0171"]),
            (["48 6B 10 47 00 00 00 00 00 00 0A"], []),
        ):
            car._send = lambda raw: lines
            self.assertEqual([c for c, _ in car.pending_codes()], expected)
        for lines in (["NO DATA"], ["BUS ERROR"], []):
            car._send = lambda raw: lines
            self.assertIsNone(car.pending_codes())


class SlowWire(serial.serial_for_url("socket://", do_not_open=True).__class__):
    """The simulator can't see slow bits, so read them here and pass the byte on."""

    def _update_break_state(self):
        now = time.monotonic()
        if self._break_state and not getattr(self, "edges", None):
            self.edges = []
        if hasattr(self, "edges"):
            self.edges.append((now, not self._break_state))
            if len(self.edges) == 10:
                self.slots = [b[0] - a[0] for a, b in zip(self.edges, self.edges[1:])]
                self.sent = sum(level << i for i, (_, level) in enumerate(self.edges[1:9]))
                self.pending = True

    def reset_input_buffer(self):
        super().reset_input_buffer()
        if getattr(self, "pending", False):
            self.pending = False
            self.write(bytes([self.sent]))


# KKL needs millisecond timing, which GitHub's shared Macs can't keep. Run these on a real Mac before a release.
exact_timing = unittest.skipIf(sys.platform == "darwin" and os.environ.get("GITHUB_ACTIONS"), "GitHub's Macs are too jittery")


class KklSimulated(unittest.TestCase):
    def setUp(self):
        self.process, self.address = simulator.start(use_kkl=True)
        self.addCleanup(simulator.stop, self.process)

    def check(self, car):
        self.assertEqual([c for c, _ in car.stored_codes()], ["P0133", "P0301"])
        self.assertEqual([c for c, _ in car.pending_codes()], ["P0420"])
        connection_log.start("KKL")
        self.assertEqual(car.vin(), "UU1TESTCAR0000001")
        ConnectionLog.assertHidden(ConnectionLog(), connection_log.text())
        self.assertIn("> 0902", connection_log.text())
        light, tests = car.status()
        self.assertTrue(light)
        self.assertEqual([name for name, done in tests if not done], ["Catalyst"])
        freeze = car.freeze_frame()
        self.assertEqual(freeze["code"][0], "P0301")
        self.assertEqual(dict((n, v) for n, v, _ in freeze["values"])["Engine speed"], 1726)
        self.assertEqual(len(car.live), 8)
        for name, cmd, *_ in car.live + car.more:
            self.assertIsNotNone(car.read(cmd), name)
        self.assertIsNone(car.self_tests())
        self.assertTrue(all(codes is None for _, codes, _ in car.renault_modules()))

    @exact_timing
    def test_fast_start(self):
        car = Car(self.address, use_kkl=True)
        self.addCleanup(car.close)
        self.assertIn("fast", car.protocol)
        self.check(car)
        for raw in (b"\x04", b"\x14\xff\x00", b"\x10\x85", b"\x2f\x01", b"\x3b\x01", b"\x08\x01"):
            with self.assertRaises(PermissionError):
                car._obd._exchange(raw)
        self.assertEqual(len(car.stored_codes()), 2)

    @exact_timing
    def test_built_in_car(self):
        car = Car(demo.start(use_kkl=True), use_kkl=True)
        self.addCleanup(car.close)
        self.assertEqual([c for c, _ in car.permanent_codes()], ["P0301"])
        self.check(car)

    @exact_timing
    def test_slow_start(self):
        wires = []

        def open_wire(url, **options):
            wires.append(SlowWire(url, **options))
            return wires[0]

        with mock.patch.object(kkl.serial, "serial_for_url", open_wire), \
                mock.patch.object(kkl.KLine, "_fast_start", lambda self: False):
            car = Car(self.address, use_kkl=True)
            self.addCleanup(car.close)
        self.assertEqual(wires[0].sent, 0x33)
        for slot in wires[0].slots:
            self.assertAlmostEqual(slot, 0.2, delta=0.01)
        self.assertIn("9141", car.protocol)
        self.check(car)

    def test_cable_unplugged(self):
        car = Car(self.address, use_kkl=True)
        self.process.terminate()
        self.process.wait()
        with self.assertRaises(CarError):
            for _ in range(MAX_FAILURES):
                car.stored_codes()

    def test_wrong_cable(self):
        process, address = simulator.start()  # an ELM327, not a KKL cable
        self.addCleanup(simulator.stop, process)
        with self.assertRaises(CarError):
            Car(address, use_kkl=True)
        with self.assertRaises(CarError):
            Car("/dev/cu.nothing", use_kkl=True)


class LostAdapter(unittest.TestCase):
    def test_reports_disconnect(self):
        process, address = simulator.start()
        try:
            car = Car(address)
        finally:
            simulator.stop(process)
        with self.assertRaises(CarError):
            for _ in range(MAX_FAILURES):
                car.stored_codes()
        car.close()


if __name__ == "__main__":
    unittest.main()
