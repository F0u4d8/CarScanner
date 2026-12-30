Reads engine fault codes, live data, freeze frames and more from OBD-II cars. Read-only: it can't clear codes or change settings.

**This is an early version, tested only against simulated cars. It has not been tried on a real car or with a real adapter yet.**
Don't use it to decide whether brakes or airbags are safe.

## New in this version

- **Connection log**: saves what the app asked and what the car or adapter answered, to help find out why a connection fails. Look for **Save connection log…** on the Engine fault codes page, or on the start page after a failed connection. The VIN is hidden. The log stays on your computer unless you share it.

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
