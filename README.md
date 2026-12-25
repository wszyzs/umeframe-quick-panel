> **📌 维护暂停公告（2026-12-25）**：当前版本 [v0.7.0-beta.1](https://github.com/wszyzs/umeframe-quick-panel/releases/tag/v0.7.0-beta.1)（测试版），核心功能可用。**一时半会可能不会更新了。** 已知问题与未完成事项见 [KNOWN_ISSUES.md](KNOWN_ISSUES.md)：核心难题是差分补丁的跨环境适配——zymooll 版用户各自在 Frame 上编译，二进制哈希不一致时补丁无法匹配（会安全降级，不影响其它功能）。**如有需求可自行构建**：面板 sh install.sh 安装；单手补丁用 device/patch/apply_qp.py 对 UmeFrame 源码打补丁后按官方 rame_install.sh 自行编译，适配任何环境。欢迎 fork 继续开发。

# UmeFrame Quick Panel
[中文](README.md) · [English](README.en.md)

当前版本：**0.7.0-beta.1**

在 Steam Frame 的快速设置菜单（QAM）底栏 `?` 右侧加一个手追标签：摄像头手追开关、强制手追、单侧永久开关、屏蔽手柄输入、防卡保护、备份/还原、语言同步、更新渠道。不修改 `/opt/steamvr`、`/etc` 等系统文件。

## 历史版本安装包已全部下架（0.6.7 及以前）

0.6.7 及以前的所有 Release 安装包已停止下载。原因：那些版本的单手补丁只适配作者早期的临时构建（`wszyzs/UmeFrame-NPU-Temp`，该仓库已删除），对现在通用的 UmeFrame 发行版没有实际价值，保留下载只会造成误装。

- **新用户**：请直接安装 0.7 及以上版本。0.7 起支持 [Minty245/UmeFrame](https://github.com/Minty245/UmeFrame) 官方最新版与 [zymooll/UmeFrame](https://github.com/zymooll/UmeFrame)（原作者版，含 CDSP HMX NPU 加速），差分补丁内置 + 在线按需下载，见下文「单手补丁」。
- **仍在用旧版面板**：面板其它功能不受影响，但「检查更新」的旧下载源已失效，请从本仓库最新 Release 手动安装升级。
- **确实需要适配自己的构建**：不必依赖预编译补丁，可自行编译——拉取 UmeFrame 源码，用 [`apply_qp.py`](device/patch/apply_qp.py) 应用对应源码补丁（zymooll 用 `device/patch/quick-panel-zymooll.patch`，Minty245 v1.2.0 用 `quick-panel-minty.patch`），再按各自官方安装脚本（如 `frame_install.sh`）在 Frame 上编译安装即可。面板通过二进制内的握手标记自动识别补丁能力。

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
- **单手补丁**（0.7 起自动差分下载）：面板探测已安装的 UmeFrame 版本与原始二进制 sha256；握手不匹配时，设置页按需显示「检测到 UmeFrame vX.Y.Z，点击下载适配补丁」。下载只把校验通过的修改版二进制暂存到面板自己的 `patch-stage/` 目录（内置 `device/patch/prebuilt/` 差分优先，未命中再查专用 `patches` Release 的 `patch-index.json`）；只有点击『修改并备份原配置』才会先备份（备份范围已扩展到 `driver_fht.so` + `fht-trackerd`）再成对替换并校验结果，还原/卸载自然回滚二进制。原生 Frame 编译产物按原始二进制 SHA-256 精确匹配；`patches` Release 索引会在 CI / 内置条目之外并列记录 `frame-native` 风味的条目。暂无适配时只提示降级（单手不可用、其它功能正常），不碰二进制。仍可从用户目录源码手动编译：用 [`apply_qp.py`](device/patch/apply_qp.py) 统一应用源码补丁——`zymooll/UmeFrame` 用 `device/patch/quick-panel-zymooll.patch`，`Minty245/UmeFrame` v1.2.0 用 `device/patch/quick-panel-minty.patch`（`--check` 只检查，`--generate PRISTINE MODIFIED` 由维护者重建补丁）；旧分步脚本已弃用。驱动 `driver_fht.cpp` 加 `controllers_with_hands_left/right`、`hand_off_left/right`、`force-hold-role`（强制侧手丢失时保持角色、不闪手柄射线）、角色切换防抖（同一侧 20 秒内切换超过 2 次后，手柄放下需连续静置 4 秒手才接管，避免来回抖到 SteamVR ~180 次上限导致输入/指针失效）与串流事件；tracker `trackerd.cpp` 加 `hand_off_left/right`、`hand_force_left/right` 并入暂停/强制掩码，被禁侧不做 finder/跟踪/输出（CPU/NPU 通用）。驱动与 tracker 必须同时具备补丁能力；若处于新旧混合/半打补丁状态，面板通过 `tracker_supports_handoff()` 等二进制探测识别后自动退回全局 `controllers_with_hands` 控制，并清理残留的单侧键。详见 [`device/patch/README.md`](device/patch/README.md)。
- **找手加速**：默认关闭，需在设置中手动开启。开启后点强制左/右/双手时 daemon 写 `find-events.fifo`，tracker 1.5 秒内对指定侧把查找间隔降到 60 ms、复核 60 ms、取消 half-rate 隔帧并临时忽略“控制器在手暂停”；该侧有手柄位置时优先靠近手柄 0.45 m 内的检测候选（没有手柄就按原顺序）；1.5 秒没确认到手则进入延长阶段，以 100 ms 间隔继续查找（最多到 4.5 秒上限），确认到手即停。
- **串流自动挂起/恢复**：Frame 驱动在 PC 串流开始/结束时写 `stream.state` + `stream-events.fifo`；daemon 挂起强制/永久开启（保存快照，驱动键回到手柄优先）并在串流结束后原样恢复；串流期间这两个操作在后端被拒绝。
- **防卡保护（仅 Frame 事件）**：daemon 启动 + `busctl --user monitor` 收到 Frame 的 `steamvr.service ActiveState → active` 时执行：双永久开启复位；`fast_hands=90` 时调官方 `fast_hands.sh set 60`。不轮询，面板关闭时不读 UmeFrame 文件。
- **90Hz 门禁**：`fast_hands` 读到 90 时模式类控件（主开关、强制、永久开/关、屏蔽时长）置灰且后端拒绝，切回 60/Off 自动恢复；运行中切 90 不干预。
- **更新**：GitHub Releases 或局域网 `update-feed`（`~/.config/fht-qam/update-feed`），Stable/Beta 渠道，semver 比较、SHA-256 校验、安全解包、VERSION 核对。默认更新源通过 GitHub Releases API 列表解析最新发布（Stable 渠道跳过预发布，Beta 渠道包含预发布；不依赖已失效的 `/releases/latest`）；包版本、文件名与校验和以 Release 内 `update.json` 为准（本测试版 tag `v0.7.0-beta.1` 与包 `VERSION` / 资产名 `umeframe-quick-panel-0.7.0-beta.1.tar.gz` / `update.json` 版本一致，二进制补丁握手 `QP_PATCH_VERSION` 独立保持 `0.7.0`；新版本 updater 仍容忍 tag 与包核心版本不一致的旧布局），`update.json` 不可达时回退到 tag 归一化版本与资产 digest；在 `update-feed` 写入 `tag:vX.Y.Z-beta.N`（或设置环境变量 `FHT_QAM_UPDATE_TAG`）可固定解析指定 GitHub Release，离线或 404 时优雅降级。安装采用暂存替换：先把全部程序与语言资源解到安装目录旁临时目录，再逐项替换并保留旧文件；替换发生 I/O 错误时恢复已换下的原文件，完成后重启服务。

### 补丁手动放置（离线 / 在线下载失败时）

设置里的补丁按钮优先使用安装包内置差分（命中时显示「准备适配补丁」，全程离线）；内置未命中才联网查 [patches 发布页](https://github.com/wszyzs/umeframe-quick-panel/releases/tag/patches)。设备无法联网时可手动放置：

1. 在能联网的电脑从 `patches` 发布页下载所需 `.bsdiff`（保持原文件名）和最新 `patch-index.json`。
2. `.bsdiff` 放进 `~/.local/share/umeframe-quick-panel/patch/prebuilt/diffs/`（与索引 `diff.file` 相对路径一致）。
3. 新条目不在内置索引时，把最新索引按远程缓存格式写入 `~/.config/fht-qam/patch-index-remote.json`（格式见 [prebuilt/README.md](device/patch/prebuilt/README.md)）。
4. 重启 `fht-qam` 服务或点设置里的「检查更新」即可看到条目。文件 SHA-256 与索引不符会被明确拒绝；放置补丁不会自动修改 UmeFrame，写入仍需点「应用修改并备份」。

每个差分适配哪个项目、哪种安装方式，见 [prebuilt/README.md](device/patch/prebuilt/README.md) 的适配对照表。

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

### UmeFrame 源码补丁（可选，单侧功能需要）

从干净的 UmeFrame 源码开始，按变体应用统一源码补丁（`zymooll/UmeFrame` 用 `quick-panel-zymooll.patch`，`Minty245/UmeFrame` v1.2.0 用 `quick-panel-minty.patch`）：

```bash
# zymooll/UmeFrame（源码目录通常在 ~/UmeFrame-src，或安装目录 ~/.local/share/frame-hand-tracking/src）
python3 device/patch/apply_qp.py --check ~/UmeFrame-src
python3 device/patch/apply_qp.py ~/UmeFrame-src
# Minty245/UmeFrame v1.2.0（独立补丁）
git apply --check device/patch/quick-panel-minty.patch
git apply device/patch/quick-panel-minty.patch
```

`zymooll/UmeFrame` 是原作者主分支，原生支持裸机 Hexagon v75 CDSP HMX FP16 主干 + 活动槽掩码，并可自动回退到 CPU `ncnn_fp16`；它仅提供源码安装（走官方 `frame_install.sh`），仓库没有 `VERSION` 文件，面板显示版本 `unknown` 属正常（有 `.git` 时按提交锚定显示为 `1.2.0+cdsp_hmx.<commit>`）。`wszyzs/UmeFrame-NPU-Temp` 已退役（仓库已删除），检测到旧 NPU-Temp 安装时按未知变体降级处理。旧的 `apply_find_boost.py`、`apply_perhand.py`、`apply_tracker_handoff.py` 等分步脚本已弃用。编译安装、混合补丁回退与回滚见 [`device/patch/README.md`](device/patch/README.md)。

### Framely 插件

- 通过官方 `.framely` 插件包安装时，安装 hook 调用 `sh install.sh --framely --yes --quiet`：安装 `fht-qam.service` 并启动当前会话，但不执行 `systemctl --user enable`，重启后由 Framely 插件启用状态决定是否启动；普通 `sh install.sh` 行为不变。
- 在 Framely 中关闭插件开关等价于**还原备份并停止 `fht-qam`**：优先调用 `POST /api/action {"action":"restore_fresh"}`，服务不可用时调用 `python3 fht_qamd.py --restore-only`；还原后清除 marker、重置面板设置为默认值。重新启用时从全新初始状态开始。
- 在 Framely 中卸载会调用本项目的分阶段卸载流程（`uninstall` 后轮询 `uninstall_progress`），保留卸载进度 UI 与红色错误警告；没有备份的全新安装也会继续清理并报告警告。
- `device/patch/apply_qp.py` 仍是可选手动步骤，Framely 安装 hook 不会自动应用源码补丁。

## 卸载 / 诊断

```bash
sh uninstall.sh    # 按还原守卫恢复 UmeFrame 文件，清 marker，删服务 + 程序 + 状态 + 备份
sh diagnose.sh     # 只读：服务、API state、目录、8081 CDP targets、日志尾
```

## 使用

- **首次**：无备份会自动打开设置；点“修改并备份原配置”后解锁。无备份时只允许设置齿轮、语言、打开 UmeFrame、备份按钮。
- **主面板**：主开关（读写 `handtracking.conf enabled`）、强制左/右/双手（3 击确认 + 倒计时；需驱动补丁的单侧会触发 1.5 s 找手加速）、状态卡、打开 UmeFrame、永久关闭/开启左右（互斥；双永久关闭自动关主开关并弹窗；永久开启第二只手需二次确认）。
- **设置**：语言（English / 中文简体 / 繁體中文台灣，自绘下拉）与“同步到 UmeFrame”；更新渠道（Stable/Beta）、更新；屏蔽时长 0–60 s；防卡保护（关闭需 3 s 倒计时 + 3 次确认）；还原（二级确认，保留界面语言）；卸载；最下方显示备份路径 `~/.local/share/umeframe-quick-panel-backup/` 与版本号。
- **支持的 UmeFrame 版本与变体**：`zymooll/UmeFrame` 主分支（原作者，原生 CDSP HMX NPU 支持：裸机 Hexagon v75 CDSP HMX FP16 主干 + 活动槽掩码，并可自动回退 CPU `ncnn_fp16`；仅源码安装，走官方 `frame_install.sh`；无 `VERSION` 文件，面板显示 `unknown` 属正常，有 `.git` 时按提交锚定显示 `1.2.0+cdsp_hmx.182f3b4`）与 `Minty245/UmeFrame` 最新官方版（`v1.2.0`）。`wszyzs/UmeFrame-NPU-Temp` 已退役（仓库已删除），旧的 NPU-Temp 安装按未知变体降级，只提示「暂无适配」、不碰二进制。版本正则为 `^\s*v?1\.2\.0(?:[-+][0-9A-Za-z][0-9A-Za-z._\-+]*)?\s*$`（`unknown` 视作兼容）；不匹配时弹出不兼容提示，可强制启用或忽略。
- **单侧功能与串流**：单侧强制/永久开关需要驱动补丁；串流前先开两个手柄，串流开始时面板自动挂起强制/永久开启，结束后恢复。PC 端要显示手部而非 Frame 手柄模型需 PC 侧安装 UmeFrame PC 驱动，Frame 的 `hand_model` 只作用于 Frame。
- **开发/测试**：`python3 tools/build.py`、`python3 -m unittest discover -s tests -p "test_*.py"`、`python3 tools/browser_test.py`（需 Chrome）、`python3 tools/make_release.py`、`GH_TOKEN_FILE=… python3 tools/publish.py`。

## 目录

```text
device/fht_qamd.py  守护进程（状态/备份/API/CDP 注入/更新/事件）
device/fht_qam.js   注入 QAM 的前端（Shadow DOM）
device/patch/       统一源码补丁 quick-panel-zymooll.patch / quick-panel-minty.patch、apply_qp.py、旧分步补丁（已弃用）
src/ tools/ tests/  前端源码、构建/发布/测试脚本
install.sh  uninstall.sh  diagnose.sh  VERSION
```

## 鸣谢

- 本项目由 **GPT-6.3 Astra** 指导，**Qwen 4 Max（千问4）**、**大肥鱼 v4.1 Flash 1214** 与 **GLM-5.3（智谱）** 共同构建；我只是在旁边对着电脑发呆。
- 注入方案参考/借鉴了 [dhies23/steam-frame-fan-panel](https://github.com/dhies23/steam-frame-fan-panel)（QAM 底栏标签注入思路），感谢原作者。
