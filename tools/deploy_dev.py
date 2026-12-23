#!/usr/bin/env python3
"""Upload the project to a Steam Frame over SSH and run install.sh (user-level, no sudo).

Needs paramiko (`pip install paramiko`). Connection comes from env:
  FHT_QAM_DEPLOY_HOST, FHT_QAM_DEPLOY_USER (default steamos), FHT_QAM_DEPLOY_PASS
"""
import os
import stat
import sys
import time
from pathlib import Path

import paramiko  # noqa: E402

ROOT = Path(r"D:\workingarea\umeframe-quick-panel")
REMOTE = "/home/steamos/umeframe-quick-panel"
SKIP_DIRS = {".tmp", ".deploy-lib", "__pycache__", ".git", "docs"}
SKIP_SUFFIX = {".pyc", ".pyo"}


class _DevSSH:
    @staticmethod
    def connect():
        c = paramiko.SSHClient()
        c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        c.connect(os.environ["FHT_QAM_DEPLOY_HOST"], port=22,
                  username=os.environ.get("FHT_QAM_DEPLOY_USER", "steamos"),
                  password=os.environ["FHT_QAM_DEPLOY_PASS"], timeout=15)
        return c

    @staticmethod
    def run(c, cmd, timeout=60, quiet=False):
        _, stdout, stderr = c.exec_command(cmd, timeout=timeout)
        out = stdout.read().decode("utf-8", "replace")
        err = stderr.read().decode("utf-8", "replace")
        rc = stdout.channel.recv_exit_status()
        if not quiet:
            print("$ " + cmd)
            if out.strip():
                print(out.rstrip())
            if err.strip():
                print("[stderr] " + err.rstrip())
            print("[rc %d]" % rc)
        return rc, out, err


devssh = _DevSSH


def mkdirs(sftp, remote):
    parts = remote.strip("/").split("/")
    cur = ""
    for p in parts:
        cur += "/" + p
        try:
            sftp.stat(cur)
        except IOError:
            sftp.mkdir(cur)


def main():
    c = devssh.connect()
    try:
        sftp = c.open_sftp()
        mkdirs(sftp, REMOTE)
        count = 0
        total = 0
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            rel_dir = os.path.relpath(dirpath, ROOT)
            rdir = REMOTE if rel_dir == "." else REMOTE + "/" + rel_dir.replace("\\", "/")
            mkdirs(sftp, rdir)
            for fn in filenames:
                if os.path.splitext(fn)[1] in SKIP_SUFFIX:
                    continue
                lp = os.path.join(dirpath, fn)
                rp = rdir + "/" + fn
                sftp.put(lp, rp)
                st = os.stat(lp)
                mode = 0o755 if (st.st_mode & stat.S_IXUSR) or fn.endswith((".sh", ".py")) else 0o644
                try:
                    sftp.chmod(rp, mode)
                except Exception:
                    pass
                count += 1
                total += st.st_size
        sftp.close()
        print("uploaded %d files, %.1f MB" % (count, total / 1e6))

        rc, out, err = devssh.run(c, "cd %s && sh install.sh 2>&1 | tail -n 30" % REMOTE, timeout=120, quiet=True)
        print(out)
        if err.strip():
            print(err[-1000:])
        print("install rc", rc)
        time.sleep(1.5)
        for cmd in (
            "systemctl --user is-active fht-qam.service; systemctl --user status fht-qam.service --no-pager -n 5 2>&1 | head -n 12",
            "curl -s --max-time 3 http://127.0.0.1:17872/health; echo; curl -s --max-time 3 http://127.0.0.1:17872/api/state | head -c 1200; echo",
            "tail -n 20 ~/.config/fht-qam/qam.log",
        ):
            devssh.run(c, cmd, timeout=30)
    finally:
        c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
