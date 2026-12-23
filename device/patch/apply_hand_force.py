#!/usr/bin/env python3
"""hand_force_left/right tracker keys: Force / Permanently Enable wins over pause_when_controllers_active.
Apply with: python3 apply_hand_force.py <source tree root>
"""
import sys
from pathlib import Path
root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".")
p = str(root / "src/daemon/trackerd.cpp")
t = open(p, encoding="utf-8").read()
old = '    std::atomic<uint8_t> hand_off_mask{static_cast<uint8_t>((cfg.get_bool("hand_off_left", false) ? 1 : 0) | (cfg.get_bool("hand_off_right", false) ? 2 : 0))};\n'
add = old + '    // UmeFrame Quick Panel: hand_force_left/right (live) -> Force / Permanently Enable makes the hand win over a controller held in it\n    std::atomic<uint8_t> hand_force_mask{static_cast<uint8_t>((cfg.get_bool("hand_force_left", false) ? 1 : 0) | (cfg.get_bool("hand_force_right", false) ? 2 : 0))};\n'
if "hand_force_mask{" not in t:
    assert old in t, "atomic anchor"
    t = t.replace(old, add, 1)
old2 = "                in.paused = static_cast<uint8_t>((pause_held ? static_cast<uint8_t>(h & 3 & ~(h >> wire::kHeldLookShift)) : 0) | hand_off_mask.load());\n"
add2 = old2 + "                in.paused = static_cast<uint8_t>(in.paused & ~hand_force_mask.load());  // Quick Panel: forced hand wins over a controller held in it (whole Force / Permanently Enable duration)\n"
if "forced hand wins over a controller held" not in t:
    assert old2 in t, "paused anchor"
    t = t.replace(old2, add2, 1)
old3 = '''                {
                    uint8_t off = static_cast<uint8_t>((cfg.get_bool("hand_off_left", false) ? 1 : 0) | (cfg.get_bool("hand_off_right", false) ? 2 : 0));
                    uint8_t prev_off = hand_off_mask.exchange(off);
                    if (off != prev_off)
                        log("hand_off: left %s, right %s (disabled side(s): no finder, tracking or output)", (off & 1) ? "off" : "on", (off & 2) ? "off" : "on");
                }
'''
new3 = '''                {
                    uint8_t off = static_cast<uint8_t>((cfg.get_bool("hand_off_left", false) ? 1 : 0) | (cfg.get_bool("hand_off_right", false) ? 2 : 0));
                    uint8_t prev_off = hand_off_mask.exchange(off);
                    if (off != prev_off)
                        log("hand_off: left %s, right %s (disabled side(s): no finder, tracking or output)", (off & 1) ? "off" : "on", (off & 2) ? "off" : "on");
                    uint8_t hf = static_cast<uint8_t>((cfg.get_bool("hand_force_left", false) ? 1 : 0) | (cfg.get_bool("hand_force_right", false) ? 2 : 0));
                    uint8_t prev_hf = hand_force_mask.exchange(hf);
                    if (hf != prev_hf)
                        log("hand_force: left %s, right %s (hand priority; controller-held pause overridden)", (hf & 1) ? "on" : "off", (hf & 2) ? "on" : "off");
                }
'''
if "hand_force: left %s" not in t:
    assert old3 in t, "reload anchor"
    t = t.replace(old3, new3, 1)
open(p, "w", encoding="utf-8", newline="\n").write(t)
print("tracker hand_force:", "hand_force_mask{" in t, "| paused override:", "forced hand wins" in t, "| reload log:", "hand_force: left %s" in t)
