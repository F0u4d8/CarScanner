"""Shrink OBDb's readings to brand_live.json.gz. Only needed to update them.

From https://github.com/OBDb, save signalsets/v3/default.json of each repository you want
(Renault-Clio, Peugeot-208, SAEJ1979...) in one folder as <repository>.json, then:
python build_brands.py that_folder

Left out: anything that needs a diagnostic session (OBDb's "din"), because that is more
than a read, and modules on 29-bit or unusual addresses.
"""
import gzip
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

KNOWN = {"hdr", "rax", "cmd", "signals", "freq", "fcm1", "dbg", "dbgfilter", "filter"}
NAMES = {"VauxhallOpel": "Opel", "Citroen": "Citroën"}
# Makes that share modules, so their readings can be compared with each other.
FAMILY = {"Dacia": "Renault", "Audi": "Volkswagen", "Seat": "Volkswagen", "Skoda": "Volkswagen",
          "Kia": "Hyundai", "Citroen": "Peugeot", "VauxhallOpel": "Peugeot"}

# --- standard sensors ---
# Readiness and which sensors exist are shown elsewhere. The rest are fixed limits.
SKIP = {"01", "02", "13", "1C", "1D", "41", "4F", "50", "5F"}
FLAGS = {  # "is this supported?" bits whose names don't match their readings
    "GEAR_RCMD": "GEAR_SUP", "GPL_STAT": "GPL_SUP", "N/G_STAT": "N/G_SUP", "N/D_STAT": "N/D_SUP",
    "PTO_STAT_AUX": "PTO_SUP", "TAC_A_CMD": "CTAC_A_SUP", "TP_A_REL": "RTP_A_SUP",
    "TAC_B_CMD": "CTAC_B_SUP", "TP_B_REL": "RTP_B_SUP",
}
# OBDb has -38665 here, which can't give its own limits of -210 to 302. SAE: raw / 128 - 210.
FIXES = {"FUEL_TIMING": {"add": -210}}


def standard(commands):
    rows, used = [], set()
    for c in commands:
        pid = c["cmd"]["01"]
        flags = {s["id"]: s["fmt"]["bix"] if "bix" in s["fmt"] else 0
                 for s in c["signals"] if s["id"].endswith("_SUP")}
        readings, paired = [], set()
        for s in c["signals"]:
            if s["id"] in flags:
                continue
            flag = FLAGS.get(s["id"], s["id"] + "_SUP")
            paired.add(flag)
            name = s["name"].strip().replace("\u00a0", " ")
            if name in used:
                name += f" [{pid}]"
            used.add(name)
            if not s.get("hidden"):
                readings.append({"name": name, **s["fmt"], **FIXES.get(s["id"], {}),
                                 **({"flag": flags[flag]} if flag in flags else {})})
        # A flag we can't match means we can't tell which readings are real.
        if pid not in SKIP and readings and not set(flags) - paired:
            rows.append({"ask": "01" + pid, "signals": readings})
    return rows


# --- brands ---

def usable(command):
    # Any key not listed above changes how the module must be spoken to, so skip those.
    (service, _), = command["cmd"].items()
    return (set(command) <= KNOWN and re.fullmatch("[67][0-9A-F]{2}", command["hdr"])
            and command["hdr"] != "7DF" and service in ("21", "22"))  # 7DF asks every module at once


def scale(fmt):
    return fmt.get("mul", 1) / fmt.get("div", 1), fmt.get("sign", False), str(fmt.get("map"))


def place(row, signal):
    return row["tx"], row["ask"], signal.get("bix", 0), signal["len"]


sets = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(sys.argv[1]).glob("*.json"))}
extra = standard(sets.pop("SAEJ1979")["commands"])

replies, scales = defaultdict(set), defaultdict(set)
for repo, data in sets.items():
    family = FAMILY.get(repo.split("-")[0], repo.split("-")[0])
    for c in filter(usable, data["commands"]):
        if "rax" in c:
            replies[family, c["hdr"]].add(c["rax"])


def reply_id(family, address):
    """Where the module answers when OBDb leaves it out. None if we can't be sure."""
    known = replies[family, address]
    if len(known) == 1:
        return next(iter(known))
    if not known and re.fullmatch("7E[0-7]", address):
        return f"{int(address, 16) + 8:X}"  # fixed by the OBD standard
    if not known and family == "Renault":
        return f"{int(address, 16) + 0x20:X}"
    return None


makes, skipped = defaultdict(dict), 0
for repo, data in sets.items():
    make, model = repo.split("-", 1)
    family, rows = FAMILY.get(make, make), []
    for c in filter(usable, data["commands"]):
        (service, number), = c["cmd"].items()
        rx = c.get("rax") or reply_id(family, c["hdr"])
        if not rx or not re.fullmatch("[67][0-9A-F]{2}", rx):
            skipped += 1
            continue
        limit = c.get("filter", {})
        rows.append({
            "tx": c["hdr"], "rx": rx, "ask": service + number, "tested": not c.get("dbg", False),
            **({"years": limit} if limit else {}),
            "signals": [{"name": s["name"], **s["fmt"]} for s in c["signals"] if not s.get("hidden")]})
        for s in rows[-1]["signals"]:
            scales[family, *place(rows[-1], s)].add(scale(s))
        if not rows[-1]["signals"]:
            rows.pop()
    # A module answers from one address. Drop the odd entries that say otherwise.
    usual = {tx: Counter(r["rx"] for r in rows if r["tx"] == tx).most_common(1)[0][0] for tx in {r["tx"] for r in rows}}
    skipped += sum(r["rx"] != usual[r["tx"]] for r in rows)
    rows = [r for r in rows if r["rx"] == usual[r["tx"]]]
    if rows:
        makes[NAMES.get(make, make)][model.replace("-", " ").replace("E Tech", "E-Tech")] = family, rows

# Models share most readings, so store each different one once.
table, models = {}, defaultdict(dict)
for make, found in makes.items():
    for model, (family, rows) in found.items():
        for row in rows:
            for s in row["signals"]:
                # Not a majority vote: models copy each other, and for wheel speed most have it wrong.
                if len(scales[family, *place(row, s)]) > 1:
                    s["disputed"] = True
        models[make][model] = [table.setdefault(json.dumps(r, ensure_ascii=False), len(table)) for r in rows]
data = {"standard": extra, "makes": models, "rows": [json.loads(r) for r in table]}
packed = gzip.compress(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode(), 9, mtime=0)
Path(__file__).with_name("brand_live.json.gz").write_bytes(packed)
print(len(extra), "standard requests;", len(models), "makes,", sum(map(len, models.values())), "models,",
      len(table), "different requests;", skipped, "skipped without a clear reply address;", len(packed) // 1024, "KB")
