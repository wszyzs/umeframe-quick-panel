#!/usr/bin/env python3
"""Adaptive role-change debounce in the Frame SteamVR driver (apply after apply_perhand.py).
Prevents controller/hand role flapping (each switch reloads SteamVR input bindings; ~180 per device breaks input).
Config keys (driver.txt): role_flap_window_s=20, role_flap_count=2, role_flap_settle_ms=4000.
Usage: python3 apply_role_debounce.py <source tree root>
"""
import sys
from pathlib import Path
root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".")
p = str(root / "drivers/steamvr/driver_fht.cpp")
t = open(p, encoding="utf-8").read()
if "role_flap_settle_ms_" not in t:
    old = '        handover_settle_ms_ = std::max(0, cfg_.get_int("handover_settle_ms", 500));\n'
    add = old + ('        role_flap_window_s_ = std::max(1, cfg_.get_int("role_flap_window_s", 20));\n'
                 '        role_flap_count_ = std::max(1, cfg_.get_int("role_flap_count", 2));\n'
                 '        role_flap_settle_ms_ = std::max(0, cfg_.get_int("role_flap_settle_ms", 4000));\n')
    assert old in t, "load"
    t = t.replace(old, add, 1)
    old = '    int no_data_release_ms_ = 3000, handover_settle_ms_ = 500, stream_start_ms_ = 5000;\n'
    add = old + ('    // Quick Panel: adaptive role-change debounce (each role change reloads SteamVR input bindings; ~180 per\n'
                 '    // device breaks input). After role_flap_count_ changes on a side within role_flap_window_s_, the hand\n'
                 '    // waits role_flap_settle_ms_ after the controller is put down before taking that side back.\n'
                 '    int role_flap_window_s_ = 20, role_flap_count_ = 2, role_flap_settle_ms_ = 4000;\n'
                 '    int role_change_cnt_[2] = {0, 0};\n'
                 '    std::chrono::steady_clock::time_point role_window_[2]{};\n')
    assert old in t, "members"
    t = t.replace(old, add, 1)
    old = '            if (raw) last_yield_[s] = now;\n            yield[s] = raw || now - last_yield_[s] < std::chrono::milliseconds(handover_settle_ms_);\n'
    new = ('            if (raw) last_yield_[s] = now;\n'
           '            // Quick Panel: adaptive debounce after repeated switches on this side within the window.\n'
           '            int settle_ms = handover_settle_ms_;\n'
           '            if (!raw && !no_data && role_change_cnt_[s] >= role_flap_count_ &&\n'
           '                now - role_window_[s] < std::chrono::seconds(role_flap_window_s_))\n'
           '                settle_ms = std::max(settle_ms, role_flap_settle_ms_);\n'
           '            yield[s] = raw || now - last_yield_[s] < std::chrono::milliseconds(settle_ms);\n')
    assert old in t, "loop"
    t = t.replace(old, new, 1)
    old = '            if (yield[s] != yielding_[s]) {\n                yielding_[s] = yield[s];\n'
    new = ('            if (yield[s] != yielding_[s]) {\n'
           '                yielding_[s] = yield[s];\n'
           '                if (now - role_window_[s] > std::chrono::seconds(role_flap_window_s_)) {\n'
           '                    role_window_[s] = now;\n'
           '                    role_change_cnt_[s] = 0;\n'
           '                }\n'
           '                ++role_change_cnt_[s];\n')
    assert old in t, "count"
    t = t.replace(old, new, 1)
    open(p, "w", encoding="utf-8", newline="\n").write(t)
print("role debounce patched:", "role_flap_settle_ms_" in t)
