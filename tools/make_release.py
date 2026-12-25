#!/usr/bin/env python3
"""Build the self-update package and its metadata in dist/.

  dist/umeframe-quick-panel-<version>.tar.gz   VERSION + device/{fht_qamd.py,fht_qam.js,lang/,patch/prebuilt/}
  dist/update.json                             {version, channel, file, sha256, size}
  dist/SHA256SUMS                               sha256 of the two files above

Asset names and update.json "version" always follow the package VERSION (for the
beta: VERSION 0.7.0-beta.1 -> umeframe-quick-panel-0.7.0-beta.1.tar.gz). The
channel defaults to beta when VERSION carries a prerelease suffix, and can be
forced with --channel stable|beta. tools/publish.py --tag must match "v"+VERSION.
Binary patch handshake QP_PATCH_VERSION is independent and stays 0.7.0.

Run after bumping VERSION:  python3 tools/make_release.py [--channel stable|beta]
"""
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main():
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    forced_channel = None
    if "--channel" in sys.argv:
        i = sys.argv.index("--channel")
        if i + 1 >= len(sys.argv) or sys.argv[i + 1] not in ("stable", "beta"):
            raise SystemExit("--channel requires stable or beta")
        forced_channel = sys.argv[i + 1]
    subprocess.check_call([sys.executable, str(ROOT / "tools" / "build.py")], cwd=str(ROOT))
    DIST.mkdir(exist_ok=True)
    name = "umeframe-quick-panel-%s.tar.gz" % ver
    tgz_path = DIST / name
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
    with tarfile.open(str(tgz_path), "w:gz") as tf:
        for rel in files:
            src = ROOT / rel
            data = src.read_bytes()
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mtime = int(time.time())
            info.mode = 0o755 if rel.endswith(("fht_qamd.py",)) else 0o644
            tf.addfile(info, io.BytesIO(data))
    tgz = tgz_path.read_bytes()
    sig = sha256_bytes(tgz)
    channel = forced_channel or ("beta" if "-" in ver.split("+")[0] else "stable")
    update = {
        "version": ver,
        "channel": channel,
        "file": name,
        "sha256": sig,
        "size": len(tgz),
        "builtAt": int(time.time() * 1000),
    }
    uj = json.dumps(update, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    (DIST / "update.json").write_bytes(uj)
    sums = "%s  %s\n%s  update.json\n" % (sig, name, sha256_bytes(uj))
    (DIST / "SHA256SUMS").write_text(sums, encoding="utf-8")
    print("release", ver, channel, "->", tgz_path.name, len(tgz), "bytes")
    print("sha256", sig)


if __name__ == "__main__":
    main()
