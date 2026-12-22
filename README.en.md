# UmeFrame Quick Panel
[中文](README.md) · [English](README.en.md)

Adds a hand-tracking tab to the right of the last native tab (the `?` help tab) in Steam Frame's **Quick Access Menu (QAM)** bottom bar. It opens the **Camera Hand Tracking** control panel.

UmeFrame has no official QAM extension API, so this uses the same approach as `steam-frame-fan-panel`: **inject a front-end script through GamepadUI's CEF debugging port (≈8081)**. The target page is the QAM overlay `valve.steam.gamepadui.barpopup`: the script clones the `?` tab inside `#QuickAccess-Menu`, adds its own content wrapper (same class structure as the native wrappers) under `#qam-scroll`, and renders the panel inside a Shadow DOM there. A user-level daemon reads/writes **the user's own** UmeFrame config files and backup snapshots. **No system files are modified** (`/opt/steamvr`, `/etc`, …), UmeFrame binaries are not patched by the panel, and backup/restore/uninstall are SHA-256 verified.

Repo: <https://github.com/wszyzs/umeframe-quick-panel> · Stable release: <https://github.com/wszyzs/umeframe-quick-panel/releases/latest> · Beta channel: pre-releases (e.g. `v0.2.1-beta.1`).

## Feature map (handoff → implementation)

| Handoff item | Implementation |
| --- | --- |
| QAM tab right of `?`, full panel, no native node removed | Injected into every `valve.steam.gamepadui.barpopup` target; clones the last native tab, own `#fht-qam-root` Shadow DOM host; isolated `fht-qam-*` prefix, idempotent, coexists with the fan panel |
| Master switch reads real state, not persisted | Reads/writes `handtracking.conf` `enabled`; turning off clears force, resets + disables permanent-enable; restart protection handled at daemon start |
| Force Left / Right / Both, 3-press 0/3→3/3 + jelly, lockout bar | Per-side `controllers_with_hands_left/right = false` (needs driver patch); both = `controllers_with_hands = false` or per-side; countdown enforced by the daemon, survives panel reloads; 0 s cooldown never starts a force |
| Status card (backend / model / service) | Reads `umetrack_backbone`, `backend`, `umetrack_model`, `systemctl --user is-active fht-trackerd`; shows "not installed" and disables controls when UmeFrame is missing |
| Open UmeFrame | Starts `~/.local/share/frame-hand-tracking/bin/fht_settings` in the user session |
| Permanently Disable left/right | Driver key `hand_off_left/right = 1`; both on → master off, both switches reset, popup; mutually exclusive with permanent-enable |
| Permanently Enable left/right | Driver key `controllers_with_hands_left/right = false`; second side needs a confirmation click (blue ring + hint); reset + disabled when master is off |
| Modify and Back Up Original Config | Captures the six UmeFrame files + SHA-256 manifest into the backup dir, then applies; gate: everything except gear/language/open is disabled without a valid backup; later backups overwrite the old one |
| Language `lang` vs `umeLang`, sync | UI language only in plugin state; sync: English restores the backed-up original language files, Chinese uses `device/lang/zh`, Traditional Chinese uses `device/lang/zh-Hant` |
| Restore (second confirmation, keeps `lang`, clears marker) | Verifies manifest hashes first; restores files + snapshot (per-hand flags, rate, `umeLang`); keeps backup; UI language untouched |
| Uninstall | Restores from backup (incl. language), clears marker, stops/removes the user unit, program dir, state dir and backup dir |
| Anti-stuck protection | Persisted; 3 s countdown + 3 confirm clicks; on daemon start (after SteamVR/device restart): dual permanent-enable → both off, `fast_hands` 90 → official `fast_hands.sh set 60` |
| Cooldown 0–60 s, version gate with ignore option, residual/damaged marker detection | Implemented as in the handoff; marker is written only after a successful UmeFrame-modifying action (not by backup alone) |
| Update channel | Real self-update via GitHub Releases or a LAN `update.json` feed: Stable/Beta, semver compare, SHA-256 check, safe extract, atomic replace, service restart |
| Single-side stop | Driver `hand_off_*` makes the hand device yield that side; tracker-side per-side skip is not in this repo yet |

## Install (on the Frame, normal `steamos` user, no sudo)

```bash
cd ~/umeframe-quick-panel
sh install.sh
```

Installs `~/.local/share/umeframe-quick-panel/` (code), `~/.config/systemd/user/fht-qam.service` and starts it. The daemon retries the CDP connection every 3 s, so installing while SteamVR is off is fine. Open the QAM from the dashboard's battery icon: the hand tab sits to the right of `?`. The binary accepts no root privileges and never writes outside the user's home.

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

## UI scaling and in-panel dropdowns

The panel is laid out for a 540 px-wide QAM pane and uniformly scaled to the real content wrapper (`transform: scale(k)`, k = wrapper width / 540, clamped 0.45–1.6, host size divided by k). The settings/dialog modals are sized against the scaled host (`max-height: 100%`), not `100vh`, so the top of the settings dialog (including the backup button) is always reachable; the small-pane case (380×555) is covered by a headless-Chrome test. The language and update-channel pickers are custom expandable lists inside the Shadow DOM.

## Version gate and restart logic

- UmeFrame version is read from `FHT_QAM_UME_VERSION` or candidate `VERSION` files (`~/.local/share/frame-hand-tracking[/share/frame-hand-tracking|/src]/VERSION`, `~/UmeFrame-NPU-Temp/VERSION`, `~/UmeFrame-latest-NPU-ready/VERSION`, `~/UmeFrame/VERSION`, …). If none is found it is `unknown` and treated as compatible.
- Compatible regex: `^\s*v?1\.2\.0(?:[-+][0-9A-Za-z][0-9A-Za-z._\-+]*)?\s*$` — the official bundle `v1.2.0` and the NPU fork's `1.2.0+cdsp_hmx.6d7162` / `v1.2.0-cdsp_hmx.6d7162-qp1` (any 1.2.0 + suffix, NPU enabled) are accepted. Anything else shows the incompatible-version dialog (force-enable or permanently ignore; appears on every restart unless ignored).
- With anti-stuck protection on, the checks are event-driven (no polling): ① at daemon start (boot / service restart); ② when the resident `busctl --user monitor org.freedesktop.systemd1` sees `steamvr_2eservice` `ActiveState → active` (SteamVR restart / new session). No fallback polling; if `busctl` is absent only the startup check runs. Action: both permanent-enable on → both off; `fast_hands` = 90 → `fast_hands.sh set 60`; toast notice.

## Backup / restore / residual states

| Case | Behaviour |
| --- | --- |
| First backup | Copy UmeFrame-owned files + snapshot + SHA-256 manifest (does not write marker) |
| Normal modifying action | Marker written after success |
| Restore | Validate manifest → restore files → clear marker → `modifiedApplied=false`; backup kept; UI `lang` untouched |
| Plugin force-deleted, installed again | With residual backup: ask whether to restore (cancel closes the app; confirm restores and clears marker). Marker left without backup: "UmeFrame has already been modified, please reinstall UmeFrame" |
| Uninstall | Restore files, clear marker, remove program/state/backup dirs |

Snapshot = `umeLang`, per-side permanent flags, `umeframeHz`. Not in backup: panel UI, plugin state/logs, `lang`, lockout duration, protection flag.

## Update channels

- Settings offers **Stable** (releases without the pre-release flag) and **Beta** (including pre-releases). Versions are compared semver-style; no downgrade.
- `check_update` uses the GitHub Releases API of `UPDATE_REPO_DEFAULT` (`wszyzs/umeframe-quick-panel`, override with `FHT_QAM_UPDATE_REPO`), or — if `~/.config/fht-qam/update-feed` exists (or `FHT_QAM_UPDATE_FEED` is set) — a LAN/self-hosted `update.json`:
  `{"channels":{"stable":{"version":…,"file":…|"url":…,"sha256":…},"beta":{…}}}`. Relative `file` resolves against the feed URL.
- `update_install`: download the tarball → verify SHA-256 (release asset digest or `update.json`) → extract only `VERSION` and `device/` (reject `..`, links) → atomically replace `fht_qamd.py`, `fht_qam.js`, `lang/`, `VERSION` in `~/.local/share/umeframe-quick-panel/` → restart `fht-qam.service` after 1 s. Backup/state/UmeFrame files are untouched.
- Packaging: `python3 tools/make_release.py` → `dist/umeframe-quick-panel-<ver>.tar.gz`, `dist/update.json`, `dist/SHA256SUMS`.
- Publishing: `GH_TOKEN_FILE=… python3 tools/publish.py [--prerelease]` (Git Data API pushes the whole tree, creates the `v<ver>` release and uploads assets), or push a `v*` tag to run `.github/workflows/release.yml` (tags with `-` become pre-releases → Beta).

## Single-hand features: driver / tracker patches

UmeFrame officially has only the global `controllers_with_hands` key and no per-side tracker stop. The patches are applied to the user's own copy of the UmeFrame source, then rebuilt and installed under the user's home; no system files are changed.

- **Driver patch** `device/patch/apply_perhand.py` (source: `drivers/steamvr/driver_fht.cpp`): adds live keys `controllers_with_hands_left/right` and `hand_off_left/right`, plus `force-hold-role` (a forced / permanently enabled side keeps the hand's role even while the hand is lost; `hand_off_<side> = 1` still wins). Rebuild `driver_fht`, back up & replace `~/.local/share/frame-hand-tracking/driver/fht/`, restart SteamVR.
- Without the driver patch the panel degrades automatically: `perHand=false`, per-side buttons disabled with a hint; master, Force Both, language sync, backup/restore/uninstall and update keep working.
- The patches are independent of the inference backend: CPU (`ncnn_int8`/`onnx`/…) and NPU (`cdsp_hmx`) share one code path, so no separate adaptation/build is needed. Reinstalling/upgrading UmeFrame overwrites the patched driver; re-apply the patch to the new source and rebuild.
- `streaming_hands = frame`: turn both controllers on before starting a stream, because a controller turned on after the stream starts cannot reach the PC for that session. Force / permanent-enable states make the hand hold the side and would block a controller; currently you have to switch them off before streaming (automatic suspend during streaming and a controllers-online check are not implemented yet).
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
| Force / permanent-enable blocks controllers while streaming | turn these off and controllers on before streaming (automatic handling not implemented) |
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
