"""CarScanner: read fault codes and live data from a car. Read-only."""
import csv
import itertools
import queue
import socket
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from serial.tools import list_ports

import brand_live
import vin
from car import EXTRA_SIGNALS, LIVE, SENSORS, Car, CarError
from graph import GraphWindow
from meanings import details
from renault import LISTED

SIMULATOR = "Simulated car"
# The packaged app has no simulated car: the simulator's licence doesn't allow bundling it.
SIMULATORS = [] if getattr(sys, "frozen", False) else [SIMULATOR]
UNITS = {name: unit for name, _, unit in SENSORS} | {
    name: brand_live.UNITS.get(s.get("unit"), "") for name, s in EXTRA_SIGNALS.items()}
MAC_PORTS = ("/dev/cu.Bluetooth-Incoming-Port", "/dev/cu.debug-console")  # never a car adapter


def adapter_ports():
    return [p.device for p in list_ports.comports() if p.device not in MAC_PORTS]


CHOOSE = "Connect, then choose the make, model and module."
ELM, KKL = "ELM327 adapter", "KKL cable (older cars)"


def start_simulator(use_kkl=False):
    """Start the simulated car as its own process. Returns (process, address)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    script = Path(__file__).with_name("simulator.py")
    process = subprocess.Popen(
        [sys.executable, str(script), str(port), *(["kkl"] if use_kkl else [])],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    if process.stdout.readline().strip() != "ready":
        stop_simulator(process)
        raise CarError("The simulator didn't start. Run: pip install -r requirements-dev.txt")
    return process, f"socket://127.0.0.1:{port}"


def stop_simulator(process):
    process.terminate()
    process.wait(timeout=5)
    process.stdin.close()
    process.stdout.close()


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
    rows = []
    for name, codes, note in modules:
        if codes is None:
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
            found.setdefault(code, details(code, certain=not status.startswith(LISTED)))
    return found.values()


def report_text(info, live, modules=None, tests=None, brand=None):
    light = {True: "ON", False: "off", None: "unknown"}[info["light"]]
    lines = ["CarScanner report"]
    if info["simulated"]:
        lines.append("*** SIMULATED CAR - NOT REAL RESULTS ***")
    lines += [
        f"Codes read: {info['time']:%Y-%m-%d %H:%M:%S}",
        f"VIN: {info['vin'] or 'not available'}",
        f"What the VIN suggests: {vin.describe(info['vin']) or 'nothing'} (years are unreliable for European cars)",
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
    lines += ["", "ABS and airbag (Renault/Dacia)"]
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
    lines += ["", "Gearbox, body and other systems were not checked for fault codes."]
    return "\n".join(lines) + "\n"


class Worker(threading.Thread):
    """Owns the car connection, so a slow adapter never freezes the window."""

    def __init__(self, port, use_kkl, out):
        super().__init__(daemon=True)
        self.port, self.use_kkl, self.out = port, use_kkl, out
        self.stop, self.rescan, self.modules = (threading.Event() for _ in range(3))
        self.watch = None  # the brand_live.Watch to keep reading, if any

    def send(self, kind, data=None):
        self.out.put((self, kind, data))

    def run(self):
        car = simulator = None
        error = None
        try:
            port = self.port
            if port == SIMULATOR:
                simulator, port = start_simulator(self.use_kkl)
            car = Car(port, self.use_kkl)
            self.send("connected", [row[0] for row in car.live + car.more] + [
                s["name"] for _, signals in car.extra for s in signals])
            self.rescan.set()
            # The main readings every time, the others three at a time so the gauges stay quick.
            others = car.more + car.extra
            turn = itertools.cycle(others)
            while not self.stop.is_set():
                if self.rescan.is_set():
                    self.rescan.clear()
                    light, readiness = car.status()
                    self.send("info", {
                        "stored": car.stored_codes(), "pending": car.pending_codes(),
                        "permanent": car.permanent_codes(),
                        "light": light, "readiness": readiness,
                        "freeze": car.freeze_frame(), "vin": car.vin(),
                        "protocol": car.protocol, "time": datetime.now(),
                        "simulated": self.port == SIMULATOR})
                    self.send("tests", car.self_tests())
                if self.modules.is_set():
                    self.modules.clear()
                    self.send("modules", car.renault_modules())
                values = {}
                for row in car.live + list(itertools.islice(turn, min(3, len(others)))):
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
        finally:
            try:
                if car:
                    car.close()
            finally:
                if simulator:
                    stop_simulator(simulator)
                self.send("closed", error)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("CarScanner")
        self.messages = queue.Queue()
        self.worker = self.info = self.modules = self.tests = self.recording = None
        self.brand = None  # (model and module, {row id: (name, value, check)}) for the report
        self.names = []
        self.live = {}

        top = ttk.Frame(self, padding=12)
        top.pack(fill="x")
        ttk.Label(top, text="Cable type").pack(side="left")
        self.cable = ttk.Combobox(top, width=20, values=(ELM, KKL), state="readonly")
        self.cable.set(ELM)
        self.cable.pack(side="left", padx=8)
        ttk.Label(top, text="Connection").pack(side="left")
        # Editable, so a Wi-Fi adapter can be typed in: socket://192.168.0.10:35000
        self.port = ttk.Combobox(top, width=26, postcommand=self.list_ports)
        self.port.set((SIMULATORS or adapter_ports() or [""])[0])
        self.port.pack(side="left", padx=8)
        self.connect_button = ttk.Button(top, text="Connect", width=len("Disconnect"), command=self.toggle)
        self.connect_button.pack(side="left")
        self.save_button = ttk.Button(top, text="Save report…", command=self.save, state="disabled")
        self.save_button.pack(side="right")
        self.scan_button = ttk.Button(top, text="Read codes again", command=self.scan, state="disabled")
        self.scan_button.pack(side="right", padx=8)

        self.status = ttk.Label(self, padding=(12, 0), text="Not connected. Test while parked.")
        self.status.pack(fill="x")
        self.summary = ttk.Label(self, padding=(12, 4))
        self.summary.pack(fill="x")

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True, padx=12, pady=8)
        self.codes = self.add_table("Engine fault codes", ("Type", 90), ("Code", 90), ("Meaning", 500))
        self.module_codes = self.add_table(
            "ABS & airbag", ("Module", 80), ("Code", 100), ("Status", 170), ("Meaning", 420))
        self.details = {}
        self.add_details(self.codes)
        self.modules_button = ttk.Button(
            self.module_codes.master, text="Read ABS and airbag codes (Renault/Dacia only)",
            command=self.read_modules, state="disabled")
        self.modules_button.pack(side="top", anchor="w", pady=(0, 8), before=self.module_codes.bar)
        self.add_details(self.module_codes)
        self.readiness = self.add_table("Emissions readiness", ("Self-test", 260), ("Since codes were cleared", 400))
        self.test_results = self.add_table(
            "Self-test results", ("Monitor", 210), ("Test", 240), ("Value", 90), ("Limits", 140), ("Result", 130))
        self.freeze = self.add_table("Freeze frame", ("Reading", 260), ("When the fault was set", 400))
        self.more = self.add_table("More sensors", ("Sensor", 420), ("Now", 240))

        self.add_brand_tab()

        gauges = ttk.LabelFrame(self, text="Live data", padding=8)
        gauges.pack(fill="x", padx=12, pady=(0, 12))
        self.gauges = {}
        for i, (name, _, unit, low, high) in enumerate(LIVE):
            cell = ttk.Frame(gauges, padding=8)
            cell.grid(row=i // 4, column=i % 4, sticky="ew")
            gauges.columnconfigure(i % 4, weight=1)
            ttk.Label(cell, text=name).pack(anchor="w")
            value = ttk.Label(cell, text="—", font=("TkDefaultFont", 20))
            value.pack(anchor="w")
            bar = ttk.Progressbar(cell, maximum=high - low)
            bar.pack(fill="x")
            self.gauges[name] = (value, bar, unit, low, high)
        record = ttk.Frame(gauges, padding=(8, 4))
        record.grid(row=2, column=0, columnspan=4, sticky="ew")
        self.record_button = ttk.Button(
            record, text="Start recording…", command=self.toggle_recording, state="disabled")
        self.record_button.pack(side="left")
        ttk.Button(record, text="Open a graph…", command=self.open_graph).pack(side="left", padx=(8, 0))
        self.record_status = ttk.Label(record)
        self.record_status.pack(side="left", padx=8)

        self.update_idletasks()
        self.minsize(self.winfo_reqwidth(), self.winfo_reqheight())  # nothing cut off
        self.protocol("WM_DELETE_WINDOW", self.quit_app)
        self.after(100, self.pump)

    def add_table(self, title, *columns):
        frame = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(frame, text=title)
        table = ttk.Treeview(frame, columns=[c for c, _ in columns], show="headings", height=5)
        for column, width in columns:
            table.heading(column, text=column, anchor="w")
            table.column(column, width=width, stretch=column == columns[-1][0])
        bar = ttk.Scrollbar(frame, command=table.yview)
        table.configure(yscrollcommand=bar.set)
        table.bar = bar
        bar.pack(side="right", fill="y")
        table.pack(side="left", fill="both", expand=True)
        return table

    def add_brand_tab(self):
        self.brand_table = self.add_table(
            "Live data by make", ("Reading", 380), ("Now", 140), ("How sure", 250))
        frame, bar = self.brand_table.master, self.brand_table.bar
        choose = ttk.Frame(frame)
        choose.pack(side="top", fill="x", before=bar)
        self.make = ttk.Combobox(choose, width=16, values=brand_live.makes(), state="readonly")
        self.make.set("Choose the make")
        self.make.bind("<<ComboboxSelected>>", self.choose_make)
        self.make.pack(side="left", padx=(0, 8))
        self.model = ttk.Combobox(choose, width=22, state="disabled")
        self.model.bind("<<ComboboxSelected>>", self.choose_model)
        self.model.pack(side="left")
        self.module = ttk.Combobox(choose, width=22, state="disabled")
        self.module.pack(side="left", padx=8)
        self.brand_button = ttk.Button(
            choose, text="Start", width=6, command=self.toggle_brand, state="disabled")
        self.brand_button.pack(side="left")
        self.brand_status = ttk.Label(frame, text=CHOOSE)
        self.brand_status.pack(side="top", fill="x", pady=8, before=bar)
        ttk.Label(frame, text=brand_live.CREDIT + " Values may be wrong on your car.").pack(
            side="bottom", anchor="w", pady=(8, 0), before=bar)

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
        box = tk.Text(table.master, height=9, width=1, wrap="word", state="disabled", relief="flat",
                      font="TkDefaultFont", padx=8, pady=6)
        box.pack(side="bottom", fill="x", pady=(8, 0), before=table.bar)
        self.details[table] = box
        table.bind("<<TreeviewSelect>>", lambda _: self.explain(table))
        self.explain(table)

    def explain(self, table):
        text = "Click a code to see its common causes and symptoms." if table.get_children() else ""
        for row in table.selection():
            code = str(table.set(row, "Code"))
            if code[:1] in "PCBU" and code[1:2].isdigit():
                older = "Status" in table["columns"] and table.set(row, "Status").startswith(LISTED)
                text = details(code, certain=not older) + "\nGeneral guidance, not a diagnosis of this car."
        box = self.details[table]
        box["state"] = "normal"
        box.replace("1.0", "end", text)
        box["state"] = "disabled"

    def fill(self, table, rows):
        table.delete(*table.get_children())
        for row in rows:
            table.insert("", "end", values=row)
        if table in self.details:
            self.explain(table)

    def list_ports(self):
        self.port["values"] = [*SIMULATORS, *adapter_ports()]

    def toggle(self):
        if self.worker:
            self.worker.stop.set()
            self.connect_button["state"] = "disabled"
            self.status["text"] = "Disconnecting…"
            return
        port = self.port.get().strip()
        if not port:
            self.status["text"] = "Plug in the adapter, then choose it under Connection."
            return
        self.info = self.modules = self.tests = self.brand = None
        self.live = {}
        self.clear()
        self.save_button["state"] = "disabled"
        self.port["state"] = self.cable["state"] = "disabled"
        self.connect_button["text"] = "Disconnect"
        self.status["text"] = "Connecting… this can take up to a minute."
        self.worker = Worker(port, self.cable.get() == KKL, self.messages)
        self.worker.start()

    def clear(self):
        for table in (self.codes, self.module_codes, self.readiness,
                      self.test_results, self.freeze, self.more, self.brand_table):
            self.fill(table, [])
        self.summary["text"] = self.record_status["text"] = ""
        for name in self.gauges:
            self.show_value(name, None)

    def scan(self):
        self.scan_button["state"] = "disabled"
        self.worker.rescan.set()

    def read_modules(self):
        if not self.confirm_make("Renault") or not self.worker:  # it may have disconnected while the question was open
            return
        self.modules_button["state"] = "disabled"
        self.fill(self.module_codes, [("—", "", "Reading…", "")])
        self.worker.modules.set()

    def on_modules(self, modules):
        self.modules = modules
        self.fill(self.module_codes, module_rows(modules))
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
        kind = "SIMULATED car, not real results" if self.worker.port == SIMULATOR else "car"
        self.status["text"] = f"Connected to {kind}. Reading only."
        for name, (label, *_) in self.gauges.items():
            if name not in names:
                label["text"] = "Not supported"
        for name in names:
            if name not in self.gauges:
                self.more.insert("", "end", iid=name, values=(name, "—"))

    def on_info(self, info):
        self.info = info
        light = {True: "ON", False: "off", None: "unknown"}[info["light"]]
        about = vin.describe(info["vin"])
        self.summary["text"] = (f"VIN: {info['vin'] or 'not available'}{f' ({about})' if about else ''}"
                                f"     Engine warning light: {light}")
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
                self.codes.insert("", "end", values=(kind.capitalize(), *row))
        self.explain(self.codes)
        self.scan_button["state"] = self.save_button["state"] = "normal"
        if not self.worker.modules.is_set():
            self.modules_button["state"] = "normal"
        self.set_brand_button()

    def on_values(self, values):
        self.live.update(values)
        for name, value in values.items():
            self.show_value(name, value)

    def show_value(self, name, value):
        if name not in self.gauges:
            self.more.set(name, "Now", shown(name, value))
            return
        label, bar, unit, low, high = self.gauges[name]
        label["text"] = "—" if value is None else f"{value:.0f} {unit}"
        bar["value"] = 0 if value is None else min(max(value, low), high) - low

    def on_closed(self, error):
        self.worker = None
        self.stop_brand(CHOOSE)
        for name in (*self.gauges, *self.more.get_children()):  # never leave old readings looking live
            self.show_value(name, None)
        self.port["state"] = "normal"
        self.cable["state"] = "readonly"
        self.connect_button.configure(text="Connect", state="normal")
        if self.recording:
            self.stop_recording()
        self.scan_button["state"] = self.modules_button["state"] = self.record_button["state"] = "disabled"
        self.fill(self.module_codes, module_rows(self.modules) if self.modules else [])
        self.status["text"] = error or "Disconnected."

    def save(self):
        path = filedialog.asksaveasfilename(
            defaultextension=".txt", initialfile=f"report-{datetime.now():%Y%m%d-%H%M}.txt")
        if not path:
            return
        try:
            brand = self.brand and (self.brand[0], self.brand[1].values())
            Path(path).write_text(
                report_text(self.info, self.live, self.modules, self.tests, brand), encoding="utf-8")
        except OSError as e:
            messagebox.showerror("Could not save the report", str(e))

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
