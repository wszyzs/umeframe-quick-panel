#!/usr/bin/env python3
"""UmeFrame Quick Panel daemon (user level, Python 3 standard library only).

Responsibilities
  * read / modify only the user's UmeFrame files (config + installed language
    assets) and the plugin's own directory; never touches /opt/steamvr, /etc or
    any system file
  * backup / restore / marker logic per the handoff document
  * HTTP API on 127.0.0.1:17872 for the injected QAM frontend (CORS)
  * optional CEF/CDP injector that injects device/fht_qam.js into GamepadUI

Run:  python3 fht_qamd.py [--port 17872] [--no-injector]
"""
import argparse
import base64
import hashlib
import io
import json
import logging
import os
import re
import shlex
import signal
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "0.6.7"
QP_PATCH_VERSION = "0.6.7"
UPDATE_REPO_DEFAULT = "wszyzs/umeframe-quick-panel"
DEFAULT_PORT = 17872
# Supported UmeFrame versions. Base 1.2.0, with an optional suffix:
#   official  https://github.com/zymooll/UmeFrame            -> 1.2.0
#   NPU fork  https://github.com/wszyzs/UmeFrame-NPU-Temp    -> 1.2.0-cdsp_hmx.6d7162-qp1,
#                                                               1.2.0-npu, 1.2.0+cdsp_hmx, ...
COMPATIBLE_VERSION_PATTERN = r"^\s*v?1\.2\.0(?:[-+][0-9A-Za-z][0-9A-Za-z._\-+]*)?\s*$"
COMPATIBLE_VERSION_RE = re.compile(COMPATIBLE_VERSION_PATTERN)
COMPATIBLE_VERSIONS = {"1.2.0"}
DEFAULT_COOLDOWN_MS = 5000

# UmeFrame-owned files that this plugin may change (relative to $HOME).
TRACKED_FILES = [
    ".config/frame-hand-tracking/handtracking.conf",
    ".config/frame-hand-tracking/driver.txt",
    ".config/frame-hand-tracking/fast_hands",
    ".local/share/frame-hand-tracking/bin/fht_settings",
    ".local/share/frame-hand-tracking/share/fht_settings/settings.rml",
    ".local/share/frame-hand-tracking/share/fht_settings/fonts/simhei.ttf",
]
LANG_FILES = [
    ".local/share/frame-hand-tracking/bin/fht_settings",
    ".local/share/frame-hand-tracking/share/fht_settings/settings.rml",
    ".local/share/frame-hand-tracking/share/fht_settings/fonts/simhei.ttf",
]
CONF_FILES = [rel for rel in TRACKED_FILES if rel not in LANG_FILES]
RESTORE_UPGRADE_WARNING = "UmeFrame was updated; language/settings files were not rolled back"
UNINSTALL_NO_BACKUP_WARNING = "No backup found; UmeFrame files were not restored"
DEFAULT_UNINSTALL_STAGE_DELAY = 0.55
UNINSTALL_DONE_HOLD = 1.1
MAX_UNINSTALL_STAGE_DELAY = 5.0
INJECTOR_TEARDOWN_JS = "(function(){try{if(window.__fhtQam&&window.__fhtQam.teardown)window.__fhtQam.teardown();}catch(e){}return true})()"
INJECTOR_TEARDOWN_TIMEOUT = 1.5
DEFAULT_FRAMELY_PLUGIN_ID = "ume.umeframe-quick-panel"
FRAMELY_MARKER_FILE = ".framely-managed"
FRAMELY_BIN = "/var/lib/framely/current/bin/framely"
FRAMELY_UNINSTALL_TIMEOUT = 20
# SteamVR GamepadUI's CEF page is served from this trusted local UI host; the injected
# adapter fetches the daemon API cross-origin from here.
STEAM_UI_ORIGINS = frozenset({
    "https://steamloopback.host",
    "http://steamloopback.host",
})
DIAGNOSTICS_DIR_NAME = "diagnostics"
DIAGNOSTICS_PREFIX = "fht-qam-diagnostics-"
DIAGNOSTICS_KEEP = 2
DIAGNOSTICS_MAX_BYTES = 5 * 1024 * 1024
SAFE_MODE_ERROR = "Safe mode: patch version mismatch; controls are read-only. Restore backup in Settings to recover."
UPDATE_LOCK_ERROR = "Update in progress — settings are being replayed; controls are temporarily locked"
SAFE_MODE_BLOCKED_ACTIONS = frozenset({
    "backup_apply", "set_master", "force", "cancel_force",
    "set_perm_off", "set_perm_on", "lang_sync",
    "set_cooldown", "set_protection", "set_find_boost",
})
UPDATE_LOCKED_ACTIONS = frozenset({
    "backup_apply", "set_master", "force", "cancel_force",
    "set_perm_off", "set_perm_on", "lang_sync",
    "set_cooldown", "set_protection", "set_find_boost",
    "restore", "restore_fresh", "restore_residual",
    "uninstall", "set_update_channel",
})
UNINSTALL_CONFIG_KEYS = (
    "controllers_with_hands",
    "hand_off_left",
    "hand_off_right",
    "hand_force_left",
    "hand_force_right",
    "controllers_with_hands_left",
    "controllers_with_hands_right",
)

# UmeFrame install-root detection. The share dir may live anywhere the user chose;
# the config dir stays at the fixed XDG location (~/.config/frame-hand-tracking).
UME_SHARE_REL_PREFIX = ".local/share/frame-hand-tracking/"
UME_ROOT_ENV = "FHT_QAM_UME_PATH"
UME_DETECT_TTL = 2.0
UME_NOT_FOUND_ERROR = "UmeFrame is not installed or could not be detected; controls are unavailable. Uninstall is still available."
BACKUP_MISSING_SAFE_ERROR = "Safe mode: backup is missing; controls are read-only. Restore the backup file or reinstall UmeFrame to recover."
# Panel-level/UI actions that stay available when UmeFrame is not detected. Every
# other write action is rejected server-side with errorCode "ume_not_found".
NOT_INSTALLED_BLOCKED_ACTIONS = frozenset({
    "backup_apply", "set_master", "force", "cancel_force",
    "set_perm_off", "set_perm_on", "lang_sync",
    "set_cooldown", "set_protection", "set_find_boost",
    "restore", "restore_fresh", "restore_residual", "open_umeframe",
})

log = logging.getLogger("fht-qam")


# --------------------------------------------------------------------------- helpers
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_bytes(path: Path, data: bytes, mode=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".fht-qam-tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if mode is not None:
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
    os.replace(tmp, path)


def atomic_write_text(path: Path, text: str, mode=0o644):
    atomic_write_bytes(path, text.encode("utf-8"), mode)


def parse_conf(text: str) -> dict:
    """key = value lines; '#' starts a comment. Last occurrence wins."""
    out = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


_VRPATH_LABEL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 _/.-]*\s*:")
_ABS_PATH_RE = re.compile(r"^(/|[A-Za-z]:[\\/])")


def parse_vrpathreg_drivers(text: str) -> list:
    """Extract external driver directories from `vrpathreg show` output.

    Tolerant to the two common layouts: an `External drivers:` section followed
    by indented path lines, and labelled lines like `Runtime path : /x`.
    Falls back to scanning every line for a path that looks like an fht driver.
    """
    out = []
    lines = (text or "").splitlines()
    in_ext = False
    for raw in lines:
        s = raw.strip()
        if not s:
            continue
        if re.search(r"external\s+drivers?", s, re.I):
            in_ext = True
            tail = s.split(":", 1)[1].strip() if ":" in s else ""
            if _ABS_PATH_RE.match(tail):
                out.append(tail)
            continue
        if in_ext:
            if _ABS_PATH_RE.match(s):
                out.append(s)
                continue
            if _VRPATH_LABEL_RE.match(s):
                in_ext = False
            continue
    if out:
        return out
    for raw in lines:
        s = raw.strip()
        if not s:
            continue
        if _ABS_PATH_RE.match(s):
            candidate = s
        elif _VRPATH_LABEL_RE.match(s) and ":" in s:
            candidate = s.split(":", 1)[1].strip()
        else:
            continue
        if not _ABS_PATH_RE.match(candidate):
            continue
        norm = candidate.replace("\\", "/").rstrip("/").lower()
        if norm.endswith("/fht") or "/driver/fht" in norm or "driver_fht" in norm:
            out.append(candidate)
    return out


def set_conf(text: str, key: str, value: str) -> str:
    """Replace `key = ...` (first active occurrence) or append; keep everything else."""
    lines = text.splitlines()
    pat = re.compile(r"^\s*" + re.escape(key) + r"\s*=")
    replaced = False
    for i, line in enumerate(lines):
        if pat.match(line):
            lines[i] = "%s = %s" % (key, value)
            replaced = True
            break
    if not replaced:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("%s = %s" % (key, value))
    return "\n".join(lines) + "\n"


def del_conf_keys(text: str, keys) -> str:
    """Remove active lines for `keys`; keep comments, other lines, and newlines intact."""
    if not keys:
        return text
    pat = re.compile(r"^\s*(?:" + "|".join(re.escape(k) for k in keys) + r")\s*=")
    lines = text.splitlines(keepends=True)
    kept = [line for line in lines if not pat.match(line)]
    return text if len(kept) == len(lines) else "".join(kept)


def bool_text(v: bool) -> str:
    return "true" if v else "false"


def parse_version(v):
    """'v0.2.1-beta.1' -> ((0, 2, 1), 'beta.1'); release has prerelease None."""
    if not isinstance(v, str):
        return None
    m = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.\-]+))?(?:\+[0-9A-Za-z.\-]+)?\s*$", v)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))), m.group(4)


def is_compatible_version(v) -> bool:
    """1.2.0, v1.2.0, 1.2.0-npu, 1.2.0-cdsp_hmx.6d7162-qp1 ... are compatible."""
    if not isinstance(v, str):
        return False
    return bool(COMPATIBLE_VERSION_RE.match(v))


def _pre_gt(a, b):
    """Compare prerelease strings; b may be None (release). Returns True if a > b."""
    if a == b:
        return False
    if a is None:
        return True
    if b is None:
        return False
    aa = a.split(".")
    bb = b.split(".")
    for x, y in zip(aa, bb):
        if x == y:
            continue
        xn, yn = x.isdigit(), y.isdigit()
        if xn and yn:
            return int(x) > int(y)
        if xn != yn:
            return not xn
        return x > y
    return len(aa) > len(bb)


def version_gt(a, b):
    """Semver-ish: is version string a newer than b?"""
    pa, pb = parse_version(a), parse_version(b)
    if not pa or not pb:
        return False
    if pa[0] != pb[0]:
        return pa[0] > pb[0]
    return _pre_gt(pa[1], pb[1])


# --------------------------------------------------------------------------- CDP injector
class WebSocket:
    """Minimal RFC6455 client (text frames only)."""

    def __init__(self, url: str, timeout: float = 5.0):
        u = urllib.parse.urlparse(url)
        if u.scheme != "ws":
            raise ValueError("unsupported url: %s" % url)
        self.host = u.hostname or "127.0.0.1"
        self.port = u.port or 80
        self.path = u.path or "/"
        if u.query:
            self.path += "?" + u.query
        self.timeout = timeout
        self.sock = None
        self._buf = b""

    def connect(self):
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            "GET %s HTTP/1.1\r\n"
            "Host: %s:%d\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n" % (self.path, self.host, self.port, key)
        )
        self.sock.sendall(req.encode())
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("websocket handshake closed")
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0].decode("latin1")
        if " 101 " not in status:
            raise ConnectionError("websocket handshake failed: %s" % status)
        self._buf = rest

    def _send_frame(self, opcode: int, payload: bytes):
        header = bytearray([0x80 | opcode])
        mask = os.urandom(4)
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += n.to_bytes(2, "big")
        else:
            header.append(0x80 | 127)
            header += n.to_bytes(8, "big")
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def send(self, text: str):
        self._send_frame(0x1, text.encode("utf-8"))

    def _read(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("websocket closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _parse_frame(self):
        buf = self._buf
        if len(buf) < 2:
            return None
        b0, b1 = buf[0], buf[1]
        fin = bool(b0 & 0x80)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        n = b1 & 0x7F
        pos = 2
        if n == 126:
            if len(buf) < pos + 2:
                return None
            n = int.from_bytes(buf[pos:pos + 2], "big")
            pos += 2
        elif n == 127:
            if len(buf) < pos + 8:
                return None
            n = int.from_bytes(buf[pos:pos + 8], "big")
            pos += 8
        mask = None
        if masked:
            if len(buf) < pos + 4:
                return None
            mask = buf[pos:pos + 4]
            pos += 4
        if len(buf) < pos + n:
            return None
        payload = buf[pos:pos + n]
        self._buf = buf[pos + n:]
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return fin, opcode, payload

    def recv(self, timeout: float = 5.0) -> str:
        deadline = time.monotonic() + max(0.0, timeout) if timeout is not None else None
        if self.sock is not None:
            self.sock.settimeout(timeout)
        while True:
            parsed = self._parse_frame()
            if parsed is not None:
                fin, opcode, payload = parsed
                if opcode == 0x8:
                    raise ConnectionError("websocket closed by peer")
                if opcode == 0x9:
                    self._send_frame(0xA, payload)
                    continue
                if opcode == 0xA:
                    continue
                if not fin:
                    continue  # no fragmented messages expected from CDP for our usage
                return payload.decode("utf-8", "replace")
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("websocket recv timed out")
                self.sock.settimeout(remaining)
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("websocket closed")
            self._buf += chunk

    def close(self):
        if self.sock:
            try:
                self._send_frame(0x8, b"")
            except Exception:
                pass
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None


def discover_cdp_targets(ports):
    """Return all websocket URLs of the best GamepadUI target class from /json/list.

    On the Steam Frame the Quick Access Menu is rendered in its own CEF
    overlay page (`vrOverlayKey=valve.steam.gamepadui.barpopup`, inside
    #QuickAccess-Menu). That page exists even while the QAM is closed, so the
    injected script can wait there for the QAM to open. Several barpopup
    targets can exist at once (old overlays linger after a reload / dashboard
    restart), so every equally-best target is returned and injected.
    """
    found = []
    for port in ports:
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/json/list" % port, timeout=1.5) as r:
                targets = json.loads(r.read().decode("utf-8", "replace"))
        except Exception:
            continue
        for t in targets if isinstance(targets, list) else []:
            if not isinstance(t, dict):
                continue
            if t.get("type") != "page" or not t.get("webSocketDebuggerUrl"):
                continue
            url = str(t.get("url", "")).lower()
            title = str(t.get("title", "")).lower()
            if "chrome-devtools" in url:
                continue
            score = 0
            if "barpopup" in url:
                score += 100
            if "gamepadui" in url or "gamepad-ui" in url:
                score += 10
            if "frame.menu" in url:
                score += 2
            if "gamepadui.main" in url:
                score += 2
            for skip in ("keyboard", "tooltip", "notifications", "volumelevel", "floatingfooter"):
                if skip in url:
                    score -= 30
            if "steam" in title or "qam" in title:
                score += 1
            found.append((score, t["webSocketDebuggerUrl"]))
    if not found:
        return []
    top = max(s for s, _ in found)
    return [u for s, u in found if s == top]


def discover_cdp(ports):
    """Return one best GamepadUI page websocket URL (compatibility helper)."""
    urls = discover_cdp_targets(ports)
    return urls[0] if urls else None


def _valid_framely_plugin_id(value) -> bool:
    if not isinstance(value, str) or not value or ".." in value:
        return False
    return bool(re.match(r"^[a-z0-9][a-z0-9._-]{0,79}$", value))


class Injector(threading.Thread):
    """Injects device/fht_qam.js into GamepadUI through CEF's CDP port."""

    def __init__(self, js_path: Path, ports, interval=3.0, stop_event=None, cleanup_event=None):
        super().__init__(daemon=True, name="fht-qam-injector")
        self.js_path = js_path
        self.ports = ports
        self.interval = interval
        self.stop_event = stop_event or threading.Event()
        self.cleanup_event = cleanup_event or threading.Event()
        self._cache = (None, None)
        self._conns = {}  # ws_url -> WebSocket
        self._msg_id = 0
        self._last_error = None

    def _source(self) -> str:
        st = self.js_path.stat()
        key = (st.st_mtime_ns, st.st_size)
        if self._cache[0] != key:
            self._cache = (key, self.js_path.read_text(encoding="utf-8"))
        return self._cache[1]

    def _evaluate(self, ws, source: str, timeout=8.0, abort_on_stop=True):
        self._msg_id += 1
        mid = self._msg_id
        cmd = json.dumps({
            "id": mid,
            "method": "Runtime.evaluate",
            "params": {"expression": source, "returnByValue": False, "awaitPromise": False},
        })
        ws.send(cmd)
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            if abort_on_stop and self.stop_event.is_set():
                raise TimeoutError("injector stopping")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("CDP evaluate timed out")
            wait = remaining if not abort_on_stop else min(0.1, remaining)
            try:
                raw = ws.recv(timeout=max(0.01, wait))
            except (socket.timeout, TimeoutError):
                continue
            msg = json.loads(raw)
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError("CDP error: %s" % msg["error"])
                res = msg.get("result", {}).get("result", {})
                if res.get("subtype") == "error":
                    raise RuntimeError("JS error: %s" % res.get("description", ""))
                return

    def _drop(self, url):
        ws = self._conns.pop(url, None)
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    def _teardown_connections(self, timeout=INJECTOR_TEARDOWN_TIMEOUT):
        conns = list(self._conns.items())
        if not conns:
            return
        try:
            timeout = float(timeout)
        except (TypeError, ValueError):
            timeout = INJECTOR_TEARDOWN_TIMEOUT
        if timeout != timeout:  # NaN
            timeout = INJECTOR_TEARDOWN_TIMEOUT
        timeout = max(0.0, min(2.0, timeout))
        per_conn = max(0.02, timeout / len(conns))
        for url, ws in conns:
            try:
                try:
                    if getattr(ws, "sock", None) is not None:
                        ws.sock.settimeout(per_conn)
                except Exception:
                    pass
                self._evaluate(ws, INJECTOR_TEARDOWN_JS, timeout=per_conn, abort_on_stop=False)
            except Exception as exc:  # noqa: BLE001
                log.warning("injector teardown (%s): %s", url[-24:], exc)
            finally:
                self._drop(url)

    def run(self):
        try:
            while not self.stop_event.is_set():
                try:
                    urls = discover_cdp_targets(self.ports)
                    if self.stop_event.is_set():
                        break
                    if not urls:
                        raise ConnectionError("no GamepadUI CDP target")
                    source = self._source()
                    for url in urls:
                        if self.stop_event.is_set():
                            break
                        try:
                            ws = self._conns.get(url)
                            if ws is None:
                                ws = WebSocket(url)
                                ws.connect()
                                self._conns[url] = ws
                                log.info("CDP connected: %s", url)
                            self._evaluate(ws, source)
                        except Exception as exc:  # noqa: BLE001
                            if self.stop_event.is_set():
                                break
                            if str(exc) != self._last_error:
                                log.warning("injector (%s): %s", url[-24:], exc)
                                self._last_error = str(exc)
                            self._drop(url)
                    if self.stop_event.is_set():
                        break
                    # forget connections to targets that vanished
                    for url in list(self._conns):
                        if url not in urls:
                            self._drop(url)
                    self._last_error = None
                except Exception as exc:  # noqa: BLE001 - keep daemon alive
                    if self.stop_event.is_set():
                        break
                    if str(exc) != self._last_error:
                        log.warning("injector: %s", exc)
                        self._last_error = str(exc)
                self.stop_event.wait(self.interval)
        finally:
            try:
                self._teardown_connections()
            finally:
                self.cleanup_event.set()


# --------------------------------------------------------------------------- core logic
def default_state() -> dict:
    return {
        "lang": "en",
        "umeLang": "en",
        "modifiedApplied": False,
        "backupExists": False,
        "backupSnapshot": None,
        "hasOpened": False,
        "umeFrameVersion": "unknown",
        "ignoreVersionWarning": False,
        "cooldownMs": DEFAULT_COOLDOWN_MS,
        "permanentOffLeft": False,
        "permanentOffRight": False,
        "permanentEnableLeft": False,
        "permanentEnableRight": False,
        "umeframeHz": 60,
        "protectionDisabled": False,
        "force": None,
        "restartNotice": False,
        "popupBothOff": False,
        "updateChannel": "stable",
        "updateInfo": None,
        "streaming": False,
        "streamSuspend": None,
        "findBoost": False,
        "updateReplayPending": False,
        "updateRecoveryRequired": False,
        "updateError": None,
        "patchSafeMode": False,
        "patchMismatchHandled": False,
        "backupMissingChoice": None,
        "backupMissingNeverShow": False,
    }


class ActionError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class QuickPanel:
    def __init__(self, home=None, install_dir=None):
        self.home = Path(home or os.environ.get("FHT_QAM_HOME") or "~").expanduser()
        self.ume_cfg = self.home / ".config" / "frame-hand-tracking"
        self._ume_cache = None
        self.qp_cfg = self.home / ".config" / "fht-qam"
        # Backup + marker live in a user data directory OUTSIDE the program and
        # state folders, so removing/updating the plugin cannot take the backup
        # with it by accident. Normal uninstall still removes it after restoring.
        self.backup = self.home / ".local" / "share" / "umeframe-quick-panel-backup"
        self.state_file = self.qp_cfg / "state.json"
        self.marker = self.backup / "marker"
        self.install_dir = Path(install_dir) if install_dir else Path(__file__).resolve().parent
        self.lang_dir = self.install_dir / "lang"
        self.js_path = self.install_dir / "fht_qam.js"
        self._lock = threading.RLock()
        self._state = None
        self._service_cache = (0.0, "stopped")
        self._force_wake = threading.Event()
        self._driver_cache = {}
        self._tracker_cache = {}
        self._patch_version_cache = {}
        self._lang_hashes = {}
        self._update_lock = threading.Lock()
        self._update_phase = None
        self._rollback_replay = False
        self.port = int(os.environ.get("FHT_QAM_PORT", DEFAULT_PORT))
        self._uninstall_progress = None
        self._uninstall_active = False
        self._uninstall_thread = None
        self.injector_stop_event = None
        self.injector_cleanup_event = None
        self.injector = None
        raw_delay = os.environ.get("FHT_QAM_UNINSTALL_STAGE_DELAY")
        try:
            delay = DEFAULT_UNINSTALL_STAGE_DELAY if raw_delay in (None, "") else float(raw_delay)
            if delay != delay:  # NaN
                delay = DEFAULT_UNINSTALL_STAGE_DELAY
        except (TypeError, ValueError):
            delay = DEFAULT_UNINSTALL_STAGE_DELAY
        self.uninstall_stage_delay = max(0.0, min(MAX_UNINSTALL_STAGE_DELAY, delay))

    # ---------------- persistence
    def load_state(self) -> dict:
        self._migrate_legacy_backup()
        st = default_state()
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
        except Exception:
            raw = None
        if isinstance(raw, dict):
            for k, dflt in st.items():
                if k not in raw:
                    continue
                v = raw[k]
                if k == "force":
                    if isinstance(v, dict) and v.get("mode") in ("left", "right", "both") and isinstance(v.get("endsAt"), (int, float)) and isinstance(v.get("totalMs"), (int, float)):
                        st[k] = {"mode": v["mode"], "endsAt": int(v["endsAt"]), "totalMs": int(v["totalMs"])}
                elif isinstance(dflt, bool):
                    if isinstance(v, bool):
                        st[k] = v
                elif isinstance(dflt, str):
                    if isinstance(v, str):
                        st[k] = v
                elif isinstance(dflt, int):
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        st[k] = int(v)
                elif k == "backupSnapshot":
                    st[k] = v if isinstance(v, dict) else None
                elif k == "updateInfo":
                    st[k] = v if isinstance(v, dict) else None
                elif k == "streamSuspend":
                    st[k] = v if isinstance(v, dict) else None
                elif k == "findBoost":
                    st[k] = bool(v)
                elif k == "backupMissingChoice":
                    st[k] = v if v in ("safe", "continue") else None
        st["lang"] = st["lang"] if st["lang"] in ("en", "zh", "zh-Hant") else "en"
        st["umeLang"] = st["umeLang"] if st["umeLang"] in ("en", "zh", "zh-Hant") else "en"
        st["cooldownMs"] = max(0, min(60000, st["cooldownMs"]))
        st["updateChannel"] = st["updateChannel"] if st["updateChannel"] in ("stable", "beta") else "stable"
        self._state = st
        return st

    def _migrate_legacy_backup(self):
        """Older builds kept backup/ + marker in ~/.config/fht-qam; move them once."""
        old = self.qp_cfg / "backup"
        try:
            if (self.backup / "manifest.json").is_file() or not (old / "manifest.json").is_file():
                return
            if self.backup.exists():
                shutil.rmtree(self.backup, ignore_errors=True)
            self.backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(old), str(self.backup))
            old_marker = self.qp_cfg / "marker"
            if old_marker.is_file() and not self.marker.exists():
                shutil.copy2(str(old_marker), str(self.marker))
                old_marker.unlink()
            log.info("migrated backup from %s to %s", old, self.backup)
        except Exception as exc:  # noqa: BLE001
            log.warning("backup migration failed: %s", exc)

    def state(self) -> dict:
        if self._state is None:
            self.load_state()
        return self._state

    def save_state(self):
        st = self.state()
        try:
            atomic_write_text(self.state_file, json.dumps(st, ensure_ascii=False, indent=2), 0o600)
        except Exception as exc:  # noqa: BLE001
            log.error("save_state failed: %s", exc)

    # ---------------- environment helpers
    def _user_env(self):
        env = dict(os.environ)
        try:
            uid = os.getuid()
        except Exception:
            uid = None
        if uid is not None:
            env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % uid)
            env.setdefault("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/%d/bus" % uid)
        return env

    def _run(self, args, timeout=15, env=None):
        if os.environ.get("FHT_QAM_NO_SYSTEMCTL") == "1" and args and args[0] == "systemctl":
            return 0, "", ""
        try:
            p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env or self._user_env())
            return p.returncode, p.stdout.strip(), p.stderr.strip()
        except FileNotFoundError:
            return 127, "", "not found: %s" % args[0]
        except subprocess.TimeoutExpired:
            return 124, "", "timeout"

    def service_state(self) -> str:
        now = time.time()
        if now - self._service_cache[0] < 1.0:
            return self._service_cache[1]
        rc, out, _ = self._run(["systemctl", "--user", "is-active", "fht-trackerd"], timeout=5)
        st = "running" if rc == 0 and out.startswith("active") else "stopped"
        self._service_cache = (now, st)
        return st

    # ---------------- UmeFrame files
    def _read_text(self, rel) -> str:
        try:
            return self._rel_to_abs(rel).read_text(encoding="utf-8", errors="replace")
        except Exception:
            return ""

    def version(self) -> str:
        try:
            v = (self.install_dir / "VERSION").read_text(encoding="utf-8").strip()
            if v:
                return v
        except Exception:
            pass
        return VERSION

    def update_repo(self) -> str:
        return (os.environ.get("FHT_QAM_UPDATE_REPO") or UPDATE_REPO_DEFAULT).strip()

    def update_feed(self) -> str:
        """Optional self-hosted / LAN update feed (update.json URL) overriding GitHub.

        Sources: env FHT_QAM_UPDATE_FEED, then ~/.config/fht-qam/update-feed (one URL line).
        Feed format: {"channels": {"stable": {...}, "beta": {...}}} where each entry has
        version, file or url, sha256, optional notes/size.
        """
        for v in (os.environ.get("FHT_QAM_UPDATE_FEED"),):
            if v and v.strip():
                return v.strip()
        try:
            v = (self.qp_cfg / "update-feed").read_text(encoding="utf-8").strip()
            if v:
                return v
        except Exception:
            pass
        return ""

    def _http_json(self, url: str):
        req = urllib.request.Request(url, headers={
            "User-Agent": "umeframe-quick-panel/" + self.version(),
            "Accept": "application/vnd.github+json",
        })
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))

    def _http_get(self, url: str, dest: Path):
        req = urllib.request.Request(url, headers={
            "User-Agent": "umeframe-quick-panel/" + self.version(),
            "Accept": "application/octet-stream",
        })
        with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)

    def read_enabled(self) -> bool:
        v = parse_conf(self._read_text(".config/frame-hand-tracking/handtracking.conf")).get("enabled", "1")
        return v.strip() not in ("0", "false", "False", "off", "no")

    def ume_installed(self) -> bool:
        """UmeFrame is installed when its binaries exist under the detected install root.

        The official uninstaller keeps the config files under ~/.config, so config
        presence must NOT count as installed.
        """
        return self._has_ume_binaries(self.ume_share)

    # ---------------- UmeFrame install-root detection
    @property
    def ume_share(self) -> Path:
        env = (os.environ.get(UME_ROOT_ENV) or "").strip()
        if env:
            return Path(env).expanduser()
        now = time.time()
        cached = getattr(self, "_ume_cache", None)
        if cached and (now - cached[0]) < UME_DETECT_TTL:
            return cached[1]
        root = self._detect_ume_root()
        self._ume_cache = (now, root)
        return root

    def _read_openvrpaths(self):
        cands = []
        xdg = (os.environ.get("XDG_CONFIG_HOME") or "").strip()
        if xdg:
            cands.append(Path(xdg) / "openvr" / "openvrpaths.vrpath")
        cands.extend([
            self.home / ".config" / "openvr" / "openvrpaths.vrpath",
            self.home / ".steam" / "steam" / "config" / "openvrpaths.vrpath",
        ])
        for p in cands:
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig"))
            except Exception:  # noqa: BLE001
                continue
            if isinstance(data, dict):
                return data
        return None

    def _vrpathreg_exe(self, vp):
        cands = []
        for rt in (vp or {}).get("runtime") or []:
            if not isinstance(rt, str) or not rt.strip():
                continue
            base = Path(rt)
            cands.extend([
                base / "bin" / "vrpathreg.sh",
                base / "bin" / "vrpathreg",
                base / "bin" / "linux64" / "vrpathreg",
                base / "bin" / "linux64" / "vrpathreg.sh",
            ])
        for base in (
            self.home / ".steam" / "steam" / "steamapps" / "common" / "SteamVR",
            self.home / ".local" / "share" / "Steam" / "steamapps" / "common" / "SteamVR",
        ):
            cands.extend([
                base / "bin" / "vrpathreg.sh",
                base / "bin" / "vrpathreg",
                base / "bin" / "linux64" / "vrpathreg",
            ])
        for c in cands:
            try:
                if c.is_file():
                    return c
            except OSError:
                continue
        return None

    def _registry_driver_paths(self) -> list:
        """SteamVR driver registry: `vrpathreg show` first, openvrpaths.vrpath as fallback."""
        out = []
        vp = self._read_openvrpaths()
        exe = self._vrpathreg_exe(vp)
        if exe is not None:
            cmd = ["bash", str(exe), "show"] if exe.suffix.lower() == ".sh" else [str(exe), "show"]
            try:
                rc, stdout, _err = self._run(cmd, timeout=5)
                if rc == 0 and stdout:
                    out.extend(parse_vrpathreg_drivers(stdout))
            except Exception:  # noqa: BLE001
                pass
        if vp:
            try:
                for d in vp.get("external_drivers") or []:
                    if isinstance(d, str) and d.strip():
                        out.append(d.strip())
            except Exception:  # noqa: BLE001
                pass
        return out

    @staticmethod
    def _is_fht_driver_dir(d) -> bool:
        p = Path(d)
        if p.name.lower() == "fht":
            return True
        try:
            man = json.loads((p / "driver.vrdrivermanifest").read_text(encoding="utf-8-sig"))
            if isinstance(man, dict) and str(man.get("name", "")).lower() == "fht":
                return True
        except Exception:  # noqa: BLE001
            pass
        try:
            for _ in p.glob("**/driver_fht.so"):
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    @staticmethod
    def _root_from_driver_dir(d) -> Path:
        p = Path(d)
        if p.name.lower() == "fht" and p.parent.name.lower() == "driver":
            return p.parent.parent
        return p

    def _systemd_tracker_root(self):
        """Cross-check: fht-trackerd.service ExecStart → its install root."""
        cands = []
        xdg = (os.environ.get("XDG_CONFIG_HOME") or "").strip()
        if xdg:
            cands.append(Path(xdg) / "systemd" / "user" / "fht-trackerd.service")
        cands.append(self.home / ".config" / "systemd" / "user" / "fht-trackerd.service")
        exec_paths = []
        for uf in cands:
            try:
                text = uf.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for line in text.splitlines():
                line = line.strip()
                if not line.startswith("ExecStart="):
                    continue
                val = line[len("ExecStart="):].strip().lstrip("-@+!")
                if not val:
                    continue
                tok = val.split()[0].strip('"').strip("'")
                tok = tok.replace("%h", str(self.home))
                if _ABS_PATH_RE.match(tok):
                    exec_paths.append(tok)
        if not exec_paths and os.environ.get("FHT_QAM_NO_SYSTEMCTL") != "1":
            try:
                rc, stdout, _err = self._run(
                    ["systemctl", "--user", "show", "fht-trackerd.service", "-p", "ExecStart", "--value"], timeout=5)
                if rc == 0 and stdout:
                    for m in re.finditer(r"path=([^;\s]+)", stdout):
                        exec_paths.append(m.group(1))
            except Exception:  # noqa: BLE001
                pass
        for tok in exec_paths:
            p = Path(tok)
            if p.name == "fht-trackerd":
                return p.parent.parent
        return None

    def _has_ume_binaries(self, root: Path) -> bool:
        try:
            if (root / "bin" / "fht-trackerd").is_file():
                return True
            if (root / "bin" / "fht_settings").is_file():
                return True
            driver = root / "driver"
            if driver.is_dir():
                for _ in driver.glob("**/driver_fht.so"):
                    return True
        except OSError:
            pass
        return False

    def _detect_ume_root(self) -> Path:
        cands = []
        for d in self._registry_driver_paths():
            try:
                if self._is_fht_driver_dir(d):
                    cands.append(self._root_from_driver_dir(d))
            except Exception:  # noqa: BLE001
                continue
        sd = self._systemd_tracker_root()
        if sd is not None:
            cands.append(sd)
        cands.append(self.home / ".local" / "share" / "frame-hand-tracking")
        uniq = []
        seen = set()
        for c in cands:
            try:
                key = str(c.expanduser().resolve())
            except Exception:  # noqa: BLE001
                key = str(c)
            if key in seen:
                continue
            seen.add(key)
            uniq.append(c.expanduser())
        for c in uniq:
            if self._has_ume_binaries(c):
                return c
        return uniq[0]

    def _rel_to_abs(self, rel) -> Path:
        """Map a logical tracked path (as stored in the backup manifest) to its real location."""
        rel = str(rel)
        if rel.startswith(UME_SHARE_REL_PREFIX):
            return self.ume_share / rel[len(UME_SHARE_REL_PREFIX):]
        return self.home / rel

    def detect_hz(self) -> int:
        try:
            v = (self.ume_cfg / "fast_hands").read_text(encoding="utf-8").strip()
        except Exception:
            return 0
        return int(v) if v in ("45", "60", "90") else 0

    def detect_ume_version(self) -> str:
        env = os.environ.get("FHT_QAM_UME_VERSION")
        if env:
            return env.strip()
        for p in (
            self.ume_share / "VERSION",
            self.ume_share / "share" / "frame-hand-tracking" / "VERSION",
            self.ume_share / "bin" / "UME_VERSION",
            self.ume_share / "src" / "VERSION",
            self.ume_cfg / "ume_version",
            self.home / "UmeFrame-NPU-Temp" / "VERSION",
            self.home / "UmeFrame-latest-NPU-ready" / "VERSION",
            self.home / "UmeFrame" / "VERSION",
        ):
            try:
                m = re.search(r"v?\d+\.\d+\.\d+(?:[-+][0-9A-Za-z][0-9A-Za-z._\-+]*)?", p.read_text(encoding="utf-8", errors="replace"))
                if m:
                    return m.group(0)
            except Exception:
                continue
        return "unknown"

    def driver_supports_perhand(self) -> bool:
        env = os.environ.get("FHT_QAM_DRIVER_PATH")
        cands = []
        if env:
            cands.append(Path(env))
        try:
            cands.extend(sorted((self.ume_share / "driver").glob("**/driver_fht.so")))
        except Exception:
            pass
        for p in cands:
            try:
                stamp = self._file_stamp(p)
                if self._driver_cache.get(p, (None,))[0] != stamp:
                    data = p.read_bytes()
                    self._driver_cache[p] = (stamp, b"hand_off_" in data and b"controllers_with_hands_" in data)
                if self._driver_cache[p][1]:
                    return True
            except Exception:
                continue
        return False

    def tracker_supports_handoff(self) -> bool:
        env = os.environ.get("FHT_QAM_TRACKER_PATH")
        p = Path(env) if env else self.ume_share / "bin" / "fht-trackerd"
        try:
            stamp = self._file_stamp(p)
            if self._tracker_cache.get(p, (None,))[0] != stamp:
                data = p.read_bytes()
                self._tracker_cache[p] = (
                    stamp,
                    b"hand_off_left" in data and b"hand_force_left" in data,
                )
            return self._tracker_cache[p][1]
        except Exception:
            return False

    @staticmethod
    def _file_stamp(path):
        info = path.stat()
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def _binary_patch_version(self, path):
        try:
            path = Path(path)
            stamp = self._file_stamp(path)
        except OSError:
            return None
        cached = self._patch_version_cache.get(path)
        if cached and cached[0] == stamp:
            return cached[1]
        try:
            data = path.read_bytes()
        except OSError:
            return None
        version = None
        if b"QP_PATCH_VERSION" in data:
            match = re.search(
                rb"QP_PATCH_VERSION(?:=|:|\x00|\s)*([0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z._-]+)?)",
                data,
            )
            version = match.group(1).decode("ascii", "replace") if match else "unknown"
        self._patch_version_cache[path] = (stamp, version)
        return version

    def patch_info(self):
        # The QP_PATCH_VERSION marker is a fail-closed handshake heuristic: a
        # binary that happens to contain the token can at worst trigger safe
        # mode, which is recoverable through Settings restore/re-apply.
        expected = QP_PATCH_VERSION
        driver_paths = []
        env_driver = os.environ.get("FHT_QAM_DRIVER_PATH")
        if env_driver:
            driver_paths.append(Path(env_driver))
        try:
            driver_paths.extend(sorted((self.ume_share / "driver").glob("**/driver_fht.so")))
        except Exception:  # noqa: BLE001
            pass
        driver_versions = [v for v in (self._binary_patch_version(p) for p in driver_paths) if v is not None]
        driver = None
        if driver_versions:
            unique = set(driver_versions)
            driver = next(iter(unique)) if len(unique) == 1 else "mixed"
        env_tracker = os.environ.get("FHT_QAM_TRACKER_PATH")
        tracker_path = Path(env_tracker) if env_tracker else self.ume_share / "bin" / "fht-trackerd"
        tracker = self._binary_patch_version(tracker_path)
        if driver is None and tracker is None:
            return {
                "patchMismatch": False, "patchExpected": expected, "patchActual": None,
                "patchStatus": "unpatched",
            }
        if driver == expected and tracker == expected:
            return {
                "patchMismatch": False, "patchExpected": expected, "patchActual": expected,
                "patchStatus": "ok",
            }
        if driver is not None and tracker is not None and driver == tracker:
            actual = driver
        elif driver is not None and tracker is not None:
            actual = "mixed"
        else:
            actual = driver if driver is not None else tracker
        return {
            "patchMismatch": True, "patchExpected": expected, "patchActual": actual or "unknown",
            "patchStatus": "mismatch",
        }

    def _backup_missing(self) -> bool:
        st = self.state()
        return bool(st.get("modifiedApplied") and not self.backup_exists())

    def _backup_missing_choice(self):
        choice = self.state().get("backupMissingChoice")
        return choice if choice in ("safe", "continue") else None

    def _safe_mode_reason(self):
        """None | 'patchMismatch' | 'backupMissing'.

        backupMissing engages the read-only machinery while the dialog is
        undecided (choice None) or after the user picked 否 ('safe'). Choosing
        是 ('continue') lifts it and leaves writes enabled (restore stays
        unavailable because there is no backup).
        """
        st = self.state()
        try:
            patch_mismatch = bool(self.patch_info().get("patchMismatch"))
        except Exception:  # noqa: BLE001
            patch_mismatch = False
        if patch_mismatch and st.get("patchSafeMode"):
            return "patchMismatch"
        if self._backup_missing() and self._backup_missing_choice() != "continue" and self.ume_installed():
            return "backupMissing"
        return None

    def _safe_mode_active(self) -> bool:
        return self._safe_mode_reason() is not None

    def _reject_safe_mode(self):
        reason = self._safe_mode_reason()
        if reason == "patchMismatch":
            raise ActionError(SAFE_MODE_ERROR, code="safe_mode")
        if reason == "backupMissing":
            raise ActionError(BACKUP_MISSING_SAFE_ERROR, code="safe_mode")

    def _update_locked(self) -> bool:
        if self._update_phase in ("restoring", "installing", "replay_pending"):
            return True
        try:
            return bool(self.state().get("updateReplayPending"))
        except Exception:  # noqa: BLE001
            return False

    def _replay_ume_keys(self):
        if not (self.state().get("modifiedApplied") and self.backup_exists()):
            return False
        self._apply_side_keys()
        self._apply_tracker_keys()
        return True

    def _language_hash(self, path):
        # This cache is for display only. Restoration always verifies the backup bytes.
        stamp = self._file_stamp(path)
        cached = self._lang_hashes.get(path)
        if cached and cached[0] == stamp:
            return cached[1]
        digest = sha256_file(path)
        self._lang_hashes[path] = (stamp, digest)
        return digest

    def _lang_assets(self, lang) -> dict:
        """Return {rel: Path} for the plugin-shipped language assets of `lang`."""
        base = self.lang_dir / lang
        out = {}
        if not base.is_dir():
            return out
        if (base / "fht_settings").is_file():
            out[".local/share/frame-hand-tracking/bin/fht_settings"] = base / "fht_settings"
        if (base / "settings.rml").is_file():
            out[".local/share/frame-hand-tracking/share/fht_settings/settings.rml"] = base / "settings.rml"
        if (base / "simhei.ttf").is_file():
            out[".local/share/frame-hand-tracking/share/fht_settings/fonts/simhei.ttf"] = base / "simhei.ttf"
        return out

    def detect_ume_lang(self) -> str:
        for lang in ("zh-Hant", "zh"):
            assets = self._lang_assets(lang)
            if not assets:
                continue
            try:
                if all(self._rel_to_abs(rel).is_file() and self._language_hash(self._rel_to_abs(rel)) == self._language_hash(src) for rel, src in assets.items()):
                    return lang
            except Exception:
                continue
        # Compare with backup (= default English UI) when available.
        man = self._load_manifest()
        if man:
            ents = {e["rel"]: e for e in man["files"]}
            checked = 0
            same = True
            for rel in LANG_FILES:
                e = ents.get(rel)
                if not e or not e.get("existed"):
                    continue
                target = self._rel_to_abs(rel)
                if not target.is_file() or self._language_hash(target) != e["sha256"]:
                    same = False
                    break
                checked += 1
            if checked and same:
                return "en"
        return self._state.get("umeLang", "en") if self._state else "en"

    # ---------------- backup
    def _manifest_file(self) -> Path:
        return self.backup / "manifest.json"

    def _load_manifest(self):
        try:
            man = json.loads(self._manifest_file().read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(man, dict) or not isinstance(man.get("files"), list):
            return None
        if not self._validate_snapshot(man.get("snapshot")):
            return None
        for e in man["files"]:
            if not isinstance(e, dict):
                return None
            if e.get("rel") not in TRACKED_FILES or not isinstance(e.get("existed"), bool):
                return None
            if e.get("existed") and not (isinstance(e.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", e["sha256"])):
                return None
        if sorted(e["rel"] for e in man["files"]) != sorted(TRACKED_FILES):
            return None
        return man

    def manifest_valid(self) -> bool:
        man = self._load_manifest()
        if not man or not self.backup_exists():
            return False
        for e in man["files"]:
            if not e["existed"]:
                continue
            bp = self.backup / "files" / e["rel"]
            try:
                if not bp.is_file() or sha256_file(bp) != e["sha256"]:
                    return False
            except Exception:
                return False
        return True

    def backup_exists(self) -> bool:
        return self._manifest_file().is_file()

    def capture_backup(self, snapshot: dict):
        """Copy the current UmeFrame files into backup/files and write the manifest."""
        old = self.backup / "files"
        if old.exists():
            shutil.rmtree(old, ignore_errors=True)
        files = []
        for rel in TRACKED_FILES:
            src = self._rel_to_abs(rel)
            dst = self.backup / "files" / rel
            if src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                files.append({"rel": rel, "existed": True, "sha256": sha256_file(dst), "size": dst.stat().st_size})
            else:
                files.append({"rel": rel, "existed": False})
        man = {"version": 1, "created": int(time.time() * 1000), "files": files, "snapshot": snapshot}
        atomic_write_text(self._manifest_file(), json.dumps(man, ensure_ascii=False, indent=2), 0o600)
        return man

    def _snapshot_from_state(self, ume_lang: str) -> dict:
        st = self.state()
        return {
            "umeLang": ume_lang,
            "permanentOffLeft": bool(st["permanentOffLeft"]),
            "permanentOffRight": bool(st["permanentOffRight"]),
            "permanentEnableLeft": bool(st["permanentEnableLeft"]),
            "permanentEnableRight": bool(st["permanentEnableRight"]),
            "umeframeHz": st["umeframeHz"],
        }

    @staticmethod
    def _validate_snapshot(snap) -> bool:
        if not isinstance(snap, dict):
            return False
        if snap.get("umeLang") not in ("en", "zh", "zh-Hant"):
            return False
        for k in ("permanentOffLeft", "permanentOffRight", "permanentEnableLeft", "permanentEnableRight"):
            if not isinstance(snap.get(k), bool):
                return False
        return snap.get("umeframeHz") in (45, 60, 90)

    def restore_files(self):
        """Restore configs, skipping changed language assets after an UmeFrame update.

        Returns (ok, warning). Backup hashes are verified before live files are
        touched, and config writes are rolled back if any config restore fails.
        """
        if not self.manifest_valid():
            return False, None
        man = self._load_manifest()
        staged = []
        skipped_lang = []
        for e in man["files"]:
            rel = e["rel"]
            target = self._rel_to_abs(rel)
            existed = e["existed"]
            expected = e.get("sha256")
            data = None
            if existed:
                bp = self.backup / "files" / rel
                try:
                    data = bp.read_bytes()
                except OSError as exc:
                    log.error("restore backup read failed for %s: %s", rel, exc)
                    return False, None
                if hashlib.sha256(data).hexdigest() != expected:
                    return False, None
            try:
                if target.exists() and not target.is_file():
                    log.error("restore target is not a regular file: %s", target)
                    return False, None
                if existed:
                    live_matches = target.is_file() and sha256_file(target) == expected
                else:
                    live_matches = not target.exists()
            except OSError as exc:
                log.error("restore live hash failed for %s: %s", rel, exc)
                return False, None
            if live_matches:
                continue
            if rel in LANG_FILES:
                skipped_lang.append(rel)
                continue
            if rel not in CONF_FILES:
                log.error("unexpected tracked restore path: %s", rel)
                return False, None
            mode = 0o755 if rel.endswith("/fht_settings") else 0o644
            staged.append((target, data if existed else None, mode))

        applied = []
        for target, data, mode in staged:
            try:
                old_data = target.read_bytes() if target.is_file() else None
                old_mode = stat.S_IMODE(target.stat().st_mode) if target.is_file() else None
                if data is None:
                    if target.is_file():
                        target.unlink()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write_bytes(target, data, mode)
                applied.append((target, old_data, old_mode))
            except Exception as exc:  # noqa: BLE001
                log.error("restore failed for %s: %s", target, exc)
                for old_target, old_data, old_mode in reversed(applied):
                    try:
                        if old_data is None:
                            if old_target.is_file():
                                old_target.unlink()
                        else:
                            atomic_write_bytes(old_target, old_data, old_mode)
                    except Exception as rollback_exc:  # noqa: BLE001
                        log.error("restore rollback failed for %s: %s", old_target, rollback_exc)
                return False, None

        if skipped_lang:
            log.warning(
                "UmeFrame was updated; language/settings files were not rolled back: %s",
                ", ".join(skipped_lang),
            )
            return True, RESTORE_UPGRADE_WARNING
        return True, None

    def _backup_live_differs(self) -> bool:
        man = self._load_manifest()
        if not man:
            return False
        for e in man["files"]:
            target = self._rel_to_abs(e["rel"])
            if e["existed"]:
                if not target.is_file():
                    return True
                try:
                    if sha256_file(target) != e["sha256"]:
                        return True
                except OSError:
                    return True
            elif target.exists():
                return True
        return False

    # ---------------- driver keys
    def _driver_path(self) -> Path:
        return self.ume_cfg / "driver.txt"

    def _write_driver_keys(self, updates: dict, removals=()):
        if self._safe_mode_active() and not self._rollback_replay:
            return
        p = self._driver_path()
        try:
            text = p.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = ""
        original = text
        existing = parse_conf(text)
        for k, v in updates.items():
            if existing.get(k) != v:
                text = set_conf(text, k, v)
        if removals:
            text = del_conf_keys(text, removals)
        if text != original:
            atomic_write_text(p, text, 0o644)

    def _apply_tracker_keys(self):
        """handtracking.conf hand_off_left/right: the tracker skips that side's finder/tracking entirely."""
        if self._safe_mode_active() and not self._rollback_replay:
            return
        if not self.ume_installed():
            return
        p = self.ume_cfg / "handtracking.conf"
        if not p.is_file():
            return
        st = self.state()
        force = st.get("force")
        fa = bool(force and force["endsAt"] > int(time.time() * 1000))
        mode = force["mode"] if fa else None
        fl = (mode in ("left", "both") or st["permanentEnableLeft"]) and not st["permanentOffLeft"]
        fr = (mode in ("right", "both") or st["permanentEnableRight"]) and not st["permanentOffRight"]
        desired = {
            "hand_off_left": "1" if st["permanentOffLeft"] else "0",
            "hand_off_right": "1" if st["permanentOffRight"] else "0",
            "hand_force_left": "1" if fl else "0",
            "hand_force_right": "1" if fr else "0",
        }
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:
            return
        conf = parse_conf(text)
        perhand_keys = tuple(desired)
        if not (self.driver_supports_perhand() and self.tracker_supports_handoff()):
            if not any(k in conf for k in perhand_keys):
                return
            desired = {k: "0" for k in perhand_keys}
        else:
            any_flag = bool(st["permanentOffLeft"] or st["permanentOffRight"] or fl or fr)
            present = any(k in conf for k in perhand_keys)
            if not any_flag and not present:
                return  # never touched this file for hand_off: leave original bytes alone
        if all(conf.get(k) == v for k, v in desired.items()):
            return
        for k, v in desired.items():
            text = set_conf(text, k, v)
        atomic_write_text(p, text, 0o644)

    def _apply_side_keys(self, perhand: bool = None):
        """Write the persisted per-hand state (perm-off / perm-on) plus active force."""
        if self._safe_mode_active() and not self._rollback_replay:
            return
        st = self.state()
        if not self.ume_installed():
            return
        supported = self.driver_supports_perhand() and self.tracker_supports_handoff()
        perhand = supported if perhand is None else (bool(perhand) and supported)
        force = st.get("force")
        force_active = bool(force and force["endsAt"] > int(time.time() * 1000))
        mode = force["mode"] if force_active else None
        try:
            conf = parse_conf(self._driver_path().read_text(encoding="utf-8"))
        except Exception:
            conf = {}
        upd = {}
        if perhand:
            names = ("controllers_with_hands_left", "controllers_with_hands_right", "hand_off_left", "hand_off_right")
            any_flag = bool(mode) or any(st["permanentOff" + c] or st["permanentEnable" + c] for c in ("Left", "Right"))
            if not any_flag and not any(n in conf for n in names):
                return  # nothing to enforce and the file never had our keys: leave driver.txt untouched
            for side, cap in (("left", "Left"), ("right", "Right")):
                off = bool(st["permanentOff" + cap])
                on = bool(st["permanentEnable" + cap]) and not off
                # force / permanent enable make the hand win over a controller
                cwh = not on
                if mode == "both" or mode == side:
                    cwh = False
                if off:
                    cwh = True  # hand is off; controllers own the side
                upd["controllers_with_hands_" + side] = bool_text(cwh)
                upd["hand_off_" + side] = "1" if off else "0"
            self._write_driver_keys(upd)
        else:
            # stock driver: only the global switch is available
            upd = {}
            if mode == "both":
                upd["controllers_with_hands"] = "false"
            elif str(conf.get("controllers_with_hands", "true")).strip().lower() != "true":
                upd["controllers_with_hands"] = "true"
            self._write_driver_keys(
                upd,
                ("controllers_with_hands_left", "controllers_with_hands_right", "hand_off_left", "hand_off_right"),
            )

    def _clear_force(self):
        st = self.state()
        if st.get("force") and st.get("findBoost"):
            self._signal_find_boost(0, 0)
        st["force"] = None
        self._force_wake.set()

    def _end_force(self):
        self._clear_force()
        self._apply_side_keys()
        self._apply_tracker_keys()
        self.save_state()

    # ---------------- marker
    def mark(self):
        """Called only after a successful action that changed UmeFrame files."""
        if not self.backup_exists():
            # A marker without a backup manifest is read as the "damaged" state.
            # In backup-missing/continue mode there is no manifest to pair with.
            return
        try:
            self.marker.parent.mkdir(parents=True, exist_ok=True)
            self.marker.write_text("1", encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            log.warning("marker write failed: %s", exc)

    def unmark(self):
        try:
            if self.marker.exists():
                self.marker.unlink()
        except Exception as exc:  # noqa: BLE001
            log.warning("marker unlink failed: %s", exc)

    def marker_present(self) -> bool:
        return self.marker.is_file()

    # ---------------- language apply
    def apply_language(self, lang: str):
        if lang == "en":
            if not self.manifest_valid():
                raise ActionError("backup snapshot is invalid")
            man = self._load_manifest()
            ents = {e["rel"]: e for e in man["files"]}
            for rel in LANG_FILES:
                e = ents.get(rel)
                target = self._rel_to_abs(rel)
                if not e or not e.get("existed"):
                    continue
                bp = self.backup / "files" / rel
                try:
                    data = bp.read_bytes()
                    if hashlib.sha256(data).hexdigest() != e["sha256"]:
                        raise ActionError("backup file hash mismatch: %s" % rel)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    mode = 0o755 if rel.endswith("/fht_settings") else 0o644
                    atomic_write_bytes(target, data, mode)
                except ActionError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    raise ActionError("language restore failed: %s" % exc)
            return
        assets = self._lang_assets(lang)
        if not assets:
            raise ActionError("language assets missing for %s" % lang)
        for rel, src in assets.items():
            target = self._rel_to_abs(rel)
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                mode = 0o755 if rel.endswith("/fht_settings") else 0o644
                atomic_write_bytes(target, src.read_bytes(), mode)
            except Exception as exc:  # noqa: BLE001
                raise ActionError("language apply failed: %s" % exc)

    # ---------------- capability / state
    def can_modify(self) -> bool:
        st = self.state()
        if not st["modifiedApplied"]:
            return False
        if st["backupExists"] and self.manifest_valid():
            return True
        # Backup missing but the user chose 是/continue: writes stay enabled on
        # the live files (restore remains unavailable until re-applied).
        return bool(self._backup_missing() and self._backup_missing_choice() == "continue")

    def _reject_in_90hz(self):
        """Fast hands 90Hz: controllers are not tracked; hand-tracking mode controls are disabled."""
        if self.detect_hz() == 90:
            raise ActionError("UmeFrame Fast hands is set to 90Hz: hand-tracking mode controls are disabled")

    def _require_modify(self):
        self._reject_safe_mode()
        if not self.ume_installed():
            raise ActionError("UmeFrame is not installed")
        if not self.can_modify():
            raise ActionError("Complete Modify and Back Up Original Config in Settings first")

    def build_state(self) -> dict:
        st = self.state()
        enabled = self.read_enabled()
        installed = self.ume_installed()
        version = self.detect_ume_version()
        st["umeFrameVersion"] = version
        compatible = is_compatible_version(version) or version == "unknown"
        ume_lang = self.detect_ume_lang()
        st["umeLang"] = ume_lang
        hz = self.detect_hz()
        # 90 is the only gating mode. If fast_hands is "off"/missing (detect_hz -> 0)
        # a previously stored 90 must be cleared, otherwise the panel would stay
        # greyed out after the user switches UmeFrame back to Off.
        st["umeframeHz"] = hz if hz else 60
        conf = parse_conf(self._read_text(".config/frame-hand-tracking/handtracking.conf"))
        backbone = conf.get("umetrack_backbone", "ncnn_int8")
        backend_map = {
            "cdsp_hmx": "CDSP HMX", "ncnn_int8": "NCNN INT8", "ncnn_fp16": "NCNN FP16",
            "onnx": "ONNX Runtime", "ncnn": "NCNN",
        }
        backend_disp = backend_map.get(backbone, backbone.upper())
        backend_name = conf.get("backend", "auto")
        model = "Meta Quest 3"
        if backend_name not in ("meta", "auto") and not str(conf.get("umetrack_model", "")).startswith("meta"):
            model = "UmeTrack" if backend_name == "umetrack" else "Auto"
        marker = self.marker_present()
        backup = self.backup_exists()
        modified = bool(st["modifiedApplied"])
        residual = marker and backup and not (modified and backup)
        damaged = marker and not backup
        force = st.get("force")
        if force and force["endsAt"] <= int(time.time() * 1000):
            force = None
        patch = self.patch_info()
        patch_handled = bool(st.get("patchMismatchHandled"))
        patch_safe = bool(st.get("patchSafeMode"))
        backup_missing = bool(modified and not backup)
        choice = st.get("backupMissingChoice")
        choice = choice if choice in ("safe", "continue") else None
        safe_reason = self._safe_mode_reason()
        safe_mode = safe_reason is not None
        patch_dialog = bool(patch["patchMismatch"] and not patch_handled and not patch_safe)
        show_backup_missing_dialog = bool(
            backup_missing and installed and choice is None
            and not st.get("backupMissingNeverShow") and not damaged
            and safe_reason == "backupMissing" and not patch_dialog
        )
        update_pending = bool(st.get("updateReplayPending"))
        out = dict(st)
        out.update({
            "version": self.version(),
            "now": int(time.time() * 1000),
            "umeInstalled": installed,
            "umePath": str(self.ume_share),
            "master": enabled if installed else False,
            "service": self.service_state(),
            "backend": backend_disp if installed else "-",
            "model": model if installed else "-",
            "compatible": compatible,
            "perHand": self.driver_supports_perhand() and self.tracker_supports_handoff(),
            "backupExists": backup,
            "modifiedApplied": modified,
            "markerPresent": marker,
            "residual": residual,
            "damaged": damaged,
            "backupSnapshot": st.get("backupSnapshot") if self._validate_snapshot(st.get("backupSnapshot")) else None,
            "force": force,
            "umeLang": ume_lang,
            "updateChannel": st.get("updateChannel", "stable"),
            "updateInfo": st.get("updateInfo"),
            "streaming": bool(st.get("streaming")),
            "streamSuspend": st.get("streamSuspend"),
            "findBoost": bool(st.get("findBoost", False)),
            "backupPath": str(self.backup),
            "uninstallProgress": self.uninstall_progress(),
            "patchMismatch": patch["patchMismatch"],
            "patchExpected": patch["patchExpected"],
            "patchActual": patch["patchActual"],
            "patchStatus": patch["patchStatus"],
            "patchMismatchHandled": patch_handled,
            "patchSafeMode": patch_safe,
            "safeMode": safe_mode,
            "safeModeReason": safe_reason,
            "backupMissing": backup_missing,
            "backupMissingChoice": choice,
            "showBackupMissingDialog": show_backup_missing_dialog,
            "showPatchMismatchDialog": bool(patch["patchMismatch"] and not patch_handled and not patch_safe),
            "updateLocked": self._update_locked(),
            "updateReplayPending": update_pending,
            "updatePhase": self._update_phase or ("replay_pending" if update_pending else "idle"),
            "updateRecoveryRequired": bool(st.get("updateRecoveryRequired")),
            "updateError": st.get("updateError"),
        })
        return out

    # ---------------- actions
    def uninstall_progress(self):
        progress = self._uninstall_progress
        return dict(progress) if isinstance(progress, dict) else None

    def _set_uninstall_progress(self, phase, pct, detail, done=False, error=None, warning=None):
        with self._lock:
            progress = {
                "phase": phase,
                "pct": int(pct),
                "detail": detail,
                "done": bool(done),
                "error": error,
            }
            if warning:
                progress["warning"] = warning
            self._uninstall_progress = progress
        return self.uninstall_progress()

    def action(self, payload) -> dict:
        if not isinstance(payload, dict) or not isinstance(payload.get("action"), str):
            return {"ok": False, "error": "bad request"}
        name = payload["action"]
        if name in ("check_update", "update_install"):
            return self._update_action(name, payload)
        if name == "uninstall_progress":
            with self._lock:
                state = self.build_state()
            return {"ok": True, "uninstallProgress": self.uninstall_progress(), "state": state, "now": state["now"]}
        with self._lock:
            try:
                if self._uninstall_active and name != "uninstall":
                    raise ActionError("Uninstall is in progress")
                if self._update_locked() and name in UPDATE_LOCKED_ACTIONS:
                    raise ActionError(UPDATE_LOCK_ERROR, code="update_locked")
                if name in NOT_INSTALLED_BLOCKED_ACTIONS and not self.ume_installed():
                    raise ActionError(UME_NOT_FOUND_ERROR, code="ume_not_found")
                if name in SAFE_MODE_BLOCKED_ACTIONS:
                    reason = self._safe_mode_reason()
                    if reason == "patchMismatch":
                        raise ActionError(SAFE_MODE_ERROR, code="safe_mode")
                    if reason == "backupMissing":
                        raise ActionError(BACKUP_MISSING_SAFE_ERROR, code="safe_mode")
                if name in ("uninstall", "set_update_channel") and self._update_lock.locked():
                    raise ActionError("An uninstall is in progress" if name == "uninstall" else "An update is in progress")
                fn = getattr(self, "act_" + name, None)
                if fn is None:
                    return {"ok": False, "error": "unknown action"}
                res = fn(payload) or {}
                self.save_state()
                state = self.build_state()
                out = {"ok": True, "state": state, "now": state["now"]}
                out.update(res)
                return out
            except ActionError as exc:
                out = {"ok": False, "error": str(exc), "state": self.build_state(), "now": int(time.time() * 1000)}
                if getattr(exc, "code", None):
                    out["errorCode"] = exc.code
                return out
            except Exception as exc:  # noqa: BLE001
                log.exception("action %s failed", name)
                return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc), "state": self.build_state(), "now": int(time.time() * 1000)}

    def act_ack_popups(self, payload=None):
        st = self.state()
        st["restartNotice"] = False
        st["popupBothOff"] = False

    def act_opened(self, payload=None):
        self.state()["hasOpened"] = True

    def act_ack_version_boot(self, payload=None):
        return {}

    def act_patch_mismatch_defer(self, payload=None):
        if not self.patch_info().get("patchMismatch"):
            raise ActionError("no patch version mismatch")
        st = self.state()
        st["patchSafeMode"] = True
        st["patchMismatchHandled"] = True
        return {"safeMode": True, "patchSafeMode": True, "patchMismatchHandled": True}

    def act_backup_missing_choice(self, payload=None):
        payload = payload or {}
        choice = payload.get("choice")
        if choice not in ("safe", "continue"):
            raise ActionError("invalid backup missing choice")
        st = self.state()
        if not (st.get("modifiedApplied") and not self.backup_exists()):
            raise ActionError("no missing backup to decide")
        if "suppress" in payload:
            st["backupMissingNeverShow"] = bool(payload.get("suppress"))
        st["backupMissingChoice"] = choice
        st["backupExists"] = False
        return {"backupMissingChoice": choice}

    def act_set_ignore_version_warning(self, payload):
        self.state()["ignoreVersionWarning"] = bool(payload.get("value"))

    def act_set_lang(self, payload):
        lang = payload.get("lang")
        if lang not in ("en", "zh", "zh-Hant"):
            raise ActionError("unsupported language")
        self.state()["lang"] = lang

    def act_backup_apply(self, payload=None):
        self._reject_safe_mode()
        if not self.ume_installed():
            raise ActionError("UmeFrame is not installed")
        st = self.state()
        had_backup = self.backup_exists()
        ume_lang = self.detect_ume_lang()
        snapshot = self._snapshot_from_state(ume_lang)
        self.capture_backup(snapshot)
        st["backupExists"] = True
        st["modifiedApplied"] = True
        st["backupSnapshot"] = snapshot
        # first apply: no per-hand flag changes, keep driver keys consistent
        self._apply_side_keys()
        self._apply_tracker_keys()
        st["patchSafeMode"] = False
        st["updateRecoveryRequired"] = False
        st["updateError"] = None
        # A fresh baseline was captured: forget the previous missing-backup
        # decision so a future missing backup asks again. When the user ticked
        # "don't show this message again" the choice is kept instead.
        if not st.get("backupMissingNeverShow"):
            st["backupMissingChoice"] = None
        if self.patch_info().get("patchMismatch"):
            st["patchMismatchHandled"] = True
        return {"hadBackup": had_backup}

    def act_set_master(self, payload):
        self._require_modify()
        self._reject_in_90hz()
        on = bool(payload.get("on"))
        st = self.state()
        p = self.ume_cfg / "handtracking.conf"
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:
            text = "# UmeFrame tracker settings\n"
        text = set_conf(text, "enabled", "1" if on else "0")
        atomic_write_text(p, text, 0o644)
        self.mark()
        if not on:
            st["permanentEnableLeft"] = False
            st["permanentEnableRight"] = False
            st["streamSuspend"] = None
            self._clear_force()
            self._apply_side_keys()
            self._apply_tracker_keys()
        else:
            if self.service_state() != "running":
                self._run(["systemctl", "--user", "start", "fht-trackerd"], timeout=15)
                self._service_cache = (0.0, "stopped")
        return {}

    def _signal_find_boost(self, mask: int, ms: int = 1500):
        """Ask the (patched) tracker to search the forced side(s) every ~60 ms for `ms`.

        mask: 1 left, 2 right, 3 both. Tracker listens on find-events.fifo; if the
        tracker is not patched the FIFO does not exist and this is a silent no-op.
        """
        try:
            fd = os.open(str(self.qp_cfg / "find-events.fifo"), os.O_WRONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
            try:
                if not stat.S_ISFIFO(os.fstat(fd).st_mode):
                    return
                os.write(fd, ("%d %d\n" % (mask, ms)).encode())
            finally:
                os.close(fd)
        except Exception as exc:  # noqa: BLE001
            log.debug("find boost fifo not available: %s", exc)

    def act_set_find_boost(self, payload):
        st = self.state()
        if st["findBoost"] and not payload.get("on") and st.get("force"):
            self._signal_find_boost(0, 0)
        st["findBoost"] = bool(payload.get("on"))
        self.save_state()
        return {}

    def act_cancel_force(self, payload=None):
        """End the active Force lockout early (tap the lockout row while it is active)."""
        if not self.state().get("force"):
            return {}
        self._end_force()
        return {}

    def act_force(self, payload):
        self._require_modify()
        self._reject_in_90hz()
        if self.state().get("streaming"):
            raise ActionError("Streaming to PC: hand-priority controls are temporarily suspended")
        st = self.state()
        side = payload.get("side")
        if side not in ("left", "right", "both"):
            raise ActionError("bad side")
        if not self.read_enabled():
            raise ActionError("Camera hand tracking is off")
        if side == "left" and st["permanentOffLeft"]:
            raise ActionError("This hand is permanently disabled")
        if side == "right" and st["permanentOffRight"]:
            raise ActionError("This hand is permanently disabled")
        if side == "both" and (st["permanentOffLeft"] or st["permanentOffRight"]):
            raise ActionError("This hand is permanently disabled")
        if side != "both" and not (self.driver_supports_perhand() and self.tracker_supports_handoff()):
            raise ActionError("Per-hand control needs the driver and tracker patches")
        if st.get("force"):
            if st["force"]["endsAt"] > int(time.time() * 1000):
                return {}
            self._end_force()
        ms = max(0, min(60000, int(st["cooldownMs"])))
        if ms <= 0:
            return {}
        st["force"] = {"mode": side, "endsAt": int(time.time() * 1000) + ms, "totalMs": ms}
        self._apply_side_keys()
        self._apply_tracker_keys()
        self.mark()
        mask = {"left": 1, "right": 2, "both": 3}.get(side, 0)
        if mask and st.get("findBoost", False):
            self._signal_find_boost(mask, 1500)
        self._force_wake.set()
        return {}

    def act_set_perm_off(self, payload):
        self._require_modify()
        self._reject_in_90hz()
        st = self.state()
        side = payload.get("side")
        on = bool(payload.get("on"))
        if side not in ("left", "right"):
            raise ActionError("bad side")
        if not (self.driver_supports_perhand() and self.tracker_supports_handoff()):
            raise ActionError("Per-hand control needs the driver and tracker patches")
        cap = "Left" if side == "left" else "Right"
        st["permanentOff" + cap] = on
        if on:
            st["permanentEnable" + cap] = False
            force = st.get("force")
            if force and force["mode"] in (side, "both"):
                if force["mode"] == "both":
                    force["mode"] = "right" if side == "left" else "left"
                    if st["findBoost"]:
                        self._signal_find_boost(0, 0)
                else:
                    self._clear_force()
        if st["permanentOffLeft"] and st["permanentOffRight"]:
            # both off: turn master off, reset both switches (two perm-off switches do not stay on)
            p = self.ume_cfg / "handtracking.conf"
            text = p.read_text(encoding="utf-8") if p.is_file() else ""
            atomic_write_text(p, set_conf(text, "enabled", "0"), 0o644)
            st["permanentOffLeft"] = False
            st["permanentOffRight"] = False
            st["permanentEnableLeft"] = False
            st["permanentEnableRight"] = False
            self._clear_force()
            st["streamSuspend"] = None
            st["popupBothOff"] = True
        self._apply_side_keys()
        self._apply_tracker_keys()
        self.mark()
        return {}

    def act_set_perm_on(self, payload):
        self._require_modify()
        self._reject_in_90hz()
        if self.state().get("streaming"):
            raise ActionError("Streaming to PC: hand-priority controls are temporarily suspended")
        st = self.state()
        side = payload.get("side")
        on = bool(payload.get("on"))
        if side not in ("left", "right"):
            raise ActionError("bad side")
        if not (self.driver_supports_perhand() and self.tracker_supports_handoff()):
            raise ActionError("Per-hand control needs the driver and tracker patches")
        cap = "Left" if side == "left" else "Right"
        if on:
            if not self.read_enabled():
                raise ActionError("Camera hand tracking is off")
            st["permanentEnable" + cap] = True
            st["permanentOff" + cap] = False
        else:
            st["permanentEnable" + cap] = False
        self._apply_side_keys()
        self._apply_tracker_keys()
        self.mark()
        return {}

    def act_set_cooldown(self, payload):
        self._require_modify()
        self._reject_in_90hz()
        try:
            sec = int(payload.get("sec"))
        except Exception:
            raise ActionError("bad cooldown")
        sec = max(0, min(60, sec))
        st = self.state()
        st["cooldownMs"] = sec * 1000
        if st.get("force"):
            now = int(time.time() * 1000)
            st["force"]["endsAt"] = min(st["force"]["endsAt"], now + st["cooldownMs"])
            if not sec:
                self._end_force()
            self._force_wake.set()
        return {}

    def act_set_protection(self, payload):
        self._require_modify()
        self.state()["protectionDisabled"] = bool(payload.get("disabled"))

    def act_lang_sync(self, payload=None):
        self._require_modify()
        st = self.state()
        target = st["lang"]
        if target == st["umeLang"]:
            return {}
        self.apply_language(target)
        st["umeLang"] = target
        self.mark()
        return {}

    def act_open_umeframe(self, payload=None):
        exe = self.ume_share / "bin" / "fht_settings"
        if not exe.is_file():
            raise ActionError("UmeFrame settings binary not found")
        try:
            subprocess.Popen([str(exe)], env=self._user_env(), start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as exc:  # noqa: BLE001
            raise ActionError("cannot open UmeFrame: %s" % exc)
        return {}

    # ---------------- update channel (GitHub Releases) ----------------
    def _update_action(self, name, payload=None):
        # Only the final install needs the control lock. Network waits must not delay Force expiry.
        if not self._update_lock.acquire(blocking=False):
            return {"ok": False, "error": "An update is in progress"}
        try:
            if name == "check_update":
                result = self.act_check_update()
            else:
                result = self.act_update_install(payload)
            with self._lock:
                if name == "check_update":
                    self.state()["updateInfo"] = result["updateInfo"]
                self.save_state()
                state = self.build_state()
                return {"ok": True, "state": state, "now": state["now"], **result}
        except Exception as exc:
            log.warning("update failed: %s", exc)
            out = {"ok": False, "error": str(exc), "state": self.build_state(), "now": int(time.time() * 1000)}
            if getattr(exc, "code", None):
                out["errorCode"] = exc.code
            return out
        finally:
            self._update_lock.release()

    def act_set_update_channel(self, payload):
        ch = payload.get("channel")
        if ch not in ("stable", "beta"):
            raise ActionError("bad update channel")
        st = self.state()
        st["updateChannel"] = ch
        st["updateInfo"] = None

    def act_check_update(self, payload=None):
        st = self.state()
        channel = st.get("updateChannel", "stable")
        repo = self.update_repo()
        feed_url = self.update_feed()
        if feed_url:
            try:
                feed = self._http_json(feed_url)
            except Exception as exc:  # noqa: BLE001
                raise ActionError("update check failed: %s" % exc)
            info = {
                "checkedAt": int(time.time() * 1000), "channel": channel, "repo": repo,
                "feed": feed_url, "latestVersion": None, "available": False, "url": None,
                "notes": "", "assetName": None, "downloadUrl": None, "sha256": None, "size": None,
            }
            entry = None
            if isinstance(feed, dict):
                chans = feed.get("channels")
                if isinstance(chans, dict):
                    entry = chans.get(channel)
                elif feed.get("version") and feed.get("channel", "stable") in (channel, "stable"):
                    entry = feed
            if isinstance(entry, dict) and parse_version(str(entry.get("version", ""))) is not None:
                ver = str(entry["version"]).lstrip("vV")
                info["latestVersion"] = ver
                info["notes"] = str(entry.get("notes", ""))[:2000]
                if version_gt(ver, self.version()):
                    file_name = entry.get("file")
                    dl = entry.get("url") or (urllib.parse.urljoin(feed_url, str(file_name)) if file_name else None)
                    info["available"] = True
                    info["assetName"] = file_name or ("umeframe-quick-panel-%s.tar.gz" % ver)
                    info["downloadUrl"] = dl
                    info["size"] = entry.get("size")
                    info["sha256"] = str(entry.get("sha256", "")).strip().lower() or None
            return {"updateInfo": info}
        try:
            rels = self._http_json("https://api.github.com/repos/%s/releases?per_page=30" % repo)
        except Exception as exc:  # noqa: BLE001
            raise ActionError("update check failed: %s" % exc)
        if not isinstance(rels, list):
            rels = []
        pick = None
        for r in rels:
            if not isinstance(r, dict) or r.get("draft"):
                continue
            if channel == "stable" and r.get("prerelease"):
                continue
            if parse_version(r.get("tag_name", "")) is None:
                continue
            if pick is None or version_gt(r.get("tag_name", ""), pick.get("tag_name", "")):
                pick = r
        info = {
            "checkedAt": int(time.time() * 1000), "channel": channel, "repo": repo,
            "latestVersion": None, "available": False, "url": None, "notes": "",
            "assetName": None, "downloadUrl": None, "sha256": None, "size": None,
        }
        if pick:
            ver = str(pick.get("tag_name", "")).lstrip("vV")
            info["latestVersion"] = ver
            info["url"] = pick.get("html_url")
            info["notes"] = (pick.get("body") or "")[:2000]
            assets = pick.get("assets") or []
            asset = next((a for a in assets if isinstance(a, dict) and a.get("name") == "umeframe-quick-panel-%s.tar.gz" % ver), None)
            if asset and version_gt(ver, self.version()):
                info["available"] = True
                info["assetName"] = asset.get("name")
                info["downloadUrl"] = asset.get("browser_download_url")
                info["size"] = asset.get("size")
                digest = asset.get("digest") or ""
                if isinstance(digest, str) and digest.startswith("sha256:"):
                    info["sha256"] = digest.split(":", 1)[1].strip().lower()
                if not info["sha256"]:
                    uj = next((a for a in assets if isinstance(a, dict) and a.get("name") == "update.json"), None)
                    if uj and uj.get("browser_download_url"):
                        try:
                            meta = self._http_json(uj["browser_download_url"])
                            if isinstance(meta, dict) and isinstance(meta.get("sha256"), str):
                                info["sha256"] = meta["sha256"].strip().lower()
                        except Exception:
                            pass
        return {"updateInfo": info}

    def act_update_install(self, payload=None):
        st = self.state()
        if st.get("updateReplayPending"):
            raise ActionError(UPDATE_LOCK_ERROR, code="update_locked")
        force_update = isinstance(payload, dict) and payload.get("force") is True
        info = st.get("updateInfo")
        if not isinstance(info, dict) or not info.get("available") or not info.get("downloadUrl") or not info.get("latestVersion"):
            raise ActionError("no update available; check for updates first")
        ver = str(info["latestVersion"])
        want_sig = str(info.get("sha256") or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", want_sig):
            raise ActionError("update has no checksum; refusing to install")
        current_ver = self.version()
        if parse_version(ver) is None:
            raise ActionError("invalid update version")
        if not force_update and not version_gt(ver, current_ver):
            raise ActionError("update version %s is not newer than installed %s; refusing downgrade" % (ver, current_ver))
        work = self.qp_cfg / "update.tmp"
        if work.exists():
            shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        archive = work / "pkg.tar.gz"
        extract = work / "x"
        try:
            try:
                self._http_get(info["downloadUrl"], archive)
            except Exception as exc:  # noqa: BLE001
                raise ActionError("download failed: %s" % exc)
            if sha256_file(archive) != want_sig:
                raise ActionError("checksum mismatch")
            extract.mkdir()
            try:
                with tarfile.open(archive, "r:gz") as tf:
                    members = tf.getmembers()
                    for m in members:
                        if not (m.isfile() or m.isdir()):
                            raise ActionError("bad archive member")
                        name = m.name.removeprefix("./")
                        if name.startswith("/") or ".." in Path(name).parts or "\\" in name:
                            raise ActionError("bad archive path")
                        if not (name == "VERSION" or name.startswith("device/")):
                            raise ActionError("unexpected archive member: %s" % name)
                    tf.extractall(str(extract), filter="data")
            except ActionError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise ActionError("bad archive: %s" % exc)
            src_dev = extract / "device"
            for fn in ("fht_qamd.py", "fht_qam.js"):
                if not (src_dev / fn).is_file():
                    raise ActionError("update package is missing device/%s" % fn)
            try:
                pkg_ver = (extract / "VERSION").read_text(encoding="utf-8").strip()
            except (OSError, UnicodeError) as exc:
                raise ActionError("missing or unreadable package version") from exc
            if pkg_ver != ver:
                raise ActionError("package version mismatch")
            if not force_update and not version_gt(pkg_ver, current_ver):
                raise ActionError("update package %s is not newer than installed %s; refusing downgrade" % (pkg_ver, current_ver))
            with self._lock:
                if self.state().get("updateInfo") != info:
                    raise ActionError("Update selection changed")
                restored_for_update = False
                # Never restore UmeFrame files into a missing install (not-found
                # mode): without detected binaries there is nothing to replay onto.
                if self.backup_exists() and self.ume_installed():
                    st["updateReplayPending"] = True
                    self.save_state()
                    self._update_phase = "restoring"
                    ok, _restore_warning = self.restore_files()
                    if not ok:
                        self._update_phase = None
                        st["updateReplayPending"] = False
                        self.save_state()
                        raise ActionError("pre-update restore failed")
                    restored_for_update = True
                self._update_phase = "installing"
                try:
                    self._install_files(src_dev, pkg_ver)
                except Exception as exc:
                    replay_error = None
                    if restored_for_update:
                        try:
                            self._rollback_replay = True
                            self._replay_ume_keys()
                            log.info("update rollback: replayed saved UmeFrame settings")
                        except Exception as replay_exc:  # noqa: BLE001
                            log.error("update rollback replay failed: %s", replay_exc)
                            replay_error = replay_exc
                        finally:
                            self._rollback_replay = False
                    self._update_phase = None
                    st["updateReplayPending"] = False
                    if replay_error is not None:
                        st["updateRecoveryRequired"] = True
                        st["updateError"] = "update failed; reinstall required"
                    self.save_state()
                    if replay_error is not None:
                        raise ActionError("update failed; reinstall required: %s" % replay_error)
                    if isinstance(exc, ActionError):
                        raise
                    raise ActionError("update install failed: %s" % exc)
                st["updateInfo"] = None
                st["updateRecoveryRequired"] = False
                st["updateError"] = None
                if restored_for_update:
                    st["updateReplayPending"] = True
                    self._update_phase = "replay_pending"
                else:
                    st["updateReplayPending"] = False
                    self._update_phase = None
                self.save_state()
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if os.environ.get("FHT_QAM_TEST_NO_SERVICE_RESTART") != "1":
            try:
                subprocess.Popen(["sh", "-c", "sleep 1; systemctl --user restart fht-qam.service"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True, env=self._user_env())
            except Exception as exc:  # noqa: BLE001
                log.warning("service restart after update failed to spawn: %s", exc)
        return {"installedVersion": pkg_ver}

    def _install_files(self, src_dev, pkg_ver):
        # Stage all assets before replacing files. Retain originals for rollback on an I/O error.
        names = ["fht_qamd.py", "fht_qam.js"]
        if (src_dev / "lang").is_dir():
            names.append("lang")
        names.append("VERSION")
        with tempfile.TemporaryDirectory(dir=self.install_dir, prefix=".update-") as tmp:
            stage = Path(tmp)
            for name in names:
                if name == "lang":
                    shutil.copytree(src_dev / name, stage / name)
                elif name == "VERSION":
                    atomic_write_text(stage / name, pkg_ver + "\n")
                else:
                    atomic_write_bytes(stage / name, (src_dev / name).read_bytes(), 0o755 if name.endswith(".py") else 0o644)
            replaced = []
            try:
                for name in names:
                    target = self.install_dir / name
                    old = stage / (name + ".prev")
                    if target.exists():
                        os.replace(target, old)
                    replaced.append((target, old))
                    os.replace(stage / name, target)
            except OSError:
                for target, old in reversed(replaced):
                    if target.exists():
                        os.replace(target, stage / target.name)
                    if old.exists():
                        os.replace(old, target)
                raise

    def act_restore(self, payload=None):
        st = self.state()
        patch_mismatch = bool(self.patch_info().get("patchMismatch"))
        has_backup = self.backup_exists()
        manifest_ok = has_backup and self.manifest_valid()
        if not (st["modifiedApplied"] or self.marker_present() or (patch_mismatch and manifest_ok)):
            raise ActionError("nothing to restore")
        if not manifest_ok:
            raise ActionError("backup snapshot is invalid")
        ok, warning = self.restore_files()
        if not ok:
            raise ActionError("restore failed")
        snap = self._load_manifest()["snapshot"]
        if not self._validate_snapshot(snap):
            raise ActionError("backup snapshot is invalid")
        st["modifiedApplied"] = False
        self._clear_force()
        st["streamSuspend"] = None
        st["popupBothOff"] = False
        st["restartNotice"] = False
        st["umeLang"] = snap["umeLang"]
        for k in ("permanentOffLeft", "permanentOffRight", "permanentEnableLeft", "permanentEnableRight"):
            st[k] = bool(snap[k])
        st["umeframeHz"] = snap["umeframeHz"]
        st["backupSnapshot"] = snap
        st["patchSafeMode"] = False
        st["updateRecoveryRequired"] = False
        st["updateError"] = None
        if patch_mismatch:
            st["patchMismatchHandled"] = True
        self.unmark()
        result = {"restored": True}
        if warning:
            result["warning"] = warning
        return result

    def act_restore_fresh(self, payload=None):
        """Restore the backup if applied and reset persisted settings to defaults."""
        st = self.state()
        restored = False
        warning = None
        modified = bool(st.get("modifiedApplied"))
        marker = self.marker_present()
        backup_exists = self.backup_exists()
        manifest_ok = backup_exists and self.manifest_valid()
        drifted = manifest_ok and self._backup_live_differs()
        if modified or marker or drifted:
            if not manifest_ok:
                raise ActionError("backup snapshot is invalid")
            ok, warning = self.restore_files()
            if not ok:
                raise ActionError("restore failed")
            restored = True
            self.unmark()
        fresh = default_state()
        fresh["backupExists"] = self.backup_exists()
        if self.patch_info().get("patchMismatch"):
            fresh["patchMismatchHandled"] = True
        self._state = fresh
        self.save_state()
        result = {"fresh": True, "restored": restored}
        if warning:
            result["warning"] = warning
        return result

    def act_restore_residual(self, payload=None):
        if not self.backup_exists():
            raise ActionError("no residual backup")
        if not self.manifest_valid():
            raise ActionError("backup snapshot is invalid")
        ok, warning = self.restore_files()
        if not ok:
            raise ActionError("restore failed")
        snap = self._load_manifest()["snapshot"]
        st = self.state()
        st["modifiedApplied"] = False
        st["backupExists"] = True
        self._clear_force()
        st["streamSuspend"] = None
        st["patchSafeMode"] = False
        st["updateRecoveryRequired"] = False
        st["updateError"] = None
        if self.patch_info().get("patchMismatch"):
            st["patchMismatchHandled"] = True
        if self._validate_snapshot(snap):
            st["umeLang"] = snap["umeLang"]
            for k in ("permanentOffLeft", "permanentOffRight", "permanentEnableLeft", "permanentEnableRight"):
                st[k] = bool(snap[k])
            st["umeframeHz"] = snap["umeframeHz"]
        self.unmark()
        if self.marker_present():
            raise ActionError("UmeFrame still modified")
        return {"warning": warning} if warning else {}

    def act_uninstall(self, payload=None):
        if self._uninstall_active:
            return {"started": True, "uninstallProgress": self.uninstall_progress()}
        if not self._update_lock.acquire(blocking=False):
            raise ActionError("An update or uninstall is in progress")
        self._uninstall_active = True
        self._set_uninstall_progress("stopping_injector", 10, "Stopping injector and removing tab")
        thread = threading.Thread(target=self._run_uninstall, daemon=True, name="fht-qam-uninstall")
        self._uninstall_thread = thread
        thread.start()
        return {"started": True, "uninstallProgress": self.uninstall_progress()}

    def _uninstall_delay(self):
        delay = float(getattr(self, "uninstall_stage_delay", 0.0) or 0.0)
        if delay > 0:
            time.sleep(delay)

    def _cleanup_config_keys(self):
        for path in (self._driver_path(), self.ume_cfg / "handtracking.conf"):
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                continue
            cleaned = del_conf_keys(text, UNINSTALL_CONFIG_KEYS)
            if cleaned != text:
                mode = stat.S_IMODE(path.stat().st_mode)
                atomic_write_text(path, cleaned, mode)

    def _run_uninstall(self):
        warning = None
        pct = 10
        try:
            self._uninstall_delay()

            pct = 40
            self._set_uninstall_progress("restoring_files", pct, "Restoring files from backup")
            self._uninstall_delay()
            with self._lock:
                st = self.state()
                modified = bool(st["modifiedApplied"])
                backup_exists = self.backup_exists()
            if not backup_exists:
                warning = UNINSTALL_NO_BACKUP_WARNING
            elif modified:
                if not self.ume_installed():
                    # UmeFrame was uninstalled: there is no install tree to restore
                    # into (restoring would resurrect partial files). Just forget
                    # the applied flag; config keys are still cleaned below.
                    log.info("UmeFrame is not installed; skipping file restore during uninstall")
                    with self._lock:
                        st = self.state()
                        st["modifiedApplied"] = False
                        st["streamSuspend"] = None
                        self._clear_force()
                        self.save_state()
                elif not self.manifest_valid():
                    raise ActionError("restore failed; uninstall aborted")
                else:
                    ok, warning = self.restore_files()
                    if not ok:
                        raise ActionError("restore failed; uninstall aborted")
                    with self._lock:
                        st = self.state()
                        st["modifiedApplied"] = False
                        st["streamSuspend"] = None
                        self._clear_force()
                        self.save_state()

            pct = 60
            self._set_uninstall_progress("cleaning_config", pct, "Cleaning configuration keys")
            self._uninstall_delay()
            try:
                self._cleanup_config_keys()
            except Exception as exc:  # noqa: BLE001
                raise ActionError("config cleanup failed: %s" % exc)

            pct = 80
            self._set_uninstall_progress("removing_service", pct, "Removing service and plugin files")
            self._uninstall_delay()

            framely_id = self.framely_plugin_id()
            cleanup_errors = self._cleanup_installed_resources()
            if cleanup_errors:
                raise ActionError("cleanup failed: " + "; ".join(cleanup_errors))
            self._uninstall_delay()
            self._set_uninstall_progress("done", 100, "Final cleanup and backup removal", done=True, warning=warning)
            delay = float(getattr(self, "uninstall_stage_delay", 0.0) or 0.0)
            if delay != delay or delay < 0:
                delay = 0.0
            hold = max(UNINSTALL_DONE_HOLD, min(MAX_UNINSTALL_STAGE_DELAY, delay * 2.0))
            time.sleep(hold)
            self._stop_injector_and_wait()
            if framely_id:
                self._spawn_self_removal(framely_id)
            else:
                self._spawn_self_removal()
        except Exception as exc:  # noqa: BLE001
            message = str(exc) or exc.__class__.__name__
            log.warning("uninstall failed: %s", message)
            self._set_uninstall_progress("error", pct, message, done=True, error=message)
        finally:
            with self._lock:
                self._uninstall_active = False
                self._uninstall_thread = None
            try:
                self._update_lock.release()
            except RuntimeError:
                pass

    def _stop_injector_and_wait(self, timeout=2.0):
        stop_event = getattr(self, "injector_stop_event", None)
        cleanup_event = getattr(self, "injector_cleanup_event", None)
        injector = getattr(self, "injector", None)
        if stop_event is None and injector is not None:
            stop_event = getattr(injector, "stop_event", None)
        if cleanup_event is None and injector is not None:
            cleanup_event = getattr(injector, "cleanup_event", None)
        deadline = time.monotonic() + max(0.0, float(timeout))
        timed_out = False
        if stop_event is not None:
            try:
                stop_event.set()
            except Exception as exc:  # noqa: BLE001
                log.warning("uninstall could not stop injector cleanly: %s", exc)
        if injector is not None and hasattr(injector, "join"):
            try:
                alive_before = injector.is_alive() if hasattr(injector, "is_alive") else True
                if alive_before:
                    injector.join(timeout=max(0.0, deadline - time.monotonic()))
                    alive_after = injector.is_alive() if hasattr(injector, "is_alive") else False
                    if alive_after is True:
                        timed_out = True
            except Exception as exc:  # noqa: BLE001
                log.warning("uninstall could not join injector cleanly: %s", exc)
        if cleanup_event is not None and not cleanup_event.is_set():
            if cleanup_event.wait(max(0.0, deadline - time.monotonic())):
                return
            timed_out = True
        if timed_out:
            log.warning("injector teardown timed out after %.1fs", timeout)

    def _remove_owned_tree(self, path):
        path = Path(path)
        if not path.exists() and not path.is_symlink():
            return
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        forbidden = {
            Path("/").resolve(),
            self.home.resolve(),
            (self.home / ".config").resolve(),
            (self.home / ".local").resolve(),
            (self.home / ".local" / "share").resolve(),
        }
        if resolved in forbidden:
            raise OSError("refusing to remove protected path %s" % path)
        if path.is_symlink() or path.is_file():
            path.unlink()
            return
        repo_root = Path(__file__).resolve().parent.parent
        if path.resolve() == (repo_root / "device").resolve() and (repo_root / "src").is_dir():
            return
        shutil.rmtree(path)

    def _unit_files(self):
        unit_dirs = [self.home / ".config" / "systemd" / "user"]
        xdg = os.environ.get("XDG_CONFIG_HOME")
        if xdg:
            extra = Path(xdg) / "systemd" / "user"
            if extra not in unit_dirs:
                unit_dirs.append(extra)
        return [unit_dir / "fht-qam.service" for unit_dir in unit_dirs]

    def _cleanup_installed_resources(self):
        errors = []
        self._run(["systemctl", "--user", "disable", "fht-qam.service"], timeout=10)
        loggers = [logging.getLogger(), log]
        loggers.extend(v for v in logging.root.manager.loggerDict.values() if isinstance(v, logging.Logger))
        for logger in {id(item): item for item in loggers}.values():
            for handler in list(logger.handlers):
                if isinstance(handler, logging.FileHandler):
                    try:
                        handler.flush()
                        handler.close()
                    except Exception:
                        pass
                    logger.removeHandler(handler)
        for label, path in (("install", self.install_dir), ("config", self.qp_cfg)):
            try:
                self._remove_owned_tree(path)
            except OSError as exc:
                errors.append("%s %s: %s" % (label, path, exc))
        if not errors:
            try:
                self._remove_owned_tree(self.backup)
            except OSError as exc:
                errors.append("backup %s: %s" % (self.backup, exc))
        return errors

    def framely_plugin_id(self):
        env_id = os.environ.get("FRAMELY_PLUGIN_ID", "").strip()
        if _valid_framely_plugin_id(env_id):
            return env_id
        marker = self.install_dir / FRAMELY_MARKER_FILE
        try:
            raw = marker.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        candidate = ""
        if raw.startswith("{"):
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    candidate = str(data.get("id", "")).strip()
            except Exception:  # noqa: BLE001
                candidate = ""
        else:
            lines = [line.strip() for line in raw.splitlines() if line.strip()]
            candidate = lines[0] if lines else ""
        if _valid_framely_plugin_id(candidate):
            return candidate
        log.warning("ignoring invalid Framely plugin marker: %s", marker)
        return None

    def _framely_uninstall_shell(self, plugin_id):
        payload = json.dumps({"plugin": plugin_id, "force": True}, separators=(",", ":"))
        argv = [FRAMELY_BIN, "call", "plugin.uninstall", payload]
        quoted = " ".join(shlex.quote(part) for part in argv)
        return (
            "if [ -x " + shlex.quote(FRAMELY_BIN) + " ]; then "
            "echo 'fht-qam: notifying Framely to remove plugin registry entry'; "
            # `$?` right after the command: shell variables like ${x}/$x would be
            # expanded (to empty) by systemd-run when building the transient unit.
            "timeout %d %s; echo \"fht-qam: framely plugin.uninstall rc=$?\"; "
            "else echo 'fht-qam: framely binary unavailable; registry entry may remain'; fi"
        ) % (FRAMELY_UNINSTALL_TIMEOUT, quoted)

    def _spawn_self_removal(self, framely_id=None):
        if os.environ.get("FHT_QAM_TEST_NO_UNINSTALL") == "1":
            return
        if framely_id is None:
            framely_id = self.framely_plugin_id()
        remove_units = "rm -f " + " ".join(shquote(str(unit)) for unit in self._unit_files())
        script = (
            "sleep 2; systemctl --user stop fht-qam.service >/dev/null 2>&1 || true; "
            f"{remove_units}; systemctl --user daemon-reload >/dev/null 2>&1 || true"
        )
        if framely_id:
            script += "; " + self._framely_uninstall_shell(framely_id)
        unit_name = "fht-qam-cleanup-%d" % time.time_ns()
        cmd = [
            "systemd-run", "--user", "--quiet", "--collect",
            "--unit=" + unit_name, "--", "/bin/sh", "-c", script,
        ]
        try:
            launched = subprocess.run(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=5, env=self._user_env(),
            )
            if launched.returncode == 0:
                return
        except Exception:
            pass
        fallback = (
            "sleep 2; systemctl --user --no-block stop fht-qam.service >/dev/null 2>&1; "
            f"{remove_units}; systemctl --user daemon-reload >/dev/null 2>&1 || true"
        )
        if framely_id:
            fallback += "; " + self._framely_uninstall_shell(framely_id)
        try:
            subprocess.Popen(
                ["sh", "-c", fallback], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, env=self._user_env(),
            )
        except Exception as exc:  # noqa: BLE001
            log.error("self removal failed to spawn: %s", exc)

    # ---------------- diagnostics export
    def diagnostics_dir(self) -> Path:
        override = os.environ.get("FHT_QAM_DIAGNOSTICS_DIR")
        if override:
            return Path(override).expanduser()
        try:
            xdg_user_dir = shutil.which("xdg-user-dir")
            if xdg_user_dir:
                env = self._user_env()
                env["HOME"] = str(self.home)
                result = subprocess.run(
                    [xdg_user_dir, "DOWNLOAD"], capture_output=True, text=True,
                    timeout=2, env=env,
                )
                candidate = (result.stdout or "").strip() if result.returncode == 0 else ""
                if candidate:
                    path = Path(candidate).expanduser()
                    if path.resolve() != self.home.resolve():
                        return path
        except Exception:  # noqa: BLE001
            pass
        return self.home / "Downloads"

    @staticmethod
    def _tail_bytes(path, limit):
        try:
            with open(path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                start = max(0, size - limit)
                handle.seek(start)
                return handle.read(limit)
        except OSError:
            return None

    def _collect_journal(self):
        cmd = [
            "journalctl", "--user", "-n", "2000", "--no-pager",
            "-u", "fht-qam.service", "-u", "fht-trackerd",
        ]
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=10, env=self._user_env(),
            )
        except FileNotFoundError:
            return "", "journalctl not available"
        except Exception as exc:  # noqa: BLE001
            return "", "journal collection failed: %s" % exc
        text = result.stdout or ""
        if result.stderr:
            if text and not text.endswith("\n"):
                text += "\n"
            text += result.stderr
        if result.returncode != 0:
            return text, "journalctl exited %d" % result.returncode
        return text, None

    def _write_diagnostics_archive(self, archive_path, journal_bytes, limit):
        members = []
        try:
            state_bytes = self.state_file.read_bytes()
        except OSError:
            state_bytes = json.dumps(self.state(), ensure_ascii=False, indent=2).encode("utf-8")
        members.append(("state.json", state_bytes[:limit]))
        for name, path, cap in (
            ("driver.txt", self._driver_path(), 1024 * 1024),
            ("handtracking.conf", self.ume_cfg / "handtracking.conf", 1024 * 1024),
            ("qam.log", self.qp_cfg / "qam.log", limit),
        ):
            data = self._tail_bytes(path, min(limit, cap))
            if data is not None:
                members.append((name, data))
        if journal_bytes:
            members.append(("journal.txt", journal_bytes[-limit:]))
        with tarfile.open(archive_path, "w:gz") as tf:
            for name, data in members:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = 0o644
                info.mtime = int(time.time())
                tf.addfile(info, io.BytesIO(data))

    def export_diagnostics(self):
        out_dir = self.diagnostics_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        millis = (time.time_ns() // 1000000) % 1000
        filename = "%s%s-%03d.tar.gz" % (DIAGNOSTICS_PREFIX, stamp, millis)
        final_path = (out_dir / filename).resolve()
        journal_text, journal_warning = self._collect_journal()
        journal_bytes = journal_text.encode("utf-8", "replace")
        tmp_path = out_dir / (".%s.%d.tmp" % (filename, os.getpid()))
        limit = 2 * 1024 * 1024
        try:
            while True:
                self._write_diagnostics_archive(tmp_path, journal_bytes, limit)
                size = tmp_path.stat().st_size
                if size <= DIAGNOSTICS_MAX_BYTES or limit <= 4096:
                    break
                limit = max(4096, limit // 2)
            if size > DIAGNOSTICS_MAX_BYTES:
                raise ActionError("diagnostics archive exceeds size limit")
            os.replace(tmp_path, final_path)
        finally:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
        self._prune_diagnostics(out_dir)
        result = {
            "path": str(final_path),
            "bytes": final_path.stat().st_size,
            "filename": final_path.name,
            "downloadPath": "/api/diagnostics",
            "downloadUrl": "http://127.0.0.1:%d/api/diagnostics" % self.port,
        }
        if journal_warning:
            result["warning"] = journal_warning
        return result

    def _prune_diagnostics(self, out_dir):
        try:
            archives = [
                p for p in out_dir.glob(DIAGNOSTICS_PREFIX + "*.tar.gz") if p.is_file()
            ]
            archives.sort(key=lambda p: (p.stat().st_mtime_ns, p.name))
        except OSError:
            return
        for old in archives[:-DIAGNOSTICS_KEEP]:
            try:
                old.unlink()
            except OSError:
                pass

    def latest_diagnostics_path(self):
        out_dir = self.diagnostics_dir()
        try:
            archives = [
                p for p in out_dir.glob(DIAGNOSTICS_PREFIX + "*.tar.gz") if p.is_file()
            ]
            if not archives:
                return None
            return max(archives, key=lambda p: (p.stat().st_mtime_ns, p.name))
        except OSError:
            return None

    def act_export_diagnostics(self, payload=None):
        return self.export_diagnostics()

    # ---------------- startup
    def on_start(self):
        """Called once when the daemon (user service) starts."""
        with self._lock:
            # Coexistence note (handoff section 6): we never touch the fan panel's
            # files/services. Our frontend uses its own prefix (#fht-qam-root,
            # window.__fhtQam) so both injectors can live in the same QAM page.
            for other in ("/home/steamos/sf-fan-qam", "/etc/systemd/system/sf-fan-qamd.service"):
                if Path(other).exists():
                    log.info("coexisting injector detected (%s); running with isolated fht-qam-* prefix", other)
            st = self.state()
            if st["backupExists"] and not self.backup_exists():
                # The backup file is gone. Keep modifiedApplied so the panel can
                # raise the backup-missing dialog (safe mode vs continue) instead
                # of silently forgetting that UmeFrame was modified.
                st["backupExists"] = False
            patch = self.patch_info()
            if patch.get("patchMismatch"):
                log.warning(
                    "native patch version mismatch: expected %s, actual %s",
                    patch.get("patchExpected"), patch.get("patchActual"),
                )
            if st.get("patchSafeMode") and not patch.get("patchMismatch"):
                st["patchSafeMode"] = False
                st["patchMismatchHandled"] = False
                log.info("native patch version matches; leaving safe mode")
            replaying_update = bool(st.get("updateReplayPending"))
            safe_mode = self._safe_mode_active()
            installed = self.ume_installed()
            if replaying_update:
                if st["modifiedApplied"] and st["backupExists"] and not safe_mode and installed:
                    if st.get("force") and st["force"]["endsAt"] <= int(time.time() * 1000):
                        st["force"] = None
                    self._replay_ume_keys()
                    log.info("update replay resumed saved UmeFrame settings")
                elif not installed:
                    log.warning("UmeFrame is not detected; update replay skipped")
                elif safe_mode:
                    log.warning("update replay skipped while safe mode is active")
                st["updateReplayPending"] = False
                self._update_phase = None
                log.info("update replay complete; controls unlocked")
            elif st["modifiedApplied"] and st["backupExists"] and not safe_mode and installed:
                if st["permanentOffLeft"] and st["permanentOffRight"]:
                    # legacy state: both permanent-disable switches on
                    p = self.ume_cfg / "handtracking.conf"
                    text = p.read_text(encoding="utf-8") if p.is_file() else ""
                    atomic_write_text(p, set_conf(text, "enabled", "0"), 0o644)
                    st["permanentOffLeft"] = False
                    st["permanentOffRight"] = False
                    st["permanentEnableLeft"] = False
                    st["permanentEnableRight"] = False
                    st["force"] = None
                    st["popupBothOff"] = True
                self.apply_restart_protection(async_fh=False)
                if st.get("force") and st["force"]["endsAt"] <= int(time.time() * 1000):
                    st["force"] = None
                self._apply_side_keys()
                self._apply_tracker_keys()
            self.save_state()
            self.reconcile_stream_state()

    def apply_restart_protection(self, async_fh=False):
        """Anti-stuck protection for 'after a SteamVR / Steam / device restart'.

        With protection on: both permanent-enable switches on -> both off;
        fast_hands at 90 -> official fast_hands.sh set 60. Called once when the
        daemon starts and again whenever a new SteamVR session is detected
        (the daemon itself now stays alive across SteamVR restarts).
        """
        with self._lock:
            if self._safe_mode_active():
                return False
            if not self.ume_installed():
                return False
            st = self.state()
            if not (st["modifiedApplied"] and st["backupExists"]):
                return False
            if st["protectionDisabled"]:
                return False
            changed = False
            if st["permanentEnableLeft"] and st["permanentEnableRight"]:
                st["permanentEnableLeft"] = False
                st["permanentEnableRight"] = False
                st["restartNotice"] = True
                changed = True
            if self.detect_hz() == 90:
                if async_fh:
                    threading.Thread(target=self._set_fast_hands, args=(60,), daemon=True).start()
                else:
                    self._set_fast_hands(60)
                st["umeframeHz"] = 60
                st["restartNotice"] = True
                changed = True
            if changed:
                self._apply_side_keys()
                self._apply_tracker_keys()
                self.save_state()
                log.info("anti-stuck protection applied on restart")
            return changed

    def _set_fast_hands(self, rate: int) -> bool:
        script = self.ume_share / "bin" / "fast_hands.sh"
        if not script.is_file():
            log.warning("fast_hands.sh not found")
            return False
        rc, out, err = self._run(["sh", str(script), "set", str(rate)], timeout=75)
        if rc != 0:
            log.warning("fast_hands.sh set %s failed: rc=%s %s %s", rate, rc, out, err)
        return rc == 0

    # ---------------- PC streaming session (hand-priority controls are suspended) ----------------
    def _stream_state_file(self):
        return self.qp_cfg / "stream.state"

    def _stream_fifo(self):
        return self.qp_cfg / "stream-events.fifo"

    def on_stream_change(self, active: bool):
        """PC stream started/ended (event from the Frame driver via stream.state + FIFO).

        Starting a PC stream: temporarily suspend the states that make hands win
        over controllers (Force, Permanently Enable) so controllers can hold the
        roles when Steam Link creates its PC devices; remember them. Ending the
        stream: restore exactly what was on before.
        """
        with self._lock:
            st = self.state()
            if bool(st.get("streaming")) == active and (active or not st.get("streamSuspend")):
                return
            st["streaming"] = active
            if not (st["modifiedApplied"] and st["backupExists"]) or not self.ume_installed():
                st["streamSuspend"] = None
                self.save_state()
                return
            if active:
                saved = {"permanentEnable" + side: st["permanentEnable" + side] for side in ("Left", "Right")}
                st["streamSuspend"] = saved if any(saved.values()) else None
                st["permanentEnableLeft"] = st["permanentEnableRight"] = False
                self._clear_force()
            else:
                saved = st.get("streamSuspend") or {}
                st["streamSuspend"] = None
                enabled = self.read_enabled()
                for side in ("Left", "Right"):
                    key = "permanentEnable" + side
                    st[key] = enabled and bool(saved.get(key)) and not st["permanentOff" + side]
            self._apply_side_keys()
            self._apply_tracker_keys()
            self.save_state()
            log.info("PC streaming %s; driver and tracker synchronized", "started" if active else "ended")

    def reconcile_stream_state(self):
        try:
            active = self._stream_state_file().read_text(encoding="utf-8").strip() == "1"
        except Exception:
            active = False
        st = self.state()
        if active != bool(st.get("streaming")) or (not active and st.get("streamSuspend")):
            self.on_stream_change(active)

    def stream_listener(self, stop_event: threading.Event):
        """Blocking read of a FIFO the Frame driver writes on PC stream start/stop. Zero polling."""
        if os.environ.get("FHT_QAM_NO_STREAM_EVENTS") == "1":
            return
        fifo = self._stream_fifo()
        try:
            self.qp_cfg.mkdir(parents=True, exist_ok=True)
            if not fifo.exists():
                os.mkfifo(str(fifo), 0o600)
            fd = os.open(str(fifo), os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
            if not stat.S_ISFIFO(os.fstat(fd).st_mode):
                os.close(fd)
                log.warning("stream event path is not a FIFO")
                return
        except Exception as exc:  # noqa: BLE001
            log.warning("stream event FIFO unavailable: %s", exc)
            return
        buf = b""
        try:
            with self._lock:
                self.reconcile_stream_state()
            while not stop_event.is_set():
                try:
                    chunk = os.read(fd, 64)
                except InterruptedError:
                    continue
                if not chunk:
                    continue
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    v = line.strip()
                    if v == b"1":
                        self.on_stream_change(True)
                    elif v == b"0":
                        self.on_stream_change(False)
        except Exception as exc:  # noqa: BLE001
            log.debug("stream listener stopped: %s", exc)
        finally:
            try:
                os.close(fd)
            except Exception:
                pass

    # ---------------- scheduler thread
    def scheduler(self, stop_event: threading.Event):
        while not stop_event.is_set():
            with self._lock:
                self._force_wake.clear()
                f = self.state().get("force")
                delay = 2.0
                if f:
                    remaining = f["endsAt"] / 1000 - time.time()
                    if remaining <= 0:
                        self._end_force()
                    else:
                        delay = min(remaining, 2.0)
            self._force_wake.wait(delay)


def shquote(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


def steamvr_active_signal(block: str) -> bool:
    """True for a busctl-monitor block saying steamvr.service became ActiveState=active."""
    return ("steamvr_2eservice" in block and "Member=PropertiesChanged" in block
            and 'STRING "ActiveState"' in block and 'STRING "active"' in block)


def is_bus_message_start(line: str) -> bool:
    """busctl prints each message with a leading '‣' (U+2023); accept '#'/'Type=' too."""
    s = (line or "").lstrip()
    if s[:1] in ("\u2023", "#"):
        s = s[1:].lstrip()
    return s.startswith("Type=")


class SteamVRWatcher(threading.Thread):
    """Zero-polling SteamVR start/restart detector: listens on the systemd user bus.

    `busctl --user monitor org.freedesktop.systemd1` blocks on the bus and only
    wakes on messages; when steamvr.service becomes ActiveState=active, the
    anti-stuck protection runs once (the same check as at daemon start).
    No fallback polling: if busctl is missing the startup check still applies.
    """

    def __init__(self, panel, stop_event):
        super().__init__(daemon=True, name="fht-qam-vr-watch")
        self.panel = panel
        self.stop_event = stop_event
        self.proc = None
        self._last_trigger = 0.0

    def run(self):
        if os.environ.get("FHT_QAM_NO_SYSTEMCTL") == "1":
            return
        while not self.stop_event.is_set():
            try:
                self.proc = subprocess.Popen(
                    ["busctl", "--user", "monitor", "org.freedesktop.systemd1"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                    text=True, bufsize=1, env=self.panel._user_env())
            except FileNotFoundError:
                log.info("busctl not found; SteamVR restart events disabled (startup protection still applies)")
                return
            except Exception as exc:  # noqa: BLE001
                log.warning("cannot start busctl monitor: %s", exc)
                self.stop_event.wait(5)
                continue
            buf = []
            try:
                for line in self.proc.stdout:
                    if self.stop_event.is_set():
                        break
                    if is_bus_message_start(line):
                        if buf:
                            self._block(buf)
                        buf = []
                    buf.append(line.rstrip("\n"))
                if buf and not self.stop_event.is_set():
                    self._block(buf)
            except Exception as exc:  # noqa: BLE001
                log.warning("busctl monitor read failed: %s", exc)
            finally:
                try:
                    self.proc.terminate()
                except Exception:
                    pass
                self.proc = None
            if not self.stop_event.is_set():
                self.stop_event.wait(1.0)  # busctl exited (e.g. dbus restart): respawn

    def _block(self, lines):
        try:
            if not steamvr_active_signal("\n".join(lines)):
                return
            now = time.monotonic()
            if now - self._last_trigger < 2.0:
                return  # systemd emits several PropertiesChanged while a unit starts
            self._last_trigger = now
            log.info("SteamVR became active (systemd user bus signal); anti-stuck protection check")
            self.panel.apply_restart_protection(async_fh=True)
        except Exception as exc:  # noqa: BLE001
            log.warning("protection on SteamVR start failed: %s", exc)


# --------------------------------------------------------------------------- HTTP
class ApiHandler(BaseHTTPRequestHandler):
    panel = None  # set by make_server
    server_version = "fht-qam/" + VERSION

    def log_message(self, fmt, *args):  # quiet access log
        log.debug("%s - %s", self.address_string(), fmt % args)

    def _send_json(self, code: int, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _host_allowed(self):
        host = (self.headers.get("Host") or "").strip().lower()
        match = re.fullmatch(r"127\.0\.0\.1(?::(\d{1,5}))?", host)
        if not match:
            return False
        if match.group(1) is not None and not (1 <= int(match.group(1)) <= 65535):
            return False
        return True

    def _origin_allowed(self):
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        origin = origin.strip().lower().rstrip("/")
        if origin == "null":
            return True
        if not origin:
            return False
        host = (self.headers.get("Host") or "").strip().lower().rstrip("/")
        if origin in ("http://" + host, "https://" + host):
            return True
        if origin in STEAM_UI_ORIGINS:
            return True
        extra = os.environ.get("FHT_QAM_ALLOWED_ORIGINS", "")
        allowed = {item.strip().lower().rstrip("/") for item in extra.split(",") if item.strip()}
        return origin in allowed

    def _cors_origin(self):
        """Echo Origin for allowed cross-origin callers (Steam UI / null / env extras).
        Same-origin requests need no CORS headers and keep responses header-free."""
        origin = self.headers.get("Origin")
        if origin is None:
            return None
        origin = origin.strip()
        if not origin:
            return None
        norm = origin.lower().rstrip("/")
        host = (self.headers.get("Host") or "").strip().lower().rstrip("/")
        if norm in ("http://" + host, "https://" + host):
            return None
        if not self._origin_allowed():
            return None
        return origin

    def _send_cors_headers(self, preflight=False):
        cors = self._cors_origin()
        if not cors:
            return
        self.send_header("Access-Control-Allow-Origin", cors)
        self.send_header("Vary", "Origin")
        if preflight:
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Max-Age", "600")

    def _guard_request(self, method):
        if not self._host_allowed():
            self._send_json(403, {"ok": False, "error": "forbidden host"})
            return False
        if not self._origin_allowed():
            self._send_json(403, {"ok": False, "error": "forbidden origin"})
            return False
        if method == "POST":
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self._send_json(415, {"ok": False, "error": "Content-Type must be application/json"})
                return False
        return True

    def do_OPTIONS(self):
        if not self._guard_request("OPTIONS"):
            return
        self.send_response(204)
        self._send_cors_headers(preflight=True)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self._guard_request("GET"):
            return
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/state":
            st = self.panel.build_state()
            self._send_json(200, {"ok": True, "state": st, "now": st["now"]})
        elif path == "/health":
            patch = self.panel.patch_info()
            self._send_json(200, {
                "ok": True, "version": self.panel.version(),
                "patchMismatch": patch["patchMismatch"],
                "patchExpected": patch["patchExpected"],
                "patchActual": patch["patchActual"],
                "patchStatus": patch["patchStatus"],
            })
        elif path == "/api/diagnostics":
            latest = self.panel.latest_diagnostics_path()
            if latest is None:
                self._send_json(404, {"ok": False, "error": "no diagnostics available"})
                return
            try:
                data = latest.read_bytes()
            except OSError as exc:
                self._send_json(500, {"ok": False, "error": "cannot read diagnostics: %s" % exc})
                return
            self.send_response(200)
            self._send_cors_headers()
            self.send_header("Content-Type", "application/gzip")
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % latest.name)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self._send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if not self._guard_request("POST"):
            return
        path = urllib.parse.urlparse(self.path).path
        if path != "/api/action":
            self._send_json(404, {"ok": False, "error": "not found"})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 65536:
                raise ValueError("bad length")
            payload = json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            self._send_json(400, {"ok": False, "error": "invalid JSON"})
            return
        out = self.panel.action(payload)
        self._send_json(200, out)


def make_server(panel: QuickPanel, port: int):
    handler = type("BoundApiHandler", (ApiHandler,), {"panel": panel})
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


# --------------------------------------------------------------------------- main
def setup_logging(log_path: Path, verbose=False):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(str(log_path), encoding="utf-8"), logging.StreamHandler(sys.stderr)],
    )


def make_stop_handler(stop_event, server_ref):
    shutdown_started = [False]

    def request_stop(signum, frame):
        stop_event.set()
        server = server_ref[0] if server_ref else None
        if server is not None and not shutdown_started[0]:
            shutdown_started[0] = True
            threading.Thread(target=server.shutdown, name="fht-qam-shutdown", daemon=True).start()
    return request_stop


def shutdown_background(panel, injector, cleanup_event, server=None):
    """Stop accepting requests, let an in-flight uninstall finish, then stop CDP."""
    try:
        if server is not None:
            server.server_close()
    finally:
        uninstall_thread = getattr(panel, "_uninstall_thread", None)
        if uninstall_thread is not None and uninstall_thread.is_alive():
            uninstall_thread.join(timeout=3.0)
            if uninstall_thread.is_alive():
                log.warning("uninstall still running during shutdown")
        try:
            if injector is not None:
                injector.join(timeout=2.5)
        finally:
            if cleanup_event is not None and not cleanup_event.is_set():
                cleanup_event.wait(timeout=0.5)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("FHT_QAM_PORT", DEFAULT_PORT)))
    ap.add_argument("--home", default=None)
    ap.add_argument("--no-injector", action="store_true")
    ap.add_argument("--inject-only", action="store_true", help="only run the CDP injector (debug)")
    ap.add_argument("--restore-only", action="store_true", help="restore UmeFrame and reset settings, then exit")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    panel = QuickPanel(home=args.home)
    panel.port = args.port
    if args.restore_only:
        result = panel.action({"action": "restore_fresh"})
        if not result.get("ok"):
            print("restore failed: %s" % (result.get("error") or "unknown error"), file=sys.stderr)
            return 1
        if result.get("warning"):
            print("warning: %s" % result["warning"])
        print("restored" if result.get("restored") else "nothing to restore")
        return 0
    setup_logging(panel.qp_cfg / "qam.log", args.verbose)
    log.info("starting UmeFrame Quick Panel daemon v%s (home=%s)", panel.version(), panel.home)

    stop_event = threading.Event()
    cleanup_event = threading.Event()
    server_ref = [None]
    panel.injector_stop_event = stop_event
    panel.injector_cleanup_event = cleanup_event
    stop_handler = make_stop_handler(stop_event, server_ref)
    for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGINT", None)):
        if sig is not None:
            try:
                signal.signal(sig, stop_handler)
            except Exception:
                pass
    ports = [int(x) for x in os.environ.get("FHT_QAM_CDP_PORTS", "8081,9222").split(",") if x.strip()]
    injector = None
    if not args.no_injector and os.environ.get("FHT_QAM_NO_INJECTOR") != "1":
        injector = Injector(
            panel.js_path, ports,
            interval=float(os.environ.get("FHT_QAM_INJECT_INTERVAL", "3")),
            stop_event=stop_event, cleanup_event=cleanup_event,
        )
        panel.injector = injector
        injector.start()
    else:
        cleanup_event.set()

    if args.inject_only:
        try:
            while not stop_event.wait(0.5):
                pass
        except KeyboardInterrupt:
            stop_event.set()
        finally:
            if injector is not None:
                injector.join(timeout=2.5)
        return 0

    panel.on_start()

    SteamVRWatcher(panel, stop_event).start()
    threading.Thread(target=panel.stream_listener, args=(stop_event,), daemon=True, name="fht-qam-stream").start()
    sched = threading.Thread(target=panel.scheduler, args=(stop_event,), daemon=True, name="fht-qam-sched")
    sched.start()

    server = make_server(panel, args.port)
    server_ref[0] = server
    try:
        if not stop_event.is_set():
            server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        shutdown_background(panel, injector, cleanup_event, server)
    return 0


if __name__ == "__main__":
    sys.exit(main())
