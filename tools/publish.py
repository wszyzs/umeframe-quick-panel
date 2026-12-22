#!/usr/bin/env python3
"""Publish the repo (source tree) and the dist/ release assets to GitHub.

Token: env GH_TOKEN, or a file path in env GH_TOKEN_FILE.
Needs `dist/` from tools/make_release.py.

  python3 tools/publish.py [--prerelease] [--owner OWNER]
"""
import base64
import json
import mimetypes
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "umeframe-quick-panel"
SKIP_DIRS = {".tmp", "dist", "__pycache__", ".git", ".deploy-lib", ".pytest_cache"}
SKIP_FILES = {"Thumbs.db", ".DS_Store"}
API = "https://api.github.com"


def token():
    t = os.environ.get("GH_TOKEN")
    if not t:
        p = os.environ.get("GH_TOKEN_FILE")
        if p and Path(p).is_file():
            t = Path(p).read_text(encoding="utf-8").strip()
    if not t:
        raise SystemExit("no GitHub token (set GH_TOKEN or GH_TOKEN_FILE)")
    return t


TOK = token()


def req(method, url, data=None, headers=None, raw=None, ok=(200, 201, 204, 302)):
    h = {"Authorization": "Bearer " + TOK, "Accept": "application/vnd.github+json", "User-Agent": "umeframe-quick-panel-publisher"}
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
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if fn in SKIP_FILES or fn.endswith((".pyc", ".pyo")):
                continue
            p = Path(dirpath) / fn
            rel = str(p.relative_to(ROOT)).replace("\\", "/")
            files.append((rel, p))
    return files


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
    try:
        _, info = req("GET", "%s/repos/%s/%s" % (API, owner, REPO))
        return info
    except RuntimeError as exc:
        if "-> 404" not in str(exc):
            raise
    _, info = req("POST", API + "/user/repos", {
        "name": REPO, "description": "UmeFrame Quick Panel — camera hand tracking QAM tab for Steam Frame (injected, user-level, with backup/restore and self-update channels)",
        "private": False, "has_issues": True, "has_wiki": False,
    })
    return info


def push_tree(owner, files):
    base = "%s/repos/%s/%s" % (API, owner, REPO)
    _, repo_info = req("GET", base)
    default_branch = repo_info.get("default_branch") or "main"
    parent = None; base_tree = None
    try:
        _, ref = req("GET", "%s/git/ref/heads/%s" % (base, default_branch))
        parent = ref["object"]["sha"]
        _, commit = req("GET", "%s/git/commits/%s" % (base, parent))
        base_tree = commit["tree"]["sha"]
    except RuntimeError:
        # empty repository: Git Data API refuses to create blobs until it has one commit,
        # so seed it through the Contents API first.
        req("PUT", base + "/contents/README.md", {
            "message": "Initial commit",
            "content": base64.b64encode(b"# UmeFrame Quick Panel\n").decode(),
            "branch": default_branch,
        })
        _, ref = req("GET", "%s/git/ref/heads/%s" % (base, default_branch))
        parent = ref["object"]["sha"]
        _, commit = req("GET", "%s/git/commits/%s" % (base, parent))
        base_tree = commit["tree"]["sha"]
    tree = []
    for rel, path in files:
        data = path.read_bytes()
        _, blob = req("POST", base + "/git/blobs", {"content": base64.b64encode(data).decode(), "encoding": "base64"})
        mode = "100755" if (os.access(str(path), os.X_OK) or rel.endswith((".sh", ".py"))) else "100644"
        tree.append({"path": rel, "mode": mode, "type": "blob", "sha": blob["sha"]})
    payload = {"tree": tree}
    if base_tree:
        payload["base_tree"] = base_tree
    _, tree_res = req("POST", base + "/git/trees", payload)
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    commit_payload = {"message": "Release v%s: UmeFrame Quick Panel" % ver, "tree": tree_res["sha"]}
    if parent:
        commit_payload["parents"] = [parent]
    _, commit_res = req("POST", base + "/git/commits", commit_payload)
    if parent:
        req("PATCH", "%s/git/refs/heads/%s" % (base, default_branch), {"sha": commit_res["sha"], "force": True})
    else:
        req("POST", base + "/git/refs", {"ref": "refs/heads/" + default_branch, "sha": commit_res["sha"]})
    return default_branch, commit_res["sha"]


def ensure_release(owner, branch, prerelease):
    base = "%s/repos/%s/%s" % (API, owner, REPO)
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    tag = "v" + ver
    title = "UmeFrame Quick Panel " + tag
    body = (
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
        "\n\nBuilt entirely by 大肥鱼.\n\n"
        "See README.md for install and the per-hand driver patch." % ver
    )
    rels = req("GET", base + "/releases?per_page=50")[1]
    existing = next((r for r in rels if r.get("tag_name") == tag), None)
    if existing:
        rel = existing
        if rel.get("body") != body:
            rel = req("PATCH", "%s/releases/%d" % (base, rel["id"]), {"body": body})[1]
    else:
        rel = req("POST", base + "/releases", {
            "tag_name": tag, "target_commitish": branch, "name": title, "body": body,
            "draft": False, "prerelease": bool(prerelease),
        })[1]
    dist = ROOT / "dist"
    assets = ["umeframe-quick-panel-%s.tar.gz" % ver, "update.json", "SHA256SUMS"]
    have = {a["name"]: a for a in rel.get("assets", [])}
    out = {"release": rel.get("html_url"), "tag": tag, "assets": []}
    for name in assets:
        p = dist / name
        if not p.is_file():
            raise SystemExit("missing dist/%s; run tools/make_release.py first" % name)
        if name in have:
            req("DELETE", "%s/releases/assets/%d" % (base, have[name]["id"]), ok=(204, 404))
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        url = "https://uploads.github.com/repos/%s/%s/releases/%d/assets?name=%s" % (owner, REPO, rel["id"], name)
        _, up = req("POST", url, raw=p.read_bytes(), headers={"Content-Type": ("application/json" if name.endswith(".json") else ctype), "Content-Length": str(p.stat().st_size)})
        out["assets"].append({"name": name, "size": len(p.read_bytes()), "browser_download_url": up.get("browser_download_url") if isinstance(up, dict) else None})
    return out


def main():
    prerelease = "--prerelease" in sys.argv
    owner = None
    if "--owner" in sys.argv:
        owner = sys.argv[sys.argv.index("--owner") + 1]
    if not owner:
        _, user = req("GET", API + "/user")
        owner = user["login"]
    print("owner:", owner, "repo:", REPO)
    set_update_repo(owner)
    info = ensure_repo(owner)
    print("repo:", info.get("html_url"))
    files = collect_files()
    print("uploading %d files via git data API..." % len(files))
    branch, sha = push_tree(owner, files)
    print("pushed commit", sha[:12], "to", branch)
    out = ensure_release(owner, branch, prerelease)
    print(json.dumps(out, indent=1))
    Path(".publish-info.json")  # noqa
    return 0


if __name__ == "__main__":
    sys.exit(main())
