"""Check a packaged app against the simulated car: python check_build.py path/to/CarScanner.exe"""
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

import app
import simulator

program = Path(sys.argv[1]).resolve()
# Once over the network, as with a real adapter, and once with the simulated car inside the app.
process, address = simulator.start()
try:
    with tempfile.TemporaryDirectory() as folder:
        for port in (address, app.SIMULATOR):
            report = Path(folder, "report.txt")
            subprocess.run([program, "--report", port, report], check=True, timeout=120)
            text = report.read_text(encoding="utf-8")
            for expected in ("P0301: Cylinder 1 Misfire Detected", "UU1TESTCAR0000001", "Renault Dacia", "OUTSIDE LIMITS"):
                assert expected in text, f"{expected!r} is missing from:\n{text}"
            assert ("SIMULATED CAR" in text) == (port == app.SIMULATOR), text
finally:
    simulator.stop(process)

window = subprocess.Popen([program], start_new_session=True)
try:
    window.wait(timeout=10)
except subprocess.TimeoutExpired:
    # Still open, as it should be. The one-file app runs as two processes, so close both.
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(window.pid)], check=True)
    else:
        os.killpg(window.pid, signal.SIGKILL)
else:
    sys.exit(f"The window closed by itself, code {window.returncode}")
print("The packaged app works.")
