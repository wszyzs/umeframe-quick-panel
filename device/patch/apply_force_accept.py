#!/usr/bin/env python3
"""Force/Permanently Enable side: the first accepted seed shows immediately (skip the hidden guess wait).
Usage: python3 apply_force_accept.py <source tree root>
"""
import sys
from pathlib import Path
root = str(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("."))

# backend.h: new fallback field for forced sides
p = root + "/src/backends/backend.h"
t = open(p, encoding="utf-8").read()
old = "    uint8_t boost = 0;                // UmeFrame Quick Panel find boost: bit 0 left, bit 1 right (force-find now)\n"
if "uint8_t hand_force = 0;" not in t:
    assert old in t
    t = t.replace(old, old + "    uint8_t hand_force = 0;           // UmeFrame Quick Panel: bits of sides forced/permanently enabled (hand wins over controller-held pause)\n", 1)
    open(p, "w", encoding="utf-8", newline="\n").write(t)
print("backend.h hand_force:", "uint8_t hand_force = 0;" in t)

# trackerd: pass hand_force mask to backend
p = root + "/src/daemon/trackerd.cpp"
t = open(p, encoding="utf-8").read()
old = "                in.paused = static_cast<uint8_t>(in.paused & ~hand_force_mask.load());  // Quick Panel: forced hand wins over a controller held in it (whole Force / Permanently Enable duration)\n"
if "in.hand_force = hand_force_mask.load();" not in t:
    assert old in t
    t = t.replace(old, old + "                in.hand_force = hand_force_mask.load();\n", 1)
    open(p, "w", encoding="utf-8", newline="\n").write(t)
print("trackerd passes hand_force:", "in.hand_force = hand_force_mask.load();" in t)

# umetrack_backend: accept the first seed immediately for a forced side, bypass rejected-spot memory
p = root + "/src/backends/umetrack/umetrack_backend.cpp"
t = open(p, encoding="utf-8").read()
old = "        boost_ = in.boost;\n"
if "hand_force_ = in.hand_force;" not in t:
    assert old in t
    t = t.replace(old, old + "        hand_force_ = in.hand_force;\n", 1)
old = "            if (!taken && !find.landmark_verified) {\n"
if "!(hand_force_ & (1u << side))" not in t:
    assert old in t
    t = t.replace(old, "            if (!taken && !find.landmark_verified && !(hand_force_ & (1u << side))) {\n", 1)
old = "            start_track(side, mp);\n"
if "forced side: skip the hidden guess wait" not in t:
    assert old in t
    t = t.replace(old, "            start_track(side, mp);\n            if (hand_force_ & (1u << side)) tracks_[side].guess = false;  // forced side: skip the hidden guess wait\n", 1)
old = "    uint8_t boost_ = 0;   // UmeFrame Quick Panel find boost mask (BackendInput::boost)\n"
if "uint8_t hand_force_ = 0;" not in t:
    assert old in t
    t = t.replace(old, old + "    uint8_t hand_force_ = 0;  // Quick Panel: sides where Force / Permanently Enable wins\n", 1)
open(p, "w", encoding="utf-8", newline="\n").write(t)
print("umetrack accept forced:", "hand_force_ = in.hand_force;" in t and "skip the hidden guess wait" in t)
