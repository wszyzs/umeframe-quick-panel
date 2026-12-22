#!/usr/bin/env python3
"""Add per-side tracker stop to UmeFrame's fht-trackerd (source patch).

Why: the driver's hand_off_<side> only makes that side's hand device yield; the
tracker would still run its finder / hand model for it. This patch adds live
`hand_off_left` / `hand_off_right` keys to handtracking.conf: the disabled side
is OR-ed into BackendInput::paused, which UmeFrame's umetrack/meta backend
already treats as "don't track or look for this side" (same mask used when a
controller is held). The side gets no finder search, no tracking runs and no
output (tracked=false); the other side and the rest of the pipeline are
untouched. Works for CPU (ncnn/onnx) and NPU (cdsp_hmx): the mask is checked in
the backend before inference.

Usage:
  python3 apply_tracker_handoff.py /path/to/UmeFrame-main/src/daemon/trackerd.cpp
  python3 apply_tracker_handoff.py --check SRC
  python3 apply_tracker_handoff.py --diff SRC
"""
import difflib
import sys
from pathlib import Path

MUT = []


def rep(text, old, new, tag):
    if new in text:
        return text
    if text.count(old) != 1:
        raise SystemExit("anchor not found exactly once (%s)" % tag)
    MUT.append(tag)
    return text.replace(old, new)


def patch(text: str) -> str:
    text = rep(
        text,
        "    std::atomic<bool> proc_cfg_changed{false};\n",
        "    std::atomic<bool> proc_cfg_changed{false};\n"
        "    // UmeFrame Quick Panel: hand_off_left/right (live) -> that side's tracker pipeline is skipped\n"
        "    std::atomic<uint8_t> hand_off_mask{static_cast<uint8_t>((cfg.get_bool(\"hand_off_left\", false) ? 1 : 0) | (cfg.get_bool(\"hand_off_right\", false) ? 2 : 0))};\n",
        "mask-decl",
    )
    text = rep(
        text,
        "                in.paused = pause_held ? static_cast<uint8_t>(h & 3 & ~(h >> wire::kHeldLookShift)) : 0;\n",
        "                in.paused = static_cast<uint8_t>((pause_held ? static_cast<uint8_t>(h & 3 & ~(h >> wire::kHeldLookShift)) : 0) | hand_off_mask.load());\n",
        "paused-mask",
    )
    text = rep(
        text,
        "                if (a != armed) log(a ? \"armed (enabled = 1): tracking hands\" : \"disarmed (enabled = 0): no hands until enabled = 1\");\n"
        "                armed = a;\n",
        "                if (a != armed) log(a ? \"armed (enabled = 1): tracking hands\" : \"disarmed (enabled = 0): no hands until enabled = 1\");\n"
        "                armed = a;\n"
        "                {\n"
        "                    uint8_t off = static_cast<uint8_t>((cfg.get_bool(\"hand_off_left\", false) ? 1 : 0) | (cfg.get_bool(\"hand_off_right\", false) ? 2 : 0));\n"
        "                    uint8_t prev_off = hand_off_mask.exchange(off);\n"
        "                    if (off != prev_off)\n"
        "                        log(\"hand_off: left %s, right %s (disabled side(s): no finder, tracking or output)\", (off & 1) ? \"off\" : \"on\", (off & 2) ? \"off\" : \"on\");\n"
        "                }\n",
        "reload-mask",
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
        sys.stdout.writelines(difflib.unified_diff(orig.splitlines(keepends=True), new.splitlines(keepends=True),
                                                    fromfile=str(src), tofile=str(src) + ".patched"))
    if check:
        print("patchable; edits: %s" % ", ".join(MUT))
        return 0
    if not show_diff:
        src.write_text(new, encoding="utf-8", newline="\n")
        print("patched %s; edits: %s" % (src, ", ".join(MUT)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
