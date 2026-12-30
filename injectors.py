"""Which injector to look at first, from codes and misfire counts the app has already read. Asks the car nothing.

This is evidence, not proof: a misfire can just as well come from a spark plug, coil, valve or low compression.
"""
import re

ELECTRICAL, FUEL, MISFIRE, CHECK = "Electrical fault", "Uneven fuel or power", "Misfiring", "Check"
FEW, NOTHING, UNKNOWN = "A few misfires", "Nothing found", "Not known"
MANY = 20  # misfires in one drive worth following up. Our own estimate: makers' limits differ
SHARED = {  # codes that can affect every injector
    "P0200", "P062D", *(f"P{n}" for n in range(2146, 2158)),  # injector circuit, driver and supply voltage
    "P0087", "P0088", "P0093", "P0171", "P0172", "P0174", "P0175", "P0300",  # fuel pressure, mixture, random misfire
}
CAREFUL = ("Never unplug an injector or touch its wires while the engine runs: some use dangerous voltage. "
           "Never loosen a high-pressure fuel pipe while it runs or just after.")
ADVICE = {
    ELECTRICAL: "With the engine off, check this injector's connector and wires. Then compare its resistance with the "
                "others and the repair manual. A wiring fault is as likely as a bad injector. " + CAREFUL,
    CHECK: "These codes can affect every cylinder. Check the shared causes first: injector fuse, relay and supply wire, "
           "fuel pressure and filter, and air leaks. " + CAREFUL,
    FEW: "A few misfires are often normal. Repeat after another drive and see if the number grows.",
    NOTHING: "Nothing points to this injector. That doesn't prove it is good: a slightly dirty or leaking one often sets no code.",
    UNKNOWN: "The car didn't give enough to judge. This does not mean the injectors are fine.",
}
PETROL = ("Swap the spark plug, or the coil, with another cylinder. If the fault moves with it, that part is bad. "
          "If it stays, test the injector and the compression. ")
DIESEL = "Do a leak-off (return flow) test to compare the injectors, then test the compression. "


def advice(result, engine):
    if result in ADVICE:
        return ADVICE[result]
    diesel, petrol = "diesel" in (engine or "").lower(), "petrol" in (engine or "").lower()
    return (DIESEL if diesel else PETROL if petrol else f"On petrol: {PETROL}On diesel: {DIESEL}") + CAREFUL


def circuit_codes(cylinder):
    first = 261 + 3 * (cylinder - 1)
    return {f"P02{cylinder:02d}", f"P0{first}", f"P0{first + 1}"}


def balance_code(cylinder):
    return f"P0{263 + 3 * (cylinder - 1)}"


def misfires(tests):
    """{cylinder: misfires in the last or current drive, or None if not read}"""
    counts = {}
    for monitor, test, value, *_, result in tests or []:
        if found := re.fullmatch(r"Misfire Cylinder (\d+) Data", monitor):
            counts.setdefault(int(found[1]), None)
            if test.startswith("Misfire counts for last/current") and result != "Not run yet":
                counts[int(found[1])] = int(float(value))
    return counts


def check(info, tests=None, modules=None, readings=()):
    """[(cylinder, result, evidence)]. readings: (name, value) pairs from "Live data by make"."""
    codes = {}  # {code: where it was listed}
    for kind in ("stored", "pending", "permanent"):
        for code, _ in info[kind] or []:
            codes.setdefault(code, []).append(kind)
    for name, found, _ in modules or []:
        for code, *_ in (found or []) if name.startswith("Engine") else []:
            codes.setdefault(code[:5], ["maker's list"])
    counts = misfires(tests)
    named = {n for n in range(1, 13) if codes.keys() & (circuit_codes(n) | {balance_code(n), f"P03{n:02d}"})}

    def listed(wanted):
        return [f"{code} ({', '.join(codes[code])})" for code in sorted(codes.keys() & wanted)]

    rows = []
    shared = listed(SHARED)
    if shared:
        rows.append(("All cylinders", CHECK, ", ".join(shared)))
    for n in sorted(counts.keys() | named):
        electrical, balance, misfire = listed(circuit_codes(n)), listed({balance_code(n)}), listed({f"P03{n:02d}"})
        count = counts.get(n)
        result = (ELECTRICAL if electrical else FUEL if balance else MISFIRE if misfire or (count or 0) >= MANY
                  else FEW if count else UNKNOWN if info["stored"] is None or count is None else NOTHING)
        evidence = electrical + balance + misfire or ["No codes" if info["stored"] is not None else "Codes not read"]
        evidence.append("misfire count not available" if count is None else f"{count} misfires in the last drive")
        evidence += [f"{name}: {value}" for name, value in readings
                     if value != "—" and re.search(rf"cylinder {n}\b", name, re.I)
                     and re.search("inject|fuel|balance", name, re.I)]
        rows.append((f"Cylinder {n}", result, ", ".join(evidence)))
    if not counts and not named:
        rows.append(("Each cylinder", UNKNOWN, "The car gave no codes or misfire counts for single cylinders."))
    return rows
