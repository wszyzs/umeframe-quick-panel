#!/usr/bin/env python3
"""Publish the repo (source tree) and the dist/ release assets to GitHub.

Token: env GH_TOKEN, or a file path in env GH_TOKEN_FILE.
Needs `dist/` from tools/make_release.py.

  python3 tools/publish.py [--prerelease] [--owner OWNER] [--expected-head SHA]
                              [--prepared] [--dry-run]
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


def set_update_repo(owner):
    """Point the daemon's default update repo at the publishing account, then rebuild dist/."""
    p = ROOT / "device" / "fht_qamd.py"
    s = p.read_text(encoding="utf-8")
    new = re.sub(r'UPDATE_REPO_DEFAULT = "[^"]*"', 'UPDATE_REPO_DEFAULT = "%s/%s"' % (owner, REPO), s, count=1)
    if new != s:
        p.write_text(new, encoding="utf-8", newline="\n")
        print("UPDATE_REPO_DEFAULT ->", owner + "/" + REPO)
    subprocess.check_call([sys.executable, str(ROOT / "tools" / "make_release.py")], cwd=str(ROOT))


def ensure_repo(owner):
    _, info = req("GET", "%s/repos/%s/%s" % (API, owner, REPO))
    return info


def push_tree(owner, files, expected_head=None):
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
    commit_payload = {"message": "Release v%s: UmeFrame Quick Panel" % ver, "tree": tree_res["sha"], "parents": [parent]}
    _, commit_res = req("POST", base + "/git/commits", commit_payload)
    req("PATCH", "%s/git/refs/heads/%s" % (base, default_branch), {"sha": commit_res["sha"], "force": False})
    return default_branch, commit_res["sha"]


def ensure_tag_absent(owner):
    base = "%s/repos/%s/%s" % (API, owner, REPO)
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    tag = "v" + ver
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


def ensure_release(owner, commit_sha, prerelease):
    base = "%s/repos/%s/%s" % (API, owner, REPO)
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    tag = "v" + ver
    title = "UmeFrame Quick Panel " + tag
    notes_file = ROOT / ("RELEASE_NOTES_%s.md" % tag)
    if notes_file.is_file():
        body = notes_file.read_text(encoding="utf-8")
    else:
        body = _default_body(ver)
    ensure_tag_absent(owner)
    rel = req("POST", base + "/releases", {
        "tag_name": tag, "target_commitish": commit_sha, "name": title, "body": body,
        "draft": True, "prerelease": bool(prerelease),
    })[1]
    dist = ROOT / "dist"
    assets = ["umeframe-quick-panel-%s.tar.gz" % ver, "update.json", "SHA256SUMS"]
    out = {"release": None, "tag": tag, "assets": []}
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
        "- Official UmeFrame: https://github.com/zymooll/UmeFrame — bundle `VERSION` is **`v1.2.0`** (base version 1.2.0).\n"
        "- NPU fork: https://github.com/wszyzs/UmeFrame-NPU-Temp — `VERSION` is **`1.2.0+cdsp_hmx.6d7162`**, current tag **`v1.2.0-cdsp_hmx.6d7162-qp1`**; "
        "any **1.2.0 + suffix** (`-xxx` or `+xxx`, NPU enabled) build is supported too, e.g. `1.2.0-npu`, `1.2.0+cdsp_hmx`.\n"
        "- Compatibility is matched with the regex `^\\s*v?1\\.2\\.0(?:[-+][0-9A-Za-z][0-9A-Za-z._\\-+]*)?\\s*$` "
        "(anything else shows the “incompatible UmeFrame version” prompt, which can be force-enabled or silenced).\n"
        "- This applies to both CPU (ncnn/onnx) and NPU (cdsp_hmx) backends; no separate build is needed for NPU.\n\n"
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
    prerelease = "--prerelease" in sys.argv
    prepared = "--prepared" in sys.argv
    dry_run = "--dry-run" in sys.argv
    owner = get_arg("--owner") or DEFAULT_OWNER
    expected_head = get_arg("--expected-head")
    print("owner:", owner, "repo:", REPO)
    if prepared:
        validate_prepared()
    elif not dry_run:
        set_update_repo(owner)
        validate_prepared()
    if dry_run:
        files = collect_files()
        print("dry-run: would push %d files to %s/%s" % (len(files), owner, REPO))
        for rel, _ in files:
            print("  " + rel)
        if prepared:
            print("dist validated")
        if expected_head:
            print("expected head:", expected_head)
        return 0
    info = ensure_repo(owner)
    print("repo:", info.get("html_url"))
    ensure_tag_absent(owner)
    files = collect_files()
    print("uploading %d files via git data API..." % len(files))
    branch, sha = push_tree(owner, files, expected_head)
    print("pushed commit", sha[:12], "to", branch)
    out = ensure_release(owner, sha, prerelease)
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
