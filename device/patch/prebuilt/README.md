# Prebuilt patch diffs (device/patch/prebuilt/)

Small `bsdiff` deltas that turn a known pristine UmeFrame binary pair into the
Quick Panel patched pair. Shipped inside the panel package so the settings
patch entry can work offline; the same files are also mirrored to the dedicated
`patches` GitHub Release (asset `patch-index.json` plus the referenced `*.bsdiff`
assets).

> **Status note**: the diffs checked into this directory are built with
> `flavor: pc-cross-zig-0.14.1` and remain a **development preview**. The
> dedicated `patches` prerelease now carries live
> `flavor: ci-ubuntu-22.04-arm` entries produced by
> `.github/workflows/patch-build.yml`, with Minty entries anchored to the
> official `fht-frame.tar.gz` binaries and NPU-Temp entries anchored to the
> CI-built pristine binaries. Official Minty users should match the CI entry.
> NPU-Temp users who compile natively on the Frame usually produce a different
> pristine hash and therefore degrade gracefully to global mode (per-hand
> controls greyed); whether to publish a canonical NPU-Temp build stays a
> product decision pending.

## CI-built entries

The `patches` GitHub Release is maintained by
`.github/workflows/patch-build.yml` on GitHub's `ubuntu-22.04-arm` runner.
Matrix builds upload artifacts, and one serialized publish job updates the
combined `patch-index.json` and the `flavor: ci-ubuntu-22.04-arm` diff assets.
These entries have `"builtin": false`; the checked-in preview bundle remains
unchanged.

## Files

- `patch-index.json` — index (schema 1) with one entry per variant / version / flavor.
- `diffs/minty-1.2.0-arm64-fht-trackerd.bsdiff` — Minty245/UmeFrame v1.2.0 tracker delta (65.6 KB).
- `diffs/npz-1.2.0-arm64-fht-trackerd.bsdiff` — wszyzs/UmeFrame-NPU-Temp tracker delta (101.0 KB).
- `diffs/driver-arm64.bsdiff` — shared `driver_fht.so` delta (54.7 KB, both variants, identical source).

Total unique payload: 226,724 bytes (~221 KB). All entries were round-trip
verified (`bspatch(pristine, diff) == patched`).

## Entry schema (schema 1)

```json
{
  "schema": 1,
  "entries": [
    {
      "id": "minty-1.2.0-arm64",
      "variant": "minty",            // "minty" (Minty245/UmeFrame) | "npz" (wszyzs/UmeFrame-NPU-Temp)
      "upstream": "Minty245/UmeFrame",
      "version": "v1.2.0",
      "backend": "cpu",              // "cpu" (ONNX Runtime) | "npu" (CDSP HMX + ncnn)
      "arch": "arm64",
      "flavor": "pc-cross-zig-0.14.1",
      "builtin": true,
      "files": {
        "fht-trackerd": {
          "install_path": "bin/fht-trackerd",
          "pristine": {"sha256": "...", "size": 1220024},
          "patched":  {"sha256": "...", "size": 1232736},
          "diff": {"file": "diffs/...", "url": "https://github.com/wszyzs/umeframe-quick-panel/releases/download/patches/...", "sha256": "...", "size": 67208, "gzip_size": 67200}
        },
        "driver_fht.so": {
          "install_path": "driver/fht/bin/linuxarm64/driver_fht.so",
          "pristine": {"sha256": "...", "size": ...},
          "patched":  {"sha256": "...", "size": ...},
          "diff": {"file": "diffs/driver-arm64.bsdiff", "url": "...", "sha256": "...", "size": 56061}
        }
      }
    }
  ]
}
```

## How the panel must use an entry

1. Read the installed `UmeFrame VERSION` (or the source VERSION file) and probe the
   backend (CPU/ORT vs NPU/ncnn-CDSP) — pick the matching entry.
2. Compute `sha256` of the installed binary. It MUST equal `files.<name>.pristine.sha256`.
   If it does not match, **do not apply** — the installed binary was built by a
   different toolchain or modified; fall back to global mode (per-hand stays grey).
3. Verify the diff asset against `diff.sha256`, `bspatch(pristine, diff)`, then verify the
   result equals `patched.sha256` before staging it.
4. Download only stages the patched binaries in the panel's own directory. The
   installed files change only when the user presses 「应用修改并备份」; the backup
   then includes the two binaries so 还原/卸载 restore the original pair.

## Flavor caveat (important)

`flavor` identifies the build recipe whose pristine binaries the diff matches.
The entries currently checked in were built on the author's PC with zig 0.14.1
(`flavor: pc-cross-zig-0.14.1`); they only apply to binaries built by exactly
that recipe. Official Minty releases are built on GitHub `ubuntu-22.04-arm`
(gcc) and have different hashes (e.g. official tracker sha256
`67443ded…c7a7`, 6,313,752 bytes), so CI-generated entries
(`flavor: ci-ubuntu-22.04-arm`) anchor the Minty diff to the official release
binaries and are the ones end users will normally hit. NPU-Temp has no official
release binaries — users build on the Frame with native g++; such binaries are
unlikely to match a CI-built pristine hash, so NPU-Temp entries may fall back
to "not adaptable" unless a canonical NPU-Temp build is distributed.
