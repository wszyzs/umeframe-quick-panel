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
import bz2
import hashlib
import http.client
import ipaddress
import io
import json
import logging
import os
import posixpath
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

# Panel package version (may carry a prerelease suffix such as 0.7.0-beta.1).
# QP_PATCH_VERSION is the independent native-binary handshake version and
# stays 0.7.0 for the already-built/verified 0.7 patch pairs.
VERSION = "0.7.0-beta.1"
QP_PATCH_VERSION = "0.7.0"
UPDATE_REPO_DEFAULT = "wszyzs/umeframe-quick-panel"
DEFAULT_PORT = 17872
# Supported UmeFrame versions/variants. Base 1.2.0, with an optional suffix:
#   zymooll   https://github.com/zymooll/UmeFrame   (original author, native CDSP HMX NPU)
#                                                   -> 1.2.0, 1.2.0+cdsp_hmx.182f3b4, ...
#   minty     https://github.com/Minty245/UmeFrame  (official release v1.2.0, CPU)
#   retired   wszyzs/UmeFrame-NPU-Temp (deleted)    -> detected as unknown variant, degraded
COMPATIBLE_VERSION_PATTERN = r"^\s*v?1\.2\.0(?:[-+][0-9A-Za-z][0-9A-Za-z._\-+]*)?\s*$"
COMPATIBLE_VERSION_RE = re.compile(COMPATIBLE_VERSION_PATTERN)
COMPATIBLE_VERSIONS = {"1.2.0"}
DEFAULT_COOLDOWN_MS = 5000

# UmeFrame-owned files that this plugin may change (relative to $HOME).
LEGACY_TRACKED_FILES = [
    ".config/frame-hand-tracking/handtracking.conf",
    ".config/frame-hand-tracking/driver.txt",
    ".config/frame-hand-tracking/fast_hands",
    ".local/share/frame-hand-tracking/bin/fht_settings",
    ".local/share/frame-hand-tracking/share/fht_settings/settings.rml",
    ".local/share/frame-hand-tracking/share/fht_settings/fonts/simhei.ttf",
]
# UmeFrame binaries replaced only when a verified binary patch is applied via
# 「应用修改并备份」 (0.7+). They join the backup/restore/uninstall tracked list
# so restore naturally reverts the driver + tracker pair.
BINARY_FILES = [
    ".local/share/frame-hand-tracking/bin/fht-trackerd",
    ".local/share/frame-hand-tracking/driver/fht/bin/linuxarm64/driver_fht.so",
]
TRACKED_FILES = LEGACY_TRACKED_FILES + BINARY_FILES
MANIFEST_VERSION = 2
LANG_FILES = [
    ".local/share/frame-hand-tracking/bin/fht_settings",
    ".local/share/frame-hand-tracking/share/fht_settings/settings.rml",
    ".local/share/frame-hand-tracking/share/fht_settings/fonts/simhei.ttf",
]
CONF_FILES = [rel for rel in TRACKED_FILES if rel not in LANG_FILES]
RESTORE_UPGRADE_WARNING = "UmeFrame was updated; language/settings files were not rolled back"
RESTORE_BINARY_UPGRADE_WARNING = "UmeFrame binaries were updated; patched binaries were not rolled back"
RESTORE_UPGRADE_AND_BINARY_WARNING = "UmeFrame was updated; language/settings files and patched binaries were not rolled back"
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
OPERATION_BUSY_ERROR = "Another patch/update/uninstall operation is in progress"
# Actions that mutate installed files / backup state and must serialise with
# patch download, self-update install and uninstall through `_ops_lock`.
OPS_LOCKED_ACTIONS = frozenset({"backup_apply", "restore", "restore_fresh", "restore_residual"})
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

# Differential patch consumer (0.7+). The index lists bsdiff deltas anchored to
# pristine binary hashes; builtin entries ship in the panel package under
# <install_dir>/patch/prebuilt/, remote entries live on the dedicated "patches"
# GitHub Release (tag `patches`). Download only stages verified patched files in
# the panel's own directory; UmeFrame files change only on backup_apply.
PATCH_SCHEMA = 1
PATCH_MANIFEST_SCHEMA = 1
PATCH_STAGE_DIRNAME = "patch-stage"
PATCH_PREBUILT_REL = "patch/prebuilt"
PATCH_BINARY_NAMES = ("fht-trackerd", "driver_fht.so")
PATCH_REMOTE_INDEX_FILE = "patch-index-remote.json"
PATCH_REMOTE_MAX_AGE_MS = 6 * 3600 * 1000
PATCH_REMOTE_RETRY_SECONDS = 600.0
PATCH_DOWNLOAD_STEPS = 4
PATCH_INDEX_URL_DEFAULT = "https://github.com/wszyzs/umeframe-quick-panel/releases/download/patches/patch-index.json"
PATCH_NO_ENTRY_ERROR = "no matching patch entry for the installed UmeFrame binaries"
BSDIFF_MAGIC = b"BSDIFF40"
# Hard allocation/transfer caps for the differential-patch consumer and the
# self-update fetcher (defense against a hostile index, redirect or diff).
PATCH_INDEX_MAX_BYTES = 1024 * 1024
PATCH_INDEX_MAX_ENTRIES = 128
PATCH_DIFF_MAX_BYTES = 2 * 1024 * 1024
PATCH_BINARY_MAX_BYTES = 64 * 1024 * 1024
BSPATCH_MAX_OUTPUT = 64 * 1024 * 1024
BSPATCH_MAX_CTRL_BYTES = 8 * 1024 * 1024
HTTP_JSON_MAX_BYTES = 2 * 1024 * 1024
UPDATE_ARCHIVE_MAX_BYTES = 64 * 1024 * 1024
# Exact allowlist: an index entry (builtin or remote) may only ever target
# these two paths inside the detected UmeFrame root.
PATCH_INSTALL_PATHS = {
    "fht-trackerd": "bin/fht-trackerd",
    "driver_fht.so": "driver/fht/bin/linuxarm64/driver_fht.so",
}
PATCH_LEGACY_HINT_SHA256 = {
    # 0.6.7-era (pre-0.7.0 handshake) patched binaries. Live files matching
    # these were patched by an older panel and have no pristine backup.
    "7918856862a234e19a8afea7e4d0d52cadac326a3a84ddef7d03fb8e595d4ece": "minty",
    "b63d149ac09bc9bb8642ca733336151ad79d1b2d8f386540ccea096e1b80c481": "npz",
    "df411a561c0f542e677cf17efba0f1ac1a3bff84aaef9d74ca5ce967adf389d1": "minty/npz",
}
# Upstream variant identity. zymooll/UmeFrame is the original author's repo
# (native CDSP HMX NPU support); wszyzs/UmeFrame-NPU-Temp is deleted/retired.
VARIANT_ZYMooLL = "zymooll"
VARIANT_MINTY = "minty"
VARIANT_UNKNOWN = "unknown"
ACTIVE_VARIANTS = (VARIANT_ZYMooLL, VARIANT_MINTY)
VARIANT_UPSTREAM = {
    VARIANT_ZYMooLL: "zymooll/UmeFrame",
    VARIANT_MINTY: "Minty245/UmeFrame",
}
RETIRED_VARIANT_ALIASES = frozenset({"npz", "npu-temp", "umeframe-npu-temp"})
RETIRED_UPSTREAMS = frozenset({"wszyzs/umeframe-npu-temp"})
ZYMooLL_VERSION_PREFIX = "1.2.0+cdsp_hmx."

log = logging.getLogger("fht-qam")


# --------------------------------------------------------------------------- helpers
def _bsdiff_offt(buf, pos) -> int:
    """Decode a bsdiff 8-byte off_t (sign-magnitude, high bit of byte 7 = sign)."""
    if pos + 8 > len(buf):
        raise ValueError("truncated bsdiff header")
    raw = buf[pos:pos + 8]
    value = int.from_bytes(raw[:7], "little") | ((raw[7] & 0x7F) << 56)
    if raw[7] & 0x80:
        value = -value
    return value


def _bz2_decompress_bounded(data: bytes, limit: int, label: str) -> bytes:
    """Decompress bzip2 data while bounding the decompressed output to `limit` bytes."""
    if limit < 0:
        raise ValueError("negative decompression limit")
    out = bytearray()
    dec = bz2.BZ2Decompressor()
    pos = 0
    total = len(data)
    while True:
        if dec.eof:
            if pos >= total:
                break
            dec = bz2.BZ2Decompressor()  # concatenated stream
        if dec.needs_input:
            if pos >= total:
                raise ValueError("truncated bzip2 stream in %s block" % label)
            chunk = data[pos:pos + 65536]
            pos += len(chunk)
        else:
            chunk = b""
        room = limit + 1 - len(out)
        part = dec.decompress(chunk, max_length=room)
        out += part
        if len(out) > limit:
            raise ValueError("%s block exceeds %d byte decompressed limit" % (label, limit))
    return bytes(out)


def bspatch(old: bytes, patch: bytes, expected_size=None, max_size: int = BSPATCH_MAX_OUTPUT) -> bytes:
    """Apply a BSDIFF40 delta (bsdiff / bsdiff4 output) using only the stdlib (bz2).

    Layout: 8-byte magic + three 8-byte off_t values (control len, diff len,
    new size), then three bzip2 streams: control triples (add, copy, seek),
    diff bytes (added modulo 256 to old) and extra bytes (copied verbatim).

    The output size is capped (`max_size`, 64 MB default) before any allocation,
    and when `expected_size` is given the header must match it exactly.
    """
    if not isinstance(old, (bytes, bytearray, memoryview)):
        raise TypeError("old data must be bytes")
    if not isinstance(patch, (bytes, bytearray, memoryview)):
        raise TypeError("patch data must be bytes")
    old = bytes(old)
    patch = bytes(patch)
    if not isinstance(max_size, int) or isinstance(max_size, bool) or max_size <= 0:
        raise ValueError("invalid bsdiff output cap")
    if len(old) > max_size:
        raise ValueError("bsdiff input exceeds %d byte limit" % max_size)
    if len(patch) < 32 or patch[:8] != BSDIFF_MAGIC:
        raise ValueError("not a BSDIFF40 patch")
    ctrl_len = _bsdiff_offt(patch, 8)
    diff_len = _bsdiff_offt(patch, 16)
    new_size = _bsdiff_offt(patch, 24)
    if ctrl_len < 0 or diff_len < 0 or new_size < 0:
        raise ValueError("negative bsdiff header length")
    if new_size > max_size:
        raise ValueError("bsdiff output size %d exceeds %d byte limit" % (new_size, max_size))
    if expected_size is not None:
        if not isinstance(expected_size, int) or isinstance(expected_size, bool) or expected_size < 0:
            raise ValueError("invalid expected bsdiff output size")
        if expected_size > max_size:
            raise ValueError("expected bsdiff output size %d exceeds %d byte limit" % (expected_size, max_size))
        if new_size != expected_size:
            raise ValueError("bsdiff header size %d does not match expected size %d" % (new_size, expected_size))
    ctrl_end = 32 + ctrl_len
    diff_end = ctrl_end + diff_len
    if diff_end > len(patch):
        raise ValueError("truncated bsdiff payload")
    ctrl_limit = min(BSPATCH_MAX_CTRL_BYTES, max(64 * 1024, new_size))
    try:
        ctrl = _bz2_decompress_bounded(patch[32:ctrl_end], ctrl_limit, "control")
        diff = _bz2_decompress_bounded(patch[ctrl_end:diff_end], new_size, "diff")
        extra = _bz2_decompress_bounded(patch[diff_end:], new_size, "extra")
    except (OSError, EOFError, ValueError) as exc:
        raise ValueError("corrupt bsdiff block: %s" % exc)
    old_size = len(old)
    new = bytearray(new_size)
    oldpos = newpos = ctrlpos = 0
    diffpos = extrapos = 0
    while newpos < new_size:
        if ctrlpos + 24 > len(ctrl):
            raise ValueError("truncated bsdiff control block")
        add_len = _bsdiff_offt(ctrl, ctrlpos)
        copy_len = _bsdiff_offt(ctrl, ctrlpos + 8)
        seek_len = _bsdiff_offt(ctrl, ctrlpos + 16)
        ctrlpos += 24
        if add_len < 0 or copy_len < 0 or newpos + add_len + copy_len > new_size:
            raise ValueError("corrupt bsdiff control triple")
        if diffpos + add_len > len(diff) or extrapos + copy_len > len(extra):
            raise ValueError("corrupt bsdiff payload length")
        if add_len:
            if oldpos < 0 or oldpos + add_len > old_size:
                raise ValueError("bsdiff add block out of range")
            seg = diff[diffpos:diffpos + add_len]
            if any(seg):
                for i, delta in enumerate(seg):
                    new[newpos + i] = (old[oldpos + i] + delta) & 0xFF
            else:
                new[newpos:newpos + add_len] = old[oldpos:oldpos + add_len]
            diffpos += add_len
            oldpos += add_len
            newpos += add_len
        if copy_len:
            new[newpos:newpos + copy_len] = extra[extrapos:extrapos + copy_len]
            extrapos += copy_len
            newpos += copy_len
        oldpos += seek_len
    return bytes(new)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------- network safety
def _host_is_local_or_private(host) -> bool:
    """True for loopback/private/link-local/unspecified/multicast/reserved hosts."""
    text = str(host or "").strip().strip("[]").rstrip(".").lower()
    if not text:
        return True
    if text == "localhost" or text.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    return bool(
        ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified
        or ip.is_multicast or ip.is_reserved
    )


def _validate_http_url(url, allow_private: bool = False) -> str:
    """Only http(s) URLs to hosts outside loopback/private/link-local ranges are fetched."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("empty URL")
    text = url.strip()
    parts = urllib.parse.urlsplit(text)
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError("unsupported URL scheme: %s" % (parts.scheme or "<none>"))
    host = parts.hostname
    if not host:
        raise ValueError("URL has no host")
    if not allow_private and _host_is_local_or_private(host):
        raise ValueError("refusing to fetch loopback/private/link-local host: %s" % host)
    return text


class _GuardedHTTPConnection(http.client.HTTPConnection):
    allow_private = False

    def connect(self):
        super().connect()
        self._check_peer()

    def _check_peer(self):
        if self.allow_private:
            return
        try:
            peer = self.sock.getpeername()[0]
        except (OSError, AttributeError, IndexError, TypeError):
            return
        if _host_is_local_or_private(peer):
            try:
                self.close()
            except Exception:  # noqa: BLE001
                pass
            raise OSError("refusing connection to loopback/private/link-local address %s" % peer)


class _GuardedHTTPSConnection(http.client.HTTPSConnection):
    allow_private = False
    _check_peer = _GuardedHTTPConnection._check_peer

    def connect(self):
        super().connect()
        self._check_peer()


class _GuardedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, allow_private=False):
        super().__init__()
        self._allow_private = bool(allow_private)

    def http_open(self, req):
        conn_cls = _GuardedHTTPConnection
        if self._allow_private:
            class _Conn(_GuardedHTTPConnection):
                allow_private = True
            conn_cls = _Conn
        return self.do_open(conn_cls, req)


class _GuardedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, allow_private=False):
        super().__init__()
        self._allow_private = bool(allow_private)

    def https_open(self, req):
        conn_cls = _GuardedHTTPSConnection
        if self._allow_private:
            class _Conn(_GuardedHTTPSConnection):
                allow_private = True
            conn_cls = _Conn
        return self.do_open(conn_cls, req, context=self._context)


class _GuardedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow_private=False):
        super().__init__()
        self._allow_private = bool(allow_private)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_http_url(newurl, allow_private=self._allow_private)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_http(req, timeout=15, allow_private=False):
    """Open a Request with scheme + private-host + redirect guards."""
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    _validate_http_url(url, allow_private=allow_private)
    opener = urllib.request.build_opener(
        _GuardedHTTPHandler(allow_private),
        _GuardedHTTPSHandler(allow_private),
        _GuardedRedirectHandler(allow_private),
    )
    return opener.open(req, timeout=timeout)


def _content_length(resp):
    headers = getattr(resp, "headers", None)
    if headers is None:
        return None
    raw = headers.get("Content-Length")
    if raw is None:
        return None
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def _read_bounded(resp, max_bytes: int, label: str = "response") -> bytes:
    """Read a response body while enforcing an upper byte bound."""
    length = _content_length(resp)
    if length is not None and length > max_bytes:
        raise ValueError("%s exceeds %d byte limit (Content-Length %d)" % (label, max_bytes, length))
    chunks = []
    got = 0
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        got += len(chunk)
        if got > max_bytes:
            raise ValueError("%s exceeds %d byte limit" % (label, max_bytes))
        chunks.append(chunk)
    return b"".join(chunks)


def _norm_posix_rel_path(value):
    """Return a strictly canonical POSIX relative path, or None when unsafe."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or "\x00" in text or "\\" in text or text.startswith("/") or text.endswith("/"):
        return None
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    norm = posixpath.normpath(text)
    if norm != text or norm in (".", "..") or norm.startswith("../"):
        return None
    return norm


def _optional_size(value):
    """Return a non-negative int size, None when absent, or raise ValueError when bogus."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("invalid size")
    return value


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


def _version_core(value):
    """Return the X.Y.Z core of a version/tag ('v0.7.0-beta.1' -> '0.7.0'), or None."""
    parsed = parse_version(value)
    if not parsed:
        return None
    core, _pre = parsed
    return "%d.%d.%d" % core


def _package_version_matches(pkg_ver: str, expected) -> bool:
    """A package VERSION matches the expected version or its base when expected carries a prerelease tag."""
    if not isinstance(pkg_ver, str) or not isinstance(expected, str):
        return False
    pkg = pkg_ver.strip().lstrip("vV")
    exp = expected.strip().lstrip("vV")
    if pkg == exp:
        return True
    parsed = parse_version(exp)
    if parsed and parsed[1] is not None:
        core = "%d.%d.%d" % parsed[0]
        return pkg == core
    return False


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
        "patchAppliedEntry": None,
        "patchAppliedFiles": None,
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
        self._binary_sha_cache = {}
        self._builtin_index_cache = (None, None)
        self._patch_remote_index = None
        self._patch_remote_loaded = False
        self._patch_remote_status = None
        self._patch_remote_attempt = 0.0
        self._patch_remote_refreshing = False
        self._stage_cache = {}
        self._patch_lock = threading.Lock()
        self._patch_thread = None
        self._patch_active = False
        self._patch_cancel = threading.Event()
        # Single operation lock serialising patch download/apply, restore,
        # self-update install and uninstall.
        self._ops_lock = threading.Lock()
        self._patch_progress = None
        self._patch_error = None
        self._lang_hashes = {}
        self._update_lock = threading.Lock()
        self._update_phase = None
        self._rollback_replay = False
        self._variant_cache = None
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
                elif k == "patchAppliedFiles":
                    st[k] = v if isinstance(v, dict) else None
                elif k == "findBoost":
                    st[k] = bool(v)
                elif k == "patchAppliedEntry":
                    st[k] = v if isinstance(v, str) else None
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

    def _http_json(self, url: str, max_bytes: int = HTTP_JSON_MAX_BYTES, allow_private: bool = False):
        req = urllib.request.Request(url, headers={
            "User-Agent": "umeframe-quick-panel/" + self.version(),
            "Accept": "application/vnd.github+json",
        })
        with _open_http(req, timeout=15, allow_private=allow_private) as r:
            data = _read_bounded(r, max_bytes, "JSON response")
        return json.loads(data.decode("utf-8"))

    def _http_get(self, url: str, dest: Path, max_bytes: int = UPDATE_ARCHIVE_MAX_BYTES, allow_private: bool = False):
        req = urllib.request.Request(url, headers={
            "User-Agent": "umeframe-quick-panel/" + self.version(),
            "Accept": "application/octet-stream",
        })
        with _open_http(req, timeout=120, allow_private=allow_private) as r, open(dest, "wb") as f:
            length = _content_length(r)
            if length is not None and length > max_bytes:
                raise ValueError("download exceeds %d byte limit (Content-Length %d)" % (max_bytes, length))
            got = 0
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                got += len(chunk)
                if got > max_bytes:
                    raise ValueError("download exceeds %d byte limit" % max_bytes)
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

    def _detect_ume_version_file(self):
        env = os.environ.get("FHT_QAM_UME_VERSION")
        if env:
            return env.strip()
        for p in (
            self.ume_share / "VERSION",
            self.ume_share / "share" / "frame-hand-tracking" / "VERSION",
            self.ume_share / "bin" / "UME_VERSION",
            self.ume_share / "src" / "VERSION",
            self.ume_cfg / "ume_version",
            self.home / "UmeFrame" / "VERSION",
            self.home / "UmeFrame-latest-NPU-ready" / "VERSION",
            self.home / "UmeFrame-NPU-Temp" / "VERSION",
        ):
            try:
                m = re.search(r"v?\d+\.\d+\.\d+(?:[-+][0-9A-Za-z][0-9A-Za-z._\-+]*)?", p.read_text(encoding="utf-8", errors="replace"))
                if m:
                    return m.group(0)
            except Exception:
                continue
        return None

    def detect_ume_version(self) -> str:
        found = self._detect_ume_version_file()
        if found:
            return found
        # zymooll/UmeFrame ships no VERSION file: derive display metadata from
        # the source checkout's git HEAD when present (pristine sha256 stays the
        # authoritative gate for patch selection).
        if self.detect_ume_variant() == VARIANT_ZYMooLL:
            for src in self._ume_source_candidates():
                sha = self._git_head_short(src)
                if sha:
                    return ZYMooLL_VERSION_PREFIX + sha
        return "unknown"

    def _ume_source_candidates(self):
        """Likely UmeFrame source checkout locations (git remote / README signals)."""
        cands = [
            self.home / "UmeFrame",
            self.home / "UmeFrame" / "source",
            self.home / "UmeFrame-latest-NPU-ready",
            self.home / "UmeFrame-latest-NPU-ready" / "source",
            self.home / "UmeFrame-NPU-Temp",
            self.home / "UmeFrame-NPU-Temp" / "source",
            self.home / "source" / "UmeFrame",
            self.ume_share / "source",
            self.ume_share / "src",
            self.ume_share.parent / "source",
            self.ume_share.parent / "src",
        ]
        out = []
        seen = set()
        for c in cands:
            try:
                key = str(c)
            except Exception:  # noqa: BLE001
                continue
            if key in seen:
                continue
            seen.add(key)
            try:
                if c.is_dir():
                    out.append(c)
            except OSError:
                continue
        return out

    @staticmethod
    def _git_head_short(directory: Path):
        """Return the 7-char git HEAD commit for a checkout, or None."""
        git_dir = directory / ".git"
        try:
            if git_dir.is_file():
                text = git_dir.read_text(encoding="utf-8", errors="replace").strip()
                m = re.match(r"gitdir:\s*(.+)", text)
                if not m:
                    return None
                git_dir = (directory / m.group(1).strip()).resolve()
            head = (git_dir / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
            if re.fullmatch(r"[0-9a-fA-F]{7,40}", head):
                return head[:7].lower()
            m = re.match(r"ref:\s*(\S+)", head)
            if not m:
                return None
            ref = m.group(1)
            ref_path = git_dir / ref
            sha = None
            try:
                sha = ref_path.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                packed = git_dir / "packed-refs"
                try:
                    for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
                        line = line.strip()
                        if not line or line.startswith(("#", "^")):
                            continue
                        parts = line.split()
                        if len(parts) == 2 and parts[1] == ref:
                            sha = parts[0]
                            break
                except OSError:
                    sha = None
            if isinstance(sha, str) and re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
                return sha[:7].lower()
        except Exception:  # noqa: BLE001
            return None
        return None

    @staticmethod
    def _normalize_variant(variant=None, upstream=None):
        """Map index metadata / git remote / README markers to a canonical variant id.

        Returns 'zymooll', 'minty', 'npz' (retired) or None (unknown).
        """
        v = str(variant or "").strip().lower()
        up = str(upstream or "").strip().lower().rstrip("/")
        for prefix in ("https://github.com/", "http://github.com/", "ssh://git@github.com/",
                       "git@github.com:", "github.com/"):
            if up.startswith(prefix):
                up = up[len(prefix):]
                break
        if up.endswith(".git"):
            up = up[:-4]
        up = up.strip("/")
        if v == VARIANT_ZYMooLL or up == "zymooll/umeframe":
            return VARIANT_ZYMooLL
        if v in (VARIANT_MINTY, "minty245") or up == "minty245/umeframe":
            return VARIANT_MINTY
        if v in RETIRED_VARIANT_ALIASES or up in RETIRED_UPSTREAMS:
            return "npz"
        return None

    @staticmethod
    def _variant_from_source_dir(directory: Path):
        """Detect variant from a source checkout (git remote, README markers, dir name)."""
        # 1) git remote URL is the strongest source signal.
        try:
            cfg = directory / ".git" / "config"
            if cfg.is_file():
                text = cfg.read_text(encoding="utf-8", errors="replace")
                for m in re.finditer(r"url\s*=\s*(\S+)", text):
                    got = QuickPanel._normalize_variant(upstream=m.group(1))
                    if got is not None:
                        return got
        except Exception:  # noqa: BLE001
            pass
        # 2) README markers (zymooll native NPU branch vs retired NPU-Temp vs Minty).
        try:
            readme = directory / "README.md"
            if readme.is_file():
                with open(readme, "rb") as fh:
                    head = fh.read(65536).decode("utf-8", errors="replace")
                if "UmeFrame-NPU-Temp" in head or "临时构建" in head:
                    return "npz"
                low = head.lower()
                if ("cdsp" in low and ("hmx" in low or "hexagon" in low or "npu" in low)) or "cdsp_hmx" in low:
                    return VARIANT_ZYMooLL
                if "minty245/umeframe" in low:
                    return VARIANT_MINTY
        except Exception:  # noqa: BLE001
            pass
        # 3) checkout directory name (zip extractions / manual clones).
        name = directory.name.lower()
        if "npu-temp" in name:
            return "npz"
        if "zymooll" in name:
            return VARIANT_ZYMooLL
        if "minty" in name:
            return VARIANT_MINTY
        return None

    def detect_ume_variant(self, entry=None):
        """Return the installed UmeFrame variant id: 'zymooll', 'minty' or 'unknown'.

        Old wszyzs/UmeFrame-NPU-Temp installs are retired and degrade to
        'unknown'. Binary-hash matching wins over source markers; version and
        variant strings are display metadata only.
        """
        try:
            if isinstance(entry, dict):
                got = self._normalize_variant(entry.get("variant"), entry.get("upstream"))
                if got in ACTIVE_VARIANTS:
                    return got
            staged = self._valid_staged_patch()
            if staged is not None:
                got = self._normalize_variant((staged.get("entry") or {}).get("variant"),
                                              (staged.get("entry") or {}).get("upstream"))
                if got in ACTIVE_VARIANTS:
                    return got
            sel = self._select_patch_entry()
            if sel is not None:
                got = self._normalize_variant(sel["entry"].get("variant"), sel["entry"].get("upstream"))
                if got in ACTIVE_VARIANTS:
                    return got
            applied_id = self.state().get("patchAppliedEntry")
            if isinstance(applied_id, str) and applied_id:
                for _source, index in self._patch_index_sources():
                    for item in index.get("entries", []):
                        if item.get("id") == applied_id:
                            got = self._normalize_variant(item.get("variant"), item.get("upstream"))
                            if got in ACTIVE_VARIANTS:
                                return got
            for src in self._ume_source_candidates():
                got = self._variant_from_source_dir(src)
                if got in ACTIVE_VARIANTS:
                    return got
        except Exception as exc:  # noqa: BLE001
            log.debug("variant detection failed: %s", exc)
        return VARIANT_UNKNOWN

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
                "patchStatus": "unpatched", "patchLegacy": False,
            }
        if driver == expected and tracker == expected:
            return {
                "patchMismatch": False, "patchExpected": expected, "patchActual": expected,
                "patchStatus": "ok", "patchLegacy": False,
            }
        if driver is not None and tracker is not None and driver == tracker:
            actual = driver
        elif driver is not None and tracker is not None:
            actual = "mixed"
        else:
            actual = driver if driver is not None else tracker
        legacy = self._legacy_patch_detected()
        return {
            "patchMismatch": True, "patchExpected": expected, "patchActual": actual or "unknown",
            "patchStatus": "legacy" if legacy else "mismatch", "patchLegacy": legacy,
        }

    def _installed_binary_paths(self):
        paths = []
        env_driver = os.environ.get("FHT_QAM_DRIVER_PATH")
        if env_driver:
            paths.append(Path(env_driver))
        try:
            paths.extend(sorted((self.ume_share / "driver").glob("**/driver_fht.so")))
        except Exception:  # noqa: BLE001
            pass
        env_tracker = os.environ.get("FHT_QAM_TRACKER_PATH")
        paths.append(Path(env_tracker) if env_tracker else self.ume_share / "bin" / "fht-trackerd")
        return paths

    def _legacy_patch_detected(self) -> bool:
        """True when live binaries match a known 0.6.7-era patched hash (no pristine backup)."""
        for p in self._installed_binary_paths():
            digest = self._patch_sha_cached(p)
            if digest and digest in PATCH_LEGACY_HINT_SHA256:
                return True
        return False

    # ---------------- differential patch consumer (0.7+)
    def patch_prebuilt_dir(self) -> Path:
        env = (os.environ.get("FHT_QAM_PATCH_PREBUILT_DIR") or "").strip()
        if env:
            return Path(env).expanduser()
        return self.install_dir / PATCH_PREBUILT_REL

    def patch_stage_dir(self) -> Path:
        env = (os.environ.get("FHT_QAM_PATCH_STAGE_DIR") or "").strip()
        if env:
            return Path(env).expanduser()
        return self.install_dir / PATCH_STAGE_DIRNAME

    def patch_index_url(self) -> str:
        """Remote patch index URL. FHT_QAM_PATCH_INDEX_URL overrides; empty disables."""
        env = os.environ.get("FHT_QAM_PATCH_INDEX_URL")
        if env is not None:
            return env.strip()
        repo = self.update_repo()
        if repo == UPDATE_REPO_DEFAULT:
            return PATCH_INDEX_URL_DEFAULT
        return "https://github.com/%s/releases/download/patches/patch-index.json" % repo

    def _patch_sha_cached(self, path):
        try:
            path = Path(path)
            stamp = self._file_stamp(path)
        except OSError:
            return None
        cached = self._binary_sha_cache.get(path)
        if cached and cached[0] == stamp:
            return cached[1]
        try:
            digest = sha256_file(path)
        except OSError:
            return None
        self._binary_sha_cache[path] = (stamp, digest)
        return digest

    @staticmethod
    def _valid_patch_sha(value) -> bool:
        return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value.strip().lower()) is not None

    @classmethod
    def _validate_patch_index(cls, raw):
        """Return a normalized index dict or None. Unknown/malformed entries are dropped."""
        if not isinstance(raw, dict) or raw.get("schema") != PATCH_SCHEMA:
            return None
        entries = raw.get("entries")
        if not isinstance(entries, list):
            return None
        if len(entries) > PATCH_INDEX_MAX_ENTRIES:
            return None
        clean = []
        seen_ids = set()
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            entry_id = entry.get("id")
            files = entry.get("files")
            if not isinstance(entry_id, str) or not entry_id or not isinstance(files, dict):
                continue
            if entry_id in seen_ids:
                continue
            # Variant gate: zymooll (original author, native CDSP HMX) and minty
            # stay active; the deleted npz fork and unknown variants are dropped.
            variant = cls._normalize_variant(entry.get("variant"), entry.get("upstream"))
            if variant not in ACTIVE_VARIANTS:
                continue
            ok = True
            norm_files = {}
            for name in PATCH_BINARY_NAMES:
                f = files.get(name)
                if not isinstance(f, dict):
                    ok = False
                    break
                install_path = f.get("install_path")
                norm_path = _norm_posix_rel_path(install_path)
                if norm_path is None or norm_path != PATCH_INSTALL_PATHS[name]:
                    # Remote/builtin indexes may only ever target the pinned paths.
                    ok = False
                    break
                pristine = f.get("pristine")
                patched = f.get("patched")
                diff = f.get("diff")
                if not (isinstance(pristine, dict) and isinstance(patched, dict) and isinstance(diff, dict)):
                    ok = False
                    break
                if not (cls._valid_patch_sha(pristine.get("sha256")) and cls._valid_patch_sha(patched.get("sha256")) and cls._valid_patch_sha(diff.get("sha256"))):
                    ok = False
                    break
                try:
                    pristine_size = _optional_size(pristine.get("size"))
                    patched_size = _optional_size(patched.get("size"))
                    diff_size = _optional_size(diff.get("size"))
                    diff_gzip_size = _optional_size(diff.get("gzip_size"))
                except ValueError:
                    ok = False
                    break
                if pristine_size is not None and pristine_size > PATCH_BINARY_MAX_BYTES:
                    ok = False
                    break
                if patched_size is not None and patched_size > BSPATCH_MAX_OUTPUT:
                    ok = False
                    break
                if diff_size is not None and diff_size > PATCH_DIFF_MAX_BYTES:
                    ok = False
                    break
                if diff_gzip_size is not None and diff_gzip_size > PATCH_DIFF_MAX_BYTES:
                    ok = False
                    break
                diff_file = diff.get("file")
                diff_url = diff.get("url")
                if diff_file is not None and diff_file != "":
                    diff_file = _norm_posix_rel_path(diff_file)
                    if diff_file is None:
                        ok = False
                        break
                else:
                    diff_file = None
                if diff_url is not None and diff_url != "":
                    if not isinstance(diff_url, str):
                        ok = False
                        break
                    try:
                        diff_url = _validate_http_url(diff_url)
                    except ValueError:
                        ok = False
                        break
                else:
                    diff_url = None
                norm_files[name] = {
                    "install_path": norm_path,
                    "pristine": {"sha256": pristine["sha256"].strip().lower(), "size": pristine_size},
                    "patched": {"sha256": patched["sha256"].strip().lower(), "size": patched_size},
                    "diff": {
                        "file": diff_file,
                        "url": diff_url,
                        "sha256": diff["sha256"].strip().lower(),
                        "size": diff_size,
                        "gzip_size": diff_gzip_size,
                    },
                }
            if not ok:
                continue
            if len({f["install_path"] for f in norm_files.values()}) != len(PATCH_BINARY_NAMES):
                continue
            clean_entry = dict(entry)
            clean_entry["variant"] = variant
            upstream = entry.get("upstream")
            clean_entry["upstream"] = upstream.strip() if isinstance(upstream, str) and upstream.strip() else VARIANT_UPSTREAM[variant]
            clean_entry["files"] = norm_files
            clean.append(clean_entry)
            seen_ids.add(entry_id)
        out = {"schema": PATCH_SCHEMA, "flavor": raw.get("flavor"), "entries": clean}
        if isinstance(raw.get("generated"), str):
            out["generated"] = raw["generated"]
        return out

    def _load_builtin_index(self):
        path = self.patch_prebuilt_dir() / "patch-index.json"
        try:
            stamp = self._file_stamp(path)
        except OSError:
            return None
        cached = self._builtin_index_cache
        if cached[0] == stamp:
            return cached[1]
        idx = None
        try:
            if stamp[2] > PATCH_INDEX_MAX_BYTES:
                raise ValueError("builtin patch index exceeds %d byte limit" % PATCH_INDEX_MAX_BYTES)
            idx = self._validate_patch_index(json.loads(path.read_text(encoding="utf-8")))
        except Exception as exc:  # noqa: BLE001
            log.warning("builtin patch index unreadable: %s", exc)
        self._builtin_index_cache = (stamp, idx)
        return idx

    def _remote_index_cache_file(self) -> Path:
        return self.qp_cfg / PATCH_REMOTE_INDEX_FILE

    def _load_remote_index(self):
        if not self._patch_remote_loaded:
            self._patch_remote_loaded = True
            try:
                cache_file = self._remote_index_cache_file()
                if cache_file.stat().st_size > PATCH_INDEX_MAX_BYTES:
                    raise ValueError("remote patch index cache exceeds %d byte limit" % PATCH_INDEX_MAX_BYTES)
                raw = json.loads(cache_file.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                raw = None
            if isinstance(raw, dict):
                self._patch_remote_index = self._validate_patch_index(raw.get("index"))
                status = raw.get("status")
                if isinstance(status, dict) and self._patch_remote_status is None:
                    self._patch_remote_status = status
        return self._patch_remote_index

    def _remote_cache_entry(self):
        self._load_remote_index()
        return self._patch_remote_status

    def _save_remote_index(self, index, url, now_ms):
        doc = {
            "schema": 1,
            "fetchedAt": now_ms,
            "url": url,
            "status": {"checkedAt": now_ms, "ok": True, "error": None, "url": url, "entries": len(index["entries"])},
            "index": index,
        }
        self._patch_remote_index = index
        self._patch_remote_loaded = True
        try:
            atomic_write_text(self._remote_index_cache_file(), json.dumps(doc, ensure_ascii=False, indent=2), 0o600)
        except Exception as exc:  # noqa: BLE001
            log.warning("patch index cache write failed: %s", exc)

    def _refresh_remote_index(self):
        """Fetch the remote patch index. Network/format failures degrade gracefully."""
        url = self.patch_index_url()
        now = int(time.time() * 1000)
        self._patch_remote_attempt = time.monotonic()
        if not url:
            status = {"checkedAt": now, "ok": None, "error": None, "url": None, "disabled": True}
            self._patch_remote_status = status
            return status
        try:
            raw = self._http_json(url, max_bytes=PATCH_INDEX_MAX_BYTES)
            index = self._validate_patch_index(raw)
            if index is None:
                raise ValueError("invalid patch index schema")
            self._save_remote_index(index, url, now)
            status = {"checkedAt": now, "ok": True, "error": None, "url": url, "entries": len(index["entries"])}
        except Exception as exc:  # noqa: BLE001
            status = {"checkedAt": now, "ok": False, "error": "%s: %s" % (type(exc).__name__, exc), "url": url}
            log.info("patch index refresh failed: %s", status["error"])
        self._patch_remote_status = status
        return status

    def _maybe_autocheck_remote(self, lock=False):
        """Background remote index lookup when no builtin entry matches (at most every 10 min)."""
        if lock or self._patch_remote_refreshing or self._patch_active:
            return
        if not self.patch_index_url():
            return
        now_mono = time.monotonic()
        if self._patch_remote_attempt and (now_mono - self._patch_remote_attempt) < PATCH_REMOTE_RETRY_SECONDS:
            return
        self._patch_remote_attempt = now_mono
        self._patch_remote_refreshing = True

        def worker():
            try:
                self._refresh_remote_index()
            finally:
                self._patch_remote_refreshing = False

        try:
            threading.Thread(target=worker, daemon=True, name="fht-qam-patch-index").start()
        except Exception as exc:  # noqa: BLE001
            self._patch_remote_refreshing = False
            log.debug("patch index auto-check not started: %s", exc)

    def _patch_index_sources(self):
        sources = []
        builtin = self._load_builtin_index()
        if builtin is not None:
            sources.append(("builtin", builtin))
        remote = self._load_remote_index()
        if remote is not None:
            sources.append(("remote", remote))
        return sources

    @staticmethod
    def _norm_ume_version(value) -> str:
        text = str(value or "").strip().lower()
        if text.startswith("v"):
            text = text[1:]
        return text

    def _patch_binaries_present(self) -> bool:
        for rel in BINARY_FILES:
            try:
                if not self._rel_to_abs(rel).is_file():
                    return False
            except OSError:
                return False
        return True

    def _safe_install_target(self, install_path, name=None):
        """Resolve a pinned binary install path inside the UmeFrame root.

        Rejects unlisted paths and symlink escapes outside the UmeFrame root.
        """
        norm = _norm_posix_rel_path(install_path)
        if norm is None:
            raise ActionError("unsafe install path in patch metadata", code="patch_bad_path")
        if name is not None:
            if norm != PATCH_INSTALL_PATHS.get(name):
                raise ActionError("install path for %s is not pinned" % name, code="patch_bad_path")
        elif norm not in PATCH_INSTALL_PATHS.values():
            raise ActionError("install path is not allowlisted: %s" % norm, code="patch_bad_path")
        try:
            root = self.ume_share.resolve()
        except OSError as exc:
            raise ActionError("cannot resolve UmeFrame root: %s" % exc, code="patch_bad_path")
        cur = root
        for part in norm.split("/"):
            cur = cur / part
            try:
                if cur.is_symlink():
                    resolved = cur.resolve()
                    try:
                        resolved.relative_to(root)
                    except ValueError:
                        raise ActionError("symlink escapes UmeFrame root: %s" % norm, code="patch_bad_path")
            except OSError:
                continue
        target = root.joinpath(*norm.split("/"))
        try:
            target.resolve().relative_to(root)
        except (OSError, ValueError):
            raise ActionError("path escapes UmeFrame root: %s" % norm, code="patch_bad_path")
        return target

    def _select_patch_entry(self):
        """Pick the first index entry whose pristine hashes match both installed binaries."""
        version = self._norm_ume_version(self._detect_ume_version_file() or "unknown")
        candidates = []
        for source, index in self._patch_index_sources():
            for entry in index.get("entries", []):
                files = entry["files"]
                variant = self._normalize_variant(entry.get("variant"), entry.get("upstream"))
                if variant not in ACTIVE_VARIANTS:
                    continue
                match = True
                for name in PATCH_BINARY_NAMES:
                    f = files[name]
                    try:
                        path = self._safe_install_target(f.get("install_path"), name)
                    except ActionError:
                        match = False
                        break
                    digest = self._patch_sha_cached(path)
                    if digest is None or digest != f["pristine"]["sha256"]:
                        match = False
                        break
                    size = f["pristine"].get("size")
                    if isinstance(size, int) and not isinstance(size, bool):
                        try:
                            if path.stat().st_size != size:
                                match = False
                                break
                        except OSError:
                            match = False
                            break
                if match:
                    same_version = self._norm_ume_version(entry.get("version")) == version
                    candidates.append((source, entry, same_version))
        if not candidates:
            return None
        # builtin entries come first; prefer the entry whose version matches the detected VERSION.
        candidates.sort(key=lambda item: 0 if item[2] else 1)
        source, entry, _ = candidates[0]
        return {"source": source, "entry": entry}

    def _patch_diff_local_path(self, entry, name):
        diff = entry["files"][name]["diff"]
        rel = diff.get("file")
        if not isinstance(rel, str) or not rel:
            return None
        cands = [self.patch_prebuilt_dir() / rel]
        for cand in cands:
            try:
                if cand.is_file() and sha256_file(cand) == diff["sha256"]:
                    return cand
            except OSError:
                continue
        return None

    def _valid_staged_patch(self):
        """Return the stage manifest only when stage files + installed pristine hashes verify."""
        stage_dir = self.patch_stage_dir()
        manifest_path = stage_dir / "stage.json"
        try:
            stamp = self._file_stamp(manifest_path)
        except OSError:
            return None
        try:
            binary_stamps = tuple(
                self._file_stamp(self._rel_to_abs(rel)) for rel in BINARY_FILES
            )
        except OSError:
            binary_stamps = None
        cache_key = (stamp, binary_stamps)
        cached = self._stage_cache.get("valid")
        if cached and cached[0] == cache_key:
            return cached[1]
        result = None
        try:
            man = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (
                isinstance(man, dict)
                and man.get("schema") == PATCH_MANIFEST_SCHEMA
                and isinstance(man.get("entry"), dict)
                and isinstance(man.get("files"), dict)
            ):
                ok = True
                seen_targets = set()
                for name in PATCH_BINARY_NAMES:
                    info = man["files"].get(name)
                    if not isinstance(info, dict):
                        ok = False
                        break
                    install_path = info.get("install_path")
                    if install_path != PATCH_INSTALL_PATHS[name]:
                        ok = False
                        break
                    rel = info.get("rel")
                    if rel != UME_SHARE_REL_PREFIX + PATCH_INSTALL_PATHS[name]:
                        ok = False
                        break
                    if rel in seen_targets:
                        ok = False
                        break
                    seen_targets.add(rel)
                    try:
                        live_target = self._safe_install_target(install_path, name)
                    except ActionError:
                        ok = False
                        break
                    if not (self._valid_patch_sha(info.get("pristineSha256")) and self._valid_patch_sha(info.get("patchedSha256"))):
                        ok = False
                        break
                    if self._patch_sha_cached(live_target) != info["pristineSha256"]:
                        ok = False
                        break
                    staged_file = stage_dir / name
                    if self._patch_sha_cached(staged_file) != info["patchedSha256"]:
                        ok = False
                        break
                    size = info.get("size")
                    if isinstance(size, int) and not isinstance(size, bool):
                        try:
                            if staged_file.stat().st_size != size:
                                ok = False
                                break
                        except OSError:
                            ok = False
                            break
                if ok:
                    result = man
        except Exception:  # noqa: BLE001
            result = None
        self._stage_cache = {"valid": (cache_key, result)}
        return result

    def _clear_patch_stage(self):
        stage_dir = self.patch_stage_dir()
        for path in (stage_dir, stage_dir.with_name(stage_dir.name + ".new")):
            try:
                if path.exists():
                    shutil.rmtree(path, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass
        self._stage_cache = {}

    def patch_progress(self):
        prog = self._patch_progress
        return dict(prog) if isinstance(prog, dict) else None

    def _set_patch_progress(self, phase, pct, step, error=None):
        with self._lock:
            prog = {
                "phase": phase,
                "pct": max(0, min(100, int(pct))),
                "step": int(step),
                "steps": PATCH_DOWNLOAD_STEPS,
                "error": error,
            }
            self._patch_progress = prog
        return dict(prog)

    def _patch_backend_label(self, version: str) -> str:
        conf = parse_conf(self._read_text(".config/frame-hand-tracking/handtracking.conf"))
        backbone = str(conf.get("umetrack_backbone", "")).lower()
        if backbone.startswith("cdsp") or "cdsp" in str(version).lower() or "+" in str(version):
            return "NPU"
        return "CPU"

    def patch_flow_state(self, installed: bool, patch: dict, lock: bool, uninstalling: bool) -> dict:
        version = self.detect_ume_version()
        flow = {
            "visible": False,
            "phase": "hidden",
            "umeVersion": version,
            "backend": self._patch_backend_label(version) if installed else "-",
            "variant": None,
            "entryId": None,
            "entryVersion": None,
            "entryFlavor": None,
            "source": None,
            "diffBytes": None,
            "staged": False,
            "downloading": False,
            "progress": None,
            "error": None,
            "remoteCheckedAt": None,
            "remoteOk": None,
            "remoteError": None,
            "stage": None,
            "canDownload": False,
            "appliedEntry": None,
        }
        status = self._remote_cache_entry()
        if isinstance(status, dict):
            flow["remoteCheckedAt"] = status.get("checkedAt")
            flow["remoteOk"] = status.get("ok")
            flow["remoteError"] = status.get("error")
        st = self.state()
        flow["appliedEntry"] = st.get("patchAppliedEntry")
        if not installed:
            return flow
        flow["variant"] = self.detect_ume_variant()
        # Hidden whenever the native handshake matches (patched binaries active).
        if patch.get("patchStatus") == "ok":
            return flow
        flow["visible"] = True
        progress = self.patch_progress()
        flow["progress"] = progress
        if self._patch_active:
            flow["phase"] = "downloading"
            flow["downloading"] = True
            flow["canDownload"] = False
            return flow
        if patch.get("patchLegacy"):
            # 0.6.7-era patched binaries with no pristine backup: the user must
            # reinstall UmeFrame; no in-place delta can match them.
            flow["phase"] = "legacy"
            flow["canDownload"] = False
            return flow
        staged = self._valid_staged_patch()
        sel = None if staged else self._select_patch_entry()
        if staged is not None:
            entry = staged.get("entry") or {}
            source = staged.get("source")
        elif sel is not None:
            entry = sel["entry"]
            source = sel["source"]
        else:
            entry = None
            source = None
        if entry:
            flow["entryId"] = entry.get("id")
            flow["entryVersion"] = entry.get("version")
            flow["variant"] = self._normalize_variant(entry.get("variant"), entry.get("upstream")) or flow["variant"]
            if flow["umeVersion"] in (None, "", "unknown") and isinstance(entry.get("version"), str) and entry.get("version"):
                flow["umeVersion"] = entry.get("version")
            flow["source"] = source
            flavor = entry.get("flavor")
            if not flavor:
                for src, idx in self._patch_index_sources():
                    if src == source and idx.get("flavor"):
                        flavor = idx.get("flavor")
                        break
            flow["entryFlavor"] = flavor
            total = 0
            for name in PATCH_BINARY_NAMES:
                diff = entry["files"][name]["diff"]
                size = diff.get("gzip_size")
                if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
                    size = diff.get("size")
                if isinstance(size, int) and not isinstance(size, bool) and size > 0:
                    total += size
            flow["diffBytes"] = total or None
        if staged is not None:
            flow["phase"] = "ready"
            flow["staged"] = True
            flow["stage"] = {
                "entryId": staged.get("entryId") or entry.get("id"),
                "totalBytes": sum(int(staged["files"][n].get("size") or 0) for n in PATCH_BINARY_NAMES if isinstance(staged["files"].get(n), dict)),
            }
            return flow
        flow["error"] = self._patch_error
        if entry is not None:
            flow["phase"] = "offer"
            flow["canDownload"] = not lock and not uninstalling
            return flow
        flow["phase"] = "no_entry"
        if self._patch_binaries_present():
            self._maybe_autocheck_remote(lock=lock or uninstalling)
        return flow

    def _patch_action(self, name, payload=None):
        # Like update actions: keep the control lock free while the network/bsdiff work runs.
        if not self._patch_lock.acquire(blocking=False):
            return {"ok": False, "error": "A patch operation is in progress", "state": self.build_state(), "now": int(time.time() * 1000)}
        try:
            if self._uninstall_active:
                raise ActionError("Uninstall is in progress")
            if not self.ume_installed():
                raise ActionError(UME_NOT_FOUND_ERROR, code="ume_not_found")
            if self._update_lock.locked() or self._update_locked():
                raise ActionError(UPDATE_LOCK_ERROR, code="update_locked")
            if name == "patch_check":
                result = self.act_patch_check(payload)
            else:
                result = self.act_patch_download(payload)
            with self._lock:
                state = self.build_state()
                return {"ok": True, "state": state, "now": state["now"], **result}
        except ActionError as exc:
            out = {"ok": False, "error": str(exc), "state": self.build_state(), "now": int(time.time() * 1000)}
            if getattr(exc, "code", None):
                out["errorCode"] = exc.code
            return out
        except Exception as exc:  # noqa: BLE001
            log.exception("patch action %s failed", name)
            return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc), "state": self.build_state(), "now": int(time.time() * 1000)}
        finally:
            self._patch_lock.release()

    def act_patch_check(self, payload=None):
        status = self._refresh_remote_index()
        return {"patchCheck": status}

    def act_patch_download(self, payload=None):
        with self._lock:
            if self._uninstall_active:
                raise ActionError("Uninstall is in progress")
            if self._update_locked():
                raise ActionError(UPDATE_LOCK_ERROR, code="update_locked")
            if not self.ume_installed():
                raise ActionError(UME_NOT_FOUND_ERROR, code="ume_not_found")
            if self._patch_active:
                return {"started": False, "patchProgress": self.patch_progress()}
            staged = self._valid_staged_patch()
            if staged is not None:
                return {"started": False, "patchStaged": True, "patchProgress": None}
            sel = self._select_patch_entry()
        if sel is None:
            # No builtin/cached match: refresh the remote index once before giving up.
            self._refresh_remote_index()
            with self._lock:
                sel = self._select_patch_entry()
        if sel is None:
            raise ActionError(PATCH_NO_ENTRY_ERROR, code="patch_no_entry")
        with self._lock:
            if self._patch_active:
                return {"started": False, "patchProgress": self.patch_progress()}
            if not self._ops_lock.acquire(blocking=False):
                raise ActionError("Another patch/update/uninstall operation is in progress", code="operation_in_progress")
            self._patch_active = True
            self._patch_cancel.clear()
            self._patch_error = None
            self._patch_progress = {"phase": "download", "pct": 0, "step": 0, "steps": PATCH_DOWNLOAD_STEPS, "error": None}
            thread = threading.Thread(target=self._run_patch_download, args=(sel,), daemon=True, name="fht-qam-patch-download")
            self._patch_thread = thread
            try:
                thread.start()
            except Exception:
                self._patch_active = False
                self._patch_thread = None
                self._patch_progress = None
                self._ops_lock.release()
                raise
            progress = self.patch_progress()
        return {"started": True, "patchProgress": progress}

    def _http_get_with_progress(self, url, dest, expected_size):
        req = urllib.request.Request(url, headers={
            "User-Agent": "umeframe-quick-panel/" + self.version(),
            "Accept": "application/octet-stream",
        })
        max_bytes = PATCH_DIFF_MAX_BYTES
        got = 0
        with _open_http(req, timeout=60) as resp, open(dest, "wb") as fh:
            length = _content_length(resp)
            if length is not None and length > max_bytes:
                raise ValueError("diff download exceeds %d byte limit (Content-Length %d)" % (max_bytes, length))
            while True:
                if self._patch_cancel.is_set() or self._uninstall_active:
                    raise ActionError("patch download cancelled", code="patch_cancelled")
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                got += len(chunk)
                if got > max_bytes:
                    raise ValueError("diff download exceeds %d byte limit" % max_bytes)
                fh.write(chunk)
                if isinstance(expected_size, int) and expected_size > 0:
                    pct = 2 + min(36, int(36 * got / expected_size))
                    self._set_patch_progress("download", pct, 0)

    def _run_patch_download(self, sel):
        entry = sel["entry"]
        source = sel["source"]
        stage_dir = self.patch_stage_dir()
        new_stage = stage_dir.with_name(stage_dir.name + ".new")
        tmp_dir = self.qp_cfg / "patch-download.tmp"
        error = None

        def _check_cancel():
            if self._patch_cancel.is_set() or self._uninstall_active:
                raise ActionError("patch download cancelled", code="patch_cancelled")

        try:
            _check_cancel()
            self._set_patch_progress("download", 2, 0)
            diffs = {}
            for name in PATCH_BINARY_NAMES:
                _check_cancel()
                diff = entry["files"][name]["diff"]
                local = self._patch_diff_local_path(entry, name)
                if local is None and entry.get("builtin") is True and diff.get("file"):
                    try:
                        shipped = self.patch_prebuilt_dir() / diff["file"]
                        shipped_present = shipped.is_file()
                    except OSError:
                        shipped_present = False
                    if shipped_present:
                        # The packaged asset is present but fails its recorded hash: never fall back silently.
                        raise ActionError("builtin diff checksum mismatch for %s" % name, code="patch_diff_hash")
                if local is not None:
                    try:
                        if local.stat().st_size > PATCH_DIFF_MAX_BYTES:
                            raise ActionError("diff asset exceeds %d byte limit: %s" % (PATCH_DIFF_MAX_BYTES, name), code="patch_diff_size")
                    except OSError:
                        pass
                    data = local.read_bytes()
                else:
                    url = diff.get("url")
                    if not isinstance(url, str) or not url:
                        raise ActionError("patch entry has no diff asset for %s" % name, code="patch_no_asset")
                    want_size = diff.get("size")
                    if isinstance(want_size, int) and not isinstance(want_size, bool) and want_size > PATCH_DIFF_MAX_BYTES:
                        raise ActionError("diff asset exceeds %d byte limit: %s" % (PATCH_DIFF_MAX_BYTES, name), code="patch_diff_size")
                    tmp_dir.mkdir(parents=True, exist_ok=True)
                    dest = tmp_dir / (re.sub(r"[^A-Za-z0-9._-]", "_", name) + ".bsdiff")
                    try:
                        self._http_get_with_progress(url, dest, diff.get("size"))
                        if dest.stat().st_size > PATCH_DIFF_MAX_BYTES:
                            raise ActionError("diff download exceeds %d byte limit: %s" % (PATCH_DIFF_MAX_BYTES, name), code="patch_diff_size")
                        data = dest.read_bytes()
                    finally:
                        try:
                            if dest.exists():
                                dest.unlink()
                        except OSError:
                            pass
                _check_cancel()
                if len(data) > PATCH_DIFF_MAX_BYTES:
                    raise ActionError("diff asset exceeds %d byte limit: %s" % (PATCH_DIFF_MAX_BYTES, name), code="patch_diff_size")
                if hashlib.sha256(data).hexdigest() != diff["sha256"]:
                    raise ActionError("diff checksum mismatch for %s" % name, code="patch_diff_hash")
                want_size = diff.get("size")
                if isinstance(want_size, int) and not isinstance(want_size, bool) and len(data) != want_size:
                    raise ActionError("diff size mismatch for %s" % name, code="patch_diff_size")
                diffs[name] = data
            self._set_patch_progress("verify_source", 40, 1)
            old = {}
            for name in PATCH_BINARY_NAMES:
                _check_cancel()
                f = entry["files"][name]
                rel = UME_SHARE_REL_PREFIX + f["install_path"]
                path = self._safe_install_target(f.get("install_path"), name)
                try:
                    if path.stat().st_size > PATCH_BINARY_MAX_BYTES:
                        raise ActionError("installed binary exceeds %d byte limit: %s" % (PATCH_BINARY_MAX_BYTES, name), code="patch_pristine_too_large")
                    data = path.read_bytes()
                except OSError:
                    raise ActionError("installed binary missing: %s" % rel, code="patch_pristine_missing")
                if hashlib.sha256(data).hexdigest() != f["pristine"]["sha256"]:
                    raise ActionError("installed binary does not match the patch entry: %s" % name, code="patch_pristine_mismatch")
                want_size = f["pristine"].get("size")
                if isinstance(want_size, int) and not isinstance(want_size, bool) and len(data) != want_size:
                    raise ActionError("installed binary size mismatch: %s" % name, code="patch_pristine_mismatch")
                old[name] = data
            self._set_patch_progress("bspatch", 50, 2)
            patched = {}
            for name in PATCH_BINARY_NAMES:
                _check_cancel()
                expected_patched = entry["files"][name]["patched"].get("size")
                if isinstance(expected_patched, bool) or not isinstance(expected_patched, int):
                    expected_patched = None
                try:
                    patched[name] = bspatch(old[name], diffs[name], expected_size=expected_patched, max_size=BSPATCH_MAX_OUTPUT)
                except Exception as exc:
                    raise ActionError("bspatch failed for %s: %s" % (name, exc), code="patch_bspatch_failed")
            self._set_patch_progress("verify_result", 85, 3)
            for name in PATCH_BINARY_NAMES:
                f = entry["files"][name]
                if hashlib.sha256(patched[name]).hexdigest() != f["patched"]["sha256"]:
                    raise ActionError("patched binary checksum mismatch: %s" % name, code="patch_result_hash")
                want_size = f["patched"].get("size")
                if isinstance(want_size, int) and not isinstance(want_size, bool) and len(patched[name]) != want_size:
                    raise ActionError("patched binary size mismatch: %s" % name, code="patch_result_size")
            # Stage only inside the panel's own directory; UmeFrame files stay untouched.
            _check_cancel()
            if new_stage.exists():
                shutil.rmtree(new_stage, ignore_errors=True)
            new_stage.mkdir(parents=True, exist_ok=True)
            files = {}
            for name in PATCH_BINARY_NAMES:
                _check_cancel()
                f = entry["files"][name]
                dest = new_stage / name
                atomic_write_bytes(dest, patched[name], 0o755)
                if sha256_file(dest) != f["patched"]["sha256"]:
                    raise ActionError("staged file checksum mismatch: %s" % name, code="patch_stage_failed")
                files[name] = {
                    "rel": UME_SHARE_REL_PREFIX + f["install_path"],
                    "install_path": f["install_path"],
                    "pristineSha256": f["pristine"]["sha256"],
                    "patchedSha256": f["patched"]["sha256"],
                    "size": len(patched[name]),
                }
            manifest = {
                "schema": PATCH_MANIFEST_SCHEMA,
                "entryId": entry.get("id"),
                "source": source,
                "entry": entry,
                "files": files,
                "stagedAt": int(time.time() * 1000),
            }
            atomic_write_text(new_stage / "stage.json", json.dumps(manifest, ensure_ascii=False, indent=2), 0o644)
            # Re-check cancellation right before the staging commit (os.replace).
            _check_cancel()
            if stage_dir.exists():
                shutil.rmtree(stage_dir, ignore_errors=True)
            _check_cancel()
            os.replace(str(new_stage), str(stage_dir))
            self._stage_cache = {}
            self._set_patch_progress("done", 100, PATCH_DOWNLOAD_STEPS)
            log.info("patch staged: %s (%s)", entry.get("id"), source)
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", None) or "patch_failed"
            error = {"code": code, "message": str(exc)}
            log.warning("patch download failed: %s", exc)
            self._patch_error = error
            try:
                if new_stage.exists():
                    shutil.rmtree(new_stage, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass
            self._set_patch_progress("error", 0, 0, error=error)
        finally:
            try:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                self._patch_active = False
                self._patch_thread = None
                if error is None:
                    self._patch_progress = None
            try:
                self._ops_lock.release()
            except RuntimeError:
                pass

    def _apply_staged_patch(self, staged):
        """Replace the installed binary pair with verified staged files (caller took backup first)."""
        stage_dir = self.patch_stage_dir()
        plan = []
        for name in PATCH_BINARY_NAMES:
            info = staged["files"][name]
            install_path = info.get("install_path")
            if install_path != PATCH_INSTALL_PATHS[name] or info.get("rel") != UME_SHARE_REL_PREFIX + PATCH_INSTALL_PATHS[name]:
                raise ActionError("staged patch target is not pinned: %s" % name, code="patch_bad_path")
            target = self._safe_install_target(install_path, name)
            try:
                data = (stage_dir / name).read_bytes()
            except OSError as exc:
                raise ActionError("staged patch file unreadable: %s (%s)" % (name, exc), code="patch_stage_missing")
            if hashlib.sha256(data).hexdigest() != info["patchedSha256"]:
                raise ActionError("staged patch file checksum mismatch: %s" % name, code="patch_stage_hash")
            size = info.get("size")
            if isinstance(size, int) and not isinstance(size, bool) and len(data) != size:
                raise ActionError("staged patch file size mismatch: %s" % name, code="patch_stage_hash")
            try:
                live_sha = sha256_file(target)
            except OSError:
                raise ActionError("installed binary missing before apply: %s" % name, code="patch_pristine_missing")
            if live_sha != info["pristineSha256"]:
                raise ActionError("installed binary changed before apply: %s" % name, code="patch_pristine_mismatch")
            plan.append({"name": name, "rel": info["rel"], "target": target, "data": data})
        applied = []
        try:
            for item in plan:
                if self._patch_cancel.is_set() or self._uninstall_active:
                    raise ActionError("patch apply cancelled", code="patch_cancelled")
                old_bytes = item["target"].read_bytes()
                if self._patch_cancel.is_set() or self._uninstall_active:
                    raise ActionError("patch apply cancelled", code="patch_cancelled")
                atomic_write_bytes(item["target"], item["data"], 0o755)
                applied.append((item, old_bytes))
        except ActionError:
            for item, old_bytes in reversed(applied):
                try:
                    atomic_write_bytes(item["target"], old_bytes, 0o755)
                except Exception as rollback_exc:  # noqa: BLE001
                    log.error("patch apply rollback failed for %s: %s", item["name"], rollback_exc)
            raise
        except Exception as exc:  # noqa: BLE001
            for item, old_bytes in reversed(applied):
                try:
                    atomic_write_bytes(item["target"], old_bytes, 0o755)
                except Exception as rollback_exc:  # noqa: BLE001
                    log.error("patch apply rollback failed for %s: %s", item["name"], rollback_exc)
            raise ActionError("patch apply failed: %s" % exc, code="patch_apply_failed")
        result = {}
        for item in plan:
            info = staged["files"][item["name"]]
            result[item["rel"]] = {
                "name": item["name"],
                "pristineSha256": info["pristineSha256"],
                "patchedSha256": info["patchedSha256"],
            }
        return result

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
        rels = [e["rel"] for e in man["files"]]
        if len(rels) != len(set(rels)):
            return None
        if set(rels) == set(TRACKED_FILES):
            return man
        # 0.6.x manifests tracked configs + language assets only (no binaries).
        if set(rels) == set(LEGACY_TRACKED_FILES):
            return man
        return None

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
        man = {"version": MANIFEST_VERSION, "created": int(time.time() * 1000), "files": files, "snapshot": snapshot}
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
        skipped_bin = []
        applied_files = self.state().get("patchAppliedFiles")
        if not isinstance(applied_files, dict):
            applied_files = {}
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
            live_sha = None
            try:
                if target.exists() and not target.is_file():
                    log.error("restore target is not a regular file: %s", target)
                    return False, None
                if existed:
                    if target.is_file():
                        live_sha = sha256_file(target)
                    live_matches = live_sha == expected
                else:
                    live_matches = not target.exists()
            except OSError as exc:
                log.error("restore live hash failed for %s: %s", rel, exc)
                return False, None
            if live_matches:
                # Already identical to the backup: safe no-op (covers a crash
                # between persisting the apply intent and writing binaries).
                continue
            if rel in LANG_FILES:
                skipped_lang.append(rel)
                continue
            if rel in BINARY_FILES:
                # Only roll back a binary that is still the patched file we installed.
                info = applied_files.get(rel)
                patched_sha = info.get("patchedSha256") if isinstance(info, dict) else None
                if existed and live_sha is not None and patched_sha and live_sha == patched_sha:
                    staged.append((target, data, 0o755))
                else:
                    # The binary changed outside the panel (UmeFrame update): leave it alone.
                    skipped_bin.append(rel)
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

        if skipped_lang or skipped_bin:
            if skipped_lang:
                log.warning(
                    "UmeFrame was updated; language/settings files were not rolled back: %s",
                    ", ".join(skipped_lang),
                )
            if skipped_bin:
                log.warning(
                    "UmeFrame binaries changed after the patch was applied; not rolled back: %s",
                    ", ".join(skipped_bin),
                )
            if skipped_lang and skipped_bin:
                return True, RESTORE_UPGRADE_AND_BINARY_WARNING
            if skipped_lang:
                return True, RESTORE_UPGRADE_WARNING
            return True, RESTORE_BINARY_UPGRADE_WARNING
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
    @staticmethod
    def _clear_applied_patch_state(st):
        st["patchAppliedFiles"] = None
        st["patchAppliedEntry"] = None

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
            "patchFlow": self.patch_flow_state(installed, patch, bool(self._update_locked()), bool(self._uninstall_active)),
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
        if name in ("patch_check", "patch_download"):
            return self._patch_action(name, payload)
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
                        # A verified staged patch is the recovery path out of
                        # patch-mismatch safe mode (applied via backup_apply).
                        if not (name == "backup_apply" and self._valid_staged_patch() is not None):
                            raise ActionError(SAFE_MODE_ERROR, code="safe_mode")
                    if reason == "backupMissing":
                        raise ActionError(BACKUP_MISSING_SAFE_ERROR, code="safe_mode")
                if name in ("uninstall", "set_update_channel") and self._update_lock.locked():
                    raise ActionError("An uninstall is in progress" if name == "uninstall" else "An update is in progress")
                fn = getattr(self, "act_" + name, None)
                if fn is None:
                    return {"ok": False, "error": "unknown action"}
                held_ops = False
                if name in OPS_LOCKED_ACTIONS:
                    if not self._ops_lock.acquire(blocking=False):
                        raise ActionError(OPERATION_BUSY_ERROR, code="operation_in_progress")
                    held_ops = True
                try:
                    res = fn(payload) or {}
                    self.save_state()
                    state = self.build_state()
                    out = {"ok": True, "state": state, "now": state["now"]}
                    out.update(res)
                    return out
                finally:
                    if held_ops:
                        self._ops_lock.release()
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
        staged = self._valid_staged_patch()
        # A verified staged patch is the recovery path out of patch-mismatch safe mode.
        if not (staged is not None and self._safe_mode_reason() == "patchMismatch"):
            self._reject_safe_mode()
        if not self.ume_installed():
            raise ActionError("UmeFrame is not installed")
        st = self.state()
        had_backup = self.backup_exists()
        ume_lang = self.detect_ume_lang()
        snapshot = self._snapshot_from_state(ume_lang)
        prev_modified = bool(st.get("modifiedApplied"))
        prev_snapshot = st.get("backupSnapshot")
        prev_applied_files = st.get("patchAppliedFiles")
        prev_applied_entry = st.get("patchAppliedEntry")
        self.capture_backup(snapshot)
        # Persist the apply intent, expected patched hashes, snapshot and marker
        # BEFORE any binary is written. A crash mid-apply therefore still leaves
        # restore/rollback eligibility on disk (restore no-ops files that already
        # equal the backup and rolls back the ones matching patchedSha256).
        st["backupExists"] = True
        st["modifiedApplied"] = True
        st["backupSnapshot"] = snapshot
        st["updateRecoveryRequired"] = False
        st["updateError"] = None
        if not st.get("backupMissingNeverShow"):
            st["backupMissingChoice"] = None
        if staged is not None:
            st["patchAppliedFiles"] = {
                UME_SHARE_REL_PREFIX + staged["files"][name]["install_path"]: {
                    "name": name,
                    "pristineSha256": staged["files"][name]["pristineSha256"],
                    "patchedSha256": staged["files"][name]["patchedSha256"],
                }
                for name in PATCH_BINARY_NAMES
            }
            st["patchAppliedEntry"] = staged.get("entryId")
        self.save_state()
        if staged is not None:
            # Marker + apply intent are on disk before the first binary write.
            self.mark()
            try:
                # Backup (incl. pristine binaries) is on disk before any change.
                applied_files = self._apply_staged_patch(staged)
            except Exception:
                # _apply_staged_patch rolled the binaries back; revert the
                # pre-registered state so disk and state.json agree again.
                st["modifiedApplied"] = prev_modified
                st["backupSnapshot"] = prev_snapshot if self._validate_snapshot(prev_snapshot) else None
                st["patchAppliedFiles"] = prev_applied_files
                st["patchAppliedEntry"] = prev_applied_entry
                self.save_state()
                if not prev_modified:
                    self.unmark()
                raise
            st["patchAppliedFiles"] = applied_files
            self.save_state()
            self._clear_patch_stage()
            self.save_state()
            log.info("applied staged patch %s", staged.get("entryId"))
        # first apply: no per-hand flag changes, keep driver keys consistent
        self._apply_side_keys()
        self._apply_tracker_keys()
        st["patchSafeMode"] = False
        if self.patch_info().get("patchMismatch"):
            st["patchMismatchHandled"] = True
        self.save_state()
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
        held_ops = False
        try:
            if name == "check_update":
                result = self.act_check_update()
            else:
                if self._uninstall_active:
                    raise ActionError("Uninstall is in progress")
                if not self._ops_lock.acquire(blocking=False):
                    raise ActionError(OPERATION_BUSY_ERROR, code="operation_in_progress")
                held_ops = True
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
            if held_ops:
                self._ops_lock.release()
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
        feed_spec = self.update_feed()
        pinned_tag = None
        feed_url = ""
        if feed_spec and feed_spec.lower().startswith("tag:"):
            # Explicit tag pin in the update-feed file (e.g. "tag:v0.7.0-beta.1"):
            # resolve that GitHub release regardless of channel/prerelease flags.
            pinned_tag = feed_spec.split(":", 1)[1].strip()
            if parse_version(pinned_tag) is None:
                raise ActionError("update check failed: invalid update tag in feed config: %s" % pinned_tag)
        else:
            feed_url = feed_spec
        if os.environ.get("FHT_QAM_UPDATE_TAG", "").strip() and pinned_tag is None:
            pinned_tag = os.environ["FHT_QAM_UPDATE_TAG"].strip()
            if parse_version(pinned_tag) is None:
                raise ActionError("update check failed: invalid FHT_QAM_UPDATE_TAG: %s" % pinned_tag)
        if feed_url:
            try:
                # The LAN update feed is explicitly user-configured, so private
                # addresses are allowed for it (unlike GitHub/patch URLs).
                feed = self._http_json(feed_url, allow_private=True)
            except Exception as exc:  # noqa: BLE001
                raise ActionError("update check failed: %s" % exc)
            info = {
                "checkedAt": int(time.time() * 1000), "channel": channel, "repo": repo,
                "feed": feed_url, "latestVersion": None, "available": False, "url": None,
                "notes": "", "assetName": None, "downloadUrl": None, "sha256": None, "size": None,
                "latestTag": None, "prerelease": None,
            }
            entry = None
            if isinstance(feed, dict):
                chans = feed.get("channels")
                if isinstance(chans, dict):
                    entry = chans.get(channel)
                elif feed.get("version") or feed.get("tag"):
                    entry = feed
                    tag = feed.get("tag") if isinstance(feed.get("tag"), str) else None
                    entry_channel = feed.get("channel")
                    if entry_channel not in ("stable", "beta"):
                        parsed_tag = parse_version(tag) if tag else None
                        entry_channel = "beta" if (parsed_tag and parsed_tag[1] is not None) else "stable"
                    # Single-entry feeds default to stable; a prerelease tag requires the beta channel.
                    if channel == "stable" and entry_channel != "stable":
                        entry = None
            if isinstance(entry, dict):
                tag = entry.get("tag") if isinstance(entry.get("tag"), str) and entry.get("tag").strip() else None
                raw_ver = entry.get("version")
                if not isinstance(raw_ver, str) or not raw_ver.strip():
                    # Only an explicit tag was given: normalize its prerelease suffix
                    # to the X.Y.Z core as a fallback package version.
                    raw_ver = _version_core(tag) if tag else None
                ver = str(raw_ver or "").strip().lstrip("vV")
                if parse_version(ver) is None:
                    entry = None
            if isinstance(entry, dict):
                info["latestVersion"] = ver
                if tag:
                    info["latestTag"] = tag.strip()
                parsed_ver = parse_version(ver)
                parsed_tag = parse_version(tag) if tag else None
                info["prerelease"] = bool((parsed_ver and parsed_ver[1] is not None) or (parsed_tag and parsed_tag[1] is not None))
                info["notes"] = str(entry.get("notes", ""))[:2000]
                if version_gt(ver, self.version()):
                    file_name = entry.get("file")
                    dl = entry.get("url") or (urllib.parse.urljoin(feed_url, str(file_name)) if file_name else None)
                    if dl:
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
        if pinned_tag:
            want = pinned_tag.strip().lstrip("vV")
            for r in rels:
                if not isinstance(r, dict) or r.get("draft"):
                    continue
                tag_name = str(r.get("tag_name") or "")
                if tag_name.lstrip("vV") == want:
                    pick = r
                    break
        else:
            for r in rels:
                if not isinstance(r, dict) or r.get("draft"):
                    continue
                tag_name = str(r.get("tag_name") or "")
                parsed_tag = parse_version(tag_name)
                if not parsed_tag:
                    continue
                is_pre = bool(r.get("prerelease")) or parsed_tag[1] is not None
                # Stable channel skips prereleases; beta includes both (newest by tag wins).
                if channel == "stable" and is_pre:
                    continue
                if pick is None or version_gt(tag_name, pick.get("tag_name", "")):
                    pick = r
        info = {
            "checkedAt": int(time.time() * 1000), "channel": channel, "repo": repo,
            "latestVersion": None, "available": False, "url": None, "notes": "",
            "assetName": None, "downloadUrl": None, "sha256": None, "size": None,
            "latestTag": None, "prerelease": None,
        }
        if pick:
            tag_name = str(pick.get("tag_name", ""))
            tag_norm = tag_name if tag_name.startswith("v") else "v" + tag_name
            tag_ver = tag_name.lstrip("vV")
            tag_core = _version_core(tag_name)
            info["url"] = pick.get("html_url")
            info["notes"] = (pick.get("body") or "")[:2000]
            info["latestTag"] = tag_norm
            parsed_pick = parse_version(tag_name)
            info["prerelease"] = bool(pick.get("prerelease")) or bool(parsed_pick and parsed_pick[1] is not None)
            assets = pick.get("assets") or []
            pkg_ver = None
            file_name = None
            sha = None
            size = None
            # update.json is authoritative for package version/file/sha256. The release tag
            # normally equals the package VERSION (v0.7.0-beta.1); mismatched tag/package
            # scenarios are still tolerated via the fallbacks below.
            # Fetch failures (offline/404) fall back to tag-derived metadata.
            uj = next((a for a in assets if isinstance(a, dict) and a.get("name") == "update.json"), None)
            if uj and isinstance(uj.get("browser_download_url"), str) and uj.get("browser_download_url"):
                try:
                    meta = self._http_json(uj["browser_download_url"])
                except Exception:  # noqa: BLE001
                    meta = None
                if isinstance(meta, dict):
                    mver = str(meta.get("version") or "").strip().lstrip("vV")
                    if parse_version(mver) is not None:
                        pkg_ver = mver
                    mfile = meta.get("file")
                    if isinstance(mfile, str) and mfile and "/" not in mfile and "\\" not in mfile:
                        file_name = mfile
                    msha = str(meta.get("sha256") or "").strip().lower()
                    if re.fullmatch(r"[0-9a-f]{64}", msha):
                        sha = msha
                    msize = meta.get("size")
                    if isinstance(msize, int) and not isinstance(msize, bool) and msize > 0:
                        size = msize
            if pkg_ver is None:
                # Legacy layout: asset named after the tag version; otherwise fall back to
                # the tag's prerelease-normalized core version (v0.7.0-beta.1 -> 0.7.0).
                legacy_name = "umeframe-quick-panel-%s.tar.gz" % tag_ver
                if any(isinstance(a, dict) and a.get("name") == legacy_name for a in assets):
                    pkg_ver = tag_ver
                else:
                    pkg_ver = tag_core
            if file_name is None:
                file_name = "umeframe-quick-panel-%s.tar.gz" % pkg_ver
            asset = next((a for a in assets if isinstance(a, dict) and a.get("name") == file_name), None)
            if asset is None and pkg_ver != tag_ver:
                asset = next((a for a in assets if isinstance(a, dict) and a.get("name") == "umeframe-quick-panel-%s.tar.gz" % tag_ver), None)
            if asset is not None:
                dl = asset.get("browser_download_url")
                if isinstance(dl, str) and dl:
                    info["downloadUrl"] = dl
                asz = asset.get("size")
                if size is None and isinstance(asz, int) and not isinstance(asz, bool) and asz > 0:
                    size = asz
                digest = asset.get("digest") or ""
                if not sha and isinstance(digest, str) and digest.startswith("sha256:"):
                    sha = digest.split(":", 1)[1].strip().lower() or None
            info["latestVersion"] = pkg_ver
            info["size"] = size
            info["sha256"] = sha
            if info["downloadUrl"] and pkg_ver and version_gt(pkg_ver, self.version()):
                info["available"] = True
                info["assetName"] = file_name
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
        allow_private = False
        feed_url = info.get("feed")
        if isinstance(feed_url, str) and feed_url.strip():
            try:
                feed_host = urllib.parse.urlsplit(feed_url).hostname
                dl_host = urllib.parse.urlsplit(str(info["downloadUrl"])).hostname
                allow_private = bool(feed_host and feed_host == dl_host)
            except Exception:  # noqa: BLE001
                allow_private = False
        try:
            try:
                self._http_get(info["downloadUrl"], archive, allow_private=allow_private)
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
            if parse_version(pkg_ver) is None or not _package_version_matches(pkg_ver, ver):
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
                    self._clear_applied_patch_state(st)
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
        if (src_dev / "patch" / "prebuilt" / "patch-index.json").is_file():
            names.append("patch")
        names.append("VERSION")
        with tempfile.TemporaryDirectory(dir=self.install_dir, prefix=".update-") as tmp:
            stage = Path(tmp)
            for name in names:
                if name == "lang":
                    shutil.copytree(src_dev / name, stage / name)
                elif name == "patch":
                    shutil.copytree(src_dev / "patch" / "prebuilt", stage / name / "prebuilt")
                elif name == "VERSION":
                    atomic_write_text(stage / name, pkg_ver + "\n")
                else:
                    atomic_write_bytes(stage / name, (src_dev / name).read_bytes(), 0o755 if name.endswith(".py") else 0o644)
            replaced = []
            try:
                for name in names:
                    if self._uninstall_active:
                        raise ActionError("Uninstall is in progress", code="uninstall_active")
                    target = self.install_dir / name
                    old = stage / (name + ".prev")
                    if target.exists():
                        os.replace(target, old)
                    replaced.append((target, old))
                    os.replace(stage / name, target)
            except BaseException:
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
        self._clear_applied_patch_state(st)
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
        self._clear_applied_patch_state(st)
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
        # Ask an in-flight patch download thread to stop; the uninstall thread
        # joins it before touching the install tree or restoring files.
        self._patch_cancel.set()
        self._set_uninstall_progress("stopping_injector", 10, "Stopping injector and removing tab")
        thread = threading.Thread(target=self._run_uninstall, daemon=True, name="fht-qam-uninstall")
        self._uninstall_thread = thread
        thread.start()
        return {"started": True, "uninstallProgress": self.uninstall_progress()}

    def _cancel_and_join_patch(self, timeout=15.0):
        """Cancel an in-flight patch download and wait for its thread to exit."""
        self._patch_cancel.set()
        thread = self._patch_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, float(timeout)))
            return not thread.is_alive()
        return True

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
        ops_held = False
        try:
            self._uninstall_delay()
            # Cancel + join any active patch download, then take the single
            # operation lock before restoring files or deleting the install tree.
            if not self._cancel_and_join_patch(timeout=15.0):
                raise ActionError("patch download did not stop; uninstall aborted")
            if not self._ops_lock.acquire(blocking=True, timeout=10.0):
                raise ActionError("another operation is still in progress; uninstall aborted")
            ops_held = True
            self._clear_patch_stage()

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
                        self._clear_applied_patch_state(st)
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
                        self._clear_applied_patch_state(st)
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
            if ops_held:
                try:
                    self._ops_lock.release()
                except RuntimeError:
                    pass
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
