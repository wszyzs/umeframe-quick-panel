#!/usr/bin/env python3
"""Apply or regenerate the Quick Panel source patch without requiring a Git repo.

Normal use (Linux):
    python3 device/patch/apply_qp.py [--check] CLEAN_SOURCE_ROOT

Developer-only patch regeneration:
    python3 device/patch/apply_qp.py --generate PRISTINE MODIFIED
"""

from __future__ import annotations

import argparse
import difflib
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

TRACKED_FILES = (
    "drivers/steamvr/driver_fht.cpp",
    "src/daemon/trackerd.cpp",
    "src/backends/backend.h",
    "src/backends/umetrack/umetrack_backend.cpp",
    "src/common/qp_boost.h",
    "src/common/qp_config_watch.h",
)

PATCH_NAME = "quick-panel-zymooll.patch"
SCRIPT_DIR = Path(__file__).resolve().parent
PATCH_PATH = SCRIPT_DIR / PATCH_NAME


def fail(message: str, code: int = 1):
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(code)


def ensure_not_elevated():
    geteuid = getattr(os, "geteuid", None)
    getuid = getattr(os, "getuid", None)
    if (callable(geteuid) and geteuid() == 0) or (callable(getuid) and getuid() == 0):
        fail("Refusing to run as root or while elevated. Run this command as a normal user without sudo.")


def resolve_directory(raw: str, label: str) -> Path:
    path = Path(raw).expanduser()
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        fail(f"{label} does not exist: {raw}")
    if not resolved.is_dir():
        fail(f"{label} is not a directory: {raw}")
    return resolved


def read_optional_source_file(path: Path):
    try:
        if path.is_symlink():
            fail(f"Refusing to read symlinked source file: {path}")
        if not path.exists():
            return None
        if not path.is_file():
            fail(f"Expected a regular file but found something else: {path}")
        return path.read_bytes().decode("utf-8", "surrogateescape")
    except OSError as exc:
        fail(f"Could not read {path}: {exc}")


def write_atomic_bytes(path: Path, data: bytes, mode=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except OSError as exc:
        fail(f"Could not write {path}: {exc}")
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass


def build_file_patch(rel: str, old, new) -> str:
    if old is None and new is None:
        return ""

    old_exists = old is not None
    new_exists = new is not None
    if old_exists and new_exists and old == new:
        return ""

    out = [f"diff --git a/{rel} b/{rel}\n"]
    if not old_exists and new_exists:
        out.append("new file mode 100644\n")
    elif old_exists and not new_exists:
        out.append("deleted file mode 100644\n")

    old_lines = old.splitlines(keepends=True) if old_exists else []
    new_lines = new.splitlines(keepends=True) if new_exists else []
    fromfile = f"a/{rel}" if old_exists else "/dev/null"
    tofile = f"b/{rel}" if new_exists else "/dev/null"

    diff_lines = difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile=fromfile,
        tofile=tofile,
        lineterm="\n",
    )
    for line in diff_lines:
        if line.endswith("\n"):
            out.append(line)
        else:
            out.append(line)
            out.append("\n\\ No newline at end of file\n")
    return "".join(out)


def generate_patch(pristine_arg: str, modified_arg: str) -> int:
    pristine = resolve_directory(pristine_arg, "PRISTINE source root")
    modified = resolve_directory(modified_arg, "MODIFIED source root")

    chunks = []
    changed = []
    for rel in TRACKED_FILES:
        old = read_optional_source_file(pristine / rel)
        new = read_optional_source_file(modified / rel)
        if old == new:
            continue
        chunk = build_file_patch(rel, old, new)
        if chunk:
            chunks.append(chunk)
            changed.append(rel)

    if not changed:
        fail("No differences found in the exact tracked files; refusing to write an empty patch.")

    patch_bytes = "".join(chunks).encode("utf-8", "surrogateescape")
    write_atomic_bytes(PATCH_PATH, patch_bytes, mode=0o644)
    print(f"Generated {PATCH_PATH} with {len(changed)} changed file(s).")
    for rel in changed:
        print(f"  {rel}")
    return 0


def find_git() -> str:
    git = shutil.which("git")
    if not git:
        fail("Git was not found on PATH. Install Git; a Git repository is not required, only the git apply command.")
    return git


def apply_args(patch_path: Path, *options: str):
    return [*options, "--ignore-whitespace", "-p1", str(patch_path)]


def run_git_apply(git: str, root: Path, apply_args):
    cmd = [git, "apply", *apply_args]
    env = os.environ.copy()
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("LC_ALL", "C")
    try:
        return subprocess.run(
            cmd,
            cwd=str(root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as exc:
        fail(f"Could not run {' '.join(shlex.quote(part) for part in cmd)}: {exc}")


def format_process_output(proc) -> str:
    chunks = [f"exit code {proc.returncode}"]
    if proc.stdout and proc.stdout.strip():
        chunks.append("stdout:\n" + proc.stdout.strip())
    if proc.stderr and proc.stderr.strip():
        chunks.append("stderr:\n" + proc.stderr.strip())
    if len(chunks) == 1:
        chunks.append("(no output)")
    return "\n".join(chunks)


def indented(text: str, prefix: str = "  ") -> str:
    return "\n".join(prefix + line for line in text.splitlines())


def validate_patch_paths(patch_path: Path):
    try:
        text = patch_path.read_bytes().decode("utf-8", "surrogateescape")
    except OSError as exc:
        fail(f"Could not read patch file {patch_path}: {exc}")

    seen = []
    for line in text.splitlines():
        if not line.startswith("diff --git "):
            continue
        rest = line[len("diff --git "):].strip()
        parts = rest.split()
        if len(parts) != 2 or not parts[0].startswith("a/") or not parts[1].startswith("b/"):
            fail(f"Patch has an invalid Git diff header: {line!r}")
        left = parts[0][2:]
        right = parts[1][2:]
        if left != right:
            fail(f"Patch renames files, which is not allowed: {left!r} -> {right!r}")
        if left not in TRACKED_FILES:
            allowed = "\n".join(f"  {item}" for item in TRACKED_FILES)
            fail(f"Patch touches an unexpected file: {left!r}\nAllowed files:\n{allowed}")
        seen.append(left)

    if not seen:
        fail(
            f"Patch file {patch_path} has no Git-style 'diff --git a/... b/...' headers; "
            "refusing to apply."
        )
    return tuple(dict.fromkeys(seen))


def snapshot_tracked(root: Path):
    snapshot = {}
    for rel in TRACKED_FILES:
        path = root / rel
        try:
            if path.is_symlink():
                fail(f"Refusing to patch symlinked tracked path: {path}")
            if path.exists():
                if not path.is_file():
                    fail(f"Tracked path is not a regular file: {path}")
                data = path.read_bytes()
                mode = stat.S_IMODE(path.stat().st_mode)
                snapshot[rel] = (True, data, mode)
            else:
                snapshot[rel] = (False, None, None)
        except OSError as exc:
            fail(f"Could not snapshot {path}: {exc}")
    return snapshot


def restore_tracked(root: Path, snapshot):
    had_error = False
    for rel, (existed, data, mode) in snapshot.items():
        path = root / rel
        try:
            if existed:
                write_atomic_bytes(path, data, mode=mode)
            else:
                if path.is_symlink() or path.exists():
                    if path.is_dir() and not path.is_symlink():
                        print(
                            f"WARNING: cannot restore missing file because a directory exists at {path}",
                            file=sys.stderr,
                        )
                        had_error = True
                    else:
                        path.unlink()
        except SystemExit:
            had_error = True
        except OSError as exc:
            print(f"WARNING: could not restore {path}: {exc}", file=sys.stderr)
            had_error = True
    if had_error:
        print("WARNING: one or more tracked files could not be restored; inspect the source tree.", file=sys.stderr)


def build_normalized_tree(snapshot, patch_path: Path, temp_root: Path):
    stage_root = temp_root / "source"
    stage_root.mkdir()
    for rel, (existed, data, _mode) in snapshot.items():
        if not existed:
            continue
        path = stage_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.replace(b"\r\n", b"\n"))

    try:
        patch_data = patch_path.read_bytes()
    except OSError as exc:
        fail(f"Could not read patch file {patch_path}: {exc}")
    normalized_patch = temp_root / patch_path.name
    normalized_patch.write_bytes(patch_data.replace(b"\r\n", b"\n"))
    return stage_root, normalized_patch


def write_applied_tree(stage_root: Path, root: Path, tracked_paths, snapshot):
    try:
        for rel in tracked_paths:
            staged = stage_root / rel
            target = root / rel
            if staged.exists():
                if staged.is_symlink() or not staged.is_file():
                    fail(f"Patch produced a non-regular file: {rel}")
                data = staged.read_bytes()
                existed, _old_data, old_mode = snapshot[rel]
                mode = old_mode if existed else 0o644
                write_atomic_bytes(target, data, mode=mode)
            elif target.is_symlink() or target.exists():
                target.unlink()
    except BaseException:
        restore_tracked(root, snapshot)
        raise


def apply_patch(root: Path, patch_path: Path, check_only: bool) -> int:
    if not patch_path.is_file():
        fail(
            f"Patch file not found: {patch_path}\n"
            "Generate it with the developer command:\n"
            f"  python {Path(__file__).as_posix()} --generate PRISTINE MODIFIED"
        )

    tracked_paths = validate_patch_paths(patch_path)
    git = find_git()
    snapshot = snapshot_tracked(root)

    forward = run_git_apply(git, root, apply_args(patch_path, "--check"))
    reverse = run_git_apply(git, root, apply_args(patch_path, "--reverse", "--check"))

    if forward.returncode == 0 and reverse.returncode == 0:
        fail("Patch state is ambiguous: both forward and reverse checks succeeded. Refusing to modify the source tree.")

    if forward.returncode != 0 and reverse.returncode == 0:
        print(f"OK: {PATCH_NAME} is already fully applied in {root}; nothing to do.")
        return 0

    if forward.returncode == 0 and reverse.returncode != 0:
        if check_only:
            print(f"OK: {PATCH_NAME} can be applied cleanly to {root}.")
            return 0

        applied = run_git_apply(git, root, apply_args(patch_path))
        if applied.returncode != 0:
            restore_tracked(root, snapshot)
            fail(
                "git apply failed; rolled back the tracked files to their previous state.\n"
                + indented(format_process_output(applied))
            )

        verified = run_git_apply(git, root, apply_args(patch_path, "--reverse", "--check"))
        if verified.returncode != 0:
            restore_tracked(root, snapshot)
            fail(
                "git apply reported success but the post-apply reverse check failed; "
                "rolled back the tracked files.\n"
                + indented(format_process_output(verified))
            )

        print(f"Applied {PATCH_NAME} to {root}.")
        return 0

    with tempfile.TemporaryDirectory(prefix="qp-apply-") as temp_dir:
        stage_root, normalized_patch = build_normalized_tree(snapshot, patch_path, Path(temp_dir))
        normalized_forward = run_git_apply(
            git, stage_root, apply_args(normalized_patch, "--check")
        )
        normalized_reverse = run_git_apply(
            git, stage_root, apply_args(normalized_patch, "--reverse", "--check")
        )

        if normalized_forward.returncode == 0 and normalized_reverse.returncode == 0:
            fail(
                "Patch state is ambiguous after LF line-ending normalization: both forward and "
                "reverse checks succeeded. Refusing to modify the source tree."
            )

        if normalized_forward.returncode != 0 and normalized_reverse.returncode == 0:
            print(f"OK: {PATCH_NAME} is already fully applied in {root}; nothing to do.")
            return 0

        if normalized_forward.returncode == 0 and normalized_reverse.returncode != 0:
            if check_only:
                print(
                    f"OK: {PATCH_NAME} can be applied cleanly to {root} "
                    "after LF line-ending normalization."
                )
                return 0

            applied = run_git_apply(git, stage_root, apply_args(normalized_patch))
            if applied.returncode != 0:
                fail(
                    "git apply failed in the normalized temporary source tree; "
                    f"the source tree {root} was not modified.\n"
                    + indented(format_process_output(applied))
                )

            verified = run_git_apply(
                git, stage_root, apply_args(normalized_patch, "--reverse", "--check")
            )
            if verified.returncode != 0:
                fail(
                    "git apply reported success in the normalized temporary tree but its "
                    "post-apply reverse check failed; "
                    f"the source tree {root} was not modified.\n"
                    + indented(format_process_output(verified))
                )

            write_applied_tree(stage_root, root, tracked_paths, snapshot)
            final_reverse = run_git_apply(
                git, root, apply_args(normalized_patch, "--reverse", "--check")
            )
            if final_reverse.returncode != 0:
                restore_tracked(root, snapshot)
                fail(
                    "git apply reported success but the post-apply reverse check on the source "
                    "tree failed; rolled back the tracked files.\n"
                    + indented(format_process_output(final_reverse))
                )

            print(
                f"Applied {PATCH_NAME} to {root} using LF-normalized temporary copies "
                "because the source has mixed line endings."
            )
            return 0

    inspect_cmds = (
        f"  cd {shlex.quote(str(root))}\n"
        f"  git apply --check --ignore-whitespace -p1 {shlex.quote(str(patch_path))}\n"
        f"  git apply --reverse --check --ignore-whitespace -p1 {shlex.quote(str(patch_path))}"
    )
    fail(
        "Patch is neither cleanly applicable nor fully applied. "
        "The source tree may be a mixed revision or contain local changes.\n"
        f"Inspect with:\n{inspect_cmds}\n"
        f"Forward check output:\n{indented(format_process_output(forward))}\n"
        f"Reverse check output:\n{indented(format_process_output(reverse))}"
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Apply the sibling quick-panel-zymooll.patch to a clean source tree without requiring a Git repository.",
        usage="python3 device/patch/apply_qp.py [--check] CLEAN_SOURCE_ROOT",
    )
    parser.add_argument("--check", action="store_true", help="verify only; do not modify the source tree")
    parser.add_argument(
        "--generate",
        nargs=2,
        metavar=("PRISTINE", "MODIFIED"),
        help="developer-only: regenerate sibling quick-panel-zymooll.patch from clean PRISTINE and MODIFIED source roots",
    )
    parser.add_argument("source_root", nargs="?", help="CLEAN_SOURCE_ROOT (upstream source tree)")

    args = parser.parse_args(argv)
    ensure_not_elevated()

    if args.generate is not None:
        if args.check or args.source_root is not None:
            parser.error("--generate PRISTINE MODIFIED cannot be combined with --check or CLEAN_SOURCE_ROOT")
        return generate_patch(args.generate[0], args.generate[1])

    if args.source_root is None:
        parser.error("CLEAN_SOURCE_ROOT is required unless --generate is used")

    root = resolve_directory(args.source_root, "CLEAN_SOURCE_ROOT")
    return apply_patch(root, PATCH_PATH, args.check)


if __name__ == "__main__":
    sys.exit(main())
