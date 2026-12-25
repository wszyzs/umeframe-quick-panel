# UmeFrame Quick Panel
[中文](README.md) · [English](README.en.md)

当前版本：**0.7.1-beta.1（开发中）**

在 Steam Frame 的快速设置菜单（QAM）底栏 `?` 右侧加一个手追标签：摄像头手追开关、强制手追、单侧永久开关、屏蔽手柄输入、防卡保护、备份/还原、语言同步、更新渠道。不修改 `/opt/steamvr`、`/etc` 等系统文件。

**0.7.1 的突破：单手补丁改为在 Frame 上直接用源码构建。** 不再依赖预编译差分与二进制哈希匹配，任何自行编译的 UmeFrame 都能适配：设置页点一次「构建安装单手补丁」，面板自动寻找或下载源码、打补丁、本机编译（约 26 秒）、备份原版二进制并安装校验。详见[Frame 本机构建指引](docs/FRAME_BUILD_GUIDE.md)与[PC 辅助安装指引](docs/PC_ASSIST_GUIDE.md)。

## 历史版本安装包已全部下架（0.6.7 及以前）

0.6.7 及以前的所有 Release 安装包已停止下载。原因：那些版本的单手补丁只适配作者早期的临时构建（`wszyzs/UmeFrame-NPU-Temp`，该仓库已删除），对现在通用的 UmeFrame 发行版没有实际价值，保留下载只会造成误装。

- **新用户**：请直接安装 0.7.1 及以上版本。支持 [Minty245/UmeFrame](https://github.com/Minty245/UmeFrame) 官方最新版与 [zymooll/UmeFrame](https://github.com/zymooll/UmeFrame)（原作者版，含 CDSP HMX NPU 加速）；单手补丁在 Frame 上按你的安装环境直接由源码构建，见下文「单手补丁」。
- **仍在用旧版面板**：面板其它功能不受影响，但「检查更新」的旧下载源已失效，请从本仓库最新 Release 手动安装升级。
- **自己的构建也能适配**：0.7.1 起不再需要匹配二进制哈希，面板直接在你的 Frame 上用源码构建；也可以按[本机构建指引](docs/FRAME_BUILD_GUIDE.md)手动用 [`apply_qp.py`](device/patch/apply_qp.py) + 官方 `frame_install.sh` 编译。

## 界面演示

| 快速面板主界面（中文） | 头显内实拍 |
| :---: | :---: |
| <img src="docs/demo-panel-zh-v070.png" height="420" alt="快速面板主界面（中文）"> | <img src="docs/demo-headset.png" height="420" alt="头显内快速面板实拍"> |

## 原理展示

```text
                      Steam Frame (SteamOS, 用户 steamos)
┌────────────────────────────────────┐   CDP  ws://127.0.0.1:8081
│ SteamVR GamepadUI · barpopup 页面   │◀──────────────────────────────┐
│  #QuickAccess-Menu                  │                               │
│   ├─ 原生标签 ····· ? (帮助)         │                     ┌─────────┴──────────┐
│   ├─ #fht-qam-tab  (克隆 ? 标签)     │   HTTP  17872       │ fht_qamd.py         │
│   └─ #fht-qam-panel (自己的 wrapper) │◀───────────────────▶│ 用户级 systemd 服务   │
│        └─ Shadow DOM: 面板 UI        │                     │ 状态 / 备份 / 更新    │
└────────────────────────────────────┘                     │ CDP 注入 / 事件监听   │
                                                           └─────────┬──────────┘
   busctl --user monitor ◀─── systemd 用户总线（SteamVR 启动）          │ 只读写用户目录
   stream-events.fifo     ◀─── Frame 驱动（PC 串流开始/结束）           │
   find-events.fifo       ◀─── 面板守护进程（强制找手加速）             │
              ┌──────────────────────────────────────────────────────┼─────────────────────────────┐
              ▼                                                      ▼                             ▼
  ~/.config/frame-hand-tracking/                     ~/.local/share/umeframe-quick-panel-backup/   ~/.config/fht-qam/
   handtracking.conf · driver.txt · fast_hands         manifest.json + files/ + marker            state.json · qam.log
```

- **注入**：守护进程经 GamepadUI CEF 调试端口（≈8081）向所有 `valve.steam.gamepadui.barpopup` 页注入前端；克隆 `?` 标签插到其后，在 `#qam-scroll` 里挂自己的 wrapper + Shadow DOM 面板；`fht-qam-*` 独立前缀、幂等重注入、QAM 重绘自动补回，不碰风扇面板。
- **状态与备份**：面板只调本机 `127.0.0.1:17872` API；守护进程是唯一改文件者。修改 UmeFrame 文件前先“修改并备份原配置”（文件 + SHA-256 清单 → 独立备份目录）；还原/卸载按哈希校验恢复。若 UmeFrame 在备份后已升级，还原/卸载会跳过备份中的语言/设置资源，只恢复配置文件，避免旧版界面文件覆盖新版；marker 只在真正改过文件后写。
- **单手补丁**（0.7.1 起在 Frame 上由源码构建）：0.7.0 及更早靠预编译差分匹配二进制 SHA-256，而每个人自己编译的 Frame 二进制哈希可能不同，补丁对不上。0.7.1 改为**本机源码构建**：设置页点「构建安装单手补丁」，面板给 UmeFrame 源码（`zymooll/UmeFrame` 用 `quick-panel-zymooll.patch`，`Minty245/UmeFrame` v1.2.0 用 `quick-panel-minty.patch`）打补丁后在本机编译（实测约 26 秒，复用官方安装已有的依赖），产物天然匹配当前这台 Frame，彻底消除哈希失配问题。构建前会先备份原版 `driver_fht.so` + `fht-trackerd`，安装后校验并重启服务；还原/卸载照旧回滚二进制与配置。源码按优先级自动准备：① 安装目录已有且版本匹配的 `~/.local/share/frame-hand-tracking/src/` 直接使用（零下载）；② 离线放置目录 `~/.local/share/umeframe-quick-panel/ume-src/`；③ 联网下载（GitHub 官方 + 两个验证过的镜像自动切换）；④ 离线且没有源码时提示把源码放进 `ume-src/`。临时文件自动清理。驱动 `driver_fht.cpp` 加 `controllers_with_hands_left/right`、`hand_off_left/right`、`force-hold-role`（强制侧手丢失时保持角色、不闪手柄射线）、角色切换防抖（同一侧 20 秒内切换超过 2 次后，手柄放下需连续静置 4 秒手才接管，避免来回抖到 SteamVR ~180 次上限导致输入/指针失效）与串流事件；tracker `trackerd.cpp` 加 `hand_off_left/right`、`hand_force_left/right` 并入暂停/强制掩码，被禁侧不做 finder/跟踪/输出（CPU/NPU 通用）。驱动与 tracker 必须同时具备补丁能力；若处于新旧混合/半打补丁状态，面板通过 `tracker_supports_handoff()` 等二进制探测识别后自动退回全局 `controllers_with_hands` 控制，并清理残留的单侧键。旧分步脚本已弃用。详见[Frame 本机构建指引](docs/FRAME_BUILD_GUIDE.md)、[PC 辅助安装指引](docs/PC_ASSIST_GUIDE.md)与 [`device/patch/README.md`](device/patch/README.md)。
- **找手加速**：默认关闭，需在设置中手动开启。开启后点强制左/右/双手时 daemon 写 `find-events.fifo`，tracker 1.5 秒内对指定侧把查找间隔降到 60 ms、复核 60 ms、取消 half-rate 隔帧并临时忽略“控制器在手暂停”；该侧有手柄位置时优先靠近手柄 0.45 m 内的检测候选（没有手柄就按原顺序）；1.5 秒没确认到手则进入延长阶段，以 100 ms 间隔继续查找（最多到 4.5 秒上限），确认到手即停。
- **串流自动挂起/恢复**：Frame 驱动在 PC 串流开始/结束时写 `stream.state` + `stream-events.fifo`；daemon 挂起强制/永久开启（保存快照，驱动键回到手柄优先）并在串流结束后原样恢复；串流期间这两个操作在后端被拒绝。
- **防卡保护（仅 Frame 事件）**：daemon 启动 + `busctl --user monitor` 收到 Frame 的 `steamvr.service ActiveState → active` 时执行：双永久开启复位；`fast_hands=90` 时调官方 `fast_hands.sh set 60`。不轮询，面板关闭时不读 UmeFrame 文件。
- **90Hz 门禁**：`fast_hands` 读到 90 时模式类控件（主开关、强制、永久开/关、屏蔽时长）置灰且后端拒绝，切回 60/Off 自动恢复；运行中切 90 不干预。
- **更新**：GitHub Releases 或局域网 `update-feed`（`~/.config/fht-qam/update-feed`），Stable/Beta 渠道，semver 比较、SHA-256 校验、安全解包、VERSION 核对。默认更新源通过 GitHub Releases API 列表解析最新发布（Stable 渠道跳过预发布，Beta 渠道包含预发布；不依赖已失效的 `/releases/latest`）；包版本、文件名与校验和以 Release 内 `update.json` 为准（发布时 tag `v0.7.1-beta.1` 与包 `VERSION` / 资产名 `umeframe-quick-panel-0.7.1-beta.1.tar.gz` / `update.json` 版本一致；updater 仍容忍 tag 与包核心版本不一致的旧布局），`update.json` 不可达时回退到 tag 归一化版本与资产 digest；在 `update-feed` 写入 `tag:vX.Y.Z-beta.N`（或设置环境变量 `FHT_QAM_UPDATE_TAG`）可固定解析指定 GitHub Release，离线或 404 时优雅降级。安装采用暂存替换：先把全部程序与语言资源解到安装目录旁临时目录，再逐项替换并保留旧文件；替换发生 I/O 错误时恢复已换下的原文件，完成后重启服务。

### 单手补丁源码下载与离线放置

0.7.1 起，设置页的「构建安装单手补丁」会先找本机源码，再按需联网下载。你也可以提前把源码放到离线目录，完全跳过下载。

**源码优先级**：

1. `~/.local/share/frame-hand-tracking/src/`：已安装的 UmeFrame 源码，与当前版本匹配时直接使用，零下载。
2. `~/.local/share/umeframe-quick-panel/ume-src/`：离线放置目录，可放 `.tar.gz` 源码包或解压后的源码目录。
3. 联网下载：按下面的镜像表自动切换。
4. 离线且没有源码：面板提示把源码放进 `ume-src/`，参考[PC 辅助安装指引](docs/PC_ASSIST_GUIDE.md)。

**镜像列表**（前缀改写规则：`https://<镜像域名>/<原始 GitHub 完整 URL>`，发布资产与源码归档均适用）：

| 顺序 | 来源 | 示例（zymooll 源码包） |
| --- | --- | --- |
| 1 | gh-proxy.com | `https://gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |
| 2 | hk.gh-proxy.com | `https://hk.gh-proxy.com/https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |
| 3 | GitHub 官方 | `https://github.com/zymooll/UmeFrame/archive/refs/heads/main.tar.gz` |

**自动切换行为**：面板按 gh-proxy.com → hk.gh-proxy.com → GitHub 官方的顺序依次尝试；连接超时、HTTP 错误、返回的不是有效源码包或内容校验失败时自动换下一个来源，无需手动切换。连接阶段约 5 秒超时，但不会用 5 秒截断整个源码包下载；长时间无数据才判定失败。测试中 `gh.llkk.cc` 虽返回 HTTP 200 却是域名停放页面，因此面板会校验实际内容而不只看状态码。两个镜像为同一长期运营的 GitHub 代理项目的两个入口；其余测试候选（`mirror.ghproxy.com`、`ghfast.top`、`github.kkgithub.com`、`github.moeyy.xyz`、`gitclone.com`、`ghproxy.net`）在测试机上出现 TLS 失败、超时、502 或速度不稳定，未列入默认来源。PC 上手动下载时若官方源缓慢，可直接使用上面的镜像地址，详见[PC 辅助安装指引](docs/PC_ASSIST_GUIDE.md)。

## 安装

### GitHub 直接下载

```bash
cd ~
curl -fL -o uqp.tar.gz https://github.com/wszyzs/umeframe-quick-panel/archive/refs/heads/main.tar.gz
mkdir -p umeframe-quick-panel && tar xzf uqp.tar.gz -C umeframe-quick-panel --strip-components=1
cd umeframe-quick-panel && sh install.sh
```

### 本地安装（源码文件夹已在 Frame 上）

```bash
cd ~/umeframe-quick-panel
sh install.sh
```

`install.sh` 会把程序装到 `~/.local/share/umeframe-quick-panel/`，注册并启动用户服务 `fht-qam.service`。支持 `--yes`、`--quiet`（非交互）和 `--framely`（注册 unit 但不启用开机自启）。

### 单手补丁：在 Frame 上由源码构建（可选，单侧功能需要）

0.7.1 起，安装好面板后，在头显 QAM → 面板设置点**「构建安装单手补丁」**即可：面板自动找出或下载源码、应用源码补丁、复用官方 UmeFrame 安装已有的编译依赖，在本机编译（实测约 26 秒）、备份原版 `driver_fht.so` 与 `fht-trackerd`、安装并校验，随后重启服务。临时文件自动清理，还原/卸载仍按备份回滚。

无法在面板内完成时，可按[Frame 本机构建指引](docs/FRAME_BUILD_GUIDE.md)手动执行：下载干净源码 → 用 [`apply_qp.py`](device/patch/apply_qp.py) 应用对应源码补丁（`zymooll/UmeFrame` 用 `quick-panel-zymooll.patch`，`Minty245/UmeFrame` v1.2.0 用 `quick-panel-minty.patch`）→ 重新打包后交给官方 `frame_install.sh install` 在本机编译安装。Frame 连不上 GitHub 或镜像时，按[PC 辅助安装指引](docs/PC_ASSIST_GUIDE.md)用电脑下载并校验源码、scp 上传到 `ume-src/`，再回头显点一下按钮即可。旧的 `apply_find_boost.py`、`apply_perhand.py`、`apply_tracker_handoff.py` 等分步脚本已弃用。

`zymooll/UmeFrame` 是原作者主分支，原生支持裸机 Hexagon v75 CDSP HMX FP16 主干 + 活动槽掩码，并可自动回退到 CPU `ncnn_fp16`；它仅提供源码安装（走官方 `frame_install.sh`），仓库没有 `VERSION` 文件，面板显示版本 `unknown` 属正常（有 `.git` 时按提交锚定显示为 `1.2.0+cdsp_hmx.<commit>`）。`wszyzs/UmeFrame-NPU-Temp` 已退役（仓库已删除），检测到旧 NPU-Temp 安装时按未知变体处理。编译细节、混合补丁回退与回滚见 [`device/patch/README.md`](device/patch/README.md)。

### Framely 插件

- 通过官方 `.framely` 插件包安装时，安装 hook 调用 `sh install.sh --framely --yes --quiet`：安装 `fht-qam.service` 并启动当前会话，但不执行 `systemctl --user enable`，重启后由 Framely 插件启用状态决定是否启动；普通 `sh install.sh` 行为不变。
- 在 Framely 中关闭插件开关等价于**还原备份并停止 `fht-qam`**：优先调用 `POST /api/action {"action":"restore_fresh"}`，服务不可用时调用 `python3 fht_qamd.py --restore-only`；还原后清除 marker、重置面板设置为默认值。重新启用时从全新初始状态开始。
- 在 Framely 中卸载会调用本项目的分阶段卸载流程（`uninstall` 后轮询 `uninstall_progress`），保留卸载进度 UI 与红色错误警告；没有备份的全新安装也会继续清理并报告警告。
- Framely 安装 hook 不会自动打补丁或编译；需要单侧功能时，仍由用户在面板里点击「构建安装单手补丁」（或按本机构建指引手动运行 `apply_qp.py` + `frame_install.sh`）。

## 卸载 / 诊断

```bash
sh uninstall.sh    # 按还原守卫恢复 UmeFrame 文件，清 marker，删服务 + 程序 + 状态 + 备份
sh diagnose.sh     # 只读：服务、API state、目录、8081 CDP targets、日志尾
```

## 使用

- **首次**：无备份会自动打开设置；点“修改并备份原配置”后解锁。无备份时只允许设置齿轮、语言、打开 UmeFrame、备份按钮。
- **主面板**：主开关（读写 `handtracking.conf enabled`）、强制左/右/双手（3 击确认 + 倒计时；需驱动补丁的单侧会触发 1.5 s 找手加速）、状态卡、打开 UmeFrame、永久关闭/开启左右（互斥；双永久关闭自动关主开关并弹窗；永久开启第二只手需二次确认）。
- **设置**：语言（English / 中文简体 / 繁體中文台灣，自绘下拉）与“同步到 UmeFrame”；单手补丁入口「构建安装单手补丁」（自动准备源码、本机编译、校验并重启）；更新渠道（Stable/Beta）、更新；屏蔽时长 0–60 s；防卡保护（关闭需 3 s 倒计时 + 3 次确认）；还原（二级确认，保留界面语言）；卸载；最下方显示备份路径 `~/.local/share/umeframe-quick-panel-backup/` 与版本号。
- **支持的 UmeFrame 版本与变体**：`zymooll/UmeFrame` 主分支（原作者，原生 CDSP HMX NPU 支持：裸机 Hexagon v75 CDSP HMX FP16 主干 + 活动槽掩码，并可自动回退 CPU `ncnn_fp16`；仅源码安装，走官方 `frame_install.sh`；无 `VERSION` 文件，面板显示 `unknown` 属正常，有 `.git` 时按提交锚定显示 `1.2.0+cdsp_hmx.182f3b4`）与 `Minty245/UmeFrame` 最新官方版（`v1.2.0`）。0.7.1 起单手补丁在本机由源码构建，不再受二进制哈希差异限制。`wszyzs/UmeFrame-NPU-Temp` 已退役（仓库已删除），旧的 NPU-Temp 安装按未知变体处理，不会强行编译不匹配的源码。版本正则为 `^\s*v?1\.2\.0(?:[-+][0-9A-Za-z][0-9A-Za-z._\-+]*)?\s*$`（`unknown` 视作兼容）；不匹配时弹出不兼容提示，可强制启用或忽略。
- **单侧功能与串流**：单侧强制/永久开关需要已构建安装的单手补丁；串流前先开两个手柄，串流开始时面板自动挂起强制/永久开启，结束后恢复。PC 端要显示手部而非 Frame 手柄模型需 PC 侧安装 UmeFrame PC 驱动，Frame 的 `hand_model` 只作用于 Frame。
- **开发/测试**：`python3 tools/build.py`、`python3 -m unittest discover -s tests -p "test_*.py"`、`python3 tools/browser_test.py`（需 Chrome）、`python3 tools/make_release.py`、`GH_TOKEN_FILE=… python3 tools/publish.py`。

## 目录

```text
device/fht_qamd.py  守护进程（状态/备份/API/CDP 注入/更新/事件）
device/fht_qam.js   注入 QAM 的前端（Shadow DOM）
device/patch/       统一源码补丁 quick-panel-zymooll.patch / quick-panel-minty.patch、apply_qp.py、旧分步补丁（已弃用）
docs/               FRAME_BUILD_GUIDE.md（Frame 本机构建指引）、PC_ASSIST_GUIDE.md（PC 辅助安装指引）与截图
src/ tools/ tests/  前端源码、构建/发布/测试脚本
install.sh  uninstall.sh  diagnose.sh  VERSION
```

运行时相关目录：面板安装目录 `~/.local/share/umeframe-quick-panel/`（离线源码放置目录为其中的 `ume-src/`）；UmeFrame 安装与已安装源码 `~/.local/share/frame-hand-tracking/`（`src/`、`driver/fht/`、`bin/fht-trackerd`）；备份 `~/.local/share/umeframe-quick-panel-backup/`。

## 鸣谢

- 本项目由 **GPT-6.3 Astra** 指导，**Qwen 4 Max（千问4）**、**大肥鱼 v4.1 Flash 1214** 与 **GLM-5.3（智谱）** 共同构建；我只是在旁边对着电脑发呆。
- 注入方案参考/借鉴了 [dhies23/steam-frame-fan-panel](https://github.com/dhies23/steam-frame-fan-panel)（QAM 底栏标签注入思路），感谢原作者。
