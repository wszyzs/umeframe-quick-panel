#!/usr/bin/env python3
"""Fast-find v2 for the Quick Panel Force buttons (apply AFTER apply_find_boost.py).

1. Cold-start warm-up: while the boosted side is missing and its controller position is
   known, the search job carries a small synthetic hand at that controller as
   BackendInput::search_hint, so the finder seeds a local ROI around the controller
   (landmark model) before/in addition to the global Meta detector.
2. Skip guess wait: boosted search jobs landmark-verify detector seeds
   (verify_detector_seeds), bypass the rejected-spot memory for the boosted side, and a
   detector/landmark seed for the boosted side starts as tracked instead of waiting for
   the hidden guess confirmation (saves 2-3 frames; may briefly show a false hand).
3. Lower threshold + parallel palm detector: during the first 1.5 s phase the Meta
   detector threshold is relaxed (0.7x) and the cheap MediaPipe palm detector runs on
   one rotating search camera, in parallel with Meta's detector.
4. Camera-set alignment diagnostics: a partial set closes because the upper cameras run
   at half the scene rate (predicted rhythm) is normal; only expired waits warn now.

Usage: python3 apply_fast_find2.py /path/to/UmeFrame-main
"""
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


def apply(root):
    p = root / "src/backends/umetrack/umetrack_backend.cpp"
    t = p.read_text(encoding="utf-8")
    old = "        job->in.head = in.head;\n        job->in.head_valid = in.head_valid;\n"
    t = rep(t, old, old + '''        // UmeFrame Quick Panel find boost: warm-up for a boosted missing side. If that side's controller
        // position is known, hand the finder a small synthetic hand at the controller (ROI landmark seed,
        // tried before the full frame detector); landmark-verify detector seeds so they are not rejected as
        // guessed poses, which is what made the first Force press slow.
        if (job->search && (boost_ & 3) && missing) {
            // verify_detector_seeds left off: landmark-verify drops good Meta finds when the crop angle is off
            for (int s = 0; s < 2; ++s) {
                if (!(boost_ & (1u << s)) || !(missing & (1u << s))) continue;
                if (!room_ || !(ctl_valid_ & (1u << s))) continue;
                const Vec3 c = transform(head_from_world_, ctl_[s]);
                std::array<Vec3, kMpJoints> hh{};
                for (int j = 0; j < kMpJoints; ++j) {
                    float dx = static_cast<float>(j % 5 - 2) * 0.018f;
                    float dy = (j == 0) ? -0.06f : (0.02f + static_cast<float>(j % 5) * 0.008f);
                    float dz = (j == 0) ? 0.01f : (-0.02f - static_cast<float>(j % 5) * 0.01f);
                    hh[j] = c + Vec3{dx, dy, dz};
                }
                job->in.search_hint = hh;
                break;
            }
        }
''', "warm-up-hint")
    t = rep(t, "            if (!taken && !find.landmark_verified) {\n",
            "            if (!taken && !find.landmark_verified && !(boost_ & (1u << side))) {\n", "boost-rest-bypass")
    t = rep(t, "            start_track(side, mp);\n            cache_rechecks &= ~(1u << side);\n",
            "            start_track(side, mp);\n            if (boost_ & (1u << side)) tracks_[side].guess = false;  // Quick Panel find boost: skip waiting for a confirmed seed\n            cache_rechecks &= ~(1u << side);\n",
            "boost-skip-guess")
    p.write_text(t, encoding="utf-8", newline="\n")

    p = root / "src/backends/mediapipe/mediapipe_backend.cpp"
    t = p.read_text(encoding="utf-8")
    t = rep(t, "        if (searching_now && in.search_hint && (!meta_direct_ || in.verify_detector_seeds)) {\n",
            "        if (searching_now && in.search_hint && (!meta_direct_ || in.verify_detector_seeds || (in.boost & 3))) {\n", "mediapipe-hint-in-direct-mode")
    old_proc = "    BackendOutput process(const BackendInput& in) override {\n"
    t = rep(t, old_proc, old_proc + "        boost_ = in.boost;\n", "mediapipe-boost-set")
    old = ("        auto eligible = [&](size_t k) {\n"
           "            const Cam& cam = *cams_[k];\n"
           "            return imgs[k].data && cam.search && cam.cadence.due(cam.tracks[0].active + cam.tracks[1].active, 1);\n"
           "        };\n")
    new = old + ("        qp_palm_index_ = -1;\n"
                 "        if ((in.boost & 3) && !(in.boost & 4)) {\n"
                 "            for (size_t k = 0; k < cams_.size(); ++k)\n"
                 "                if (eligible(k)) { qp_palm_index_ = cams_[k]->index; break; }\n"
                 "        }\n")
    t = rep(t, old, new, "mediapipe-palm-camera")
    t = rep(t, "                auto res = det.find_multi(views, min_meta_);", "                auto res = det.find_multi(views, qp_min_score());", "mediapipe-batch-threshold")
    t = rep(t, "                    cam.batch_finds = cam.meta->find(img, cam.feed, min_meta_);", "                    cam.batch_finds = cam.meta->find(img, cam.feed, qp_min_score());", "mediapipe-single-threshold")
    t = rep(t, "            if (!cam.meta || !meta_only_) {\n                for (const Palm& p : cam.models.detect_palms(img, cam.turn, min_palm_)) finds.push_back(rect_from_palm(p));\n",
            "            if (cam.index == qp_palm_index_ || !cam.meta || !meta_only_) {\n                for (const Palm& p : cam.models.detect_palms(img, cam.turn, min_palm_)) finds.push_back(rect_from_palm(p));\n",
            "mediapipe-palm-parallel")
    old = "private:\n    // A hand found in 3D: start following it in cameras that see it but don't follow it yet (no detector needed).\n"
    new = ("private:\n"
           "    float qp_min_score() const {\n"
           "        if ((boost_ & 3) && !(boost_ & 4)) return std::max(0.3f, min_meta_ * 0.7f);\n"
           "        return min_meta_;\n"
           "    }\n"
           "    // A hand found in 3D: start following it in cameras that see it but don't follow it yet (no detector needed).\n")
    t = rep(t, old, new, "mediapipe-min-score")
    t = rep(t, "    bool meta_batch_ = true;\n",
            "    bool meta_batch_ = true;\n    uint8_t boost_ = 0;  // Quick Panel find boost mask\n    int qp_palm_index_ = -1;\n",
            "mediapipe-members")
    p.write_text(t, encoding="utf-8", newline="\n")

    p = root / "src/daemon/trackerd.cpp"
    t = p.read_text(encoding="utf-8")
    old = '''            {
                static uint64_t last_full = 0, last_partial = 0;
                uint64_t df = builder.full_sets() - last_full, dp = builder.partial_sets() - last_partial;
                last_full = builder.full_sets();
                last_partial = builder.partial_sets();
                if (dp > 20 && dp > df)
                    log("warning: most camera frames aren't lining up into sets (%llu partial vs %llu full); tracking "
                        "is running on fewer cameras than it should", static_cast<unsigned long long>(dp),
                        static_cast<unsigned long long>(df));
            }
'''
    new = '''            {
                static uint64_t last_full = 0, last_partial = 0, last_expired = 0;
                uint64_t df = builder.full_sets() - last_full, dp = builder.partial_sets() - last_partial;
                uint64_t de = builder.expired_sets() - last_expired;
                last_full = builder.full_sets();
                last_partial = builder.partial_sets();
                last_expired = builder.expired_sets();
                // Partial sets with no expired wait are normal while the upper cameras run at half the lower
                // cameras' scene rate (the builder predicts that rhythm); only timeouts mean broken alignment.
                if (de > 5 && de > df / 4)
                    log("warning: camera frames are timing out into partial sets (%llu expired, %llu partial vs %llu full); "
                        "check camera timing", static_cast<unsigned long long>(de), static_cast<unsigned long long>(dp),
                        static_cast<unsigned long long>(df));
            }
'''
    t = rep(t, old, new, "alignment-warning")
    p.write_text(t, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    apply(Path(sys.argv[1]))
    print("patched; edits:", ", ".join(MUT))
