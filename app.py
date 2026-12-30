"""CarScanner: read fault codes and live data from a car. Read-only."""
import csv
import itertools
import queue
import sys
import threading
import tkinter as tk
import traceback
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from serial.tools import list_ports

import battery
import brand_live
import connection_log
import demo
import injectors
import look
import renault
import vin
from car import EXTRA_SIGNALS, LIVE, SENSORS, Car, CarError
from graph import GraphWindow
from meanings import details
from renault import LISTED

SIMULATOR = "Simulated car"
UNITS = {name: unit for name, _, unit in SENSORS} | {
    name: brand_live.UNITS.get(s.get("unit"), "") for name, s in EXTRA_SIGNALS.items()}
MAC_PORTS = ("/dev/cu.Bluetooth-Incoming-Port", "/dev/cu.debug-console")  # never a car adapter


def adapter_ports():
    return [p.device for p in list_ports.comports() if p.device not in MAC_PORTS]


CHOOSE = "Connect, then choose the make, model and module."
ELM, KKL = "ELM327 adapter", "KKL cable (older cars)"


def codes_text(codes):
    if codes is None:
        return ["The car did not answer. This does not mean there are no faults."]
    return [f"{code}  {text}" for code, text in codes] or ["None"]


def readiness_rows(tests):
    if tests is None:
        return [("—", "The car did not report this.")]
    return [(name, "Finished" if done else "NOT finished") for name, done in tests] or [
        ("—", "The car lists no self-tests.")]


def number(value, unit):
    return "—" if value is None else f"{value:.1f} {unit}".strip()


def shown(name, value):
    """A live reading as text."""
    if name in EXTRA_SIGNALS:
        return brand_live.text(EXTRA_SIGNALS[name], value)
    return number(value, UNITS[name])


def is_rail_pressure(row):
    """row is one of car.more, or one of car.extra, which can hold several readings."""
    names = [s["name"] for s in row[1]] if isinstance(row[1], list) else [row[0]]
    return any("rail pressure" in name.lower() for name in names)


def cell(value):
    return "" if value is None else value if isinstance(value, str) else round(value, 3)


def freeze_rows(freeze):
    if freeze is None:
        return [("—", "The car did not provide freeze frame data.")]
    if not freeze:
        return [("—", "No freeze frame saved.")]
    code, text = freeze["code"]
    return [("Saved when this code was set", f"{code}  {text}".strip()),
            *((name, number(value, unit)) for name, value, unit in freeze["values"])]


def module_rows(modules):
    """Faults first, then the modules that answered, then what needs a look, then the rest."""
    def place(module):
        name, codes, note = module
        quiet = note.startswith((renault.SILENT, renault.WAITING)) and name not in renault.EXPECTED
        return not codes, codes is None, quiet

    rows = []
    for name, codes, note in sorted(modules, key=place):
        if codes is None and note.startswith(renault.WAITING):
            rows.append((name, "—", renault.WAITING, note))
        elif codes is None and note.startswith(renault.SILENT) and name not in renault.EXPECTED:
            rows.append((name, "—", renault.SILENT, f"This car may not have it. {renault.NOT_CLEAR}"))
        elif codes is None:
            rows.append((name, "—", "NOT READ", note))
        elif not codes:
            rows.append((name, "—", "No codes", "The module answered and lists no codes."))
        else:
            rows += [(name, *row) for row in codes]
    return rows


NO_PERMANENT = "The car did not provide these. Many cars don't have them."


def test_rows(tests):
    if tests is None:
        return [("—", "The car does not offer these.", "", "", "")]
    return tests


class Recording:
    """Live data as a CSV file, one row per round of readings, saved as it goes."""

    def __init__(self, path, names, simulated):
        self.names, self.source = names, "SIMULATED" if simulated else "Car"
        self.path, self.rows, self.start = Path(path), 0, None
        # utf-8-sig so that Excel shows ° correctly
        self.file = open(path, "w", newline="", encoding="utf-8-sig")
        self.csv = csv.writer(self.file)
        self.csv.writerow(["Source", "Time", "Seconds", *(
            f"{n} ({UNITS[n]})" if UNITS[n] else n for n in names)])
        self.file.flush()

    def add(self, when, values):
        """Sensors that weren't read or didn't answer this round are left empty."""
        self.start = self.start or when
        self.csv.writerow([
            self.source, f"{when:%Y-%m-%d %H:%M:%S}.{when.microsecond // 1000:03d}",
            f"{(when - self.start).total_seconds():.1f}",
            *(cell(values.get(n)) for n in self.names)])
        self.file.flush()
        self.rows += 1

    def close(self):
        self.file.close()


def explanations(info, modules):
    """Details for each code found, once each."""
    found = {}
    for kind in ("stored", "pending", "permanent"):
        for code, _ in info[kind] or []:
            found[code] = details(code)
    for _, codes, _ in modules or []:
        for code, status, _ in codes or []:
            if code[:5] in found:  # P0301-00 when the engine already gave P0301
                continue
            found.setdefault(code, details(code, certain=not status.startswith(LISTED)))
    return found.values()


def battery_rows(results):
    return [(name, *((f"{found['volts']:.1f} V", found["result"], f"{found['time']:%H:%M}") if found else ("—", "Not measured", "")))
            for name, found in ((name, results.get(step)) for step, (name, _) in battery.STEPS.items())]


def report_text(info, live, modules=None, tests=None, brand=None, volts=None):
    light = {True: "ON", False: "off", None: "unknown"}[info["light"]]
    lines = ["CarScanner report"]
    if info["simulated"]:
        lines.append("*** SIMULATED CAR - NOT REAL RESULTS ***")
    lines += [
        f"Codes read: {info['time']:%Y-%m-%d %H:%M:%S}",
        f"VIN: {info['vin'] or 'not available'}",
        f"What the VIN suggests: {vin.describe(info['vin']) or 'nothing'} (years are unreliable for European cars)",
        f"Engine: {info['engine'] or 'not reported'}",
        f"Protocol: {info['protocol']}",
        f"Engine warning light: {light}",
        "", "Stored codes", *("  " + t for t in codes_text(info["stored"])),
        "", "Pending codes", *("  " + t for t in codes_text(info["pending"])),
        "", "Permanent codes",
        *("  " + t for t in ([NO_PERMANENT] if info["permanent"] is None else codes_text(info["permanent"]))),
        "", "Emissions self-tests", *(f"  {a}: {b}" for a, b in readiness_rows(info["readiness"])),
        "", "Freeze frame", *(f"  {a}: {b}" for a, b in freeze_rows(info["freeze"])),
        "", "Self-test results",
        *("  " + " | ".join(filter(None, row)) for row in test_rows(tests)),
        "", "Last live values",
    ]
    lines += [f"  {name}: {shown(name, value)}" for name, value in live.items() if value is not None]
    if EXTRA_SIGNALS.keys() & live.keys():
        lines.append("  " + brand_live.CREDIT)
    lines += ["", "Injectors (clues from codes and misfires, not proof)"]
    for cylinder, result, evidence in injectors.check(info, tests, modules, [row[:2] for row in brand[1]] if brand else ()):
        lines += [f"  {cylinder}: {result}. {evidence}", f"    {injectors.advice(result, info['engine'])}"]
    lines += ["", "Battery and charging (general limits for 12-volt cars, not from this car's maker)"]
    for step, (name, _) in battery.STEPS.items():
        found = (volts or {}).get(step)
        lines.append(f"  {name}: " + (
            f"{found['volts']:.1f} V, {found['result']}. {found['meaning']} "
            f"(Measured by the {found['source']}, {found['time']:%Y-%m-%d %H:%M})" if found else "not measured"))
    lines += ["", "Other modules (Renault/Dacia)"]
    if modules is None:
        lines.append("  Not checked.")
    else:
        lines += [f"  {name}: {code}  {status}. {text}" for name, code, status, text in module_rows(modules)]
    lines += ["", "Live data by make"]
    if brand:
        title, rows = brand
        lines += [f"  Definitions for: {title}. They may not fit this car.",
                  *(f"  {name}: {value}  ({check})" for name, value, check in rows),
                  "  " + brand_live.CREDIT]
    else:
        lines.append("  Not read.")
    notes = explanations(info, modules)
    if notes:
        lines += ["", "What the codes can mean (general guidance from OBDex, not a diagnosis of this car)"]
        for note in notes:
            lines += ["  " + line for line in note.split("\n")] + [""]
        lines.pop()
    lines += ["", "Modules not listed here were not checked for fault codes."]
    return "\n".join(lines) + "\n"


class Worker(threading.Thread):
    """Owns the car connection, so a slow adapter never freezes the window."""

    def __init__(self, port, use_kkl, out):
        super().__init__(daemon=True)
        self.port, self.use_kkl, self.out = port, use_kkl, out
        self.stop, self.rescan, self.modules = (threading.Event() for _ in range(3))
        self.watch = None  # the brand_live.Watch to keep reading, if any
        self.battery = None  # the step of the battery test to measure now, if any

    def measure_battery(self, car):
        step = self.battery
        try:
            if self.port == SIMULATOR:
                demo.scene = step  # it does what the step asks by itself
            found = battery.measure(car, step, self.stop.is_set)
        finally:
            demo.scene = "idle"
        self.battery = None
        self.send("battery", (step, found))

    def send(self, kind, data=None):
        self.out.put((self, kind, data))

    def run(self):
        car = None
        error = None
        connection_log.start(f"{datetime.now():%Y-%m-%d %H:%M}, {KKL if self.use_kkl else ELM}, {self.port}" + (
            ", not real results" if self.port == SIMULATOR else ""))
        try:
            port = self.port
            if port == SIMULATOR:
                port = demo.start(self.use_kkl)
            car = Car(port, self.use_kkl)
            self.send("connected", [row[0] for row in car.live + car.more] + [
                s["name"] for _, signals in car.extra for s in signals])
            self.rescan.set()
            # The main readings and fuel rail pressure every time, because it changes with the accelerator.
            # The others three at a time, so the gauges stay quick.
            others = car.more + car.extra
            always = car.live + [row for row in others if is_rail_pressure(row)]
            others = [row for row in others if row not in always]
            turn = itertools.cycle(others)
            while not self.stop.is_set():
                if self.rescan.is_set():
                    self.rescan.clear()
                    light, readiness = car.status()
                    self.send("info", {
                        "stored": car.stored_codes(), "pending": car.pending_codes(),
                        "permanent": car.permanent_codes(),
                        "light": light, "readiness": readiness,
                        "freeze": car.freeze_frame(), "vin": car.vin(), "engine": car.engine(),
                        "protocol": car.protocol, "time": datetime.now(),
                        "simulated": self.port == SIMULATOR})
                    self.send("tests", car.self_tests())
                if self.modules.is_set():
                    self.modules.clear()
                    for result in car.renault_modules():
                        self.send("module", result)
                        if self.stop.is_set():
                            break
                    self.send("scanned")
                if self.battery:
                    self.measure_battery(car)
                values = {}
                for row in always + list(itertools.islice(turn, min(3, len(others)))):
                    if self.stop.is_set() or self.rescan.is_set() or self.modules.is_set():
                        break
                    got = car.read_extra(*row) if isinstance(row[1], list) else {row[0]: car.read(row[1])}
                    values.update(got)
                    self.send("values", got)
                if values:
                    self.send("round", (datetime.now(), values))
                watch = self.watch
                if watch and not (self.stop.is_set() or self.rescan.is_set() or self.modules.is_set()):
                    problem, results = car.watch(watch)
                    self.send("watch", (watch, problem, results, watch.status()))
                self.stop.wait(0.3)
        except CarError as e:
            error = str(e)
        except Exception as e:  # show it rather than leave a silent dead window
            error = f"Unexpected problem: {e!r}"
            connection_log.note("Where: " + ", ".join(
                f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(e.__traceback__)))
        finally:
            try:
                if car:
                    car.close()
            finally:
                connection_log.note(f"Closed: {error or 'no problem'}")
                self.send("closed", error)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("CarScanner")
        self.messages = queue.Queue()
        self.worker = self.info = self.modules = self.tests = self.recording = None
        self.battery, self.battery_vin = {}, None  # {step: result}, and the car they belong to
        self.brand = None  # (model and module, {row id: (name, value, check)}) for the report
        self.names = []
        self.live = {}

        look.apply(self)
        top = ttk.Frame(self, padding=(20, 12))
        top.pack(fill="x")
        ttk.Label(top, text="CarScanner", style="Brand.TLabel").pack(side="left", padx=(0, 28))
        ttk.Label(top, text="Cable", style="Muted.TLabel").pack(side="left")
        self.cable = ttk.Combobox(top, width=20, values=(ELM, KKL), state="readonly")
        self.cable.set(ELM)
        self.cable.pack(side="left", padx=(8, 16))
        ttk.Label(top, text="Connection", style="Muted.TLabel").pack(side="left")
        # Editable, so a Wi-Fi adapter can be typed in: socket://192.168.0.10:35000
        self.port = ttk.Combobox(top, width=24, postcommand=self.list_ports)
        self.port.set((adapter_ports() or [SIMULATOR])[0])
        self.port.pack(side="left", padx=8)
        self.connect_button = ttk.Button(
            top, text="Connect", width=len("Disconnect"), command=self.toggle, style="Main.TButton")
        self.connect_button.pack(side="left")
        self.save_button = ttk.Button(top, text="Save report…", command=self.save, state="disabled")
        self.save_button.pack(side="right")
        self.scan_button = ttk.Button(top, text="Read codes again", command=self.scan, state="disabled")
        self.scan_button.pack(side="right", padx=8)

        self.cluster = look.Cluster(self, [(name, unit, low, high) for name, _, unit, low, high in LIVE])
        self.cluster.tell(status="Not connected.")
        self.cluster.pack(fill="x")

        side = ttk.Frame(self, padding=(12, 14))
        side.pack(side="left", fill="y")
        self.side, self.page, self.menu = side, tk.IntVar(self), {}
        self.pages = ttk.Frame(self, style="Paper.TFrame")
        self.pages.pack(side="left", fill="both", expand=True)

        self.codes = self.add_table(
            "Engine fault codes", "Faults the engine computer has saved. Choose one to see what it can mean.",
            ("Type", 110), ("Code", 90), ("Meaning", 480))
        self.module_codes = self.add_table(
            "Other modules", "Faults saved by ABS, airbag, dashboard and others. Renault and Dacia only.",
            ("Module", 170), ("Code", 90), ("Status", 170), ("Meaning", 320))
        self.details = {}
        self.log_button = ttk.Button(
            self.codes.head, style="Paper.TButton", text="Save connection log…", command=self.save_log, state="disabled")
        self.log_button.pack(side="right")
        self.add_details(self.codes)
        self.modules_button = ttk.Button(
            self.module_codes.head, style="Paper.TButton", text="Scan modules", command=self.read_modules, state="disabled")
        self.modules_button.pack(side="right")
        self.add_details(self.module_codes)
        self.freeze = self.add_table(
            "Freeze frame", "What the engine was doing at the moment a fault was saved.",
            ("Reading", 300), ("When the fault was set", 380))
        self.readiness = self.add_table(
            "Emissions readiness", "Which of the car's own checks have finished since its codes were last cleared.",
            ("Self-test", 300), ("Since codes were cleared", 380))
        self.test_results = self.add_table(
            "Self-test results", "What the car measured in those checks, and the limits it judges itself by.",
            ("Monitor", 240), ("Test", 310), ("Value", 80), ("Limits", 115), ("Result", 125))
        self.more = self.add_table(
            "More sensors", "Everything else this car reports, updated while connected.", ("Sensor", 420), ("Now", 240))
        self.add_injector_tab()
        self.add_battery_tab()
        self.add_brand_tab()

        self.record_status = ttk.Label(side, style="Muted.TLabel", wraplength=180)
        self.record_status.pack(side="bottom", fill="x", padx=4, pady=(8, 0))
        ttk.Button(side, text="Open a graph…", command=self.open_graph).pack(side="bottom", fill="x", pady=(8, 0))
        self.record_button = ttk.Button(
            side, text="Start recording…", command=self.toggle_recording, state="disabled")
        self.record_button.pack(side="bottom", fill="x", pady=(16, 0))

        self.add_welcome()
        self.show_page()
        self.update_idletasks()
        self.minsize(self.winfo_reqwidth(), self.winfo_reqheight())  # nothing cut off
        self.protocol("WM_DELETE_WINDOW", self.quit_app)
        self.after(100, self.pump)

    def add_welcome(self):
        """Covers the empty tables until there is something to show."""
        self.welcome = ttk.Frame(self.pages, style="Paper.TFrame", padding=(28, 24))
        ttk.Label(self.welcome, text="Connect to a car", style="Title.TLabel").pack(anchor="w")
        self.problem = ttk.Label(self.welcome, style="Problem.TLabel", wraplength=640)
        self.problem.pack(anchor="w", pady=(4, 4))
        for step in ("1.  Park, put the handbrake on and turn the ignition on.",
                     "2.  Plug the adapter into the car, then connect it to this computer.",
                     "3.  Choose its connection at the top, then Connect. For Wi-Fi, type socket://ADDRESS:PORT."):
            ttk.Label(self.welcome, text=step, style="Paper.TLabel").pack(anchor="w", pady=4)
        ttk.Label(self.welcome, style="PaperMuted.TLabel", wraplength=640, text=(
            "CarScanner only reads. It can't clear codes or change settings.")).pack(anchor="w", pady=(14, 18))
        ttk.Button(self.welcome, style="Paper.TButton", text="Try the simulated car", command=self.try_simulator).pack(anchor="w")
        self.welcome_log_button = ttk.Button(  # shown after a failed try, when it's most needed
            self.welcome, style="Paper.TButton", text="Save connection log…", command=self.save_log)
        self.show_welcome(True)

    def show_welcome(self, shown):
        if shown:
            self.welcome.place(relwidth=1, relheight=1)
            self.welcome.lift()
        else:
            self.welcome.place_forget()
        for button in self.menu.values():
            button["state"] = "disabled" if shown else "normal"

    def try_simulator(self):
        self.port.set(SIMULATOR)
        self.toggle()

    def say(self, text):
        self.cluster.tell(status=text)

    def show_page(self):
        self.show_injectors()  # "Live data by make" may have added clues
        for number, (table, _) in enumerate(self.menu.items()):
            if number == self.page.get():
                table.page.pack(fill="both", expand=True)
            else:
                table.page.pack_forget()

    def add_table(self, title, about, *columns):
        page = ttk.Frame(self.pages, style="Paper.TFrame", padding=(28, 18, 16, 14))
        head = ttk.Frame(page, style="Paper.TFrame")
        head.pack(fill="x", pady=(0, 10))
        words = ttk.Frame(head, style="Paper.TFrame")
        words.pack(side="left")
        ttk.Label(words, text=title, style="Title.TLabel").pack(anchor="w")
        ttk.Label(words, text=about, style="PaperMuted.TLabel").pack(anchor="w")
        body = ttk.Frame(page, style="Paper.TFrame")
        body.pack(side="top", fill="both", expand=True)
        table = ttk.Treeview(body, columns=[c for c, _ in columns], show="tree headings", height=5)
        table.column("#0", width=36, stretch=False)  # for the coloured dots
        for column, width in columns:
            table.heading(column, text=column, anchor="w")
            table.column(column, width=width, stretch=column == columns[-1][0])
        bar = ttk.Scrollbar(body, command=table.yview)

        def scrolled(first, last):
            bar.set(first, last)
            needed = float(first) > 0 or float(last) < 1
            if needed != bool(bar.grid_info()):  # only on a change: moving it redraws the table, which calls this
                bar.grid() if needed else bar.grid_remove()

        table.configure(yscrollcommand=scrolled)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        table.grid(row=0, column=0, sticky="nsew")
        bar.grid(row=0, column=1, sticky="ns")
        table.page, table.head, table.body, table.title = page, head, body, title
        self.menu[table] = ttk.Radiobutton(
            self.side, text=title, value=len(self.menu), variable=self.page, command=self.show_page,
            style="Nav.TRadiobutton", width=22)
        self.menu[table].pack(fill="x", pady=1)
        return table

    def count(self, table, found):
        """Show in the menu how many problems a page has."""
        self.menu[table]["text"] = f"{table.title} ({found})" if found else table.title

    def add_injector_tab(self):
        self.injector_table = self.add_table(
            "Injectors", "Which cylinder to look at first, from fault codes and misfires. Clues, not proof.",
            ("Cylinder", 130), ("Result", 180), ("Evidence", 440))
        self.injector_advice = ttk.Label(self.injector_table.page, style="Paper.TLabel", wraplength=700, justify="left")
        self.injector_advice.pack(side="bottom", anchor="w", pady=(10, 0), before=self.injector_table.body)
        self.injector_table.bind("<<TreeviewSelect>>", lambda _: self.explain_injector())

    def show_injectors(self):
        if not self.info:
            return
        table, chosen = self.injector_table, self.injector_table.selection()
        table.delete(*table.get_children())
        rows = injectors.check(self.info, self.tests, self.modules, [r[:2] for r in self.brand[1].values()] if self.brand else ())
        for row in rows:
            table.insert("", "end", iid=row[0], values=row, image=self.images.get(look.mark(row), ""))
        marked = [row[0] for row in rows if look.mark(row)]
        self.count(table, len(marked))
        kept = [row for row in chosen if table.exists(row)]
        table.selection_set(kept or marked[:1] or rows[0][0])

    def explain_injector(self):
        for row in self.injector_table.selection():
            _, result, evidence = self.injector_table.item(row, "values")
            self.injector_advice["text"] = f"{row}: {evidence}.\n\n{injectors.advice(result, self.info and self.info['engine'])}"

    def add_battery_tab(self):
        self.battery_table = self.add_table(
            "Battery and charging", "Three quick voltage checks for 12-volt cars. Choose a step, do what it says, then measure.",
            ("Step", 300), ("Voltage", 100), ("Result", 140), ("Measured", 100))
        page, body = self.battery_table.page, self.battery_table.body
        self.battery_button = ttk.Button(
            self.battery_table.head, style="Paper.TButton", text="Measure", command=self.measure_battery, state="disabled")
        self.battery_button.pack(side="right")
        self.battery_advice = ttk.Label(page, style="Paper.TLabel", wraplength=700, justify="left")
        self.battery_advice.pack(side="bottom", anchor="w", pady=(10, 0), before=body)
        self.battery_table.bind("<<TreeviewSelect>>", lambda _: self.explain_battery())
        self.show_battery("off")

    def show_battery(self, step):
        self.battery_table.delete(*self.battery_table.get_children())
        for key, row in zip(battery.STEPS, battery_rows(self.battery)):
            self.battery_table.insert("", "end", iid=key, values=row, image=self.images.get(look.mark(row), ""))
        self.count(self.battery_table, sum(found["result"] != battery.GOOD for found in self.battery.values()))
        self.battery_table.selection_set(step)

    def explain_battery(self):
        for step in self.battery_table.selection():
            found = self.battery.get(step)
            self.battery_advice["text"] = f"What to do: {battery.STEPS[step][1]}" + (
                f"\n\nResult: {found['meaning']}\nMeasured by the {found['source']}." if found else "")

    def measure_battery(self):
        chosen = self.battery_table.selection()
        if self.worker and chosen:
            self.battery_button["state"] = "disabled"
            self.battery_advice["text"] = "Measuring for a few seconds. Don't change anything in the car…"
            self.worker.battery = chosen[0]

    def on_battery(self, data):
        step, found = data
        self.battery_button["state"] = "normal"
        if "problem" in found:
            self.battery_advice["text"] = found["problem"]
            return
        self.battery[step] = {**found, "time": datetime.now()}
        self.battery_vin = self.info["vin"]
        self.show_battery(step)

    def add_brand_tab(self):
        self.brand_table = self.add_table(
            "Live data by make", "Extra readings for one make and model. They may be wrong on your car.",
            ("Reading", 360), ("Now", 140), ("How sure", 230))
        page, body = self.brand_table.page, self.brand_table.body
        choose = ttk.Frame(page, style="Paper.TFrame")
        choose.pack(side="top", fill="x", before=body)
        self.make = ttk.Combobox(choose, style="Paper.TCombobox", width=16, values=brand_live.makes(), state="readonly")
        self.make.set("Choose the make")
        self.make.bind("<<ComboboxSelected>>", self.choose_make)
        self.make.pack(side="left", padx=(0, 8))
        self.model = ttk.Combobox(choose, style="Paper.TCombobox", width=22, state="disabled")
        self.model.bind("<<ComboboxSelected>>", self.choose_model)
        self.model.pack(side="left")
        self.module = ttk.Combobox(choose, style="Paper.TCombobox", width=22, state="disabled")
        self.module.pack(side="left", padx=8)
        self.brand_button = ttk.Button(
            choose, style="Paper.TButton", text="Start", width=6, command=self.toggle_brand, state="disabled")
        self.brand_button.pack(side="left")
        self.brand_status = ttk.Label(page, text=CHOOSE, style="Paper.TLabel")
        self.brand_status.pack(side="top", fill="x", pady=8, before=body)
        ttk.Label(page, text=brand_live.CREDIT, style="PaperMuted.TLabel").pack(
            side="bottom", anchor="w", pady=(8, 0), before=body)

    def choose_make(self, _=None):
        names = brand_live.models(self.make.get())
        self.model.configure(values=names, state="readonly")
        if self.model.get() not in names:
            self.model.set(names[0] if len(names) == 1 else "Choose the model")
            self.module.set("")
            self.module["state"] = "disabled"
        if self.model.get() in names:
            self.choose_model()
        self.set_brand_button()

    def choose_model(self, _=None):
        names = list(brand_live.modules(self.make.get(), self.model.get()))
        self.module.configure(values=names, state="readonly")
        if self.module.get() not in names:
            self.module.set(names[0])
        self.set_brand_button()

    def set_brand_button(self):
        ready = self.worker and self.info and self.model.get() in brand_live.models(self.make.get())
        self.brand_button["state"] = "normal" if ready else "disabled"

    def toggle_brand(self):
        if self.worker.watch:
            self.stop_brand("Stopped.")
            return
        make, model, module = self.make.get(), self.model.get(), self.module.get()
        if not self.confirm_make(make) or not self.worker:
            return
        self.fill(self.brand_table, [])
        self.brand = f"{make} {model}, {module}", {}
        self.make["state"] = self.model["state"] = self.module["state"] = "disabled"
        self.brand_button["text"] = "Stop"
        self.brand_status["text"] = "Starting…"
        self.worker.watch = brand_live.Watch(make, model, brand_live.modules(make, model)[module])

    def stop_brand(self, message):
        """Stop, and never leave old readings looking live."""
        if self.worker:
            self.worker.watch = None
        self.blank_brand()
        self.make["state"] = "readonly"
        self.model["state"] = "readonly" if self.model["values"] else "disabled"
        self.module["state"] = "readonly" if self.module.get() else "disabled"
        self.brand_button["text"] = "Start"
        self.brand_status["text"] = message
        self.set_brand_button()

    def blank_brand(self):
        for row in self.brand_table.get_children():
            self.brand_table.set(row, "Now", "—")

    def on_watch(self, data):
        watch, problem, results, status = data
        if watch is not self.worker.watch:  # stopped while this was on its way
            return
        self.brand_status["text"] = f"Paused. {problem}" if problem else status
        if problem:
            self.blank_brand()
        for row, values in results:
            for i, (signal, value) in enumerate(zip(row["signals"], values)):
                key = f"{id(row)}-{i}"  # the same request can be listed twice, for different years
                texts = (signal["name"], brand_live.text(signal, value), brand_live.trust(row, signal))
                if value is not None or key not in self.brand[1]:
                    self.brand[1][key] = texts
                if self.brand_table.exists(key):
                    self.brand_table.item(key, values=texts)
                else:
                    self.brand_table.insert("", "end", iid=key, values=texts)

    def confirm_make(self, make):
        return vin.matches(self.info["vin"], make) or messagebox.askokcancel(
            f"Is this a {make}?" if make != "Renault" else "Is this a Renault or Dacia?",
            "I couldn't confirm it from the VIN. On other brands these addresses may belong to "
            "different modules, and the readings would be wrong. Continue only if you're sure.")

    def add_details(self, table):
        """A box under the table that explains the selected code."""
        box = tk.Text(table.page, height=8, width=1, wrap="word", state="disabled", relief="flat", spacing1=3,
                      font="TkDefaultFont", padx=14, pady=8, background=look.GROUND, foreground=look.INK,
                      highlightthickness=0, borderwidth=0)
        box.tag_configure("lead", font=self.fonts["bold"])
        box.pack(side="bottom", fill="x", pady=(10, 0), padx=(0, 12), before=table.body)
        self.details[table] = box
        table.bind("<<TreeviewSelect>>", lambda _: self.explain(table))
        self.explain(table)

    def explain(self, table):
        text = "Click a code to see its common causes and symptoms." if table.get_children() else ""
        if table.selection() and "Status" in table["columns"]:
            text = "{0}: {2}\n{3}".format(*table.item(table.selection()[0], "values"))  # the row may be cut off
        for row in table.selection():
            code = str(table.set(row, "Code"))
            if code[:1] in "PCBU" and code[1:2].isdigit():
                older = "Status" in table["columns"] and table.set(row, "Status").startswith(LISTED)
                text = details(code, certain=not older) + "\nGeneral guidance, not a diagnosis of this car."
        box = self.details[table]
        box["state"] = "normal"
        box.replace("1.0", "end", text)
        for line, words in enumerate(text.split("\n"), 1):  # the code, and the label before each list
            lead = len(words) if line == 1 and table.selection() else words.split(".")[0].find(":") + 1
            box.tag_add("lead", f"{line}.0", f"{line}.{lead}")
        box["state"] = "disabled"

    def fill(self, table, rows):
        table.delete(*table.get_children())
        for row in rows:
            table.insert("", "end", values=row, image=self.images.get(look.mark(row), ""))
        if table in self.details:
            self.explain(table)

    def list_ports(self):
        self.port["values"] = [*adapter_ports(), SIMULATOR]

    def toggle(self):
        if self.worker:
            self.worker.stop.set()
            self.connect_button["state"] = "disabled"
            self.say("Disconnecting…")
            return
        port = self.port.get().strip()
        if not port:
            self.problem["text"] = "Plug in the adapter, then choose it under Connection."
            return
        self.info = self.modules = self.tests = self.brand = None
        self.live = {}
        self.clear()
        self.save_button["state"] = "disabled"
        self.port["state"] = self.cable["state"] = "disabled"
        self.connect_button["text"] = "Disconnect"
        self.log_button["state"] = "normal"
        self.problem["text"] = ""
        self.show_welcome(False)
        self.cluster.tell(status="Connecting… this can take up to a minute.", simulated=port == SIMULATOR)
        self.worker = Worker(port, self.cable.get() == KKL, self.messages)
        self.worker.start()

    def clear(self):
        for table in (self.codes, self.module_codes, self.readiness,
                      self.test_results, self.freeze, self.more, self.brand_table, self.injector_table):
            self.fill(table, [])
            self.count(table, 0)
        self.record_status["text"] = self.injector_advice["text"] = ""
        self.battery_table.delete(*self.battery_table.get_children())
        self.cluster.missing.clear()
        self.cluster.tell(car="", light=None)
        for name in self.cluster.readings:
            self.cluster.show(name, None)

    def scan(self):
        self.scan_button["state"] = "disabled"
        self.worker.rescan.set()

    def read_modules(self):
        if not self.confirm_make("Renault") or not self.worker:  # it may have disconnected while the question was open
            return
        self.modules_button["state"] = "disabled"
        self.modules = [(name, None, f"{renault.WAITING}. {renault.NOT_CLEAR}") for name, _, _ in renault.MODULES]
        self.show_modules()
        self.worker.modules.set()

    def show_modules(self):
        self.fill(self.module_codes, module_rows(self.modules))
        self.count(self.module_codes, sum(len(codes or []) for _, codes, _ in self.modules))
        self.show_injectors()
        left = sum(note.startswith(renault.WAITING) for _, _, note in self.modules)
        self.modules_button["text"] = f"Scanning, {left} left…" if left and self.worker else "Scan modules"

    def on_module(self, result):
        self.modules = [result if old[0] == result[0] else old for old in self.modules]
        self.show_modules()

    def on_scanned(self, _):
        self.modules_button["state"] = "normal"

    def pump(self):
        while not self.messages.empty():
            worker, kind, data = self.messages.get()
            if worker is self.worker:
                getattr(self, "on_" + kind)(data)
        self.after(100, self.pump)

    def on_tests(self, tests):
        self.tests = tests
        self.fill(self.test_results, test_rows(tests))
        self.show_injectors()
        self.count(self.test_results, sum(row[-1] == "OUTSIDE LIMITS" for row in tests or []))

    def toggle_recording(self):
        if self.recording:
            self.stop_recording()
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".csv", initialfile=f"recording-{datetime.now():%Y%m%d-%H%M}.csv")
        if not path or not self.worker:  # it may have disconnected while the dialog was open
            return
        try:
            self.recording = Recording(path, self.names, self.worker.port == SIMULATOR)
        except OSError as e:
            messagebox.showerror("Could not start recording", str(e))
            return
        self.record_button["text"] = "Stop recording"
        self.record_status["text"] = "Recording…"

    def open_graph(self):
        path = filedialog.askopenfilename(filetypes=[("Recordings", "*.csv")])
        if path:
            try:
                GraphWindow(self, path)
            except (OSError, ValueError, csv.Error) as e:
                messagebox.showerror("Could not open that recording", str(e))

    def stop_recording(self, error=None):
        recording, self.recording = self.recording, None
        try:
            recording.close()
        except OSError as e:
            error = error or e
        self.record_button["text"] = "Start recording…"
        self.record_status["text"] = f"Saved {recording.rows} rows to {recording.path.name}" + (
            f", then stopped: {error}" if error else "")

    def on_round(self, data):
        if self.recording:
            try:
                self.recording.add(*data)
            except OSError as e:  # disk full, drive unplugged...
                self.stop_recording(e)
            else:
                self.record_status["text"] = f"Recording to {self.recording.path.name}: {self.recording.rows} rows"

    def on_connected(self, names):
        self.names = names
        self.record_button["state"] = "normal"
        self.say("Connected. Reading the car…")
        self.cluster.missing.update(self.cluster.readings.keys() - set(names))
        for name in names:
            if name not in self.cluster.readings:
                self.more.insert("", "end", iid=name, values=(name, "—"))

    def on_info(self, info):
        self.info = info
        # Starting the engine can cut the connection, so keep the results if this is surely the same car.
        if not self.battery_table.get_children():
            if not info["vin"] or info["vin"] != self.battery_vin:
                self.battery = {}
            self.show_battery(next((s for s in battery.STEPS if s not in self.battery), "off"))
        if not self.worker.battery:
            self.battery_button["state"] = "normal"
        about = vin.describe(info["vin"])
        self.cluster.tell(status="Connected. Reading only.", light=info["light"],
                          car="\n".join(filter(None, (
                              info["engine"] or "Fuel not reported", f"VIN {info['vin'] or 'not available'}", about))))
        self.fill(self.readiness, readiness_rows(info["readiness"]))
        self.fill(self.freeze, freeze_rows(info["freeze"]))
        self.fill(self.codes, [])
        for kind in ("stored", "pending", "permanent"):
            found = info[kind]
            if found:
                rows = found
            else:
                rows = [("—", NO_PERMANENT if kind == "permanent" and found is None else codes_text(found)[0])]
            for row in rows:
                row = kind.capitalize(), *row
                self.codes.insert("", "end", values=row, image=self.images.get(look.mark((*row, "")[:3]), ""))
        self.count(self.codes, len({code for kind in ("stored", "pending", "permanent") for code, _ in info[kind] or []}))
        self.explain(self.codes)
        self.show_injectors()
        self.scan_button["state"] = self.save_button["state"] = "normal"
        if not self.worker.modules.is_set():
            self.modules_button["state"] = "normal"
        self.set_brand_button()

    def on_values(self, values):
        self.live.update(values)
        for name, value in values.items():
            self.show_value(name, value)

    def show_value(self, name, value):
        if name in self.cluster.readings:
            self.cluster.show(name, value)
        else:
            self.more.set(name, "Now", shown(name, value))

    def on_closed(self, error):
        self.worker = None
        self.stop_brand(CHOOSE)
        for name in (*self.cluster.readings, *self.more.get_children()):  # never leave old readings looking live
            self.show_value(name, None)
        self.port["state"] = "normal"
        self.cable["state"] = "readonly"
        self.connect_button.configure(text="Connect", state="normal")
        if self.recording:
            self.stop_recording()
        for button in (self.scan_button, self.modules_button, self.record_button, self.battery_button):
            button["state"] = "disabled"
        self.explain_battery()
        if self.modules:
            self.show_modules()
        self.say(error or "Disconnected.")
        if not self.info:  # nothing was read, so say what to do instead of showing empty tables
            self.problem["text"] = error or ""
            self.show_welcome(True)
            self.welcome_log_button.pack(anchor="w", pady=(8, 0))
            if error:
                self.say("Not connected.")

    def save(self):
        path = filedialog.asksaveasfilename(
            defaultextension=".txt", initialfile=f"report-{datetime.now():%Y%m%d-%H%M}.txt")
        if not path:
            return
        try:
            brand = self.brand and (self.brand[0], self.brand[1].values())
            Path(path).write_text(
                report_text(self.info, self.live, self.modules, self.tests, brand, self.battery), encoding="utf-8")
        except OSError as e:
            messagebox.showerror("Could not save the report", str(e))

    def save_log(self):
        path = filedialog.asksaveasfilename(
            defaultextension=".txt", initialfile=f"connection-log-{datetime.now():%Y%m%d-%H%M}.txt")
        if path:
            try:
                Path(path).write_text(connection_log.text(self.info and self.info["vin"]), encoding="utf-8")
            except OSError as e:
                messagebox.showerror("Could not save the log", str(e))

    def quit_app(self):
        if self.worker:
            self.worker.stop.set()
            self.worker.join(timeout=3)
        if self.recording:
            self.stop_recording()
        self.destroy()


def save_report(port, path):
    """Read the car once and save a report, without the window."""
    out, found = queue.Queue(), {}
    worker = Worker(port, False, out)
    worker.start()
    while "tests" not in found:
        _, kind, data = out.get()
        if kind == "closed":
            sys.exit(data)
        found[kind] = data
    worker.stop.set()
    worker.join()
    Path(path).write_text(report_text(found["info"], {}, tests=found["tests"]), encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--report"] and len(sys.argv) == 4:
        save_report(*sys.argv[2:])
    else:
        App().mainloop()
