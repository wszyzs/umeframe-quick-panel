#!/usr/bin/env python3
"""Add per-hand driver keys to UmeFrame's driver_fht.cpp (source patch).

Why: UmeFrame's official driver.txt only has the global `controllers_with_hands`
switch. The Quick Panel's per-hand Force / Permanently Enable / Permanently
Disable need a per-side switch, and this patch adds it without touching system
files: it edits a copy of UmeFrame's source tree, which is then built and
installed into the user's own ~/.local/share/frame-hand-tracking.

New driver.txt keys (live, no SteamVR restart):
  controllers_with_hands_left  / controllers_with_hands_right  (true|false)
      per-side override of controllers_with_hands
  hand_off_left / hand_off_right  (0|1)
      that hand never takes its role (controller owns the side)

Usage:
  python3 apply_perhand.py /path/to/UmeFrame-main/drivers/steamvr/driver_fht.cpp        # patch in place
  python3 apply_perhand.py --check SRC                                                  # report only
  python3 apply_perhand.py --diff SRC                                                   # print unified diff
"""
import difflib
import sys
from pathlib import Path

MUT = []


def rep(text, old, new, tag):
    if new in text:
        return text  # already patched
    if text.count(old) != 1:
        raise SystemExit("anchor not found exactly once (%s)" % tag)
    MUT.append(tag)
    return text.replace(old, new)


def patch(text: str) -> str:
    text = rep(
        text,
        "        bool yield[2] = {false, false};\n        if (fresh) last_fresh_ = now;\n        if (controllers_with_hands_) {\n",
        "        bool yield[2] = {false, false};\n        if (fresh) last_fresh_ = now;\n"
        "        // UmeFrame Quick Panel: per-hand controllers_with_hands (left/right override the global switch)\n"
        "        if (controllers_with_hands_ || cwh_side_[0] || cwh_side_[1]) {\n",
        "yield-guard",
    )
    text = rep(
        text,
        "                yield[s] = yield[s] || relayed;\n            }\n        }\n",
        "                yield[s] = yield[s] || relayed;\n            }\n"
        "            // UmeFrame Quick Panel: a side with controllers_with_hands_<side> = false keeps its hand\n"
        "            for (int s = 0; s < 2; ++s)\n"
        "                if (!cwh_side_[s]) { yield[s] = false; own_held_[s] = false; }\n"
        "        }\n"
        "        // UmeFrame Quick Panel: hand_off_<side> = 1: the hand never takes that side (controller owns it)\n"
        "        for (int s = 0; s < 2; ++s)\n"
        "            if (hand_off_[s]) yield[s] = true;\n",
        "yield-per-side",
    )
    text = rep(
        text,
        '        controllers_with_hands_ = cfg_.get_bool("controllers_with_hands", true);\n',
        '        controllers_with_hands_ = cfg_.get_bool("controllers_with_hands", true);\n'
        "        // UmeFrame Quick Panel: per-hand keys (live, like controllers_with_hands)\n"
        "        for (int s = 0; s < 2; ++s) {\n"
        '            const char* side = s ? "right" : "left";\n'
        '            cwh_side_[s] = cfg_.get_bool(std::string("controllers_with_hands_") + side, controllers_with_hands_);\n'
        '            hand_off_[s] = cfg_.get_bool(std::string("hand_off_") + side, false);\n'
        "        }\n",
        "config-read",
    )
    text = rep(
        text,
        "    bool controllers_with_hands_ = true, yielding_[2] = {false, false}, own_held_[2] = {false, false};\n",
        "    bool controllers_with_hands_ = true, yielding_[2] = {false, false}, own_held_[2] = {false, false};\n"
        "    bool cwh_side_[2] = {true, true}, hand_off_[2] = {false, false};  // UmeFrame Quick Panel per-hand keys\n",
        "members",
    )
    # A forced/permanently-enabled side must keep the role even while the hand is
    # lost (hand out of view, tracker hiccup): otherwise SteamVR hands the side
    # back to the controller, whose pointer/ray then flashes every time hand
    # tracking blinks.
    text = rep(
        text,
        "            if (raw) last_yield_[s] = now;\n            yield[s] = raw || now - last_yield_[s] < std::chrono::milliseconds(handover_settle_ms_);\n",
        "            if (raw) last_yield_[s] = now;\n            yield[s] = raw || now - last_yield_[s] < std::chrono::milliseconds(handover_settle_ms_);\n"
        "            // UmeFrame Quick Panel: controllers_with_hands_<side> = false (Force / Permanently Enable): keep the\n"
        "            // hand's role even while the hand is lost, so the controller never grabs the side and flashes its ray.\n"
        "            // hand_off_<side> = 1 still wins (that side is permanently the controller's).\n"
        "            if (!cwh_side_[s] && !hand_off_[s]) yield[s] = false;\n",
        "force-hold-role",
    )
    # PC streaming session events for the Quick Panel daemon: the Frame driver
    # writes stream.state + a line to the stream-events FIFO when kPcStreaming
    # turns on/off, so the daemon can suspend/restore hand-priority controls
    # without polling. POSIX only (the daemon runs on the Frame).
    helper = (
        "#ifndef _WIN32\n"
        "// UmeFrame Quick Panel: notify the daemon when a PC streaming session starts/stops\n"
        "// (writes ~/.config/fht-qam/stream.state and signals stream-events.fifo).\n"
        "static void qp_stream_event(bool on) {\n"
        "    const char* home = std::getenv(\"HOME\");\n"
        "    if (!home || !*home) return;\n"
        "    std::string dir = std::string(home) + \"/.config/fht-qam\";\n"
        "    std::string st = dir + \"/stream.state\";\n"
        "    int fd = ::open(st.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);\n"
        "    if (fd >= 0) { const char* b = on ? \"1\\n\" : \"0\\n\"; (void)!::write(fd, b, 2); ::close(fd); }\n"
        "    std::string ff = dir + \"/stream-events.fifo\";\n"
        "    int f = ::open(ff.c_str(), O_WRONLY | O_NONBLOCK);\n"
        "    if (f >= 0) { const char* b = on ? \"1\\n\" : \"0\\n\"; (void)!::write(f, b, 2); ::close(f); }\n"
        "}\n"
        "#endif\n\n"
    )
    text = rep(text, '#include "common/config.h"\n', helper + '#include "common/config.h"\n', "stream-event-helper")
    text = rep(
        text,
        "        if (on_frame_ && fresh) {\n"
        "            if (streaming && !stream_on_) stream_since_ = now;\n"
        "            stream_on_ = streaming;\n"
        "        }\n",
        "        if (on_frame_ && fresh) {\n"
        "            if (streaming && !stream_on_) stream_since_ = now;\n"
        "            bool qp_prev_stream = stream_on_;\n"
        "            stream_on_ = streaming;\n"
        "#ifndef _WIN32\n"
        "            if (streaming != qp_prev_stream) qp_stream_event(streaming);\n"
        "#endif\n"
        "        }\n",
        "stream-event",
    )
    return text


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    check = "--check" in argv
    show_diff = "--diff" in argv
    paths = [a for a in argv[1:] if not a.startswith("--")]
    src = Path(paths[0])
    orig = src.read_text(encoding="utf-8")
    try:
        new = patch(orig)
    except SystemExit as exc:
        print("not patchable: %s" % exc)
        return 1
    if new == orig:
        print("already patched")
        return 0
    if show_diff:
        sys.stdout.writelines(difflib.unified_diff(
            orig.splitlines(keepends=True), new.splitlines(keepends=True),
            fromfile=str(src), tofile=str(src) + ".patched"))
    if check:
        print("patchable; edits: %s" % ", ".join(MUT))
        return 0
    if not show_diff:
        src.write_text(new, encoding="utf-8")
        print("patched %s; edits: %s" % (src, ", ".join(MUT)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
