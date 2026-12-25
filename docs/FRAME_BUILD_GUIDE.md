# Frame 本机构建指引（0.7.1-beta.1 开发中）

[English](#english) · [返回 README](../README.md) · [PC 辅助安装指引](PC_ASSIST_GUIDE.md)

0.7.0 及更早版本靠预编译差分补丁匹配二进制 SHA-256。每个人在各自 Frame 上编译出的二进制哈希可能不同，差分就对不上。0.7.1 起改为**在 Frame 上直接用源码编译**：面板自动找到或下载 UmeFrame 源码，打上源码补丁、本机编译并安装。产出的二进制天然匹配当前这台 Frame 上安装的 UmeFrame，不再依赖二进制哈希匹配。

## 方式一：面板自动构建（推荐）

1. 把 Quick Panel 更新到 0.7.1-beta.1 或更新版本，在头显里打开 QAM，进入面板设置。
2. 点击**「构建安装单手补丁」**。面板会自动完成源码准备、打补丁、编译、备份、安装和校验，不需要电脑，也不需要手动敲命令。
3. 面板按以下优先级自动寻找源码：
   1. **已安装的源码目录** `~/.local/share/frame-hand-tracking/src/`：如果源码存在且与当前 UmeFrame 版本匹配，直接使用，**零下载**。
   2. **离线放置目录** `~/.local/share/umeframe-quick-panel/ume-src/`：见[PC 辅助安装指引](PC_ASSIST_GUIDE.md)。
   3. **联网自动下载**：依次尝试 `gh-proxy.com` → `hk.gh-proxy.com` → GitHub 官方，失败自动切换。
   4. 都不可用（离线且没有放置源码）时，面板提示把源码放进上面的 `ume-src/` 目录。
4. Frame 已由官方 UmeFrame 安装配好编译依赖（CMake、编译器、ONNX Runtime、ncnn 等），无需额外装包。实测编译约 **26 秒**，另加下载源码的时间。
5. 构建前会先备份原版 `driver_fht.so` 与 `fht-trackerd`；安装后校验结果并重启相关服务。还原、卸载照旧按备份回滚二进制与配置。
6. 下载与编译产生的临时文件由面板自动清理，不需要手动处理。离线放置目录里的源码在构建成功后也可以自行删除。

> 以普通用户 `steamos` 使用面板即可，不要在 `root` 下运行。

## 方式二：手动命令回退

面板自动构建失败或希望自己操作时，按下面的步骤在 Frame 上编译。思路与面板相同：先给干净的 UmeFrame 源码打补丁，再交给 UmeFrame 官方的 `frame_install.sh` 编译安装。

### 1. 准备干净的 UmeFrame 源码

源码必须与 Frame 上已安装的 UmeFrame 版本一致。`zymooll/UmeFrame` 的 `main` 源码包可以从下面的地址之一下载（详见[镜像与自动切换](#镜像与自动切换)）：

```bash
# 官方
curl -fL -o ~/UmeFrame-main.tar.gz https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz
# 或任选镜像（把官方完整 URL 接在镜像前缀后面）
curl -fL -o ~/UmeFrame-main.tar.gz https://gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz
curl -fL -o ~/UmeFrame-main.tar.gz https://hk.gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz
```

已经能用 `~/UmeFrame-src` 或 `~/.local/share/frame-hand-tracking/src/` 里的源码也可以直接使用；如果不确定是否干净，重新解压一份新源码最稳妥。

```bash
mkdir -p ~/ume-src-work
tar xzf ~/UmeFrame-main.tar.gz -C ~/ume-src-work --strip-components=1
```

### 2. 应用 Quick Panel 源码补丁

使用面板自带的 [`apply_qp.py`](../device/patch/apply_qp.py)。它支持 `zymooll/UmeFrame`（默认使用 `quick-panel-zymooll.patch`）与 `Minty245/UmeFrame` v1.2.0（`quick-panel-minty.patch`）。

```bash
cd ~/.local/share/umeframe-quick-panel   # 面板安装目录

# 只检查，不写入
python3 device/patch/apply_qp.py --check ~/ume-src-work

# 应用源码补丁（幂等）
python3 device/patch/apply_qp.py ~/ume-src-work
```

如果提示补丁无法干净应用，通常说明源码不是对应版本或目录里混有旧补丁；换一份干净源码重试。详细说明见 [`device/patch/README.md`](../device/patch/README.md)。

### 3. 用官方 `frame_install.sh` 本机编译安装

`frame_install.sh` 是 UmeFrame 官方安装脚本，会从源码包在 Frame 上编译并安装到 `~/.local/share/frame-hand-tracking/`。把打好补丁的源码重新打包，再交给它安装：

```bash
tar -czf ~/UmeFrame-qp-src.tar.gz -C ~/ume-src-work .
bash ~/ume-src-work/installer/frame_install.sh install ~/UmeFrame-qp-src.tar.gz
```

如果源码包里没有 `installer/frame_install.sh`，可从 UmeFrame 官方 Release 下载 `frame_install.sh` 后执行：

```bash
curl -fL -o ~/frame_install.sh https://github.com/Minty245/UmeFrame/releases/latest/download/frame_install.sh
bash ~/frame_install.sh install ~/UmeFrame-qp-src.tar.gz
```

安装脚本会复用官方安装已有的编译依赖，在 Frame 上直接编译，实测约 26 秒。完成后重启 `steamvr.service`（脚本带 `--restart-steamvr` 时自动重启），打开面板应不再显示构建入口，单侧强制/永久开关可用。

### 4. 验证与回滚

```bash
# 源码应显示已完整应用
python3 ~/.local/share/umeframe-quick-panel/device/patch/apply_qp.py --check ~/ume-src-work

# 两个二进制都应包含单侧补丁标记
ROOT="$HOME/.local/share/frame-hand-tracking"
grep -c hand_off_left "$ROOT/driver/fht/bin/linuxarm64/driver_fht.so"
grep -c hand_force_left "$ROOT/bin/fht-trackerd"
```

- 面板里的**还原 / 卸载**仍会按备份恢复配置与被替换的二进制；构建前建立的备份保持有效。
- 手动 `frame_install.sh` 安装不会代替面板备份。若想保留一份可手动回退的原版二进制，安装前可自行复制一份 `driver/fht` 与 `bin/fht-trackerd`。
- 更新 UmeFrame 后，旧的源码补丁产物可能不再匹配；重新点击「构建安装单手补丁」即可按新源码重新构建。

## 镜像与自动切换

源码下载链接格式统一为前缀改写：`https://<镜像域名>/<原始 GitHub 完整 URL>`。发布资产与源码归档都适用；例如下载 zymooll 源码包：

| 顺序 | 来源 | 下载地址 | 说明 |
| --- | --- | --- | --- |
| 1 | gh-proxy.com | `https://gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` | 大陆实测最快且稳定，发布资产与源码包均支持 |
| 2 | hk.gh-proxy.com | `https://hk.gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` | 同一运营方的香港节点，作为备用入口 |
| 3 | GitHub 官方 | `https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` | 最终回退，始终可用时优先使用官方源 |

面板联网下载时按上表顺序自动尝试，某个来源连接超时、返回 HTTP 错误、返回的不是有效源码包或内容校验失败，就自动换下一个来源，不需要手动切换。连接阶段使用较短超时（约 5 秒），但不会用 5 秒截断整个下载；下载中长时间无数据才会判定失败。

镜像说明：`gh-proxy.com` 与 `hk.gh-proxy.com` 是同一运营方的两个入口（GitHub 加速代理，长期公开提供 GitHub 发布资产与归档转发）。测试中其他候选（`mirror.ghproxy.com`、`ghfast.top`、`github.kkgithub.com`、`gh.llkk.cc`、`github.moeyy.xyz`、`gitclone.com`、`ghproxy.net`）在测试机上存在证书断开、超时、502、域名停放或速度不稳定等问题，因此未列入默认来源。`gh.llkk.cc` 会返回 HTTP 200 的域名停放页面，所以面板不会只看状态码，而会校验下载内容。

> 源码 `main` 分支会随上游更新，校验值以官方当时公布为准。

---

## English

0.7.0 and earlier shipped prebuilt binary diffs matched by the pristine binary SHA-256. Because every Frame can be compiled differently, those hashes may not match. Starting with 0.7.1 the panel **builds from source on the Frame itself**: it finds or downloads the UmeFrame source, applies the Quick Panel source patch, compiles locally, backs up the original binaries, installs the result and verifies it. The binaries always match the UmeFrame installed on that Frame, so binary hash matching is no longer needed.

### Automatic build from the panel (recommended)

1. Update Quick Panel to 0.7.1-beta.1 or newer, open QAM in the headset and go to the panel settings.
2. Press **"Build & Install Single-Hand Patch"** (`构建安装单手补丁`). The panel handles source discovery, patching, compiling, backup, installation and verification. No PC or terminal is required.
3. Source priority:
   1. Installed source at `~/.local/share/frame-hand-tracking/src/` — used directly with zero download when it matches the installed UmeFrame version.
   2. Offline drop folder `~/.local/share/umeframe-quick-panel/ume-src/` — see the [PC assisted install guide](PC_ASSIST_GUIDE.md).
   3. Online download: `gh-proxy.com` → `hk.gh-proxy.com` → official GitHub, with automatic failover.
   4. If offline and no dropped source exists, the panel shows a hint to put the source into `ume-src/`.
4. The official UmeFrame install already provides the build dependencies (CMake, compiler, ONNX Runtime, ncnn). Measured build time on the Frame is about **26 seconds**, plus source download time.
5. The panel backs up the original `driver_fht.so` and `fht-trackerd` before installing, verifies the result and restarts the services. Restore and Uninstall keep rolling back configuration and binaries from the backup.
6. Temporary download/build files are cleaned up automatically. You may delete the source you copied into the offline drop folder after a successful build.

### Manual command fallback

If the automatic build fails, run the same steps by hand as user `steamos`:

```bash
# 1. Fetch a clean source tree matching the installed UmeFrame (official or mirror URL)
curl -fL -o ~/UmeFrame-main.tar.gz https://gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz
mkdir -p ~/ume-src-work && tar xzf ~/UmeFrame-main.tar.gz -C ~/ume-src-work --strip-components=1

# 2. Apply the Quick Panel source patch (idempotent; --check only inspects)
cd ~/.local/share/umeframe-quick-panel
python3 device/patch/apply_qp.py --check ~/ume-src-work
python3 device/patch/apply_qp.py ~/ume-src-work

# 3. Repack the patched tree and let UmeFrame's official installer build it on the Frame
tar -czf ~/UmeFrame-qp-src.tar.gz -C ~/ume-src-work .
bash ~/ume-src-work/installer/frame_install.sh install ~/UmeFrame-qp-src.tar.gz
```

`frame_install.sh` is part of the UmeFrame source (`installer/frame_install.sh`); if missing, download it from the UmeFrame release. It compiles in place using the dependencies from the official install (about 26 s). For `Minty245/UmeFrame` v1.2.0, apply `quick-panel-minty.patch` as documented in [`device/patch/README.md`](../device/patch/README.md).

Verify with `apply_qp.py --check` and by grepping the installed binaries for `hand_off_left` and `hand_force_left`. Restore/Uninstall in the panel continue to use the backup; a manual `frame_install.sh` run does not replace the panel backup, so keep copies of `driver/fht` and `bin/fht-trackerd` if you want your own manual rollback.

### Mirrors and failover

Rewrite pattern: `https://<mirror>/<full original GitHub URL>` (works for release assets and archive tarballs).

| Order | Source | URL for the zymooll source archive |
| --- | --- | --- |
| 1 | gh-proxy.com | `https://gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |
| 2 | hk.gh-proxy.com | `https://hk.gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |
| 3 | GitHub official | `https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |

The daemon tries these in order and moves to the next source on connection timeout, HTTP error, invalid archive or failed content verification. It uses a short connect timeout (~5 s) without capping the whole transfer at 5 s. `gh-proxy.com` and `hk.gh-proxy.com` are two endpoints of the same long-running GitHub proxy project. Other candidates tested (`mirror.ghproxy.com`, `ghfast.top`, `github.kkgithub.com`, `gh.llkk.cc`, `github.moeyy.xyz`, `gitclone.com`, `ghproxy.net`) showed TLS failures, timeouts, 502s, parked-domain HTML or unstable speed from the test machine. In particular `gh.llkk.cc` returns HTTP 200 with a parked-domain page, so status code alone is never trusted.
