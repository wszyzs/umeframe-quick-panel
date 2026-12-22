#!/usr/bin/env python3
"""Add a 1.5 s hand-find boost to UmeFrame (activated by the Quick Panel's Force buttons).

The panel daemon writes "<mask> <ms>\\n" to ~/.config/fht-qam/find-events.fifo when
Force Left/Right/Both is pressed (mask: 1 left, 2 right, 3 both; ms 1500).
fht-trackerd listens on that FIFO (blocking read, no polling), and for the
window passes BackendInput::boost to the umetrack/meta backend:
  * the boosted side(s) are searched for at most every 35 ms (about every
    camera frame at 30 fps) instead of waiting search_interval_ms (1000 ms) /
    reacquire (125 ms) / held (500 ms) / idle (100 ms) pacing, and rejected
    detector seeds are re-verified every 60 ms instead of 140-400 ms;
  * umetrack_half_rate no longer skips frames for the boosted side, so the hand
    is tracked on every camera frame while it is being acquired.
35 ms is the chosen balance: roughly one finder pass per camera frame while the
boost window lasts, so worst-case acquisition after the button press is ~1 frame
+ one finder pass (~11-20 ms, it runs on the unpinned background thread) instead
of up to ~1 s. The finder runs at most ~30 times/s for 1.5 s and only while the
boosted side is still missing, which does not stall the tracking frames.

Usage:
  python3 apply_find_boost.py /path/to/UmeFrame-main   # source tree root
  python3 apply_find_boost.py --check /path/to/UmeFrame-main
  python3 apply_find_boost.py --diff /path/to/UmeFrame-main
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


def patch_backend_h(text):
    return rep(
        text,
        "    uint8_t held = 0;                 // the same, including a controller resting in the hand (paused or not)\n",
        "    uint8_t held = 0;                 // the same, including a controller resting in the hand (paused or not)\n"
        "    uint8_t boost = 0;                // UmeFrame Quick Panel find boost: bit 0 left, bit 1 right (force-find now)\n",
        "backend-boost-field",
    )


HELPER = r'''#include <atomic>
#include <cerrno>
#ifndef _WIN32
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
// UmeFrame Quick Panel: find boost. The panel daemon writes "<mask> <ms>\n" to
// ~/.config/fht-qam/find-events.fifo when Force Left/Right/Both is pressed.
static std::atomic<uint8_t> qp_boost_mask{0};
static std::atomic<int64_t> qp_boost_until_ms{0};
static void qp_find_boost_thread() {
    const char* home = std::getenv("HOME");
    if (!home || !*home) return;
    std::string dir = std::string(home) + "/.config/fht-qam";
    std::string fifo = dir + "/find-events.fifo";
    ::mkdir(dir.c_str(), 0755);
    ::mkfifo(fifo.c_str(), 0600);
    int fd = ::open(fifo.c_str(), O_RDWR);  // blocking reads; keeps a reader end present
    if (fd < 0) return;
    char buf[128];
    std::string acc;
    while (true) {
        ssize_t n = ::read(fd, buf, sizeof(buf));
        if (n < 0) { if (errno == EINTR) continue; break; }
        if (n == 0) continue;
        acc.append(buf, static_cast<size_t>(n));
        size_t nl;
        while ((nl = acc.find('\n')) != std::string::npos) {
            std::string line = acc.substr(0, nl);
            acc.erase(0, nl + 1);
            unsigned m = 0; long long ms = 0;
            if (std::sscanf(line.c_str(), "%u %lld", &m, &ms) == 2 && m && ms > 0) {
                ms = std::min<long long>(ms, 5000);
                int64_t until = std::chrono::duration_cast<std::chrono::milliseconds>(
                                    std::chrono::steady_clock::now().time_since_epoch()).count() + ms;
                qp_boost_mask.store(static_cast<uint8_t>(m & 3));
                qp_boost_until_ms.store(until);
                std::fprintf(stderr, "fht-trackerd: find_boost: sides mask %u for %lld ms\n", m & 3, ms);
            }
        }
    }
}
#endif

'''


def patch_trackerd(text):
    text = rep(text, '#include "backends/backend.h"\n', HELPER + '#include "backends/backend.h"\n', "boost-helper")
    text = rep(
        text,
        "    std::thread worker([&] {\n",
        "#ifndef _WIN32\n    std::thread(qp_find_boost_thread).detach();\n#endif\n    std::thread worker([&] {\n",
        "boost-thread-start",
    )
    text = rep(
        text,
        "                in.held = pause_held ? static_cast<uint8_t>(h & 3) : 0;\n            }\n",
        "                in.held = pause_held ? static_cast<uint8_t>(h & 3) : 0;\n            }\n"
        "            {\n"
        "                const int64_t qp_now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(\n"
        "                    std::chrono::steady_clock::now().time_since_epoch()).count();\n"
        "                in.boost = (qp_now_ms < qp_boost_until_ms.load()) ? qp_boost_mask.load() : 0;\n"
        "                // find the boosted side even if a controller is held in it (pause_when_controllers_active)\n"
        "                if (in.boost) in.paused = static_cast<uint8_t>(in.paused & ~in.boost);\n"
        "            }\n",
        "boost-input",
    )
    return text


def patch_umetrack(text):
    # half-rate: never skip a boosted side while it is being acquired
    text = rep(
        text,
        "            if (settled && half_rate_ && !gesture_ready && t.sigma > 0 && t.sigma < confident_sigma_ &&\n"
        "                steady_now) {\n",
        "            if (settled && half_rate_ && !(in.boost & (1u << s)) && !gesture_ready && t.sigma > 0 && t.sigma < confident_sigma_ &&\n"
        "                steady_now) {\n",
        "boost-half-rate",
    )
    # rejected detector seeds are re-verified much sooner inside a boost window
    text = rep(
        text,
        "        const auto verify_interval = std::chrono::milliseconds(check_last_pose ? 300 : directed ? 140 : quiet ? 1500 : 400);\n",
        "        auto verify_interval = std::chrono::milliseconds(check_last_pose ? 300 : directed ? 140 : quiet ? 1500 : 400);\n"
        "        // UmeFrame Quick Panel find boost: re-check a rejected seed quickly for the boosted side\n"
        "        if (in.boost & missing) verify_interval = std::min(verify_interval, std::chrono::milliseconds(60));\n",
        "boost-verify",
    )
    # search pacing: boosted missing sides are looked for at most every 35 ms
    text = rep(
        text,
        "        if (burst) interval = std::min(interval, 60.0);\n"
        "        const bool search = free_side && (urgent || (pace > 0 ? since >= pace : !any || missing == 3 || since >= interval));\n",
        "        if (burst) interval = std::min(interval, 60.0);\n"
        "        // UmeFrame Quick Panel find boost (Force Left/Right/Both, 1.5 s window): look for the boosted\n"
        "        // missing side(s) about every camera frame instead of the normal pacing. 35 ms keeps\n"
        "        // worst-case acquisition to ~1 frame + one finder pass; the finder is capped at ~30x/s.\n"
        "        const unsigned qp_boost_missing = static_cast<unsigned>(in.boost & 3) & missing;\n"
        "        if (qp_boost_missing) interval = std::min(interval, 35.0);\n"
        "        const bool qp_boost_due = qp_boost_missing &&\n"
        "            (last_search_ == Clock::time_point{} || since >= interval);\n"
        "        const bool search = free_side && (urgent || qp_boost_due ||\n"
        "            (!qp_boost_missing && (pace > 0 ? since >= pace : !any || missing == 3 || since >= interval)));\n",
        "boost-search",
    )
    return text


FILES = [
    ("src/backends/backend.h", patch_backend_h),
    ("src/daemon/trackerd.cpp", patch_trackerd),
    ("src/backends/umetrack/umetrack_backend.cpp", patch_umetrack),
]


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    check = "--check" in argv
    show_diff = "--diff" in argv
    paths = [a for a in argv[1:] if not a.startswith("--")]
    root = Path(paths[0])
    changed = []
    for rel, fn in FILES:
        p = root / rel
        orig = p.read_text(encoding="utf-8")
        try:
            new = fn(orig)
        except SystemExit as exc:
            print("not patchable: %s: %s" % (rel, exc))
            return 1
        if new == orig:
            continue
        changed.append((p, orig, new))
    if not changed:
        print("already patched")
        return 0
    if show_diff:
        for p, orig, new in changed:
            sys.stdout.writelines(difflib.unified_diff(orig.splitlines(keepends=True), new.splitlines(keepends=True),
                                                       fromfile=str(p), tofile=str(p) + ".patched"))
    if check:
        print("patchable; edits: %s" % ", ".join(MUT))
        return 0
    if not show_diff:
        for p, orig, new in changed:
            p.write_text(new, encoding="utf-8", newline="\n")
        print("patched %d file(s); edits: %s" % (len(changed), ", ".join(MUT)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
