"""Simulated car made with somebody else's ELM327 emulator. For tests only: the app has its own, in demo.py.

Its licence doesn't allow shipping it. By hand: python simulator.py [port] [kkl]. Stops when stdin closes.
With "kkl" it acts like an older car on a KKL cable instead of an ELM327 adapter.
"""
import socket
import subprocess
import sys
import time

import elm.elm
from elm import kline, obd_message

elm.elm.setup_logging = lambda: None  # otherwise it writes elm.log wherever you run it


def reply(request, data):
    size = f"{len(bytes.fromhex(data)):02X}"
    return {"Request": f"^{request}" + obd_message.ELM_FOOTER, "Descr": "CarScanner", "Priority": 1,
            "Response": obd_message.HD("7E8") + obd_message.SZ(size) + obd_message.DT(data)}


# Saved when P0301 was set. The second page lists only fuel level.
FREEZE = {
    "020000": "42 00 00 5E 38 00 01", "022000": "42 20 00 00 02 00 00",
    "020200": "42 02 00 03 01", "020400": "42 04 00 80", "020500": "42 05 00 7B",
    "020600": "42 06 00 88", "020700": "42 07 00 78", "020B00": "42 0B 00 26",
    "020C00": "42 0C 00 1A F8", "020D00": "42 0D 00 32", "022F00": "42 2F 00 80",
}


def module_reply(address, request, line):
    return {"Request": f"^{request}$", "Descr": "CarScanner", "Priority": 1, "Header": address,
            "Response": "".join(obd_message.ST(part) for part in line.split("|"))}


# A newer ABS module (two codes) and an older airbag module (one code). The others are as in demo.py.
MODULES = {
    "ENGINE": module_reply("7E0", "1902AF", "7E8 10 0B 59 02 AF 03 01 00|7E8 21 2F 01 33 00 2F 00 00"),
    "DASHBOARD": module_reply("743", "1902AF", "763 07 59 02 AF C1 00 87 28"),
    "BODY": module_reply("745", "1902AF", "765 03 59 02 AF"),
    "CLIMATE_NEW": module_reply("744", "1902AF", "764 03 7F 19 11"),
    "CLIMATE_OLD": module_reply("744", "17FF00", "764 03 7F 17 22"),
    "ABS": module_reply("740", "1902AF", "760 10 0B 59 02 AF 40 35 13|760 21 2F 40 40 12 28 00 00"),
    "AIRBAG_NEW": module_reply("752", "1902AF", "772 03 7F 19 11"),
    "AIRBAG_OLD": module_reply("752", "17FF00", "772 05 57 01 90 01 4F"),
}

# Live data, as a parked car with a warm engine would give it. Everything else is refused.
LIVE = {
    ("740", "012F"): "760 04 62 01 2F 7E", ("740", "4B00"): "760 05 62 4B 00 00 00",
    ("740", "4B01"): "760 05 62 4B 01 00 00", ("740", "4B02"): "760 05 62 4B 02 00 00",
    ("740", "4B03"): "760 05 62 4B 03 00 00", ("740", "4B04"): "760 05 62 4B 04 00 00",
    ("7E0", "2001"): "7E8 05 62 20 01 0D F2", ("7E0", "2002"): "7E8 05 62 20 02 0D 48",
    ("713", "1800"): "77D 05 62 18 00 00 00", ("713", "1801"): "77D 05 62 18 01 00 00",  # a VW's ABS
    ("7E0", "2003"): "7E8 05 62 20 03 00 00", ("7E0", "2005"): "7E8 05 62 20 05 05 78",
}
for (address, number), line in LIVE.items():
    MODULES[f"LIVE_{address}_{number}"] = module_reply(address, "22" + number, line)
for address, answer in (("740", "760"), ("7E0", "7E8"), ("713", "77D")):
    MODULES[f"REFUSED_{address}"] = {
        **module_reply(address, "2[12](?:..)+", f"{answer} 03 7F 22 31"), "Priority": 9}


class Wire:
    """The KKL cable: a network connection that looks like a serial port to the simulator."""

    in_waiting = 0

    def __init__(self, server):
        self.link, _ = server.accept()
        self.link.settimeout(kline.KLINE_IDLE_TIMEOUT)

    def read(self, _):
        try:
            data = self.link.recv(64)
        except TimeoutError:
            return b""
        if not data:
            raise ConnectionError("closed")
        return data

    def write(self, data):
        self.link.sendall(data)

    def close(self):
        self.link.close()


def start(use_kkl=False):
    """Start it as its own process. Returns (process, address)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    process = subprocess.Popen([sys.executable, __file__, str(port), *(["kkl"] if use_kkl else [])],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    if process.stdout.readline().strip() != "ready":
        stop(process)
        raise RuntimeError("The simulator didn't start. Run: pip install -r requirements-dev.txt")
    return process, f"socket://127.0.0.1:{port}"


def stop(process):
    process.terminate()
    process.wait(timeout=5)
    process.stdin.close()
    process.stdout.close()


def main(port, kkl=False):
    replies = {request: reply(request, data) for request, data in FREEZE.items()}
    replies["0101"] = reply("0101", "41 01 82 07 A1 01")  # catalyst test not finished
    # Catalyst just below its minimum, and 42 misfires on cylinder 1, to match the codes.
    replies["0621"] = module_reply("7E0", "0621", "7E8 10 0A 46 21 A9 86 02 90|7E8 21 02 D0 7F FF 00 00 00")
    replies["06A2"] = module_reply(
        "7E0", "06A2", "7E8 10 13 46 A2 0B 24 00 05|7E8 21 00 00 FF FF A2 0C 24|7E8 22 00 2A 00 00 FF FF 00")
    replies["010D"] = reply("010D", "41 0D 00")  # parked
    replies["0902"] = module_reply(  # made-up Dacia VIN: UU1TESTCAR0000001
        "7E0", "0902", "7E8 10 14 49 02 01 55 55 31|7E8 21 54 45 53 54 43 41 52|7E8 22 30 30 30 30 30 30 31")
    replies["0120"] = reply("0120", "41 20 B0 1F F0 15")
    replies["0123"] = reply("0123", "41 23 02 44")  # fuel rail: 58 bar
    # Extra sensors: fuel rail (58 bar, target 60), torque, boost pressure (one turbo) and exhaust temperature (one probe), odometer.
    for request, line in {
        "0160": "7E8 06 41 60 E0 09 01 01", "0161": "7E8 03 41 61 A5", "0162": "7E8 03 41 62 9B",
        "0163": "7E8 04 41 63 00 FA", "01A0": "7E8 06 41 A0 04 00 00 00", "01A6": "7E8 06 41 A6 00 12 D6 87",
        "016D": "7E8 10 0D 41 6D 03 02 58 02|7E8 21 44 00 00 00 00 00 00",
        "0170": "7E8 10 0C 41 70 03 12 C0 12|7E8 21 80 00 00 00 00 00",
        "0178": "7E8 10 0B 41 78 01 0F 3C 00|7E8 21 00 00 00 00 00 00",
    }.items():
        replies[request] = module_reply("7E0", request, line)
    # The simulator's own versions of these would win otherwise.
    for section in obd_message.ObdMessage.values():
        for key in [k for k, v in section.items() if v.get("Request", "").startswith(("^010D", "^0120", "^0123", "^0902", "^0160", "^01A0", "^01A6"))]:
            del section[key]
    obd_message.ObdMessage["car"].update(replies)
    obd_message.ObdMessage["car"].update(MODULES)
    obd_message.DTC_STORED[:] = ["0133", "0301"]  # P0133, P0301
    obd_message.DTC_PENDING[:] = ["0420"]
    obd_message.DTC_PERMANENT[:] = ["0301"]
    if kkl:
        server = socket.create_server(("127.0.0.1", port))

        def open_wire(self):
            self.fd = Wire(server)
            return True

        kline.KLineServer.open = open_wire
        car = elm.elm.Elm(kline_port="kkl")
    else:
        car = elm.elm.Elm(net_port=port)
    car.__enter__()
    deadline = time.monotonic() + 5
    while car.threadState != car.THREAD.ACTIVE or not (kkl or car.sock_inet):
        if time.monotonic() > deadline or not car.thread.is_alive():
            sys.exit(f"Simulator could not open port {port}")
        time.sleep(0.05)
    car.set_sorted_obd_msg("car")
    print("ready", flush=True)
    sys.stdin.read()


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 35000, "kkl" in sys.argv[2:])
