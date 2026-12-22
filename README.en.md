# UmeFrame Quick Panel
[中文](README.md) · [English](README.en.md)

Adds a hand-tracking tab to the right of the last native tab (the `?` help tab) in Steam Frame's **Quick Access Menu (QAM)** bottom bar. It opens the **Camera Hand Tracking** control panel.

UmeFrame has no official QAM extension API, so this uses the same approach as `steam-frame-fan-panel`: **inject a front-end script through GamepadUI's CEF debugging port (≈8081)**. The target page is the QAM overlay `valve.steam.gamepadui.barpopup`: the script clones the `?` tab inside `#QuickAccess-Menu`, adds its own content wrapper (same class structure as the native wrappers) under `#qam-scroll`, and renders the panel inside a Shadow DOM there. A user-level daemon reads/writes **the user's own** UmeFrame config files and backup snapshots. **No system files are modified** (`/opt/steamvr`, `/etc`, …), UmeFrame binaries are not patched by the panel, and backup/restore/uninstall are SHA-256 verified.

Repo: <https://github.com/wszyzs/umeframe-quick-panel> · Stable release: <https://github.com/wszyzs/umeframe-quick-panel/releases/latest> · Beta channel: pre-releases (e.g. `v0.2.1-beta.1`).

## How it works

```text
                      Steam Frame (SteamOS, user steamos)
┌────────────────────────────────────┐   CDP  ws://127.0.0.1:8081
│ SteamVR GamepadUI · barpopup page   │◀──────────────────────────────┐
│  #QuickAccess-Menu                  │                               │
│   ├─ native tabs ····· ? (help)     │                     ┌─────────┴──────────┐
│   ├─ #fht-qam-tab  (clone of ?)     │   HTTP  17872       │ fht_qamd.py         │
│   └─ #fht-qam-panel (own wrapper)   │◀───────────────────▶│ user systemd service│
│        └─ Shadow DOM: panel UI      │                     │ · state / actions   │
└────────────────────────────────────┘                     │ · backup/restore    │
                                                           │ · updates / injector│
   busctl --user monitor ◀─── systemd user bus (SteamVR)    │ · SteamVR events    │
                                                           └─────────┬──────────┘
                                                                     │ user dirs only
              ┌──────────────────────────────────────────────────────┼─────────────────────────────┐
              ▼                                                      ▼                             ▼
  ~/.config/frame-hand-tracking/                     ~/.local/share/umeframe-quick-panel-backup/   ~/.config/fht-qam/
   handtracking.conf · driver.txt · fast_hands         manifest.json + files/ + marker            state.json · qam.log
```

**Injection**: UmeFrame has no QAM extension API, so the daemon connects to CEF debug port ≈8081 on every `valve.steam.gamepadui.barpopup` page and injects one front-end script. It clones the last native tab in `#QuickAccess-Menu [role=tablist]` (the `?` help tab), inserts `#fht-qam-tab` after it and adds its own wrapper (native wrapper class structure) under `#qam-scroll` holding a Shadow DOM panel. Only `fht-qam-*` prefixes are used, re-injection is idempotent, QAM re-renders are repaired automatically, and the fan panel is never touched.

**State and actions**: the panel only calls the local HTTP API (`127.0.0.1:17872` `/api/state`, `/api/action`); the daemon is the only writer. Before modifying UmeFrame files the user must "Modify and Back Up Original Config": the files that may change plus a SHA-256 manifest go to a dedicated backup directory; restore/uninstall verify the hashes and restore the whole set; the marker is written only after a real change.

**Single-hand features (source patches, rebuilt in user space)**:
- Driver `driver_fht.cpp`: adds `controllers_with_hands_left/right` (Force / Permanently Enable), `hand_off_left/right` (Permanently Disable) and `force-hold-role` (a forced side keeps the hand's role even while the hand is lost, so the controller pointer never flickers).
- Tracker `trackerd.cpp`: adds live `hand_off_left/right` keys OR-ed into `BackendInput::paused`; the disabled side gets no finder search, no model runs and no output in the umetrack/meta backend. Identical for CPU (ncnn/onnx) and NPU (cdsp_hmx). The panel's per-side permanent-disable writes both `driver.txt` and `handtracking.conf`.
- Reinstall/upgrade of UmeFrame overwrites patched binaries; re-apply the patches to the new source and rebuild. Without the driver patch the panel degrades (per-side buttons disabled).

**Anti-stuck protection (event-driven)**: runs once at daemon start and whenever the resident `busctl --user monitor org.freedesktop.systemd1` sees `steamvr.service ActiveState → active`: both permanent-enable switches reset; `fast_hands` 90 → official `fast_hands.sh set 60`. No polling and no UmeFrame file reads while the panel is closed (idle CPU ≈ 0). While the panel is open it reads state every 1.2 s; 90Hz greys out the mode controls (enforced in the backend too) and switching back to 60/Off restores them automatically.

**Find boost on Force**: pressing Force Left/Right/Both makes the daemon write `"<mask> 1500"` to `~/.config/fht-qam/find-events.fifo`. A tracker built with `apply_find_boost.py` blocks on that FIFO; for 1.5 s it sets `BackendInput::boost` for the chosen side(s): the search interval for the missing boosted side drops to **35 ms (about every frame, at most ~30 finder passes/s)**, rejected-seed re-verification drops from 140–400 ms to 60 ms, half-rate frame skipping is disabled for that side, and `pause_when_controllers_active` is ignored for the boosted side during the window (it is searched even if a controller is held). Worst-case acquisition becomes ~1 frame + one finder pass instead of the 125/500/1000 ms pacing; it only searches while the side is missing and returns to the normal cadence after 1.5 s. Applies to the umetrack/meta backend (not MediaPipe-only).

**PC streaming session events**: the Frame driver writes `stream.state` + a line to `stream-events.fifo` on `kPcStreaming` edges; the daemon's `stream_listener` blocks on the FIFO, suspends Force / Permanently Enable with a snapshot when a stream starts and restores them when it ends; a daemon restart reconciles from `stream.state`.

**Updates**: `check_update`/`update_install` use GitHub Releases or a LAN `update-feed`: semver compare, SHA-256 verification, safe extraction allowing only `VERSION` + `device/`, atomic replace of the program files and a service restart.

## Install (on the Frame, normal `steamos` user, no sudo)

### Option A: GitHub (online)

```bash
# A1. git clone
cd ~
git clone https://github.com/wszyzs/umeframe-quick-panel.git
cd umeframe-quick-panel && sh install.sh

# A2. no git: download the source archive directly
cd ~
curl -fL -o uqp.tar.gz https://github.com/wszyzs/umeframe-quick-panel/archive/refs/heads/main.tar.gz
mkdir -p umeframe-quick-panel && tar xzf uqp.tar.gz -C umeframe-quick-panel --strip-components=1
cd umeframe-quick-panel && sh install.sh
```

### Option B: mirror (e.g. a GitHub proxy or your own Alibaba Cloud OSS)

A mirror only replaces the download URL — prefix the GitHub URL (or host the archive yourself):

```bash
MIRROR=https://gh-proxy.com/      # example GitHub proxy prefix; use https://ghproxy.net/ or any mirror you trust
cd ~
curl -fL -o uqp.tar.gz "${MIRROR}https://github.com/wszyzs/umeframe-quick-panel/archive/refs/heads/main.tar.gz"
mkdir -p umeframe-quick-panel && tar xzf uqp.tar.gz -C umeframe-quick-panel --strip-components=1
cd umeframe-quick-panel && sh install.sh
```

- **Alibaba Cloud**: `mirrors.aliyun.com` does not host arbitrary GitHub repositories (its github mirror carries Linux package installers), so the Alibaba route is your own OSS bucket: upload `main.tar.gz` (or a Release's `umeframe-quick-panel-<ver>.tar.gz` self-update package) and use
  `https://<bucket>.oss-cn-<region>.aliyuncs.com/umeframe-quick-panel/main.tar.gz` in the command; or mirror the repo on Gitee / Alibaba Codeup and `git clone` that URL.
- You can also copy the source directory to the Frame with scp and run `sh install.sh` (recommended when the Frame has no internet).
- The Release asset `umeframe-quick-panel-<ver>.tar.gz` is the **self-update package** (only `VERSION` + `device/`, no `install.sh`); for a manual install use the source archive above. The panel's Update downloads and installs it automatically.
- A mirror only helps the install download; the in-panel Update still queries GitHub Releases. Offline devices use `~/.config/fht-qam/update-feed` pointing at a LAN/self-hosted `update.json` (see the usage manual).

This installs `~/.local/share/umeframe-quick-panel/` (code), `~/.config/systemd/user/fht-qam.service` and starts it. The daemon retries the CDP connection every 3 s, so installing while SteamVR is off is fine. Open the QAM from the dashboard's battery icon: the hand tab sits to the right of `?`. The binary accepts no root privileges and never writes outside the user's home.

Uninstall / diagnostics:

```bash
sh uninstall.sh    # restore UmeFrame files from backup, clear marker, remove service + program + state + backup dir
sh diagnose.sh     # read-only: service, API state, dirs, 8081 CDP targets, log tail
```

## First run: back up first

Without a valid backup the panel shows a persistent red bilingual warning, auto-opens Settings on first run, and only allows the gear, the backup button, the language picker and Open UmeFrame. Press **Modify and Back Up Original Config**: the daemon copies the UmeFrame-owned files that may be changed (`handtracking.conf`, `driver.txt`, `fast_hands`, `bin/fht_settings`, `share/fht_settings/settings.rml`, `fonts/simhei.ttf` if present) with a SHA-256 manifest into **`~/.local/share/umeframe-quick-panel-backup/`**, applies changes, then unlocks the panel. The backup path is shown at the bottom of Settings above `v0.2.1 · by 无色之羽`. The backup directory is outside the program directory and outside `~/.config/fht-qam`; normal uninstall removes it after restoring. Existing backups from older versions (`~/.config/fht-qam/backup`) are migrated automatically.

Marker rules: written only after `set_master`, `force`, `set_perm_*` or `lang_sync` succeeded; backup alone does not write it. Restore clears it; forced delete of the plugin keeps marker + backup so a reinstall offers to restore, or reports "UmeFrame has already been modified, please reinstall UmeFrame".

## Main panel

- **Camera Hand Tracking** master switch: reads/writes `enabled`; not persisted; off clears force and resets/disables permanent-enable; on starts `fht-trackerd` if it is not running.
- **Force Left / Right** (driver patch needed): per-side `controllers_with_hands_<side> = false` for the configured lockout time, then restored automatically. With the patched driver the forced side keeps its role even while the hand is temporarily lost, so the controller's pointer doesn't flicker.
- **Force Both**: three presses (0/3→3/3 segments, jelly animation); lockout countdown with bar; buttons disabled while active; 0 s never sticks.
- **Current Status**: state, backend (CDSP HMX / NCNN…), model (Meta Quest 3…), service running/stopped; read-only.
- **Open UmeFrame** launches `fht_settings`.
- **Permanently Disable left/right**: `hand_off_left/right = 1`; per-side hand never takes over; both on → automatic master off + switches reset + popup.
- **Permanently Enable left/right**: `controllers_with_hands_<side> = false`, persisted; the second side's first click only arms a confirmation; reset and disabled while master is off.

## Settings

- **Modify and Back Up Original Config** (top, pulsing until applied) + red bilingual warning.
- **Language**: custom in-panel dropdown (Shadow DOM, not a native `<select>` — CEF overlays do not render native popup lists): English / 中文（简体）/ 繁體中文（台灣）. Changes UI language only; **Sync Language to UmeFrame** is enabled when `canModify && lang != umeLang`.
- **Update channel**: custom dropdown Stable / Beta; check + install update, status line above the version note.
- **Lockout duration**: slider 0–10 s, numeric input 0–60 s, clamped 0–60 s.
- **Anti-stuck protection**: switch; disabling requires 3 s countdown + 3 confirm clicks (jelly animation, cancel available); enabling again is direct.
- **Restore**: second-level confirmation; restores all backed-up UmeFrame files and the snapshot; keeps the backup; does not restore the UI language; refuses when manifest hash validation fails without touching live files.
- **Update**: check GitHub Releases / feed then install if newer (see below).
- **Uninstall**: warning + confirmation; restores files (incl. language), clears marker, removes user service, program dir, state dir and backup dir.
- Bottom small print: `Backup location: /home/steamos/.local/share/umeframe-quick-panel-backup/` and `v0.2.1 · by 无色之羽`.

## Single-hand features: driver / tracker patches

UmeFrame officially has only the global `controllers_with_hands` key and no per-side tracker stop. The patches are applied to the user's own copy of the UmeFrame source, then rebuilt and installed under the user's home; no system files are changed.

- **Driver patch** `device/patch/apply_perhand.py` (source: `drivers/steamvr/driver_fht.cpp`): adds live keys `controllers_with_hands_left/right` and `hand_off_left/right`, plus `force-hold-role` (a forced / permanently enabled side keeps the hand's role even while the hand is lost; `hand_off_<side> = 1` still wins). Rebuild `driver_fht`, back up & replace `~/.local/share/frame-hand-tracking/driver/fht/`, restart SteamVR.
- Without the driver patch the panel degrades automatically: `perHand=false`, per-side buttons disabled with a hint; master, Force Both, language sync, backup/restore/uninstall and update keep working.
- The patches are independent of the inference backend: CPU (`ncnn_int8`/`onnx`/…) and NPU (`cdsp_hmx`) share one code path, so no separate adaptation/build is needed. Reinstalling/upgrading UmeFrame overwrites the patched driver; re-apply the patch to the new source and rebuild.
- `streaming_hands = frame`: turn both controllers on before starting a stream, because a controller turned on after the stream starts cannot reach the PC for that session. The Frame driver now emits a PC-stream event (`~/.config/fht-qam/stream.state` + `stream-events.fifo`) on `kPcStreaming` edges; the daemon listens on the FIFO (blocking read, no polling): when a stream starts it temporarily suspends Force / Permanently Enable (`controllers_with_hands_* = true`, snapshot saved) so controllers hold the roles for Steam Link, and restores them when the stream ends. During a stream these controls are greyed out and rejected by the backend. Permanent-disable is unaffected. A controllers-online check is still not implemented — turn controllers on before streaming.
- The "permanently disable stops the whole tracker pipeline for that side" tracker patch (`trackerd.cpp`) is **not** included yet; currently `hand_off_<side>` works at the driver level (that hand never takes the side), while cameras and `fht-trackerd` keep running.

## Files

| Path | Content |
| --- | --- |
| `~/.local/share/umeframe-quick-panel/` | program: `fht_qamd.py`, `fht_qam.js`, `lang/`, `VERSION` |
| `~/.config/systemd/user/fht-qam.service` | user service (`Restart=always`, no `PartOf=graphical-session.target`) |
| `~/.config/fht-qam/state.json` | panel state (disposable) |
| `~/.config/fht-qam/qam.log` | daemon log |
| `~/.config/fht-qam/update-feed` | optional LAN update feed URL |
| `~/.local/share/umeframe-quick-panel-backup/` | backup (`manifest.json`, `files/`) and `marker` |
| `~/.config/frame-hand-tracking/handtracking.conf`, `driver.txt`, `fast_hands` | UmeFrame user config that may be modified (all backed up) |
| `~/.local/share/frame-hand-tracking/bin/fht_settings`, `share/fht_settings/settings.rml`, `fonts/simhei.ttf` | language assets replaced by language sync (backed up) |
| `~/.local/share/frame-hand-tracking/backup-driver-before-*` | driver binary backups before patch/role-hold changes |


**Performance**: while the panel is open the front end asks for `/api/state` every 1.2 s (that is when UmeFrame files such as `fast_hands` are read). With the panel closed the daemon reads no UmeFrame files and spawns no `systemctl`; its only timer compares the in-memory force deadline. Switching UmeFrame to 90Hz mid-session is left alone — nothing intervenes until the next restart. While the panel is open, 90Hz greys out the mode controls (enforced in the backend too) and switching back to 60/Off restores them automatically.

## Diagnostics / troubleshooting

`sh diagnose.sh` (read-only). Logs: `~/.config/fht-qam/qam.log`, `~/.local/share/Steam/logs/vrserver.txt` (driver role switches), `journalctl --user -u fht-trackerd`.

| Symptom | Check / fix |
| --- | --- |
| No hand tab in QAM | service active; log shows `CDP connected … barpopup…`; open QAM from the dashboard battery icon; daemon re-injects after SteamVR restarts |
| Panel clipped / wrong scale | `window.__fhtQam.debug().scale`; wrapper size; design width 540; modals sized against host, not vh |
| Per-side buttons grey | `perHand=false`: driver patch missing / not rebuilt / overwritten by official update |
| Controller ray flashes while forcing one side | need driver build with `force-hold-role` loaded (SteamVR restart); old logs show 5 s put down/in hand cycles = old driver |
| Permanent-disable side still takes over | check `driver.txt` has `hand_off_<side> = 1`; look for that side's put down / in hand cycles in `vrserver.txt` |
| Force / permanent-enable blocks controllers while streaming | they are suspended automatically on PC stream start / restored on stream end; make sure the controllers are on before starting the stream |
| Update check fails | device needs internet/DNS for GitHub, or configure `update-feed` |
| Version dialog every restart | tick "don't show again" or version doesn't match the regex |
| Reinstall says UmeFrame was modified | marker exists without backup — reinstall UmeFrame or restore the backup |

## Development / build / test

```bash
python3 tools/build.py                 # src/{panel.html,adapter.js,i18n.json} -> device/fht_qam.js
python3 tools/make_hant.py             # generate device/lang/zh-Hant
python3 tools/make_preview.py          # preview.html (real bundle + in-page mock API)
python3 -m unittest discover -s tests -p "test_*.py"     # 22 backend tests
python3 tools/browser_test.py          # headless Chrome end-to-end (needs local Chrome)
python3 tools/make_release.py          # build dist/ self-update package
GH_TOKEN_FILE=… python3 tools/publish.py   # push source + release + assets
node --check device/fht_qam.js
```

Safety boundary: reads/writes only user directories (`~/.config/frame-hand-tracking`, `~/.local/share/frame-hand-tracking`, `~/.config/fht-qam`, `~/.local/share/umeframe-quick-panel*`) and the user systemd instance; no `/opt/steamvr`, `/etc` or root; driver/tracker patches apply to the user's own UmeFrame source copy; UmeFrame program files themselves are not patched by the panel (language sync replaces user language assets per the handoff, and those are backed up/restorable).

## Credits

- This project was built entirely by **大肥鱼** (Dafeiyu).
