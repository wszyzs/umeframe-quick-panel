# Prebuilt patch diffs (device/patch/prebuilt/)

Small `bsdiff` deltas that turn a real, known pristine UmeFrame binary pair
into the Quick Panel `QP_PATCH_VERSION=0.7.0` patched pair. They ship inside the
panel package so Settings can apply a matching patch offline without compiling
UmeFrame.

The bundle contains two `builtin: true` entries, chosen to match the binaries
real 1.2.0 users actually have:

1. **Minty245 v1.2.0 — `ci-ubuntu-22.04-arm`**: anchored to the official
   `fht-frame.tar.gz` release binaries (`fht-trackerd` 6,313,752 B / driver
   334,992 B). The patched side is built by `.github/workflows/patch-build.yml`
   on Ubuntu 22.04 ARM with the official `quick-panel-minty.patch`.
2. **zymooll/UmeFrame main@182f3b4b58 — `frame-native`**: version label
   `1.2.0+cdsp_hmx.182f3b4`, anchored to the binaries installed natively on a
   Steam Frame with `frame_install.sh` (GCC 15.2.1, CMake 4.2.3, SteamOS build
   `20261214.6153315`, ONNX Runtime 1.23.1, ncnn 20261020).

The retired `wszyzs/UmeFrame-NPU-Temp` (`npz`) variant is unsupported. The
earlier `pc-cross-zig-0.14.1` preview diffs matched no real user deployment and
were removed from the shipped bundle (they remain in git history only).

The remote dedicated prerelease `patches` additionally carries a secondary
zymooll `ci-ubuntu-22.04-arm` entry. The full remote `patch-index.json`
contains three entries:

- `minty` / `v1.2.0` / `ci-ubuntu-22.04-arm`
- `zymooll` / `1.2.0+cdsp_hmx.182f3b4` / `ci-ubuntu-22.04-arm`
- `zymooll` / `1.2.0+cdsp_hmx.182f3b4` / `frame-native`

The checked-in builtin bundle contains only the first and third entries above;
both are also byte-identical to their corresponding `patches` release assets.
CI gate metadata (`handshake` and `patchSha256`) identifies builds produced
from the current patch file so stale entries are rebuilt and replaced.

## Builtin entries

### Minty v1.2.0 — `ci-ubuntu-22.04-arm`

- `fht-trackerd`: pristine
  `67443ded6ec1fb4f9b0d681867338f64c987bed26ffdd4ea5211509e66ffc7a7`
  (6,313,752 B) → patched
  `3e8f047ff6bb770cf6a9d92aaeba996df16a52a4590b227e0865b38d58ba66ab`
  (6,333,544 B).
  Diff `minty-v1.2.0-arm64-fht-trackerd.bsdiff`, 170,362 B, SHA-256
  `fe6168de8bf4c41e737b6e858feed10097531e7be71cbcb02dd4f152f13c986a`.
- `driver_fht.so`: pristine
  `f0d7b85d661f5a3c6f9c3c1b344b1453747a5b4dc8d21bc1f1e016c0056fd3d0`
  (334,992 B) → patched
  `8074d26480b5b45ce3b8405ea2e0dfe539c0ea5fa22dd52f4963329fb109db5e`
  (344,024 B).
  Diff `minty-v1.2.0-arm64-driver_fht.so.bsdiff`, 26,905 B, SHA-256
  `20123a9ea38adf8c82c9ee8d94e08ca25dc70f0078817f096b793381d44daac3`.

### zymooll main@182f3b4b58 — `frame-native`

- `fht-trackerd`: pristine
  `4c0bc5015d684c21c3de11272b7376a7e90f1ae861fcaecc544c1766ebd3b545`
  (6,053,328 B) → patched
  `423c6ac4dc24391db080c2c22abb863775775b21f2bc90b5c5b913bd05c45104`
  (6,124,480 B).
  Diff `zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-fht-trackerd.bsdiff`,
  181,683 B, SHA-256
  `0086be89ef682d327e6aafda0ae11d18b34bf43a6376824e1528bde1353ae352`.
- `driver_fht.so`: pristine
  `7daf372349c133eaaf3996c6a15a96300e9476215d78cec89b5a1c983f8659fa`
  (371,296 B) → patched
  `494956ae179bdb4fa85a52a5be2a80bb982864d325ff2a263961388614db54ae`
  (371,792 B).
  Diff `zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-driver_fht.so.bsdiff`,
  30,864 B, SHA-256
  `301dd8d45e95d05143476d5c593e20e0f8ccf0747143f962d96275f0c88c3232`.

All four diffs were round-trip verified with both `bsdiff4` and the daemon's
pure-Python `bspatch`. Every reconstructed patched binary contains
`QP_PATCH_VERSION=0.7.0` exactly once and contains no `0.6.7` marker.

## 每个补丁对应的项目适配（Which patch fits which project）

| 差分文件 | 适配项目 | 适配的安装方式 | 风味 |
| --- | --- | --- | --- |
| `minty-v1.2.0-arm64-fht-trackerd.bsdiff` + `minty-v1.2.0-arm64-driver_fht.so.bsdiff` | [Minty245/UmeFrame](https://github.com/Minty245/UmeFrame) v1.2.0（CPU 后端） | 官方 Release 预编译包 `fht-frame.tar.gz` 直接安装的用户 | `ci-ubuntu-22.04-arm`（锚定官方发布二进制） |
| `zymooll-…-frame-native-fht-trackerd.bsdiff` + `zymooll-…-frame-native-driver_fht.so.bsdiff` | [zymooll/UmeFrame](https://github.com/zymooll/UmeFrame) main@`182f3b4b58`（CDSP HMX NPU + CPU 自动回退） | 在 Frame 上用官方 `frame_install.sh` 本机编译安装（GCC 15.2.1 / CMake 4.2.3 / SteamOS `20261214.6153315` / ORT 1.23.1 / ncnn 20261020） | `frame-native`（锚定实机官方流程编译产物） |
| `zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-*.bsdiff`（仅在线 `patches` 发布，不内置） | 同上 zymooll main@`182f3b4b58` | GitHub Actions ubuntu-22.04-arm 云端编译的产物（备用锚点，供未来官方预编译对齐） | `ci-ubuntu-22.04-arm` |

配对规则：追踪器与驱动的两个差分必须成对使用；面板按已装二进制的原版 SHA-256 自动选择唯一匹配条目，哈希对不上就不提供补丁（其它功能正常）。已删除的 `wszyzs/UmeFrame-NPU-Temp` 与 zymooll 旧分支不在适配范围。

## 手动放置补丁（离线 / 下载失败时）

面板「准备/下载适配补丁」优先读内置目录，其次读在线 `patches` 源。若设备离线且内置未命中（例如上游出了新版本），可手动放置：

1. 在能联网的电脑从 [patches 发布页](https://github.com/wszyzs/umeframe-quick-panel/releases/tag/patches) 下载所需 `.bsdiff`（文件名保持不变）与最新 `patch-index.json`。
2. 把 `.bsdiff` 按索引中 `diff.file` 的相对路径放进面板安装目录：
   `~/.local/share/umeframe-quick-panel/patch/prebuilt/diffs/<文件名>`
3. 若条目不在内置索引中，把最新索引包装为远程缓存格式写入
   `~/.config/fht-qam/patch-index-remote.json`：

   ```json
   {"schema": 1, "fetchedAt": <当前毫秒时间戳>, "url": "manual",
    "status": {"checkedAt": <同上>, "ok": true, "error": null, "url": "manual", "entries": <条目数>},
    "index": <patch-index.json 原文>}
   ```

4. 重启 `fht-qam` 用户服务或在设置里点「检查更新」，条目即出现；写入仍需点「应用修改并备份」。

安全说明：放置的文件必须与索引记录的 SHA-256 完全一致，校验不符会被明确拒绝，绝不静默采用；手动放置只影响候选补丁，不会自动修改 UmeFrame 文件。

## Files

- `patch-index.json` — schema 1 builtin index with two entries.
- `diffs/minty-v1.2.0-arm64-fht-trackerd.bsdiff` — 170,362 B.
- `diffs/minty-v1.2.0-arm64-driver_fht.so.bsdiff` — 26,905 B.
- `diffs/zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-fht-trackerd.bsdiff`
  — 181,683 B.
- `diffs/zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-driver_fht.so.bsdiff`
  — 30,864 B.

Unique builtin payload: **409,814 bytes (~400.2 KiB)**.

## Entry schema (schema 1)

```json
{
  "schema": 1,
  "entries": [
    {
      "id": "zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native",
      "variant": "zymooll",          // "minty" | "zymooll"
      "upstream": "zymooll/UmeFrame",
      "version": "1.2.0+cdsp_hmx.182f3b4",
      "backend": "npu",              // "cpu" | "npu"
      "arch": "arm64",
      "flavor": "frame-native",      // "ci-ubuntu-22.04-arm" | "frame-native"
      "builtin": true,
      "handshake": "0.7.0",
      "patchSha256": "fd5c1c765df978c51ff4de9de6f85e2e78bc0eb2d63e8856247ce5ee33366fd7",
      "files": {
        "fht-trackerd": {
          "install_path": "bin/fht-trackerd",
          "pristine": {"sha256": "4c0bc5015d684c21c3de11272b7376a7e90f1ae861fcaecc544c1766ebd3b545", "size": 6053328},
          "patched":  {"sha256": "423c6ac4dc24391db080c2c22abb863775775b21f2bc90b5c5b913bd05c45104", "size": 6124480},
          "diff": {
            "file": "diffs/zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-fht-trackerd.bsdiff",
            "url": "https://github.com/wszyzs/umeframe-quick-panel/releases/download/patches/zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-fht-trackerd.bsdiff",
            "sha256": "0086be89ef682d327e6aafda0ae11d18b34bf43a6376824e1528bde1353ae352",
            "size": 181683,
            "gzip_size": 181707
          }
        },
        "driver_fht.so": {
          "install_path": "driver/fht/bin/linuxarm64/driver_fht.so",
          "pristine": {"sha256": "7daf372349c133eaaf3996c6a15a96300e9476215d78cec89b5a1c983f8659fa", "size": 371296},
          "patched":  {"sha256": "494956ae179bdb4fa85a52a5be2a80bb982864d325ff2a263961388614db54ae", "size": 371792},
          "diff": {
            "file": "diffs/zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-driver_fht.so.bsdiff",
            "url": "https://github.com/wszyzs/umeframe-quick-panel/releases/download/patches/zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-driver_fht.so.bsdiff",
            "sha256": "301dd8d45e95d05143476d5c593e20e0f8ccf0747143f962d96275f0c88c3232",
            "size": 30864,
            "gzip_size": 30861
          }
        }
      }
    }
  ]
}
```

## How the panel must use an entry

1. Read the installed UmeFrame `VERSION` if present (zymooll upstream has no
   `VERSION` file; pristine hashes remain authoritative) and probe the backend.
2. Compute the installed binary's SHA-256 and size. They MUST equal
   `files.<name>.pristine.sha256` and `pristine.size`. Otherwise do not apply
   anything and fall back to global mode.
3. Verify the diff against `diff.sha256`, apply `bspatch(pristine, diff)`, then
   verify `patched.sha256` and `patched.size` before staging.
4. Downloading only stages files under the panel's own directory. Installed
   files change only when the user presses 「应用修改并备份」; backup includes
   both binaries so restore/uninstall reverts the pair.
