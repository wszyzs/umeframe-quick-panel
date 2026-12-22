# UmeFrame Quick Panel
[中文](README.md) · [English](README.en.md)

Adds a hand-tracking tab to the right of `?` in Steam Frame's Quick Access Menu (QAM): camera hand-tracking switch, Force Left/Right/Both, per-side permanent switches, controller lockout, anti-stuck protection, backup/restore, language sync, update channels. No system files (`/opt/steamvr`, `/etc`, …) are modified.

Repo: <https://github.com/wszyzs/umeframe-quick-panel> · Downloads: <https://github.com/wszyzs/umeframe-quick-panel/releases>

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
- **State/backup**: the panel only calls `127.0.0.1:17872`; the daemon is the only writer. Before modifying UmeFrame files the user must back them up (files + SHA-256 manifest → separate backup dir); restore/uninstall verify hashes; marker only after real changes.
- **Single-hand patches** (rebuilt from user-owned source): driver `driver_fht.cpp` adds `controllers_with_hands_left/right`, `hand_off_left/right`, `force-hold-role` (a forced side keeps its role while the hand is lost, no controller-pointer flicker); tracker `trackerd.cpp` adds `hand_off_left/right` OR-ed into `BackendInput::paused` (disabled side gets no finder, tracking or output; CPU/NPU alike). See [`device/patch/README.md`](device/patch/README.md).
- **Find boost**: Force Left/Right/Both writes `find-events.fifo`; for 1.5 s the tracker searches the boosted side every ~35 ms (~every frame), re-verifies rejected seeds every 60 ms, skips half-rate and ignores controller-in-hand pausing for that side; when that side's controller position is known, finder candidates within 0.45 m of it are preferred (no controller → old order); if the hand is not confirmed after 1.5 s the search interval relaxes to 60 ms until the hand is found (capped at 4.5 s total), and stops as soon as the hand is confirmed.
- **PC stream suspend/restore**: the Frame driver writes `stream.state` + `stream-events.fifo` on stream start/stop; the daemon suspends Force/Permanently Enable (snapshot saved) and restores them afterwards; those actions are rejected while streaming.
- **Anti-stuck protection (Frame events only)**: runs at daemon start and when `busctl --user monitor` sees Frame `steamvr.service ActiveState → active`: dual permanent-enable reset; `fast_hands=90` → official `fast_hands.sh set 60`. No polling; no UmeFrame file reads while the panel is closed.
- **90Hz gate**: with `fast_hands` at 90 the mode controls are greyed out and rejected by the backend; switching back to 60/Off restores them; mid-session changes are otherwise left alone.
- **Updates**: GitHub Releases or a LAN `update-feed` (`~/.config/fht-qam/update-feed`), Stable/Beta channels, semver compare, SHA-256 check, safe extraction, atomic replace, service restart.

## Install

### GitHub direct download

```bash
cd ~
curl -fL -o uqp.tar.gz https://github.com/wszyzs/umeframe-quick-panel/archive/refs/heads/main.tar.gz
mkdir -p umeframe-quick-panel && tar xzf uqp.tar.gz -C umeframe-quick-panel --strip-components=1
cd umeframe-quick-panel && sh install.sh
```

### Mirror download (jsDelivr CDN)

```bash
cd ~
curl -fL -o uqp.tar.gz https://cdn.jsdelivr.net/gh/wszyzs/umeframe-quick-panel@9b58051f006e1d413b92007a5494f199447f997b/install-bundle.tar.gz
mkdir -p umeframe-quick-panel && tar xzf uqp.tar.gz -C umeframe-quick-panel
cd umeframe-quick-panel && sh install.sh
```

### Local install (source folder already on the Frame)

```bash
cd ~/umeframe-quick-panel
sh install.sh
```

`install.sh` installs to `~/.local/share/umeframe-quick-panel/`, registers and starts the user service `fht-qam.service`.

## Uninstall / diagnostics

```bash
sh uninstall.sh    # restore UmeFrame files from backup, clear marker, remove service + program + state + backup
sh diagnose.sh     # read-only: service, API state, dirs, 8081 CDP targets, log tail
```

## Usage

- **First run**: auto-opens Settings; press “Modify and Back Up Original Config” to unlock. Without a backup only gear/language/Open UmeFrame/backup are enabled.
- **Main panel**: master switch (`handtracking.conf enabled`), Force Left/Right/Both (3-press + countdown; per-side needs the driver patch and triggers the 1.5 s find boost), status card, Open UmeFrame, permanent disable/enable left/right (mutually exclusive; both disabled → master off + popup; enabling the second side needs a confirmation click).
- **Settings**: Language (English / 简体中文 / 繁體中文台灣) and Sync to UmeFrame; Update channel (Stable/Beta) and Update; lockout 0–60 s; anti-stuck protection (disable needs 3 s countdown + 3 clicks); Restore (second confirmation, keeps UI language); Uninstall; bottom shows backup path `~/.local/share/umeframe-quick-panel-backup/` and version.
- **Supported UmeFrame versions**: official <https://github.com/zymooll/UmeFrame> (`v1.2.0`) and NPU fork <https://github.com/wszyzs/UmeFrame-NPU-Temp> (`1.2.0+cdsp_hmx.6d7162`, `v1.2.0-cdsp_hmx.6d7162-qp1`, any `1.2.0` + suffix). Regex: `^\s*v?1\.2\.0(?:[-+][0-9A-Za-z][0-9A-Za-z._\-+]*)?\s*$`; otherwise the incompatible-version dialog appears (force enable or ignore).
- **Single-hand & streaming**: per-side force/permanent switches need the driver patch; turn both controllers on before streaming — Force/Permanently Enable are suspended automatically when the PC stream starts and restored when it ends. To see hand models on PC instead of Frame controller models, install the UmeFrame PC driver on the PC; Frame's `hand_model` is Frame-only.
- **Dev/test**: `python3 tools/build.py`, `python3 -m unittest discover -s tests -p "test_*.py"`, `python3 tools/browser_test.py` (Chrome), `python3 tools/make_release.py`, `GH_TOKEN_FILE=… python3 tools/publish.py`.

## Layout

```text
device/fht_qamd.py  daemon (state/backup/API/CDP injector/updates/events)
device/fht_qam.js   injected QAM front end (Shadow DOM)
device/patch/       driver, tracker and find-boost source patches
src/ tools/ tests/  front-end source, build/publish/test scripts
install.sh  uninstall.sh  diagnose.sh  VERSION
```

## Credits

- This project was built entirely by **大肥鱼** (Dafeiyu).
