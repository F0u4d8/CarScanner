"""What a VIN says about the car. Works offline, using vininfo (BSD licence)."""
import unicodedata
from datetime import date

from vininfo import Vin

from renault import looks_renault

FIXES = {"KMH": "Hyundai"}  # vininfo says Genesis, but most are Hyundais


def plain(text):
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def look_up(vin):
    """(maker or None, country or None, [possible model years]). Nothing here is certain."""
    try:
        found = Vin(vin)
        years = sorted(y for y in found.years if y <= date.today().year + 1)
        return FIXES.get(vin[:3]) or found.manufacturer or None, found.country or None, years
    except Exception:  # a VIN it can't read shouldn't stop the app
        return None, None, []


def describe(vin):
    maker, country, years = look_up(vin) if vin else (None, None, [])
    parts = [p for p in (maker, country) if p]
    if years:
        parts.append("model year possibly " + " or ".join(map(str, years)))
    return ", ".join(parts)


def matches(vin, make):
    """Does the VIN confirm this make? False can also mean "don't know"."""
    if make in ("Renault", "Dacia"):
        return looks_renault(vin)
    return bool(vin) and plain(make) in plain(look_up(vin)[0] or "")
