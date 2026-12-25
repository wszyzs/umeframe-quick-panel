# PC 辅助安装指引（离线 / Frame 联网困难时）

[English](#english) · [返回 README](../README.md) · [Frame 本机构建指引](FRAME_BUILD_GUIDE.md)

适用于 0.7.1-beta.1 起的面板。Frame 连不上 GitHub 或镜像时，可以用能联网的电脑下载 UmeFrame 源码，校验后传到 Frame，再在头显里点一下按钮完成本机构建。整个流程不需要在 Frame 上敲命令。

## 第 1 步：在 PC 上下载 UmeFrame 源码包

源码要与 Frame 上已安装的 UmeFrame 版本一致。`zymooll/UmeFrame` 主分支的源码归档地址如下（三种任选其一，内容相同）：

| 来源 | 下载地址 |
| --- | --- |
| GitHub 官方 | `https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |
| gh-proxy.com 镜像 | `https://gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |
| hk.gh-proxy.com 镜像 | `https://hk.gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |

镜像规则是 `https://<镜像域名>/<原始 GitHub 完整 URL>`，Release 资产与源码归档都适用。面板联网时也按 gh-proxy.com → hk.gh-proxy.com → GitHub 官方的顺序自动切换；PC 手动下载同理，一个打不开就换下一个。

在 PC 上保存为 `UmeFrame-main.tar.gz`：

```bash
# Linux / macOS
curl -fL --retry 3 -o UmeFrame-main.tar.gz https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz
# 若官方很慢或失败，换成镜像地址
curl -fL --retry 3 -o UmeFrame-main.tar.gz https://gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz
```

```powershell
# Windows PowerShell
curl.exe -fL --retry 3 -o UmeFrame-main.tar.gz https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz
```

也可以用浏览器直接打开上面的链接下载。失败时先换镜像或稍后重试；下载得到的应是约 22–24 MB 的 gzip 压缩包。

## 第 2 步：校验 SHA-256 和压缩包完整性

```powershell
# Windows PowerShell
Get-FileHash .\UmeFrame-main.tar.gz -Algorithm SHA256
tar -tzf .\UmeFrame-main.tar.gz > $null
```

```bash
# Linux / macOS
sha256sum UmeFrame-main.tar.gz        # macOS 可用 shasum -a 256
tar -tzf UmeFrame-main.tar.gz > /dev/null && echo archive-ok
```

把算出的 SHA-256 与源码发布方公布的校验值比对。`main` 分支会随上游提交更新，哈希不是固定值；如果手头有 Release 页面或官方公布的摘要，以当前值为准。同时确认压缩包可以正常列出内容，且包内有 `CMakeLists.txt` 与 `src/` 目录。校验不过的包不要传到 Frame。

> 参考：测试时（2026-12）的 `main.tar.gz` 大小为 23,337,441 字节，SHA-256 为 `5672d1556adcc88f62c75848d4b237491444cec72d05d9eb078d952c335bc619`；上游更新后哈希会变化，仅用于核对下载是否完整。

## 第 3 步：通过 SSH / scp 上传到 Frame

Frame 地址以实际为准，示例用 `<frame-ip>`，用户名是 `steamos`。需要先在 Frame 设置里打开 SSH。

### 推荐：上传到离线放置目录 `ume-src/`

```bash
# Linux / macOS
ssh steamos@<frame-ip> "mkdir -p ~/.local/share/umeframe-quick-panel/ume-src"
scp ./UmeFrame-main.tar.gz steamos@<frame-ip>:~/.local/share/umeframe-quick-panel/ume-src/
```

```powershell
# Windows PowerShell
ssh steamos@<frame-ip> "mkdir -p ~/.local/share/umeframe-quick-panel/ume-src"
scp .\UmeFrame-main.tar.gz steamos@<frame-ip>:/home/steamos/.local/share/umeframe-quick-panel/ume-src/
```

允许直接放 `.tar.gz` 压缩包，也可以放解压后的源码文件夹；面板会自动识别。推荐用这个目录，不会覆盖 Frame 上已有的源码或配置。

### 可选：上传到已安装源码目录

如果你确认上传的源码与 Frame 当前安装的 UmeFrame 版本一致，也可以把**解压后的源码内容**（目录根部直接是 `CMakeLists.txt`、`src/`、`installer/`）放到 `~/.local/share/frame-hand-tracking/src/`。面板会优先直接使用与当前版本匹配的已安装源码，零下载。此方式会替换该目录原有内容，不确定时请用上面的 `ume-src/`。

```bash
# 先在 PC 上解压，再把 UmeFrame-main 目录里的内容传上去
tar xzf UmeFrame-main.tar.gz
```

```bash
# Linux / macOS：先备份 Frame 上的原目录，再上传源码内容
ssh steamos@<frame-ip> "mv ~/.local/share/frame-hand-tracking/src ~/.local/share/frame-hand-tracking/src.bak.\$(date +%Y%m%d-%H%M%S) && mkdir -p ~/.local/share/frame-hand-tracking/src"
scp -r ./UmeFrame-main/. steamos@<frame-ip>:/home/steamos/.local/share/frame-hand-tracking/src/
```

```powershell
# Windows PowerShell
ssh steamos@<frame-ip> "mv ~/.local/share/frame-hand-tracking/src ~/.local/share/frame-hand-tracking/src.bak.`$(date +%Y%m%d-%H%M%S) && mkdir -p ~/.local/share/frame-hand-tracking/src"
scp -r .\UmeFrame-main\* steamos@<frame-ip>:/home/steamos/.local/share/frame-hand-tracking/src/
```

## 第 4 步：在头显里点面板按钮

1. 在 Frame 上打开 QAM（快速设置菜单），进入 UmeFrame Quick Panel 的设置页。
2. 点击**「构建安装单手补丁」**。
3. 面板检测到 `ume-src/`（或匹配的已安装源码）后不再联网下载，直接在 Frame 上打补丁、编译并安装，实测编译约 26 秒。编译前会先备份原版 `driver_fht.so` 和 `fht-trackerd`，安装后校验并重启服务；临时文件自动清理。
4. 若面板提示源码版本不匹配或包损坏，删除 `~/.local/share/umeframe-quick-panel/ume-src/` 里的文件，换一份与当前 UmeFrame 匹配的源码重新上传即可。

完成后，设置页的构建入口消失，主界面的单侧强制与永久开启/关闭可用。原有**还原 / 卸载**仍按备份恢复配置和二进制；确认一切正常后，可以删掉 `ume-src/` 中手动放置的源码包。

---

## English

For Quick Panel 0.7.1-beta.1 and newer. When the Frame cannot reach GitHub or the mirrors, download the UmeFrame source on a networked PC, verify it, upload it over SSH/scp, then press one button in the headset. No commands are needed on the Frame.

### 1. Download the source archive on the PC

The source must match the installed UmeFrame version. For `zymooll/UmeFrame` main branch:

| Source | URL |
| --- | --- |
| GitHub official | `https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |
| gh-proxy.com mirror | `https://gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |
| hk.gh-proxy.com mirror | `https://hk.gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |

The rewrite rule is `https://<mirror>/<full original GitHub URL>`, which works for release assets and archive tarballs. Online, the panel tries gh-proxy.com → hk.gh-proxy.com → official GitHub automatically.

Save the file as `UmeFrame-main.tar.gz` (`curl -fL --retry 3 -o UmeFrame-main.tar.gz <URL>` on Linux/macOS, `curl.exe -fL --retry 3 -o UmeFrame-main.tar.gz <URL>` on Windows PowerShell, or use a browser). It should be a gzip archive of roughly 22–24 MB.

### 2. Verify SHA-256 and archive integrity

- Windows PowerShell: `Get-FileHash .\UmeFrame-main.tar.gz -Algorithm SHA256`
- Linux/macOS: `sha256sum UmeFrame-main.tar.gz` (or `shasum -a 256`)
- Check the archive lists cleanly and contains `CMakeLists.txt` and `src/` (e.g. `tar -tzf UmeFrame-main.tar.gz > /dev/null`).

Compare the SHA-256 with the value published by the source project. The `main` branch moves, so its hash changes with upstream commits. Snapshot from testing (2026-12): 23,337,441 bytes, SHA-256 `5672d1556adcc88f62c75848d4b237491444cec72d05d9eb078d952c335bc619`. Do not upload a file that fails verification.

### 3. Upload to the Frame with scp

The SSH user is `steamos`; replace `<frame-ip>` with your Frame's address and enable SSH on the Frame first. The recommended destination is the offline drop folder:

```bash
ssh steamos@<frame-ip> "mkdir -p ~/.local/share/umeframe-quick-panel/ume-src"
scp ./UmeFrame-main.tar.gz steamos@<frame-ip>:/home/steamos/.local/share/umeframe-quick-panel/ume-src/
```

The panel accepts a `.tar.gz` archive or an extracted source tree there and never overwrites existing installed source.

Advanced option: upload the extracted source (with `CMakeLists.txt`, `src/`, `installer/` at its root) into `~/.local/share/frame-hand-tracking/src/`, but only when it matches the currently installed UmeFrame version, and back up that directory first. The panel prefers a matching installed source tree for zero-download builds.

### 4. Press the button in the headset

Open QAM → UmeFrame Quick Panel → Settings → **"Build & Install Single-Hand Patch"** (`构建安装单手补丁`). The panel builds from the dropped source on the Frame (about 26 s), backing up the original `driver_fht.so` and `fht-trackerd` first, then verifies and restarts the services. Temporary files are cleaned automatically. If the panel reports a version mismatch or corrupt archive, replace the file in `ume-src/` with matching source and press again.

When finished, the build entry disappears and per-side Force / Permanently Enable/Disable work. Restore and Uninstall continue to roll back configuration and binaries from the backup. The source copy in `ume-src/` may be deleted afterwards.
