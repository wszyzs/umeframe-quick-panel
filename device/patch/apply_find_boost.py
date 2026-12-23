#!/usr/bin/env python3
"""1.5 s hand-find boost for the Quick Panel's Force Left/Right/Both (auto-extends up to 4.5 s).

The panel daemon writes "<mask> <ms>\\n" to ~/.config/fht-qam/find-events.fifo when
Force is pressed (mask 1 left, 2 right, 3 both; ms 1500). fht-trackerd listens on
that FIFO (blocking read, no polling) and for the window:

  * searches the missing boosted side(s) at most every 35 ms (~every frame at
    30 fps) instead of search_interval_ms (1000) / reacquire (125) / held (500) /
    idle (100) pacing, re-verifies rejected detector seeds every 60 ms instead of
    140-400 ms, skips umetrack_half_rate for that side, and ignores
    pause_when_controllers_active for it;
  * passes that side's controller position even while the controller-held pause
    is lifted, and the backend prefers finder candidates near that controller
    (within 0.45 m) over other candidates; without a controller position the old
    ordering is kept;
  * once the hand is confirmed tracked the boost for that side stops at once;
    if it is not confirmed after 1.5 s the window is extended once (up to 4.5 s
    total) with the search interval relaxed from 35 ms to 60 ms, then it expires.

Usage:
  python3 apply_find_boost.py /path/to/UmeFrame-main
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
static std::atomic<int64_t> qp_boost_cap_ms{0};
static std::atomic<uint8_t> qp_boost_slow{0};  // 0: 35 ms phase, 1: extended 60 ms phase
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
                int64_t now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                                     std::chrono::steady_clock::now().time_since_epoch()).count();
                qp_boost_mask.store(static_cast<uint8_t>(m & 3));
                qp_boost_until_ms.store(now_ms + ms);
                qp_boost_cap_ms.store(now_ms + ms + 3000);  // not confirmed in 1.5 s -> extend up to 4.5 s
                qp_boost_slow.store(0);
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
        "                const uint8_t qp_sides = qp_boost_mask.load() & 3;\n"
        "                in.boost = 0;\n"
        "                if (qp_sides) {\n"
        "                    if (qp_now_ms >= qp_boost_cap_ms.load()) {\n"
        "                        qp_boost_mask.store(0);\n"
        "                        qp_boost_slow.store(0);\n"
        "                        std::fprintf(stderr, \"fht-trackerd: find_boost: window expired (mask %u)\\n\", qp_sides);\n"
        "                    } else {\n"
        "                        if (qp_now_ms >= qp_boost_until_ms.load() && !qp_boost_slow.load()) {\n"
        "                            qp_boost_slow.store(1);\n"
        "                            qp_boost_until_ms.store(qp_boost_cap_ms.load());\n"
        "                            std::fprintf(stderr, \"fht-trackerd: find_boost: not confirmed in 1.5 s, 60 ms phase until found, up to 4.5 s (mask %u)\\n\", qp_sides);\n"
        "                        }\n"
        "                        in.boost = static_cast<uint8_t>(qp_sides | (qp_boost_slow.load() ? 4 : 0));\n"
        "                    }\n"
        "                }\n"
        "                // find the boosted side even if a controller is held in it (pause_when_controllers_active)\n"
        "                if (in.boost) in.paused = static_cast<uint8_t>(in.paused & ~(in.boost & 3));\n"
        "                if (in.boost) in.paused = static_cast<uint8_t>(in.paused & ~(in.boost & 3));  // find the boosted side even while its controller is held\n"
        "            }\n",
        "boost-input",
    )
    # keep the controller position available for a boosted side even though its pause was lifted
    text = rep(
        text,
        "            for (int k = 0; k < 2; ++k)\n"
        "                if ((in.paused & (1 << k)) && head_feed.controller_pos(k, in.controller[k]))\n"
        "                    in.controller_valid |= static_cast<uint8_t>(1 << k);\n",
        "            for (int k = 0; k < 2; ++k)\n"
        "                if (((in.paused | in.boost) & (1 << k)) && head_feed.controller_pos(k, in.controller[k]))\n"
        "                    in.controller_valid |= static_cast<uint8_t>(1 << k);\n",
        "boost-controller-pos",
    )
    # stop the boost for a side as soon as its hand is confirmed tracked; extend once if still missing
    text = rep(
        text,
        "            BackendOutput o = backend->process(in);\n"
        "            for (int k = 0; k < 2; ++k)\n"
        "                if (in.paused & (1 << k)) o.hands[k].tracked = false;  // every backend, even ones that ignore it\n",
        "            BackendOutput o = backend->process(in);\n"
        "            for (int k = 0; k < 2; ++k)\n"
        "                if (in.paused & (1 << k)) o.hands[k].tracked = false;  // every backend, even ones that ignore it\n"
        "#ifndef _WIN32\n"
        "            if (in.boost) {\n"
        "                uint8_t still = qp_boost_mask.load();\n"
        "                for (int k = 0; k < 2; ++k)\n"
        "                    if ((still & (1 << k)) && o.hands[k].tracked) still = static_cast<uint8_t>(still & ~(1 << k));\n"
        "                if (still != qp_boost_mask.load()) {\n"
        "                    qp_boost_mask.store(still);\n"
        "                    if (!still) qp_boost_slow.store(0);\n"
        "                    std::fprintf(stderr, \"fht-trackerd: find_boost: hand confirmed, remaining mask %u\\n\", still);\n"
        "                }\n"
        "            }\n"
        "#endif\n",
        "boost-confirm-extend",
    )
    return text


def patch_umetrack(text):
    text = rep(
        text,
        "            if (settled && half_rate_ && !gesture_ready && t.sigma > 0 && t.sigma < confident_sigma_ &&\n"
        "                steady_now) {\n",
        "            if (settled && half_rate_ && !(in.boost & (1u << s)) && !gesture_ready && t.sigma > 0 && t.sigma < confident_sigma_ &&\n"
        "                steady_now) {\n",
        "boost-half-rate",
    )
    text = rep(
        text,
        "        const auto verify_interval = std::chrono::milliseconds(check_last_pose ? 300 : directed ? 140 : quiet ? 1500 : 400);\n",
        "        auto verify_interval = std::chrono::milliseconds(check_last_pose ? 300 : directed ? 140 : quiet ? 1500 : 400);\n"
        "        // UmeFrame Quick Panel find boost: re-check a rejected seed quickly for the boosted side\n"
        "        if (in.boost & missing) verify_interval = std::min(verify_interval, std::chrono::milliseconds(60));\n",
        "boost-verify",
    )
    text = rep(
        text,
        "        if (burst) interval = std::min(interval, 60.0);\n"
        "        const bool search = free_side && (urgent || (pace > 0 ? since >= pace : !any || missing == 3 || since >= interval));\n",
        "        if (burst) interval = std::min(interval, 60.0);\n"
        "        // UmeFrame Quick Panel find boost (Force Left/Right/Both, 1.5 s window): look for the boosted\n"
        "        // missing side(s) every 60 ms (100 ms in the extended phase) instead of the normal pacing\n"
        "        // worst-case acquisition to ~1 frame + one finder pass; the finder is capped at ~30x/s.\n"
        "        // After 1.5 s without a confirmed hand (bit 4) the interval relaxes to 60 ms until found, up to 4.5 s.\n"
        "        const unsigned qp_boost_missing = static_cast<unsigned>(in.boost & 3) & missing;\n"
        "        if (qp_boost_missing) interval = std::min(interval, (in.boost & 4) ? 100.0 : 60.0);\n"
        "        const bool qp_boost_due = qp_boost_missing &&\n"
        "            (last_search_ == Clock::time_point{} || since >= interval);\n"
        "        const bool search = free_side && (urgent || qp_boost_due ||\n"
        "            (!qp_boost_missing && (pace > 0 ? since >= pace : !any || missing == 3 || since >= interval)));\n",
        "boost-search",
    )
    # remember the boost for candidate ordering and prefer candidates near that side's controller
    text = rep(
        text,
        "        if (in.paused != paused_) {\n",
        "        boost_ = in.boost;\n"
        "        if (in.paused != paused_) {\n",
        "boost-member-set",
    )
    text = rep(
        text,
        "        for (const HandState& candidate : job->found.recovery_detector_fallbacks)\n"
        "            found.push_back({&candidate, false, true});\n"
        "        if (found.empty()) return;\n",
        "        for (const HandState& candidate : job->found.recovery_detector_fallbacks)\n"
        "            found.push_back({&candidate, false, true});\n"
        "        if (found.empty()) return;\n"
        "        // UmeFrame Quick Panel find boost: when that side's controller position is known, prefer the\n"
        "        // finder candidates near that controller (the hand is usually right there after pressing Force).\n"
        "        // No controller position -> keep the original order.\n"
        "        if (boost_ && room_ && ctl_valid_ && job->in.frames.size()) {\n"
        "            auto boost_ctl_dist = [&](const HandState* h, int side) -> float {\n"
        "                if (!(boost_ & (1u << side)) || !(ctl_valid_ & (1u << side))) return 1e9f;\n"
        "                auto mh = mediapipe::from_openxr(*h);\n"
        "                Vec3 c = transform(job->world_from_head, center_of(mh));\n"
        "                return distance(c, ctl_[side]);\n"
        "            };\n"
        "            auto boost_key = [&](const SearchFind& f) -> float {\n"
        "                int side = f.hand->side == Side::Right ? 1 : 0;\n"
        "                float d = boost_ctl_dist(f.hand, side);\n"
        "                float wd = length(f.hand->joints[static_cast<int>(Joint::Wrist)].pose.position);\n"
        "                return d < 0.45f ? d : 1.0f + wd;  // near the controller first, otherwise the old wrist order\n"
        "            };\n"
        "            std::stable_sort(found.begin(), found.end(), [&](const SearchFind& a, const SearchFind& b) {\n"
        "                return boost_key(a) < boost_key(b);\n"
        "            });\n"
        "        }\n",
        "boost-controller-preference",
    )
    text = rep(
        text,
        "    uint8_t paused_ = 0;  // sides holding a controller (BackendInput::paused)\n",
        "    uint8_t paused_ = 0;  // sides holding a controller (BackendInput::paused)\n"
        "    uint8_t boost_ = 0;   // UmeFrame Quick Panel find boost mask (BackendInput::boost)\n",
        "boost-member",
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
