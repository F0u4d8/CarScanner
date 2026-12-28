"""Battery and charging test for 12-volt cars: three voltages, compared with usual limits.

The limits are cautious general ones, not from any car's maker. The voltage comes from the engine computer
or the adapter, so it can differ a little from the battery's own terminals.
"""
import statistics
import time

STEPS = {
    "off": ("Engine off", "Switch the engine, lights and heater off, then turn the ignition back on without starting. "
                          "For a true result, let the car rest for a few hours first."),
    "idle": ("Engine idling", "Put the car in neutral or park with the handbrake on, somewhere open to the air. "
                              "Start the engine and let it idle for a minute, with lights and heater off."),
    "load": ("Idling with lights and fan on", "Keep the engine idling. Switch on the headlights, the heater fan at full speed "
                                              "and the heated rear window."),
}
SECONDS = 5
RUNNING = 400  # rpm
UNSURE = "The car didn't report its engine speed, so check for yourself that the engine was as asked."
GOOD, CHECK, LOW, HIGH, UNJUDGED = "Good", "Check", "TOO LOW", "TOO HIGH", "Not judged"


def judge(step, volts):
    """(result, what it means)"""
    if volts > 18:
        return UNJUDGED, "This looks like a 24-volt vehicle. These limits are for 12 volts."
    if volts < 8:
        return UNJUDGED, "This is too low to be real while the car is answering. Measure with a multimeter."
    if step == "off":
        if volts > 12.9:
            return CHECK, "Higher than a rested battery, probably because it was just charged. Let it rest, then repeat."
        if volts >= 12.4:
            return GOOD, "The battery has enough charge. This can't show how worn it is; that needs a load tester."
        if volts >= 12.0:
            return CHECK, "The battery is only partly charged. Charge it fully, let it rest, then repeat."
        return LOW, "The battery is nearly flat. Charge it, then have it load tested before blaming anything else."
    if volts > 15.0:
        return HIGH, "This can damage the battery and electronics. Check the alternator's regulator and its wiring."
    good, low = (13.2, 12.8) if step == "idle" else (13.0, 12.6)
    if volts >= good:
        return GOOD, "The battery is being charged." if step == "idle" else "Charging keeps up with the extra demand."
    advice = ("Some newer cars lower the voltage on purpose, so confirm with a multimeter. "
              "Then check the belt, alternator, its cables and the ground straps.")
    if volts >= low:
        return CHECK, "Lower than usual. " + advice
    return LOW, "The battery may not be charging. " + advice


def measure(car, step, stopped=lambda: False):
    """{"volts", "result", "meaning", "source"}, or {"problem": why it couldn't be done}."""
    readings, unsure = [], False
    end = time.monotonic() + SECONDS
    while time.monotonic() < end and not stopped():
        speed = car.engine_speed()
        if speed is None:
            unsure = True
        elif step == "off" and speed > 0:
            return {"problem": "The engine is running. Switch it off, turn the ignition back on, then measure again."}
        elif step != "off" and speed < RUNNING:
            return {"problem": "The engine isn't running. Start it, let it idle, then measure again."}
        volts, source = car.voltage()
        if volts is not None:
            readings.append(volts)
        time.sleep(0.2)
    if len(readings) < 3:
        return {"problem": "I couldn't read the voltage. This does not mean the battery is fine. Use a multimeter."}
    volts = round(statistics.median(readings), 1)
    result, meaning = judge(step, volts)
    return {"volts": volts, "result": result, "meaning": f"{meaning} {UNSURE}" if unsure else meaning, "source": source}
