# Prebuilt patch diffs (device/patch/prebuilt/)

Small `bsdiff` deltas that turn a known pristine UmeFrame binary pair into the
Quick Panel patched pair. They ship inside the panel package so the settings
patch entry can work offline; the same index schema is also used by the
dedicated `patches` GitHub Release (asset `patch-index.json` plus referenced
`*.bsdiff` assets).

The checked-in entries use `flavor: pc-cross-zig-0.14.1` and were regenerated
with the `QP_PATCH_VERSION=0.7.0` handshake embedded in both patched binaries.
They support:

- `minty` — Minty245/UmeFrame `v1.2.0` (CPU, ONNX Runtime).
- `zymooll` — zymooll/UmeFrame `main` commit `182f3b4b58`
  (version label `1.2.0+cdsp_hmx.182f3b4`; CDSP HMX NPU with automatic
  ncnn_fp16 CPU fallback).

The retired `wszyzs/UmeFrame-NPU-Temp` (`npz`) variant and its prebuilt diff
have been removed.

## CI and native-frame entries

The `patches` GitHub Release is maintained by
`.github/workflows/patch-build.yml` on GitHub's `ubuntu-22.04-arm` runner.
Matrix builds upload artifacts, and one serialized publish job updates the
combined `patch-index.json` and `flavor: ci-ubuntu-22.04-arm` diff assets.
These entries have `"builtin": false`; the checked-in zig-built entries remain
separate because their pristine hashes come from a different toolchain.

- Minty CI entries are anchored to the official `fht-frame.tar.gz` binaries.
- zymooll has no GitHub releases and upstream builds on the Frame, so the CI
  `ci-ubuntu-22.04-arm` entry is a secondary toolchain match.
- Native Frame builds (`frame_install.sh`, g++/aarch64) have different pristine
  hashes. They are recorded as `flavor: frame-native` entries in the `patches`
  release index, without replacing the CI entries (`builtin: false`, so they
  are downloaded from that release and are not part of this zig-built bundle).

The published `frame-native` entry for zymooll main commit `182f3b4b58` was
built natively on Steam Frame with GCC 15.2.1, CMake 4.2.3, SteamOS build
`20261214.6153315`, ONNX Runtime 1.23.1 and ncnn 20261020:

- tracker: pristine
  `4c0bc5015d684c21c3de11272b7376a7e90f1ae861fcaecc544c1766ebd3b545`
  (6,053,328 B) → patched
  `423c6ac4dc24391db080c2c22abb863775775b21f2bc90b5c5b913bd05c45104`
  (6,124,480 B); diff
  `zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-fht-trackerd.bsdiff`
  (181,683 B, SHA-256
  `0086be89ef682d327e6aafda0ae11d18b34bf43a6376824e1528bde1353ae352`).
- driver: pristine
  `7daf372349c133eaaf3996c6a15a96300e9476215d78cec89b5a1c983f8659fa`
  (371,296 B) → patched
  `494956ae179bdb4fa85a52a5be2a80bb982864d325ff2a263961388614db54ae`
  (371,792 B); diff
  `zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-driver_fht.so.bsdiff`
  (30,864 B, SHA-256
  `301dd8d45e95d05143476d5c593e20e0f8ccf0747143f962d96275f0c88c3232`).
- both patched binaries contain `QP_PATCH_VERSION=0.7.0` once and no `0.6.7`;
  both diffs round-trip with `bsdiff4` and the daemon's pure-Python `bspatch`.

The daemon always gates application on the installed binary's SHA-256. Version
and variant are display/metadata fields; a mismatching hash is never patched.

## Files

- `patch-index.json` — schema 1 index with one builtin entry for `minty` and
  one for `zymooll` (`flavor: pc-cross-zig-0.14.1`).
- `diffs/minty-1.2.0-arm64-fht-trackerd.bsdiff` — Minty tracker delta (67,231 B).
- `diffs/driver-arm64.bsdiff` — Minty `driver_fht.so` delta (56,075 B).
- `diffs/zymooll-1.2.0-arm64-fht-trackerd.bsdiff` — zymooll tracker delta
  (103,732 B).
- `diffs/zymooll-1.2.0-arm64-driver_fht.so.bsdiff` — zymooll driver delta
  (62,595 B).

Unique checked-in payload: 289,633 bytes (~282.8 KB). All four entries were
round-trip verified (`bspatch(pristine, diff) == patched`), and both patched
binaries for each variant contain `QP_PATCH_VERSION=0.7.0` (none contain the
old `0.6.7` marker).

## Entry schema (schema 1)

```json
{
  "schema": 1,
  "flavor": "pc-cross-zig-0.14.1",
  "entries": [
    {
      "id": "zymooll-1.2.0-cdsp_hmx.182f3b4-arm64",
      "variant": "zymooll",          // "minty" | "zymooll"
      "upstream": "zymooll/UmeFrame",
      "version": "1.2.0+cdsp_hmx.182f3b4",
      "backend": "npu",              // "cpu" (ONNX Runtime) | "npu" (CDSP HMX + ncnn fallback)
      "arch": "arm64",
      "flavor": "pc-cross-zig-0.14.1",
      "builtin": true,
      "files": {
        "fht-trackerd": {
          "install_path": "bin/fht-trackerd",
          "pristine": {"sha256": "...", "size": 3720792},
          "patched":  {"sha256": "...", "size": 3735024},
          "diff": {
            "file": "diffs/zymooll-1.2.0-arm64-fht-trackerd.bsdiff",
            "url": "https://github.com/wszyzs/umeframe-quick-panel/releases/download/patches/zymooll-1.2.0-arm64-fht-trackerd.bsdiff",
            "sha256": "...",
            "size": 103732,
            "gzip_size": 103713
          }
        },
        "driver_fht.so": {
          "install_path": "driver/fht/bin/linuxarm64/driver_fht.so",
          "pristine": {"sha256": "...", "size": 1088736},
          "patched":  {"sha256": "...", "size": 1093312},
          "diff": {
            "file": "diffs/zymooll-1.2.0-arm64-driver_fht.so.bsdiff",
            "url": "https://github.com/wszyzs/umeframe-quick-panel/releases/download/patches/zymooll-1.2.0-arm64-driver_fht.so.bsdiff",
            "sha256": "...",
            "size": 62595,
            "gzip_size": 62605
          }
        }
      }
    }
  ]
}
```

## How the panel must use an entry

1. Read the installed `UmeFrame VERSION` if present (zymooll upstream has no
   `VERSION` file; the hash remains authoritative) and probe the backend.
2. Compute `sha256` of the installed binary. It MUST equal
   `files.<name>.pristine.sha256` and its size (when provided). If it does not
   match, **do not apply** and fall back to global mode (per-hand stays grey).
3. Verify the diff asset against `diff.sha256`, `bspatch(pristine, diff)`, then
   verify the result equals `patched.sha256` and `patched.size` before staging.
4. Download only stages the patched binaries in the panel's own directory. The
   installed files change only when the user presses 「应用修改并备份」; the
   backup includes the two binaries so 还原/卸载 restore the original pair.

## Flavor caveat (important)

`flavor` identifies the build recipe whose pristine binaries the diff matches.
The checked-in zig entries (`flavor: pc-cross-zig-0.14.1`) only apply to
binaries built by exactly that recipe. Official Minty releases are built on
GitHub `ubuntu-22.04-arm` (gcc) and use the CI entries anchored to the official
release hashes. zymooll users normally build natively on the Frame with
`frame_install.sh`; those binaries need a `frame-native` entry and otherwise
degrade safely to global mode.
