"""Graphs of a recording: one strip per reading, each with its own scale. Opens CarScanner and KIT CSV files."""
import bisect
import csv
import re
import tkinter as tk
from datetime import datetime, time
from pathlib import Path
from tkinter import ttk

from look import ACCENT, GROUND, HOVER, INK, LINE as GRID, MUTED, PAPER as SURFACE

AXIS, LINE = MUTED, ACCENT
LEFT, RIGHT, TOP, BOTTOM, STRIP = 70, 16, 26, 14, 92  # pixels
GAP = 10  # seconds without a value before the line is broken
LIMIT = 200_000  # rows; hours of driving


def when(text):
    """Seconds, from a date and time or just a time."""
    text = text.strip()
    if "-" in text:
        return datetime.fromisoformat(text).timestamp()
    clock = time.fromisoformat(text)
    return clock.hour * 3600 + clock.minute * 60 + clock.second + clock.microsecond / 1e6


def load(path):
    """(simulated?, {reading: [(seconds, value), ...]}). Raises ValueError if it isn't a recording."""
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as file:
        rows = csv.reader(file)
        header = [name.replace("Â°", "°") for name in next(rows, [])]  # KIT's files have it garbled
        if "Time" not in header:
            raise ValueError("This isn't a recording: it has no Time column.")
        clock, source = header.index("Time"), header.index("Source") if "Source" in header else None
        skip = {clock, source, header.index("Seconds") if "Seconds" in header else None}
        series = {i: [] for i in range(len(header)) if i not in skip and header[i].strip()}
        start = last = None
        day, simulated = 0, False
        for count, row in enumerate(rows):
            if count >= LIMIT:
                raise ValueError(f"This recording is too long to show (over {LIMIT:,} rows).")
            try:
                now = when(row[clock]) + day
            except (ValueError, IndexError):
                continue
            if last is not None and now < last - 43200:  # times without a date, past midnight
                day += 86400
                now += 86400
            start, last = now if start is None else start, now
            simulated = simulated or source is not None and row[source] == "SIMULATED"
            for i, points in series.items():
                try:
                    points.append((now - start, float(row[i])))
                except (ValueError, IndexError):
                    pass  # empty, or a word such as "Closed loop"
    found = {re.sub(r"\s*\[(.*)\]$", r" (\1)", header[i].strip()): sorted(p) for i, p in series.items() if len(p) > 1}
    if not found:
        raise ValueError("There are no numbers to draw in this file.")
    return simulated, found


def clock_text(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes}:{seconds:02d}"


def thin(points, width):
    """At most a few points per pixel, keeping every peak and dip."""
    if len(points) <= width * 4:
        return points
    size, out = -(-len(points) // width), []
    for i in range(0, len(points), size):
        part = points[i:i + size]
        out += sorted({part[0], min(part, key=lambda p: p[1]), max(part, key=lambda p: p[1]), part[-1]})
    return out


class GraphWindow(tk.Toplevel):
    def __init__(self, parent, path):
        self.simulated, self.series = load(path)  # first, so a bad file opens no window
        super().__init__(parent, background=GROUND)
        self.title(f"CarScanner: {Path(path).name}")
        self.end = max(p[-1][0] for p in self.series.values()) or 1
        note = "SIMULATED CAR, not real results. " if self.simulated else ""
        ttk.Label(self, padding=(12, 8), text=f"{note}{Path(path).name}, {clock_text(self.end)} long. "
                  "Click readings on the left to show or hide them. Point at the graph for values.").pack(anchor="w")
        names = list(self.series)
        self.list = tk.Listbox(self, selectmode="multiple", exportselection=False, width=34, height=20,
                               background=SURFACE, foreground=INK, selectbackground=HOVER, selectforeground=INK,
                               borderwidth=8, relief="flat", highlightthickness=0, activestyle="none")
        self.list.insert("end", *names)
        self.list.selection_set(0, min(4, len(names)) - 1)
        self.list.bind("<<ListboxSelect>>", lambda _: self.draw())
        self.list.pack(side="left", fill="y", padx=(12, 0), pady=(0, 12))
        bar = ttk.Scrollbar(self)
        self.canvas = tk.Canvas(self, width=760, height=440, background=SURFACE, highlightthickness=0,
                                yscrollcommand=bar.set)
        bar["command"] = self.canvas.yview
        bar.pack(side="right", fill="y", pady=(0, 12))
        self.canvas.pack(side="left", fill="both", expand=True, padx=(12, 0), pady=(0, 12))
        self.canvas.bind("<Configure>", lambda _: self.draw())
        self.canvas.bind("<Motion>", self.point_at)
        self.canvas.bind("<Leave>", lambda _: self.canvas.delete("hover"))
        self.canvas.bind("<MouseWheel>", lambda e: self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        self.strips = []

    def x(self, seconds):
        return LEFT + seconds / self.end * (self.canvas.winfo_width() - LEFT - RIGHT)

    def draw(self):
        canvas = self.canvas
        canvas.delete("all")
        self.strips = []
        width = max(canvas.winfo_width() - LEFT - RIGHT, 50)
        names = [self.list.get(i) for i in self.list.curselection()]
        for n, name in enumerate(names):
            top = n * (TOP + STRIP + BOTTOM) + TOP
            points = self.series[name]
            low, high = min(v for _, v in points), max(v for _, v in points)
            pad = (high - low) * 0.05 or 1

            def y(value, bottom=top + STRIP, low=low - pad, span=high - low + 2 * pad):
                return bottom - (value - low) / span * STRIP

            canvas.create_text(LEFT, top - 6, text=name, anchor="sw", fill=INK)
            for value in dict.fromkeys((low, high)):
                canvas.create_line(LEFT, y(value), LEFT + width, y(value), fill=GRID)
                canvas.create_text(LEFT - 8, y(value), text=f"{value:.5g}", anchor="e", fill=MUTED)
            canvas.create_line(LEFT, top + STRIP, LEFT + width, top + STRIP, fill=AXIS)
            run = []
            for point in [*thin(points, width), None]:
                if run and (point is None or point[0] - run[-1][0] > GAP):
                    dots = [c for t, v in run for c in (self.x(t), y(v))]
                    if len(run) > 1:
                        canvas.create_line(*dots, fill=LINE, width=2, joinstyle="round")
                    else:
                        canvas.create_oval(dots[0] - 2, dots[1] - 2, dots[0] + 2, dots[1] + 2, fill=LINE, outline="")
                    run = []
                run.append(point)
            self.strips.append((name, points, top, y))
        bottom = len(names) * (TOP + STRIP + BOTTOM)
        if names:
            for part in range(5):
                anchor = ("w", "center", "center", "center", "e")[part]
                canvas.create_text(self.x(self.end * part / 4), bottom, anchor=anchor, fill=MUTED,
                                   text=clock_text(self.end * part / 4) + (" min:s" if part == 4 else ""))
        else:
            canvas.create_text(LEFT, 40, text="Click a reading on the left.", anchor="w", fill=MUTED)
        canvas["scrollregion"] = 0, 0, LEFT + width, bottom + 14

    def point_at(self, event):
        canvas = self.canvas
        canvas.delete("hover")
        width = canvas.winfo_width() - LEFT - RIGHT
        seconds = (event.x - LEFT) / max(width, 1) * self.end
        if not self.strips or not 0 <= seconds <= self.end:
            return
        canvas.create_line(event.x, 0, event.x, self.strips[-1][2] + STRIP, fill=AXIS, tags="hover")
        for _, points, top, y in self.strips:
            i = bisect.bisect(points, (seconds,))
            t, value = min(points[max(i - 1, 0):i + 1], key=lambda p: abs(p[0] - seconds))
            text = "no value here"
            if abs(t - seconds) <= GAP:
                canvas.create_oval(self.x(t) - 4, y(value) - 4, self.x(t) + 4, y(value) + 4,
                                   fill=LINE, outline=SURFACE, width=2, tags="hover")
                text = f"{value:.5g}"
            canvas.create_text(LEFT + width, top - 6, text=f"{text}  at {clock_text(seconds)}", anchor="se",
                               fill=INK, tags="hover")
