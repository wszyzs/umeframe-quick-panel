# UmeFrame Quick Panel
[中文](README.md) · [English](README.en.md)

Current version: **0.7.1-beta.1 (in development)**

Adds a hand-tracking tab to the right of `?` in Steam Frame's Quick Access Menu (QAM): camera hand-tracking switch, Force Left/Right/Both, per-side permanent switches, controller lockout, anti-stuck protection, backup/restore, language sync, update channels. No system files (`/opt/steamvr`, `/etc`, …) are modified.

**The 0.7.1 breakthrough: single-hand patches are now built from source directly on the Frame.** Prebuilt diffs and binary hash matching are gone, so any self-compiled UmeFrame build works. Press **Build & Install Single-Hand Patch** (`构建安装单手补丁`) once in Settings; the panel finds or downloads the source, applies the patch, compiles locally (about 26 s), backs up the original binaries, installs and verifies the result. See the [Frame on-device build guide](docs/FRAME_BUILD_GUIDE.md) and the [PC assisted install guide](docs/PC_ASSIST_GUIDE.md).

## All legacy installers withdrawn (0.6.7 and earlier)

Downloads for every Release up to and including 0.6.7 have been disabled. Those versions' single-hand patches only matched the author's early temporary build (`wszyzs/UmeFrame-NPU-Temp`, repository since deleted); they offer no value for today's UmeFrame distributions and keeping them downloadable would only invite broken installs.

- **New users**: install 0.7.1 or later. The panel supports the latest official [Minty245/UmeFrame](https://github.com/Minty245/UmeFrame) and [zymooll/UmeFrame](https://github.com/zymooll/UmeFrame) (original author's repo, with CDSP HMX NPU acceleration); the single-hand patch is built from source on your own Frame — see "Single-hand patches" below.
- **Existing old-panel users**: everything else keeps working, but the old update feed is gone; upgrade manually from this repository's latest Release.
- **Your own build works too**: since 0.7.1 binary hash matching is no longer needed; the panel builds on your Frame from source. You can also follow the [on-device build guide](docs/FRAME_BUILD_GUIDE.md) and compile manually with [`apply_qp.py`](device/patch/apply_qp.py) + the official `frame_install.sh`.

## Screenshots

| Quick panel main page (Chinese) | In-headset photo |
| :---: | :---: |
| <img src="docs/demo-panel-zh-v070.png" height="420" alt="Quick panel main page (Chinese)"> | <img src="docs/demo-headset.png" height="420" alt="Quick panel inside the headset"> |

## How it works

```text
                      Steam Frame (SteamOS, user steamos)
┌────────────────────────────────────┐   CDP  ws://127.0.0.1:8081
│ SteamVR GamepadUI · barpopup page   │◀──────────────────────────────┐
│  #QuickAccess-Menu                  │                               │
│   ├─ native tabs ····· ? (help)     │                     ┌─────────┴──────────┐
│   ├─ #fht-qam-tab  (clone of ?)     │   HTTP  17872       │ fht_qamd.py         │
│   └─ #fht-qam-panel (own wrapper)   │◀───────────────────▶│ user systemd service│
│        └─ Shadow DOM: panel UI      │                     │ state/backup/update │
└────────────────────────────────────┘                     │ CDP inject/events   │
                                                           └─────────┬──────────┘
   busctl --user monitor ◀─── systemd user bus (SteamVR start)        │ user dirs only
   stream-events.fifo     ◀─── Frame driver (PC stream start/stop)    │
   find-events.fifo       ◀─── panel daemon (Force find boost)        │
              ┌──────────────────────────────────────────────────────┼─────────────────────────────┐
              ▼                                                      ▼                             ▼
  ~/.config/frame-hand-tracking/                     ~/.local/share/umeframe-quick-panel-backup/   ~/.config/fht-qam/
   handtracking.conf · driver.txt · fast_hands         manifest.json + files/ + marker            state.json · qam.log
```

- **Injection**: the daemon connects to CEF debug port ≈8081 on every `valve.steam.gamepadui.barpopup` page, clones the `?` tab, inserts `#fht-qam-tab` after it and mounts a Shadow DOM panel in its own wrapper; `fht-qam-*` prefix, idempotent re-injection, repairs QAM re-renders, leaves the fan panel alone.
- **State/backup**: the panel only calls `127.0.0.1:17872`; the daemon is the only writer. Before modifying UmeFrame files the user must back them up (files + SHA-256 manifest → separate backup dir); restore/uninstall verify hashes. If UmeFrame was upgraded after the backup, restore/uninstall skips the backed-up language/settings assets and restores only the configuration files so old UI files cannot overwrite the newer UmeFrame; marker only after real changes.
- **Single-hand patches** (built from source on the Frame since 0.7.1): 0.7.0 and earlier matched prebuilt diffs against the pristine binary SHA-256, but every self-compiled Frame can produce different hashes. 0.7.1 switches to **on-device source builds**: press **Build & Install Single-Hand Patch** in Settings and the panel patches UmeFrame source (`quick-panel-zymooll.patch` for `zymooll/UmeFrame`, `quick-panel-minty.patch` for `Minty245/UmeFrame` v1.2.0) and compiles it locally (about 26 s using dependencies already present from the official UmeFrame install). The binaries always match the UmeFrame installed on this Frame, eliminating hash mismatch entirely. The original `driver_fht.so` + `fht-trackerd` are backed up first; the result is installed, verified and the services restarted; Restore/Uninstall keep rolling back binaries and configuration. Source priority: ① a matching installed `~/.local/share/frame-hand-tracking/src/` is used directly (zero download); ② offline drop folder `~/.local/share/umeframe-quick-panel/ume-src/`; ③ online download (official GitHub plus two verified mirrors with automatic failover); ④ offline with no source → hint to place source in `ume-src/`. Temporary files are cleaned up automatically. Driver `driver_fht.cpp` adds `controllers_with_hands_left/right`, `hand_off_left/right`, `force-hold-role`, adaptive role-change debounce and stream events; tracker `trackerd.cpp` adds `hand_off_left/right` and `hand_force_left/right` into the pause/force masks. The driver and tracker must both carry the patch capability; if a mixed/half-patched state is detected, the panel falls back to global `controllers_with_hands` control and clears leftover per-side keys. Old step scripts are deprecated. See the [Frame on-device build guide](docs/FRAME_BUILD_GUIDE.md), the [PC assisted install guide](docs/PC_ASSIST_GUIDE.md) and [`device/patch/README.md`](device/patch/README.md).
- **Find boost**: off by default; enable it manually in Settings. When enabled, Force Left/Right/Both writes `find-events.fifo`; for 1.5 s the tracker searches the boosted side every 60 ms, re-verifies rejected seeds every 60 ms, skips half-rate and ignores controller-in-hand pausing for that side; when that side's controller position is known, finder candidates within 0.45 m of it are preferred (no controller → old order); if the hand is not confirmed after 1.5 s, an extended phase searches every 100 ms until the hand is confirmed (capped at 4.5 s total), then stops immediately.
- **PC stream suspend/restore**: the Frame driver writes `stream.state` + `stream-events.fifo` on stream start/stop; the daemon suspends Force/Permanently Enable (snapshot saved) and restores them afterwards; those actions are rejected while streaming.
- **Anti-stuck protection (Frame events only)**: runs at daemon start and when `busctl --user monitor` sees Frame `steamvr.service ActiveState → active`: dual permanent-enable reset; `fast_hands=90` → official `fast_hands.sh set 60`. No polling; no UmeFrame file reads while the panel is closed.
- **90Hz gate**: with `fast_hands` at 90 the mode controls are greyed out and rejected by the backend; switching back to 60/Off restores them; mid-session changes are otherwise left alone.
- **Updates**: GitHub Releases or a LAN `update-feed` (`~/.config/fht-qam/update-feed`), Stable/Beta channels, semver compare, SHA-256 check, safe extraction and VERSION verification. The default feed resolves the newest GitHub release through the Releases API list (Stable skips prereleases, Beta includes them; the dead `/releases/latest` path is not used); package version, file name and checksum come from the release's `update.json`. At release, the tag `v0.7.1-beta.1`, package `VERSION`, asset name `umeframe-quick-panel-0.7.1-beta.1.tar.gz` and `update.json` version agree (the updater still tolerates legacy tag vs package-core mismatches), falling back to the tag-normalized version plus the asset digest when `update.json` is unreachable. Put `tag:vX.Y.Z-beta.N` in the `update-feed` file (or set `FHT_QAM_UPDATE_TAG`) to pin a specific GitHub release; offline/404 failures degrade gracefully. Installation is staged: all program and language assets are extracted to a temporary directory beside the installation, then swapped in while the old files are retained; if an I/O error occurs during replacement, the already-replaced originals are restored. The service restarts after a successful install.

### Source download and offline drop folder

Since 0.7.1 the Settings button **Build & Install Single-Hand Patch** looks for local source first and downloads only when needed. You can also pre-place source in the offline drop folder to skip downloading entirely.

**Source priority**:

1. `~/.local/share/frame-hand-tracking/src/`: installed UmeFrame source, used directly with zero download when it matches the current version.
2. `~/.local/share/umeframe-quick-panel/ume-src/`: offline drop folder; accepts a `.tar.gz` source archive or an extracted source directory.
3. Online download, with automatic failover across the mirrors below.
4. Offline with no source: the panel shows a hint to place source in `ume-src/` — see the [PC assisted install guide](docs/PC_ASSIST_GUIDE.md).

**Mirror list** (rewrite rule: `https://<mirror>/<full original GitHub URL>`, works for release assets and archive tarballs):

| Order | Source | Example (zymooll source archive) |
| --- | --- | --- |
| 1 | gh-proxy.com | `https://gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |
| 2 | hk.gh-proxy.com | `https://hk.gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |
| 3 | GitHub official | `https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |

**Automatic failover**: the panel tries gh-proxy.com → hk.gh-proxy.com → official GitHub in order, moving to the next source on connection timeout, HTTP error, invalid archive or failed content verification. The connect phase times out after about 5 seconds, but the whole transfer is not capped at 5 seconds; only a long read stall fails an attempt. `gh.llkk.cc` was observed returning HTTP 200 with a parked-domain page, so the panel verifies actual content rather than trusting the status code. The two mirrors are endpoints of one long-running GitHub proxy project. Other candidates tested (`mirror.ghproxy.com`, `ghfast.top`, `github.kkgithub.com`, `github.moeyy.xyz`, `gitclone.com`, `ghproxy.net`) showed TLS failures, timeouts, 502s or unstable speed from the test machine and are not default sources. When downloading manually on a PC, use the mirror URLs above if GitHub is slow — see the [PC assisted install guide](docs/PC_ASSIST_GUIDE.md).

## Install

### GitHub direct download

```bash
cd ~
curl -fL -o uqp.tar.gz https://github.com/wszyzs/umeframe-quick-panel/archive/refs/heads/main.tar.gz
mkdir -p umeframe-quick-panel && tar xzf uqp.tar.gz -C umeframe-quick-panel --strip-components=1
cd umeframe-quick-panel && sh install.sh
```

### Local install (source folder already on the Frame)

```bash
cd ~/umeframe-quick-panel
sh install.sh
```

`install.sh` installs to `~/.local/share/umeframe-quick-panel/`, registers and starts the user service `fht-qam.service`. Flags: `--yes`, `--quiet` (non-interactive), and `--framely` (install the unit without enabling boot autostart).

### Single-hand patch: on-device source build (optional, required for per-side controls)

Since 0.7.1, once the panel is installed just open QAM → panel Settings and press **Build & Install Single-Hand Patch**. The panel finds or downloads the source, applies the source patch, reuses the build dependencies already present from the official UmeFrame install, compiles locally (about 26 s), backs up the original `driver_fht.so` and `fht-trackerd`, installs and verifies the binaries, then restarts the services. Temporary files are cleaned automatically; Restore/Uninstall keep rolling back from the backup.

If the in-panel build cannot complete, follow the [Frame on-device build guide](docs/FRAME_BUILD_GUIDE.md) to do it manually: fetch clean source → apply the matching source patch with [`apply_qp.py`](device/patch/apply_qp.py) (`quick-panel-zymooll.patch` for `zymooll/UmeFrame`, `quick-panel-minty.patch` for `Minty245/UmeFrame` v1.2.0) → repack and let the official `frame_install.sh install` compile and install on the Frame. If the Frame cannot reach GitHub or the mirrors, use the [PC assisted install guide](docs/PC_ASSIST_GUIDE.md) to download and verify the source on a PC, scp it into `ume-src/`, then press the button in the headset. Old step scripts (`apply_find_boost.py`, `apply_perhand.py`, `apply_tracker_handoff.py`, and the others) are deprecated.

`zymooll/UmeFrame` is the original author's main branch: it has native bare-metal Hexagon v75 CDSP HMX FP16 backbone + active slot mask support and falls back to CPU `ncnn_fp16` automatically. It is source-only (install via the official `frame_install.sh`) and has no `VERSION` file, so the panel showing `unknown` is normal (with `.git` present the display version is commit-anchored as `1.2.0+cdsp_hmx.<commit>`). `wszyzs/UmeFrame-NPU-Temp` is retired (repository deleted); an old NPU-Temp install is treated as an unknown variant. See [`device/patch/README.md`](device/patch/README.md) for build details, mixed-patch fallback and rollback.

### Framely plugin

- Installing the official `.framely` package runs `sh install.sh --framely --yes --quiet`: it installs and starts `fht-qam.service` for the current session but does not run `systemctl --user enable`, so boot startup follows Framely's plugin state; normal `sh install.sh` behavior is unchanged.
- Turning the plugin OFF in Framely restores the backup and stops `fht-qam`: it uses `POST /api/action {"action":"restore_fresh"}`, or `python3 fht_qamd.py --restore-only` when the daemon is stopped. Restore clears the marker and resets panel settings to defaults; re-enabling starts from a fresh state.
- Uninstalling from Framely invokes this project's staged flow (`uninstall` + `uninstall_progress` polling), keeping the progress UI and red error banner. A fresh install with no backup still cleans up and reports a warning.
- The Framely install hook does not patch or build anything; per-side features still require the user to press **Build & Install Single-Hand Patch** in the panel (or run `apply_qp.py` + `frame_install.sh` manually per the build guide).

## Uninstall / diagnostics

```bash
sh uninstall.sh    # restore UmeFrame files with the upgrade guard, clear marker, remove service + program + state + backup
sh diagnose.sh     # read-only: service, API state, dirs, 8081 CDP targets, log tail
```

## Usage

- **First run**: auto-opens Settings; press “Modify and Back Up Original Config” to unlock. Without a backup only gear/language/Open UmeFrame/backup are enabled.
- **Main panel**: master switch (`handtracking.conf enabled`), Force Left/Right/Both (3-press + countdown; per-side needs the driver patch and triggers the 1.5 s find boost), status card, Open UmeFrame, permanent disable/enable left/right (mutually exclusive; both disabled → master off + popup; enabling the second side needs a confirmation click).
- **Settings**: Language (English / 简体中文 / 繁體中文台灣) and Sync to UmeFrame; the single-hand patch entry **Build & Install Single-Hand Patch** (source discovery, local build, verification and service restart); Update channel (Stable/Beta) and Update; lockout 0–60 s; anti-stuck protection (disable needs 3 s countdown + 3 clicks); Restore (second confirmation, keeps UI language); Uninstall; bottom shows backup path `~/.local/share/umeframe-quick-panel-backup/` and version.
- **Supported UmeFrame versions/variants**: `zymooll/UmeFrame` main branch (original author; native CDSP HMX NPU support with bare-metal Hexagon v75 CDSP HMX FP16 backbone + active slot mask and automatic CPU `ncnn_fp16` fallback; source-only via the official `frame_install.sh`; no `VERSION` file — `unknown` is normal, and with `.git` the commit-anchored display version is `1.2.0+cdsp_hmx.182f3b4`) and `Minty245/UmeFrame` latest official release (`v1.2.0`). Since 0.7.1 the single-hand patch is built locally from source, so binary hash differences no longer matter. `wszyzs/UmeFrame-NPU-Temp` is retired (repository deleted); old NPU-Temp installs are treated as an unknown variant and are not force-built from mismatched source. Version regex: `^\s*v?1\.2\.0(?:[-+][0-9A-Za-z][0-9A-Za-z._\-+]*)?\s*$` (`unknown` counts as compatible); otherwise the incompatible-version dialog appears (force enable or ignore).
- **Single-hand & streaming**: per-side force/permanent switches need the built single-hand patch; turn both controllers on before streaming — Force/Permanently Enable are suspended automatically when the PC stream starts and restored when it ends. To see hand models on PC instead of Frame controller models, install the UmeFrame PC driver on the PC; Frame's `hand_model` is Frame-only.
- **Dev/test**: `python3 tools/build.py`, `python3 -m unittest discover -s tests -p "test_*.py"`, `python3 tools/browser_test.py` (Chrome), `python3 tools/make_release.py`, `GH_TOKEN_FILE=… python3 tools/publish.py`.

## Layout

```text
device/fht_qamd.py  daemon (state/backup/API/CDP injector/updates/events)
device/fht_qam.js   injected QAM front end (Shadow DOM)
device/patch/       unified quick-panel-zymooll.patch / quick-panel-minty.patch, apply_qp.py, deprecated step patches
docs/               FRAME_BUILD_GUIDE.md (on-device build guide), PC_ASSIST_GUIDE.md (PC assisted install guide) and screenshots
src/ tools/ tests/  front-end source, build/publish/test scripts
install.sh  uninstall.sh  diagnose.sh  VERSION
```

Runtime locations: panel install directory `~/.local/share/umeframe-quick-panel/` (offline source drop folder is `ume-src/` inside it); UmeFrame install and installed source `~/.local/share/frame-hand-tracking/` (`src/`, `driver/fht/`, `bin/fht-trackerd`); backup `~/.local/share/umeframe-quick-panel-backup/`.

## Credits

- Guided by **GPT-6.3 Astra**, this project was built jointly by **Qwen 4 Max**, **Dafeiyu v4.1 Flash 1214**, and **GLM-5.3**; I was just staring blankly at the computer.
