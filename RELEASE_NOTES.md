Reads engine fault codes, live data, freeze frames and more from OBD-II cars. Read-only: it can't clear codes or change settings.

**This is an early version, tested only against simulated cars. It has not been tried on a real car or with a real adapter yet.**
Don't use it to decide whether brakes or airbags are safe.

## New in this version

- **Module scan** for Renault and Dacia: fault codes from 20 modules, including ABS, airbag, gearbox, dashboard, body computer and climate. It needs an ELM327 adapter. Some modules refuse, and rare ones are not covered.
- **Battery and charging test** for 12-volt cars: three guided voltage checks. The limits are general ones, so confirm a bad result with a multimeter.
- **Fuel rail pressure** in bar, updated about every second, with the target and the difference if the car gives both.
- **Fuel type** on the dashboard and in reports, if the car reports it.

## Download

| Computer | File |
|---|---|
| Windows, 64-bit | `CarScanner-Windows.zip` |
| Mac with an M1 chip or newer | `CarScanner-Mac-Apple-Silicon.zip` |
| Mac with an Intel chip | `CarScanner-Mac-Intel.zip` |

You don't need Python. To try it without a car, choose **Simulated car** under Connection. For a real car you need an ELM327-type OBD adapter, or a KKL cable for older cars.

## First start

The app isn't signed, so your computer will warn you the first time.

- **Windows:** unzip it, open `CarScanner.exe`, then choose **More info** and **Run anyway**.
- **Mac:** unzip it and open `CarScanner.app`. When it is blocked, go to **System Settings > Privacy & Security** and choose **Open Anyway**.

Park before you connect.

## Credits

Code: GPL-2.0-only. Vehicle signal definitions adapted from the [OBDb](https://github.com/OBDb), by OBDb contributors, CC BY-SA 4.0.
Code meanings from [OBDex](https://github.com/foerbsnavi/OBDex), CC0. Details are in the README.
