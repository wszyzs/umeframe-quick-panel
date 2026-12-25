#!/usr/bin/env python3
"""Publish the repo (source tree) and the dist/ release assets to GitHub.

Token: env GH_TOKEN, or a file path in env GH_TOKEN_FILE.
Needs `dist/` from tools/make_release.py.

  python3 tools/publish.py [--tag TAG] [--notes FILE] [--prerelease]
                              [--owner OWNER] [--expected-head SHA]
                              [--prepared] [--dry-run]

The release tag defaults to "v" + VERSION and must match it (e.g. VERSION
0.7.0-beta.1 -> tag v0.7.0-beta.1). --tag confirms/selects that tag and
--notes selects the release notes file (default: RELEASE_NOTES_<tag>.md).
Asset names and update.json "version" always follow VERSION. A tag containing
"-" is published as prerelease=true. Without --prepared, the dist is rebuilt
with the channel derived from the tag before validation.
"""
import base64
import hashlib
import json
import mimetypes
import os
import re
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "umeframe-quick-panel"
DEFAULT_OWNER = "wszyzs"
SKIP_DIRS = {".tmp", "dist", "__pycache__", ".git", ".deploy-lib", ".pytest_cache", "secrets", "harness"}
SKIP_FILES = {"HANDOFF.md", "TODO.md", "Thumbs.db", ".DS_Store", "secrets", "secret", "harness"}
SKIP_NAME_RE = re.compile(r"(^|[._-])(secrets?|credentials?|tokens?|harness)([._-]|$)", re.I)
ALLOWED_NEW_PREFIXES = ("device/patch/", "tests/", "framely/", "docs/")
ALLOWED_NEW_FILES = {"manifest.json", "icon.png"}
API = "https://api.github.com"


TOK = None


def token():
    global TOK
    if TOK:
        return TOK
    t = os.environ.get("GH_TOKEN")
    if not t:
        p = os.environ.get("GH_TOKEN_FILE")
        if p and Path(p).is_file():
            t = Path(p).read_text(encoding="utf-8").strip()
    if not t:
        raise SystemExit("no GitHub token (set GH_TOKEN or GH_TOKEN_FILE)")
    TOK = t
    return t


def req(method, url, data=None, headers=None, raw=None, ok=(200, 201, 204, 302)):
    h = {"Authorization": "Bearer " + token(), "Accept": "application/vnd.github+json", "User-Agent": "umeframe-quick-panel-publisher"}
    if headers:
        h.update(headers)
    body = None
    if raw is not None:
        body = raw
    elif data is not None:
        body = json.dumps(data).encode()
        h.setdefault("Content-Type", "application/json")
    r = urllib.request.Request(url, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            content = resp.read()
            if resp.status not in ok:
                raise RuntimeError("%s %s -> %s" % (method, url, resp.status))
            if content and (resp.headers.get("Content-Type", "").startswith("application/json") or url.rstrip("/").endswith(("/user", "/repos", "/releases"))):
                try:
                    return resp.status, json.loads(content.decode())
                except Exception:
                    pass
            return resp.status, content
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise RuntimeError("%s %s -> %s %s" % (method, url, exc.code, body[:400]))


def collect_files():
    files = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [
            d for d in dirnames
            if d not in SKIP_DIRS and (not d.startswith(".") or d == ".github")
            and not SKIP_NAME_RE.search(d)
            and not (Path(dirpath) / d).is_symlink()
        ]
        for fn in filenames:
            if fn in SKIP_FILES or fn.startswith(".") or fn.endswith((".pyc", ".pyo")) or SKIP_NAME_RE.search(fn):
                continue
            p = Path(dirpath) / fn
            if p.is_symlink():
                continue
            rel = str(p.relative_to(ROOT)).replace("\\", "/")
            # Only GitHub Actions workflows are published from the dot-directory.
            if rel.startswith(".github/") and not (rel.startswith(".github/workflows/") and rel.endswith((".yml", ".yaml"))):
                continue
            files.append((rel, p))
    files.sort(key=lambda item: item[0])
    return files


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def git_blob_sha(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def local_git_mode(path):
    return "100755" if (path.stat().st_mode & 0o111) else "100644"


def allowed_new_path(rel):
    if rel in ALLOWED_NEW_FILES:
        return True
    if rel.startswith("RELEASE_NOTES_v") and rel.endswith(".md"):
        return True
    if rel in ("tools/uninstall_demo.html", "tools/version_mismatch_demo.html",
               "tools/diagnostics_small_demo.html", "tools/framely_window_demo.html",
               "tools/backup_missing_demo.html", "tools/patch_download_demo.html"):
        return True
    if rel.startswith(".github/workflows/") and rel.endswith((".yml", ".yaml")):
        return True
    return rel == "device/patch" or rel.startswith(ALLOWED_NEW_PREFIXES)


def expected_release_files():
    files = ["VERSION", "device/fht_qamd.py", "device/fht_qam.js"]
    lang = ROOT / "device" / "lang"
    for p in sorted(lang.rglob("*")):
        if p.is_file():
            files.append(str(p.relative_to(ROOT)).replace("\\", "/"))
    prebuilt = ROOT / "device" / "patch" / "prebuilt"
    if prebuilt.is_dir():
        for p in sorted(prebuilt.rglob("*")):
            if p.is_file():
                files.append(str(p.relative_to(ROOT)).replace("\\", "/"))
    return files


def validate_prepared():
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    dist = ROOT / "dist"
    name = "umeframe-quick-panel-%s.tar.gz" % ver
    tgz_path = dist / name
    upd_path = dist / "update.json"
    sums_path = dist / "SHA256SUMS"
    for p in (tgz_path, upd_path, sums_path):
        if not p.is_file():
            raise SystemExit("missing dist/%s; run tools/make_release.py first" % p.name)
    try:
        update = json.loads(upd_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit("invalid dist/update.json: %s" % exc)
    if update.get("version") != ver:
        raise SystemExit("update.json version %r != VERSION %r" % (update.get("version"), ver))
    if update.get("file") != name:
        raise SystemExit("update.json file %r != %r" % (update.get("file"), name))
    data = tgz_path.read_bytes()
    sig = sha256_bytes(data)
    if update.get("size") != len(data):
        raise SystemExit("update.json size %r != %d" % (update.get("size"), len(data)))
    if update.get("sha256") != sig:
        raise SystemExit("update.json sha256 mismatch")
    expected_sums = {name: sig, "update.json": sha256_bytes(upd_path.read_bytes())}
    got_sums = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) != 2:
            raise SystemExit("bad SHA256SUMS line: %r" % line)
        got_sums[parts[1]] = parts[0]
    if got_sums != expected_sums:
        raise SystemExit("SHA256SUMS mismatch")
    expected = expected_release_files()
    with tarfile.open(str(tgz_path), "r:gz") as tf:
        members = tf.getmembers()
        names = [m.name for m in members]
        if len(names) != len(set(names)) or set(names) != set(expected):
            extra = sorted(set(names) - set(expected))
            missing = sorted(set(expected) - set(names))
            raise SystemExit("tarball members mismatch (extra=%r missing=%r)" % (extra, missing))
        for m in members:
            if not m.isfile():
                raise SystemExit("tarball member is not a file: %s" % m.name)
            fh = tf.extractfile(m)
            if fh is None or fh.read() != (ROOT / m.name).read_bytes():
                raise SystemExit("tarball content differs: %s" % m.name)
    return ver


def resolve_tag():
    """Return (tag, explicit): --tag or default 'v' + VERSION; the tag must match VERSION exactly."""
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    raw = get_arg("--tag")
    explicit = raw is not None
    tag = raw.strip() if explicit else ("v" + ver)
    if not tag:
        raise SystemExit("empty --tag")
    if not tag.startswith("v"):
        tag = "v" + tag
    if not re.fullmatch(r"v[0-9A-Za-z][0-9A-Za-z._+-]*", tag):
        raise SystemExit("invalid release tag: %s" % tag)
    if tag[1:] != ver:
        raise SystemExit("release tag %s does not match package VERSION %s (use --tag v%s or update VERSION)" % (tag, ver, ver))
    return tag, explicit


def resolve_notes(tag, explicit_arg=None):
    """Return the release notes Path, or None to fall back to the default body."""
    if explicit_arg:
        p = Path(explicit_arg)
        if not p.is_absolute():
            p = ROOT / p
        if not p.is_file():
            raise SystemExit("release notes file not found: %s" % explicit_arg)
        return p
    p = ROOT / ("RELEASE_NOTES_%s.md" % tag)
    return p if p.is_file() else None


def update_channel_of_dist():
    try:
        return json.loads((ROOT / "dist" / "update.json").read_text(encoding="utf-8")).get("channel")
    except Exception:
        return None


def set_update_repo(owner, channel=None):
    """Point the daemon's default update repo at the publishing account, then rebuild dist/."""
    p = ROOT / "device" / "fht_qamd.py"
    s = p.read_text(encoding="utf-8")
    new = re.sub(r'UPDATE_REPO_DEFAULT = "[^"]*"', 'UPDATE_REPO_DEFAULT = "%s/%s"' % (owner, REPO), s, count=1)
    if new != s:
        p.write_text(new, encoding="utf-8", newline="\n")
        print("UPDATE_REPO_DEFAULT ->", owner + "/" + REPO)
    cmd = [sys.executable, str(ROOT / "tools" / "make_release.py")]
    if channel:
        cmd += ["--channel", channel]
    subprocess.check_call(cmd, cwd=str(ROOT))


def ensure_repo(owner):
    _, info = req("GET", "%s/repos/%s/%s" % (API, owner, REPO))
    return info


def push_tree(owner, files, expected_head=None, tag=None):
    base = "%s/repos/%s/%s" % (API, owner, REPO)
    _, repo_info = req("GET", base)
    default_branch = repo_info.get("default_branch") or "main"
    _, ref = req("GET", "%s/git/ref/heads/%s" % (base, default_branch))
    parent = ref["object"]["sha"]
    if expected_head and parent != expected_head:
        raise SystemExit("remote %s is %s, expected %s" % (default_branch, parent, expected_head))
    _, commit = req("GET", "%s/git/commits/%s" % (base, parent))
    base_tree = commit["tree"]["sha"]
    _, remote_tree = req("GET", "%s/git/trees/%s?recursive=1" % (base, base_tree))
    if remote_tree.get("truncated"):
        raise SystemExit("remote tree is truncated; cannot safely reuse blobs")
    remote = {item["path"]: item for item in remote_tree.get("tree", []) if item.get("type") == "blob"}
    for rel, _ in files:
        if rel not in remote and not allowed_new_path(rel):
            raise SystemExit("refusing to add unexpected new file: %s" % rel)
    remote_shas = {item.get("sha") for item in remote.values()}
    tree = []
    for rel, path in files:
        data = path.read_bytes()
        sha = git_blob_sha(data)
        mode = local_git_mode(path)
        old = remote.get(rel)
        if old and old.get("sha") == sha:
            if old.get("mode") != mode:
                tree.append({"path": rel, "mode": mode, "type": "blob", "sha": sha})
            continue
        if sha not in remote_shas:
            _, blob = req("POST", base + "/git/blobs", {"content": base64.b64encode(data).decode(), "encoding": "base64"})
            if blob.get("sha") != sha:
                raise SystemExit("blob sha mismatch for %s: %r != %s" % (rel, blob.get("sha"), sha))
            remote_shas.add(sha)
        tree.append({"path": rel, "mode": mode, "type": "blob", "sha": sha})
    if not tree:
        return default_branch, parent
    _, tree_res = req("POST", base + "/git/trees", {"base_tree": base_tree, "tree": tree})
    if not tree_res.get("sha"):
        raise SystemExit("create tree response missing sha")
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    commit_payload = {"message": "Release %s: UmeFrame Quick Panel" % (tag or ("v" + ver)), "tree": tree_res["sha"], "parents": [parent]}
    _, commit_res = req("POST", base + "/git/commits", commit_payload)
    req("PATCH", "%s/git/refs/heads/%s" % (base, default_branch), {"sha": commit_res["sha"], "force": False})
    return default_branch, commit_res["sha"]


def ensure_tag_absent(owner, tag=None):
    base = "%s/repos/%s/%s" % (API, owner, REPO)
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    tag = tag or ("v" + ver)
    try:
        req("GET", "%s/git/ref/tags/%s" % (base, tag))
    except RuntimeError as exc:
        if "-> 404" not in str(exc):
            raise
    else:
        raise SystemExit("tag %s already exists" % tag)
    rels = req("GET", base + "/releases?per_page=100")[1]
    if any(r.get("tag_name") == tag for r in rels):
        raise SystemExit("release for %s already exists" % tag)


def ensure_release(owner, commit_sha, prerelease, tag=None, notes_path=None):
    base = "%s/repos/%s/%s" % (API, owner, REPO)
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    tag = tag or ("v" + ver)
    title = "UmeFrame Quick Panel " + tag
    if notes_path is not None and Path(notes_path).is_file():
        body = Path(notes_path).read_text(encoding="utf-8")
    else:
        body = _default_body(ver)
    ensure_tag_absent(owner, tag)
    rel = req("POST", base + "/releases", {
        "tag_name": tag, "target_commitish": commit_sha, "name": title, "body": body,
        "draft": True, "prerelease": bool(prerelease),
    })[1]
    dist = ROOT / "dist"
    assets = [
        "umeframe-quick-panel-%s.tar.gz" % ver,
        "ume.umeframe-quick-panel-%s.framely" % ver,
        "update.json",
        "release.json",
        "SHA256SUMS",
        "ume.umeframe-quick-panel-%s-icon.png" % ver,
    ]
    out = {"release": None, "tag": tag, "prerelease": bool(prerelease), "assets": []}
    for name in assets:
        p = dist / name
        if not p.is_file():
            raise SystemExit("missing dist/%s; run tools/make_release.py first" % name)
        data = p.read_bytes()
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        url = "https://uploads.github.com/repos/%s/%s/releases/%d/assets?name=%s" % (owner, REPO, rel["id"], name)
        _, up = req("POST", url, raw=data, headers={"Content-Type": ("application/json" if name.endswith(".json") else ctype), "Content-Length": str(len(data))})
        if not isinstance(up, dict):
            raise SystemExit("upload response for %s is not JSON" % name)
        if up.get("size") != len(data):
            raise SystemExit("uploaded size mismatch for %s: %r != %d" % (name, up.get("size"), len(data)))
        local_sha = sha256_bytes(data)
        digest = str(up.get("digest") or "").lower()
        if digest not in ("sha256:" + local_sha, local_sha):
            raise SystemExit("uploaded digest mismatch for %s: %r" % (name, up.get("digest")))
        out["assets"].append({"name": name, "size": len(data), "browser_download_url": up.get("browser_download_url")})
    rel = req("PATCH", "%s/releases/%d" % (base, rel["id"]), {"draft": False, "prerelease": bool(prerelease)})[1]
    out["release"] = rel.get("html_url")
    return out


def _default_body(ver):
    return (
        "UmeFrame Quick Panel %s\n\n"
        "QAM tab injected into SteamVR GamepadUI (`valve.steam.gamepadui.barpopup`), user-level service, no sudo.\n\n"
        "### Supported UmeFrame versions\n\n"
        "- zymooll/UmeFrame (original author, main branch, native CDSP HMX NPU + automatic CPU ncnn_fp16 fallback): "
        "https://github.com/zymooll/UmeFrame — source-only via the official `frame_install.sh`; no `VERSION` file, so the panel "
        "shows `unknown` (normal) or a commit-anchored display version such as `1.2.0+cdsp_hmx.182f3b4` when `.git` is present.\n"
        "- Minty245/UmeFrame official latest release (`v1.2.0`): https://github.com/Minty245/UmeFrame.\n"
        "- wszyzs/UmeFrame-NPU-Temp is retired (repository deleted); old NPU-Temp installs degrade as an unknown variant.\n"
        "- Compatibility is matched with the regex `^\\s*v?1\\.2\\.0(?:[-+][0-9A-Za-z][0-9A-Za-z._\\-+]*)?\\s*$` "
        "(`unknown` counts as compatible; anything else shows the “incompatible UmeFrame version” prompt, which can be force-enabled or silenced).\n"
        "- Differential patches are anchored to pristine binary SHA-256 hashes, so CPU (Minty245) and NPU (zymooll) builds "
        "are matched exactly; the `patches` Release index also records `frame-native` flavor entries alongside CI/builtin entries.\n\n"
        "- Update channels: **stable** = releases without pre-release flag; **beta** = releases marked pre-release (tag like `vX.Y.Z-beta.N`).\n"
        "- In the panel: Settings → Update channel → Stable/Beta → Update. The daemon checks GitHub Releases, downloads the tarball, verifies SHA-256 and replaces its own files.\n\n"
        "\n\nGuided by GPT-6.3 Astra; built jointly by Qwen 4 Max, Dafeiyu v4.1 Flash 1214, and GLM-5.3; I was just staring blankly at the computer.\n\n"
        "See README.md for install and the per-hand driver patch." % ver
    )


def get_arg(flag):
    if flag in sys.argv:
        i = sys.argv.index(flag)
        if i + 1 >= len(sys.argv):
            raise SystemExit("missing value for " + flag)
        return sys.argv[i + 1]
    return None


def main():
    prepared = "--prepared" in sys.argv
    dry_run = "--dry-run" in sys.argv
    owner = get_arg("--owner") or DEFAULT_OWNER
    expected_head = get_arg("--expected-head")
    tag, explicit_tag = resolve_tag()
    prerelease = ("--prerelease" in sys.argv) or ("-" in tag[1:])
    notes_path = resolve_notes(tag, get_arg("--notes"))
    expected_channel = "beta" if prerelease else "stable"
    print("owner:", owner, "repo:", REPO)
    print("tag:", tag, "(explicit)" if explicit_tag else "(derived from VERSION)")
    print("prerelease:", bool(prerelease))
    print("notes:", notes_path.name if notes_path is not None else "(default release body)")
    if prepared:
        validate_prepared()
    elif not dry_run:
        # Non-prepared path rebuilds dist with the channel derived from the tag,
        # then verifies it below.
        set_update_repo(owner, expected_channel)
        validate_prepared()
    # Channel consistency is checked AFTER any rebuild.
    channel = update_channel_of_dist()
    if channel:
        print("update.json channel:", channel)
    if channel in ("stable", "beta") and channel != expected_channel:
        msg = "dist/update.json channel %r does not match %s tag %s (expected %r; rebuild with tools/make_release.py --channel %s)" % (
            channel, "prerelease" if prerelease else "stable", tag, expected_channel, expected_channel)
        if dry_run:
            print("WARNING:", msg)
        else:
            raise SystemExit(msg)
    if dry_run:
        files = collect_files()
        print("dry-run: would push %d files to %s/%s" % (len(files), owner, REPO))
        for rel, _ in files:
            print("  " + rel)
        if prepared:
            print("dist validated")
        print("would create release: tag=%s name=%s prerelease=%s" % (tag, "UmeFrame Quick Panel " + tag, bool(prerelease)))
        if expected_head:
            print("expected head:", expected_head)
        return 0
    info = ensure_repo(owner)
    print("repo:", info.get("html_url"))
    ensure_tag_absent(owner, tag)
    files = collect_files()
    print("uploading %d files via git data API..." % len(files))
    branch, sha = push_tree(owner, files, expected_head, tag=tag)
    print("pushed commit", sha[:12], "to", branch)
    out = ensure_release(owner, sha, prerelease, tag=tag, notes_path=notes_path)
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
