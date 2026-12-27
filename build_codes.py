"""Shrink OBDex's code list to codes.json.gz. Only needed to update the meanings.

Download https://foerbsnavi.github.io/OBDex/generic.min.json, then:
python build_codes.py generic.min.json
"""
import gzip
import json
import sys
from pathlib import Path


def likelihood(cause):
    return ("high", "medium", "low").index(cause["likelihood"])


codes = {
    c["code"]: [c["title"]["en"], [x["label"]["en"] for x in sorted(c.get("common_causes") or [], key=likelihood)],
                [x["en"] for x in c.get("symptoms") or []],
                (c.get("repair") or {}).get("difficulty"), c.get("related_codes") or []]
    for c in json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
}
for entry in codes.values():
    entry[4] = [code for code in entry[4] if code in codes]
data = json.dumps(codes, ensure_ascii=False, separators=(",", ":")).encode()
Path(__file__).with_name("codes.json.gz").write_bytes(gzip.compress(data, 9, mtime=0))
print(len(codes), "codes")
