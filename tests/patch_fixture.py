"""Test helpers: build synthetic BSDIFF40 deltas and patch-index fixtures.

Shared by tests/test_patch.py and tools/browser_test.py. Pure stdlib (bz2); the
encoder is deliberately simple (it only needs to produce valid BSDIFF40 files
that the production bspatch() consumer can apply).
"""
import bz2
import hashlib
import json


def encode_offt(value: int) -> bytes:
    """bsdiff off_t: 7 little-endian magnitude bytes + sign bit in the top bit of byte 7."""
    negative = value < 0
    mag = -value if negative else value
    if mag >= (1 << 63):
        raise ValueError("off_t overflow")
    raw = bytearray(mag.to_bytes(8, "little"))
    if negative:
        raw[7] |= 0x80
    return bytes(raw)


def pack_bsdiff(ctrl_triples, diff_bytes: bytes, extra_bytes: bytes, new_size: int) -> bytes:
    ctrl = b"".join(encode_offt(x) + encode_offt(y) + encode_offt(z) for (x, y, z) in ctrl_triples)
    ctrl_z = bz2.compress(ctrl)
    diff_z = bz2.compress(diff_bytes)
    extra_z = bz2.compress(extra_bytes)
    return (b"BSDIFF40" + encode_offt(len(ctrl_z)) + encode_offt(len(diff_z))
            + encode_offt(new_size) + ctrl_z + diff_z + extra_z)


def bsdiff_encode(old: bytes, new: bytes) -> bytes:
    """Minimal valid delta: one diff block over the common prefix, extra for the tail."""
    common = min(len(old), len(new))
    diff = bytes((new[i] - old[i]) & 0xFF for i in range(common))
    extra = new[common:]
    triples = [(common, len(extra), 0)]
    return pack_bsdiff(triples, diff, extra, len(new))


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_hash(rel, old_tracker: bytes, new_tracker: bytes, old_driver: bytes, new_driver: bytes,
              diff_dir_rel="diffs", url_base=None, tamper=None):
    """Build one entry's files dict; writes diff files next to a `diffs` subdir later."""
    tamper = tamper or {}
    files = {}
    specs = (
        ("fht-trackerd", "bin/fht-trackerd", old_tracker, new_tracker),
        ("driver_fht.so", "driver/fht/bin/linuxarm64/driver_fht.so", old_driver, new_driver),
    )
    diffs = {}
    for name, install_path, old, new in specs:
        diff = bsdiff_encode(old, new)
        if tamper.get("diff_" + name):
            diff = tamper["diff_" + name](diff)
        fname = "test-%s.bsdiff" % name
        diffs[f"{diff_dir_rel}/{fname}"] = diff
        patched = new
        patched_sha = sha256(patched)
        if tamper.get("patched_sha_" + name):
            patched_sha = tamper["patched_sha_" + name]
        files[name] = {
            "install_path": install_path,
            "pristine": {"sha256": sha256(old), "size": len(old)},
            "patched": {"sha256": patched_sha, "size": len(patched)},
            "diff": {
                "file": f"{diff_dir_rel}/{fname}",
                "url": ((url_base.rstrip("/") + "/" + fname) if url_base else
                        "https://github.com/wszyzs/umeframe-quick-panel/releases/download/patches/" + fname),
                "sha256": sha256(diff),
                "size": len(diff),
                "gzip_size": len(bz2.compress(diff)),
            },
        }
    return files, diffs


def make_entry(old_tracker, new_tracker, old_driver, new_driver, entry_id="test-1.2.0-arm64",
               variant="zymooll", version="1.2.0", backend="npu", flavor="test-flavor", builtin=True,
               upstream="zymooll/UmeFrame",
               url_base=None, tamper=None, diff_dir_rel="diffs"):
    files, diffs = file_hash("", old_tracker, new_tracker, old_driver, new_driver,
                             diff_dir_rel=diff_dir_rel, url_base=url_base, tamper=tamper)
    entry = {
        "id": entry_id, "variant": variant, "upstream": upstream, "version": version,
        "backend": backend, "arch": "arm64", "flavor": flavor, "builtin": builtin, "files": files,
    }
    return entry, diffs


def write_prebuilt(prebuilt_dir, entries, diffs, flavor="test-flavor"):
    prebuilt_dir.mkdir(parents=True, exist_ok=True)
    for rel, data in diffs.items():
        path = prebuilt_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    index = {"schema": 1, "generated": "2026-01-01T00:00:00Z", "flavor": flavor, "entries": entries}
    (prebuilt_dir / "patch-index.json").write_text(json.dumps(index, indent=2), encoding="utf-8")
    return index
