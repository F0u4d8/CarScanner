# CarScanner

Reads engine fault codes, freeze frames, emissions readiness,
self-test results and live data from OBD-II cars, and records live data to a CSV file
that it can also draw as a graph. Read-only: it can't clear codes or change settings.

## Run

Needs Python with Tk (python.org builds include it).

    python3.14 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    .venv/bin/python app.py

Choose "Simulated car" under Connection to try it without a car. For a real car, pick the
adapter's port, or type `socket://ADDRESS:PORT` for a Wi-Fi adapter. Test while parked.

Cable types: ELM327 compatible adapters (most cars), and KKL cables (K-line, mostly before 2008).

**Open a graph…** shows a recording. `samples/` has a real 2017 drive in a Seat Leon to try it with.
More of them: https://doi.org/10.35097/1130. The app only draws them; it doesn't look for faults in them.

**Save connection log…** (on the Engine fault codes page, and after a failed connection) saves what the app asked and
what the car answered, with the VIN hidden. Send it along when a car or adapter doesn't work.

## Download

Get the Windows or Mac app from [Releases](https://github.com/F0u4d8/CarScanner/releases). It needs no Python.
The app isn't signed, so Windows and macOS warn about it the first time.

To publish a new version, update `RELEASE_NOTES.md`, then push a tag such as `v0.2.0`. GitHub builds and tests the apps first.

To read a car once and save a report without the window: `CarScanner.exe --report COM3 report.txt`

## Test

    .venv/bin/pip install -r requirements-dev.txt
    .venv/bin/python -m unittest -v

## Limits

- Fault codes from modules other than the engine: 20 common ones on Renault and Dacia only, on 11-bit
  500 kbit/s CAN with an ELM327 adapter. Modules that need a diagnostic session opened first will refuse,
  because the app only sends reads. Rare modules, and those on 29-bit addresses, are not scanned.
- Extra standard sensors: only those the car says it has. Few cars have more than a small part of them.
- Live data by make: 14 makes on 11-bit 500 kbit/s CAN, ELM327 adapters only. Many readings are untested,
  and some models have few. Modules other than the engine (7E0) are only asked while the car stands still.
  Readings that need a diagnostic session are left out.
- VIN details are hints. Model years are unreliable for European cars.
- Tested only against simulated cars so far, not on a real car.

## Licences

CarScanner's own code is GPL-2.0-only (see `LICENSE`), like python-OBD, which it uses. The data files keep their own licences:

Code meanings come from [OBDex](https://github.com/foerbsnavi/OBDex) (CC0). `build_codes.py` updates them.
Extra sensors and live data by make: vehicle signal definitions adapted from the [OBDb](https://github.com/OBDb), by OBDb
contributors, licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). `brand_live.json.gz`
stays under that licence. Changes: only plain reads on 11-bit addresses were kept, readings whose scale differs
between models are marked, and the fuel injection timing formula was corrected. OBDb asks you to email
obdb@clutch.engineering before you release a product with its data. `build_brands.py` updates them.
VIN details use [vininfo](https://github.com/idlesign/vininfo) (BSD-3-Clause).
The drive in `samples/` is unchanged from: Weber, Marc (2023), Automotive OBD-II Dataset, https://doi.org/10.35097/1130,
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
The simulated car in the app (`demo.py`) is CarScanner's own. The tests also use ELM327-emulator, which is CC BY-NC-SA:
install it for development only, and don't bundle it with the app.
