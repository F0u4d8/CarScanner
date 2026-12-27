"""What standard fault codes mean. Works offline.

Data: OBDex (https://github.com/foerbsnavi/OBDex), CC0-1.0.
"""
import gzip
import json
import re
from functools import lru_cache
from pathlib import Path

DIFFICULTY = {"easy": "usually easy", "medium": "usually moderate", "hard": "usually difficult",
              "shop_only": "usually a workshop job"}
# SAE J2012 leaves these ranges to the car makers.
MAKER = re.compile(r"P1|P3[0-3]|[BCU][12]")


@lru_cache(maxsize=1)
def _codes():
    return json.loads(gzip.decompress(Path(__file__).with_name("codes.json.gz").read_bytes()))


def lookup(code):
    """(title, causes, symptoms, difficulty, related codes), or None. Accepts C0035-13 as well as C0035."""
    return _codes().get(code[:5])


def title(code):
    found = lookup(code)
    if found:
        return found[0]
    return "Maker-specific code, no public meaning" if MAKER.match(code) else "No description available"


def details(code, certain=True):
    """A few lines about a code. certain=False: this module may use its own numbering."""
    found = lookup(code)
    if not found:
        return f"{code}: {title(code)}."
    name, causes, symptoms, difficulty, related = found
    lines = [f"{code}: {name}" if certain else
             f"{code}: possibly {name}. This older module may number its codes differently."]
    if causes:
        lines.append("Common causes, likeliest first: " + "; ".join(causes) + ".")
    if symptoms:
        lines.append("What you may notice: " + "; ".join(symptoms) + ".")
    if code[0] in "BC":
        repair = "This can involve brakes, steering or airbags, so leave the repair to a professional."
    elif re.match("P0[A-D]", code):
        repair = "This can involve high voltage, so leave the repair to a professional."
    else:
        repair = f"Repair: {DIFFICULTY[difficulty]}." if difficulty else ""
    seen = f"Related codes: {', '.join(related)}." if related and certain else ""
    if repair or seen:
        lines.append(f"{repair} {seen}".strip())
    return "\n".join(lines)
