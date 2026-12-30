"""How CarScanner looks: colours, fonts, control styles and the instrument cluster."""
import math
import struct
import subprocess
import sys
import tkinter as tk
import tkinter.font as tkfont
import zlib
from tkinter import ttk


def prefers_dark():
    """Is this computer set to dark mode?"""
    try:
        if sys.platform == "win32":
            import winreg
            path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
                return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
        if sys.platform == "darwin":
            found = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True, text=True)
            return found.stdout.strip() == "Dark"
    except OSError:
        pass
    return False


WHITE = "#ffffff"
if prefers_dark():
    GROUND, PAPER, LINE, INK, MUTED = "#1a262b", "#223137", "#3d5059", "#e9f0f2", "#a0b2ba"
    PETROL, PETROL_DARK, ACCENT, HOVER = "#1a7a8f", "#22889e", "#7fd6e3", "#2f434b"
    RED, AMBER, GREEN = "#f27d6e", "#eab04b", "#6fc48f"  # as on a dashboard: act, check, fine
    DIAL, TRACK = "#0d2028", "#294650"
else:
    GROUND, PAPER, LINE, INK, MUTED = "#e9eff1", "#ffffff", "#ccd7db", "#14272f", "#566a73"
    PETROL, PETROL_DARK, ACCENT, HOVER = "#0b6475", "#084b58", "#0b6475", "#dce6e9"
    RED, AMBER, GREEN = "#c43325", "#b87400", "#2b7a4b"
    DIAL, TRACK = "#12303a", "#2a4d59"
GLOW, FAINT, LAMP = "#7fd6e3", "#a3bcc4", "#ffae1a"  # on the cluster, which is dark either way, like the real thing

# What a table cell says about the row. Anything else gets no dot, and "no answer" is never green.
MARKS = {
    "OUTSIDE LIMITS": RED, "Present now": RED,
    "NOT finished": AMBER, "NOT READ": AMBER, "Stored, not present now": AMBER, "Pending": AMBER, "Failed earlier": AMBER,
    "Finished": GREEN, "Within limits": GREEN, "No codes": GREEN,
    "Electrical fault": RED, "Uneven fuel or power": RED, "Misfiring": AMBER,
    "Good": GREEN, "Check": AMBER, "TOO LOW": RED, "TOO HIGH": RED,
}


def mark(row):
    """The colour of the dot beside a table row, or None."""
    kind, code, *rest = (*map(str, row), "", "")
    if kind in ("Stored", "Pending", "Permanent"):
        if code == "—":
            return GREEN if rest[0] == "None" else None
        return AMBER if kind == "Pending" else RED
    for cell in map(str, row):
        if cell.startswith(("NOT READ", "Listed")):
            return AMBER
        if cell in MARKS:
            return MARKS[cell]
    return None


def picture(size, pixel):
    """A square image with see-through parts. pixel(x, y) gives (red, green, blue, alpha)."""
    rows = b"".join(b"\0" + bytes(v for x in range(size) for v in pixel(x + .5, y + .5)) for y in range(size))
    parts = (b"IHDR", struct.pack(">2I5B", size, size, 8, 6, 0, 0, 0)), (b"IDAT", zlib.compress(rows)), (b"IEND", b"")
    return tk.PhotoImage(format="png", data=b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body)) for name, body in parts))


def rounded(fill, edge=None, radius=7, size=72, width=1.0):
    """A rounded box for ttk, which repeats its middle to fit: a small image would be slow. Tk has no rounded corners."""
    colors = [tuple(bytes.fromhex(c[1:])) for c in (fill, edge or fill)]
    middle = size / 2

    def pixel(x, y):
        dx, dy = (max(abs(v - middle) - (middle - radius), 0) for v in (x, y))
        depth = radius - math.hypot(dx, dy) if dx or dy else min(middle - abs(x - middle), middle - abs(y - middle))
        inside = min(max(depth - width + 0.5, 0), 1) if edge else 1
        color = (round(a * inside + b * (1 - inside)) for a, b in zip(*colors))
        return *color, round(255 * min(max(depth + 0.5, 0), 1))
    return picture(size, pixel)


def dot(color):
    red, green, blue = bytes.fromhex(color[1:])
    return picture(16, lambda x, y: (red, green, blue, round(255 * min(max(5 - math.hypot(x - 8, y - 8), 0), 1))))


def numerals(root):
    """DIN, the lettering of dashboards and road signs. Windows and macOS each have their own."""
    return next((f for f in ("DIN Alternate", "Bahnschrift") if f in tkfont.families(root)),
                tkfont.nametofont("TkDefaultFont").actual("family"))


def apply(root):
    """Style every control. The same on Windows and macOS, so both can be tested on one of them."""
    style = ttk.Style(root)
    style.theme_use("clam")
    body = tkfont.nametofont("TkDefaultFont")
    base = body.actual("size")
    fonts = root.fonts = {
        "bold": tkfont.Font(root, family=body.actual("family"), size=base, weight="bold"),
        "title": tkfont.Font(root, family=numerals(root), size=base + 9, weight="bold"),
        "brand": tkfont.Font(root, family=numerals(root), size=base + 5, weight="bold"),
    }
    root.configure(background=GROUND)
    style.configure(".", background=GROUND, foreground=INK, font=body, bordercolor=LINE, focuscolor=PETROL,
                    troughcolor=GROUND, lightcolor=PAPER, darkcolor=PAPER)
    style.configure("Paper.TFrame", background=PAPER)
    style.configure("Paper.TLabel", background=PAPER)
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("PaperMuted.TLabel", background=PAPER, foreground=MUTED)
    style.configure("Problem.TLabel", background=PAPER, foreground=RED, font=fonts["bold"])
    style.configure("Title.TLabel", background=PAPER, font=fonts["title"])
    style.configure("Brand.TLabel", font=fonts["brand"])

    images = root.images = {
        "plain": rounded(PAPER, LINE), "over": rounded(HOVER, LINE), "off": rounded(GROUND, LINE),
        "focus": rounded(PAPER, ACCENT, width=2), "main": rounded(PETROL), "main_over": rounded(PETROL_DARK),
        "main_focus": rounded(PETROL, INK, width=2), "nav": rounded(GROUND), "nav_on": rounded(PAPER),
        "nav_focus": rounded(GROUND, ACCENT, width=2), "nav_on_focus": rounded(PAPER, ACCENT, width=2),
        "arrow": picture(20, lambda x, y: (*bytes.fromhex(MUTED[1:]), round(255 * min(max(
            1.3 - abs(y - 12.5 + abs(x - 10)), 0), 1)) if abs(x - 10) < 5 else 0)),
        **{color: dot(color) for color in (RED, AMBER, GREEN)},
    }

    def element(name, normal, *states):
        style.element_create(name, "image", images[normal], *((*s, images[i]) for *s, i in states),
                             border=9, padding=0, width=20, height=20, sticky="nsew")

    element("Plain.box", "plain", ("disabled", "off"), ("pressed", "over"), ("focus", "focus"), ("active", "over"))
    element("Main.box", "main", ("disabled", "off"), ("pressed", "main_over"), ("focus", "main_focus"),
            ("active", "main_over"))
    element("Nav.box", "nav", ("disabled", "nav"), ("selected", "focus", "nav_on_focus"), ("selected", "nav_on"),
            ("focus", "nav_focus"), ("active", "over"))
    element("Field.box", "plain", ("disabled", "off"), ("focus", "focus"))

    style.element_create("Field.arrow", "image", images["arrow"], sticky="")

    def boxed(box, padding):
        return [(box, {"sticky": "nsew", "children": [
            (padding, {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})]})]

    style.layout("TButton", boxed("Plain.box", "Button.padding"))
    style.configure("TButton", padding=(16, 8), anchor="center")
    style.map("TButton", foreground=[("disabled", MUTED)], background=[])
    style.layout("Main.TButton", boxed("Main.box", "Button.padding"))
    style.configure("Main.TButton", foreground=WHITE, font=fonts["bold"])
    style.layout("Nav.TRadiobutton", boxed("Nav.box", "Radiobutton.padding"))
    style.configure("Nav.TRadiobutton", padding=(14, 9), anchor="w")
    style.map("Nav.TRadiobutton", background=[], foreground=[("disabled", MUTED), ("selected", ACCENT)], font=[("disabled", body), ("selected", fonts["bold"])])

    style.layout("TCombobox", [("Field.box", {"sticky": "nsew", "children": [
        ("Field.arrow", {"side": "right", "sticky": "ns"}),
        ("Combobox.padding", {"sticky": "nsew", "children": [("Combobox.textarea", {"sticky": "nsew"})]})]})])
    style.configure("TCombobox", padding=(12, 8), selectbackground=PAPER, selectforeground=INK)
    style.map("TCombobox", foreground=[("disabled", MUTED)])
    for name in ("Paper.TButton", "Paper.TCombobox"):  # on a page, so that the corners match it
        style.configure(name, background=PAPER)
    for option, value in (("background", PAPER), ("foreground", INK), ("selectBackground", PETROL),
                          ("selectForeground", WHITE), ("borderWidth", 0), ("font", body)):
        root.option_add(f"*TCombobox*Listbox.{option}", value)

    style.layout("Treeview", [("Treeview.treearea", {"sticky": "nsew"})])
    style.configure("Treeview", background=PAPER, fieldbackground=PAPER, foreground=INK, borderwidth=0, indent=0,
                    rowheight=round(body.metrics("linespace") * 1.9))
    style.map("Treeview", background=[("selected", HOVER)], foreground=[("selected", INK)])
    style.configure("Treeview.Heading", background=PAPER, foreground=MUTED, relief="flat", padding=(4, 6),
                    borderwidth=0)
    style.map("Treeview.Heading", background=[("active", PAPER)])
    style.layout("Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
        ("Vertical.Scrollbar.thumb", {"expand": 1, "sticky": "nsew"})]})])
    style.configure("Vertical.TScrollbar", background=LINE, troughcolor=PAPER, bordercolor=PAPER, lightcolor=LINE,
                    darkcolor=LINE, relief="flat", borderwidth=0, gripcount=0, arrowsize=10)
    style.map("Vertical.TScrollbar", background=[("disabled", PAPER), ("active", MUTED)],
              lightcolor=[("disabled", PAPER)], darkcolor=[("disabled", PAPER)])


class Cluster(tk.Canvas):
    """The dashboard: warning light and car on the left, two dials, then the other main readings with bars."""

    HEIGHT, INFO, DIALS = 206, 292, 190  # pixels: whole height, left part, each dial
    SWEEP, FROM = 270, 225  # degrees, as on a real rev counter

    def __init__(self, parent, readings):
        """readings: (name, unit, low, high). The first two become dials."""
        super().__init__(parent, height=self.HEIGHT, width=1040, background=DIAL, highlightthickness=0)
        self.readings = {name: (unit, low, high) for name, unit, low, high in readings}
        self.values, self.shown, self.missing = {}, {}, set()
        self.light = self.moving = None
        self.status = self.car = ""
        self.simulated = False
        family = numerals(self)
        plain = tkfont.nametofont("TkDefaultFont").actual()
        self.big, self.mid = (tkfont.Font(self, family=family, size=plain["size"] + n, weight="bold") for n in (17, 9))
        self.small = tkfont.Font(self, family=family, size=plain["size"] - 2)
        self.bold = tkfont.Font(self, family=plain["family"], size=plain["size"], weight="bold")
        self.bind("<Configure>", lambda _: self.draw())

    def tell(self, **facts):
        """Change status, car, light (True, False or None for unknown) or simulated."""
        vars(self).update(facts)
        self.draw()

    def show(self, name, value):
        """A new reading. The needle glides there; the number is always the real one."""
        self.values[name] = value
        if value is None:
            self.shown.pop(name, None)
        else:
            self.shown.setdefault(name, self.readings[name][1])
        if self.moving is None:
            self.moving = self.after(50, self.glide)

    def glide(self):
        self.moving = None
        going = False
        for name, now in self.shown.items():
            unit, low, high = self.readings[name]
            target = min(max(self.values[name], low), high)
            close = abs(target - now) < (high - low) / 200
            self.shown[name] = target if close else now + (target - now) * 0.45
            going = going or not close
        self.draw()
        if going:
            self.moving = self.after(50, self.glide)

    def text(self, name):
        value = self.values.get(name)
        return "—" if value is None else f"{value:.0f}"

    def draw(self):
        self.delete("all")
        self.draw_info()
        names = list(self.readings)
        for i, name in enumerate(names[:2]):
            self.draw_dial(name, self.INFO + self.DIALS * (i + 0.5), 108, 80)
        left = self.INFO + 2 * self.DIALS + 24
        wide = max((self.winfo_width() - left - 20) / 3, 90)
        for i, name in enumerate(names[2:]):
            self.draw_bar(name, left + i % 3 * wide, 34 + i // 3 * 84, wide - 22)

    def draw_info(self):
        lit = {True: LAMP, False: TRACK, None: TRACK}[self.light]
        engine = (0, 9, 5, 9, 5, 5, 10, 5, 10, 2, 7, 2, 7, 0, 17, 0, 17, 2, 14, 2, 14, 5, 19, 5, 22, 8, 25, 8, 25, 5,
                  28, 5, 28, 18, 25, 18, 25, 15, 22, 15, 22, 20, 11, 20, 7, 16, 5, 16, 5, 13, 2, 13, 2, 17, 0, 17)
        self.create_polygon([v + (22 if i % 2 == 0 else 24) for i, v in enumerate(engine)],
                            fill=lit if self.light else "", outline=lit, width=2)
        words = {True: "Engine light is on", False: "Engine light is off", None: "Engine light: not read"}[self.light]
        self.create_text(64, 35, text=words, anchor="w", font=self.bold, fill=LAMP if self.light else FAINT)
        wide, y = self.INFO - 40, 64
        for text, font, color in (
                ("Simulated car, not real results" if self.simulated else "", self.bold, LAMP),
                (self.status, "TkDefaultFont", WHITE), (self.car, "TkDefaultFont", FAINT)):
            if text:
                item = self.create_text(22, y, text=text, anchor="nw", width=wide, font=font, fill=color)
                y = self.bbox(item)[3] + 6

    def draw_dial(self, name, x, y, radius):
        unit, low, high = self.readings[name]
        box = x - radius, y - radius, x + radius, y + radius
        self.create_arc(*box, start=self.FROM, extent=-self.SWEEP, style="arc", width=9, outline=TRACK)
        steps, each = (8, 1) if high == 8000 else (6, 40)
        for i in range(steps + 1):
            angle = math.radians(self.FROM - self.SWEEP * i / steps)
            self.create_text(x + (radius - 19) * math.cos(angle), y - (radius - 19) * math.sin(angle),
                             text=i * each, font=self.small, fill=FAINT)
        if name in self.shown:
            part = (self.shown[name] - low) / (high - low)
            if part > 0:
                self.create_arc(*box, start=self.FROM, extent=-self.SWEEP * part, style="arc", width=9, outline=GLOW)
            angle = math.radians(self.FROM - self.SWEEP * part)
            self.create_line(*(v for r in (radius - 9, radius + 7) for v in (
                x + r * math.cos(angle), y - r * math.sin(angle))), fill=WHITE, width=4, capstyle="round")
        if name in self.missing:
            self.create_text(x, y, text="Not supported", fill=FAINT)
        else:
            self.create_text(x, y - 4, text=self.text(name), font=self.big, fill=WHITE)
            self.create_text(x, y + 21, text=unit, font=self.small, fill=FAINT)
        self.create_text(x, y + radius - 5, text=name if steps == 6 else "Engine, x1000", fill=FAINT, font=self.small)

    def draw_bar(self, name, x, y, wide):
        unit, low, high = self.readings[name]
        self.create_text(x, y, text=name, anchor="w", fill=FAINT)
        if name in self.missing:
            self.create_text(x, y + 25, text="Not supported", anchor="w", fill=FAINT)
            return
        item = self.create_text(x, y + 25, text=self.text(name), anchor="w", font=self.mid, fill=WHITE)
        if self.values.get(name) is not None:
            self.create_text(self.bbox(item)[2] + 5, y + 27, text=unit, anchor="w", fill=FAINT)
        at, y = lambda value: x + (value - low) / (high - low) * wide, y + 46
        zero = 0 if low == -high else low  # fuel trims go either way from the middle
        self.create_line(x, y, x + wide, y, fill=TRACK, width=5, capstyle="round")
        if name in self.shown:
            self.create_line(at(zero), y, at(self.shown[name]), y, fill=GLOW, width=5, capstyle="round")
        if zero != low:
            self.create_line(at(0), y - 6, at(0), y + 6, fill=FAINT)
