#!/usr/bin/env python3
"""Generate device/lang/zh-Hant (Taiwan Traditional Chinese) from device/lang/zh.

  * settings.rml: text replacements from tools/hant_pairs.json
  * fht_settings: in-place UTF-8 string replacement inside the zh-patched binary.
    zh-Hant strings must fit in the original bytes; shorter ones are NUL padded
    (C string ends at NUL, so the UI shows the right text).
  * simhei.ttf: copied as-is (the shared font covers the traditional glyphs used)

Run:  python3 tools/make_hant.py
"""
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ZH = ROOT / "device" / "lang" / "zh"
HANT = ROOT / "device" / "lang" / "zh-Hant"
PAIRS = json.loads((ROOT / "tools" / "hant_pairs.json").read_text(encoding="utf-8"))


def main():
    HANT.mkdir(parents=True, exist_ok=True)
    # ---- rml
    rml = (ZH / "settings.rml").read_text(encoding="utf-8")
    # longest first, otherwise a short pair (e.g. 开启) would break a longer one
    for zh in sorted(PAIRS, key=lambda s: -len(s)):
        rml = rml.replace(zh, PAIRS[zh])
    (HANT / "settings.rml").write_text(rml, encoding="utf-8")

    # ---- binary: longest source string first
    data = bytearray((ZH / "fht_settings").read_bytes())
    replaced = 0
    missing = []
    padded = []
    for zh in sorted(PAIRS, key=lambda s: -len(s.encode("utf-8"))):
        hant = PAIRS[zh]
        zb = zh.encode("utf-8")
        hb = hant.encode("utf-8")
        if len(hb) > len(zb):
            missing.append((zh, hant, "longer"))
            continue
        if hb == zb:
            continue
        idx = 0
        hit = False
        while True:
            i = data.find(zb, idx)
            if i < 0:
                break
            data[i:i + len(zb)] = hb + b"\x00" * (len(zb) - len(hb))
            idx = i + len(zb)
            hit = True
        if hit:
            replaced += 1
        else:
            missing.append((zh, hant, "not found"))
    (HANT / "fht_settings").write_bytes(bytes(data))
    if (ZH / "simhei.ttf").is_file():
        shutil.copy2(ZH / "simhei.ttf", HANT / "simhei.ttf")
    print("zh-Hant generated: rml strings + %d binary strings; missing/too long: %s" % (replaced, missing))
    return 0 if not [m for m in missing if m[2] == "longer"] else 1


if __name__ == "__main__":
    sys.exit(main())
