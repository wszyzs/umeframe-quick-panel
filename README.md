# UmeFrame Quick Panel
[中文](README.md) · [English](README.en.md)

在 Steam Frame 的 **快速设置菜单（QAM）** 底栏最后一个原生标签（`?` 帮助）右侧加一个手追标签，点开后是「摄像头手追」控制面板。
功能与交互按 `umeframe-qam-handoff.md`（v0.1 · by 无色之羽）实现。

官方 UmeFrame 没有 QAM 扩展接口 → 用与 `steam-frame-fan-panel` 相同的办法：从 **GamepadUI 的 CEF 调试端口（约 8081）注入**一份前端脚本，
目标页面是 QAM 所在的 `valve.steam.gamepadui.barpopup` overlay；注入脚本把标签克隆到 `#QuickAccess-Menu` 的 `?` 标签右侧、在 `#qam-scroll` 里加自己的内容 wrapper（与原生 wrapper 同 class 结构），面板 UI 放在其中的 Shadow DOM；面板状态交给用户级守护进程读写 **用户自己的** UmeFrame 配置文件。
**不修改 `/opt/steamvr`、`/etc` 或任何系统文件**；不动 UmeFrame 程序本体；备份/还原/卸载全部带 SHA-256 校验。

## 原理展示

```text
                      Steam Frame (SteamOS, 用户 steamos)
┌────────────────────────────────────┐   CDP  ws://127.0.0.1:8081
│ SteamVR GamepadUI · barpopup 页面   │◀──────────────────────────────┐
│  #QuickAccess-Menu                  │                               │
│   ├─ 原生标签 ····· ? (帮助)         │                     ┌─────────┴──────────┐
│   ├─ #fht-qam-tab  (克隆 ? 标签)     │   HTTP  17872       │ fht_qamd.py         │
│   └─ #fht-qam-panel (自己的 wrapper) │◀───────────────────▶│ 用户级 systemd 服务   │
│        └─ Shadow DOM: 面板 UI        │                     │ · 状态机 / 动作 API   │
└────────────────────────────────────┘                     │ · 备份 / 还原 / 标记   │
                                                           │ · 更新渠道 / CDP 注入  │
   busctl --user monitor ◀─── systemd 用户总线(SteamVR 启动) │ · SteamVR 事件监听     │
                                                           └─────────┬──────────┘
                                                                     │ 只读写用户目录
              ┌──────────────────────────────────────────────────────┼─────────────────────────────┐
              ▼                                                      ▼                             ▼
  ~/.config/frame-hand-tracking/                     ~/.local/share/umeframe-quick-panel-backup/   ~/.config/fht-qam/
   handtracking.conf · driver.txt · fast_hands         manifest.json + files/ + marker            state.json · qam.log
```

**注入**：官方无 QAM 扩展接口，守护进程通过 CEF 调试端口（≈8081）连所有 `valve.steam.gamepadui.barpopup` 页面，注入一份前端脚本；前端克隆 `#QuickAccess-Menu [role=tablist]` 的最后一个标签（`?`）插到其后，在 `#qam-scroll` 里用自己的 wrapper（同原生 wrapper class 结构）挂 Shadow DOM 面板。只用 `fht-qam-*` 前缀、幂等重注入、QAM 重绘自动补回；与风扇面板互不触碰。

**状态与动作**：面板只调用本机 `127.0.0.1:17872` 的 `/api/state`、`/api/action`；守护进程是唯一改文件的一方。修改 UmeFrame 文件前必须先“修改并备份原配置”：把会被改的用户文件 + SHA-256 清单存到独立备份目录，还原/卸载按哈希校验后整批恢复；`marker` 只在真正改过文件后写。

**单手功能（需源码补丁并重编，均在用户目录）**：
- 驱动 `driver_fht.cpp`：新增 `controllers_with_hands_left/right`（强制/永久开启）、`hand_off_left/right`（永久关闭），以及 `force-hold-role`（强制侧在手暂时丢失时仍保持角色，手柄不抢、不闪射线）。
- tracker `trackerd.cpp`：新增实时键 `hand_off_left/right`，并入 `BackendInput::paused` 位掩码——被禁用的一侧在 umetrack/meta 后端里**不做 finder 搜索、不跑跟踪模型、不输出**；与 CPU/NPU 后端无关，一份改动通用。面板“永久关闭左/右”会同时写 `driver.txt` 与 `handtracking.conf`。
- 官方重装/升级覆盖后需重新打补丁并重编；未打驱动补丁时面板自动降级（单侧按钮置灰）。

**防卡保护（重启事件驱动）**：守护进程启动时执行一次；运行中常驻 `busctl --user monitor org.freedesktop.systemd1`，收到 `steamvr.service` 的 `ActiveState → active` 即执行：双永久开启复位；`fast_hands` 为 90 时调用官方 `fast_hands.sh set 60`。不轮询、不读 UmeFrame 文件，空闲 CPU≈0。面板打开时每 1.2 秒读一次 state，检测到 90Hz 会把模式类控件置灰并在后端拒绝（切回 60/Off 自动恢复）。

**强制按钮的找手加速（find boost）**：点强制左/右/双手时守护进程向 `~/.config/fht-qam/find-events.fifo` 写 `"<mask> 1500"`，打过 `apply_find_boost.py` 补丁的 tracker 阻塞读该 FIFO，1.5 秒内把指定侧 `BackendInput::boost` 置位：缺失的该侧查找间隔降到 **35 ms（约每帧，最多约 30 次/秒）**、被拒候选复核间隔从 140–400 ms 降到 60 ms、取消该侧 half-rate 隔帧，并在窗口内忽略 `pause_when_controllers_active`（手柄握在手里也去找这只手）；最坏找手约 1 帧 + 一次 finder；只在该侧仍缺失时才查，1.5 秒后回原节奏，仅在 umetrack/meta 后端生效（MediaPipe-only 后端不加速）。

**PC 串流会话事件**：Frame 驱动在 `kPcStreaming` 边沿写 `stream.state` + FIFO；守护进程 `stream_listener` 阻塞读 FIFO，开始时挂起强制/永久开启并快照，结束时恢复；守护进程中途重启会用 `stream.state` 对账。

**更新**：`check_update`/`update_install` 走 GitHub Releases（或局域网 `update-feed`），semver 比较、SHA-256 校验、只允许包内 `VERSION`+`device/` 的安全解包、原子替换程序文件并重启服务。

## 安装（在 Steam Frame 上，普通 `steamos` 用户，无需 sudo）

### 方式 A：GitHub 联网安装

```bash
# A1. git clone
cd ~
git clone https://github.com/wszyzs/umeframe-quick-panel.git
cd umeframe-quick-panel && sh install.sh

# A2. 没有 git：直接下载源码压缩包
cd ~
curl -fL -o uqp.tar.gz https://github.com/wszyzs/umeframe-quick-panel/archive/refs/heads/main.tar.gz
mkdir -p umeframe-quick-panel && tar xzf uqp.tar.gz -C umeframe-quick-panel --strip-components=1
cd umeframe-quick-panel && sh install.sh
```

### 方式 B：镜像源安装

镜像只需替换源码包地址（在 GitHub 地址前加镜像前缀）：

```bash
MIRROR=https://gh-proxy.com/      # 示例：GitHub 加速前缀，可换成 https://ghproxy.net/ 等你信任的镜像
cd ~
curl -fL -o uqp.tar.gz "${MIRROR}https://github.com/wszyzs/umeframe-quick-panel/archive/refs/heads/main.tar.gz"
mkdir -p umeframe-quick-panel && tar xzf uqp.tar.gz -C umeframe-quick-panel --strip-components=1
cd umeframe-quick-panel && sh install.sh
```

- **阿里云**：`mirrors.aliyun.com` 不托管任意 GitHub 仓库（它的 github 镜像放的是 Linux 软件包/安装包），所以阿里云这条路是 **自建 OSS 镜像**：把 `main.tar.gz`（或 Release 的 `umeframe-quick-panel-<ver>.tar.gz` 自更新包）传到自己的 OSS bucket，命令里把地址换成
  `https://<bucket>.oss-cn-<region>.aliyuncs.com/umeframe-quick-panel/main.tar.gz` 即可；也可以在阿里云效/Gitee 上镜像本仓库后 `git clone` 那个地址。
- 已经拿到源码目录也可以直接 scp 到 Frame，`cd umeframe-quick-panel && sh install.sh`（设备无外网时的推荐做法）。
- Release 里的 `umeframe-quick-panel-<ver>.tar.gz` 是**自更新包**（只有 `VERSION` + `device/`、没有 `install.sh`），手动安装请用上面的源码包；它在面板的“更新”里自动下载安装。
- 镜像只影响安装下载；面板内的“更新”仍访问 GitHub Releases，设备无外网时用 `~/.config/fht-qam/update-feed` 指向局域网/自建 `update.json`（见“完整使用说明”§8）。

安装写入以下用户目录（全部在用户目录内）：

```text
~/.local/share/umeframe-quick-panel/   代码（fht_qamd.py、fht_qam.js、lang/）
~/.config/fht-qam/                     状态 state.json、日志 qam.log（可丢）
~/.local/share/umeframe-quick-panel-backup/   备份（manifest.json、files/）与 marker；独立于程序/状态目录，设置面板最下方显示该路径
~/.config/systemd/user/fht-qam.service 用户级服务（Restart=always）
```

`install.sh` 会等守护进程的 `/health` 就绪。之后戴头显打开 QAM（底栏电池图标的快速菜单），手形标签在 `?` 右侧。若安装时 SteamVR 没开，守护进程会每 3 秒重试 CDP 连接，SteamVR 起来后自动注入，不需要重装。

**单手开关**（强制左/右、永久关闭/开启左/右）需要应用可选驱动补丁，见 [`device/patch/README.md`](device/patch/README.md)。
不打补丁时这些按钮置灰并提示，其余功能全部可用。

## 卸载 / 诊断

```bash
sh uninstall.sh        # 先恢复所有 UmeFrame 文件（含语言），再停服务、删程序与插件状态
sh diagnose.sh         # 只读：服务状态、API state、目录、8081 CDP targets、日志尾部
```

面板内的“设置 → 卸载”走同一个恢复流程，并会弹确认框。

## 本地开发与测试（Windows / Linux 均可）

```bash
python3 tools/build.py                 # src/panel.html + src/adapter.js + src/i18n.json -> device/fht_qam.js
python3 tools/make_hant.py             # 生成 device/lang/zh-Hant（台湾用语；二进制内原位替换 + NUL 填充）
python3 -m unittest discover -s tests -p "test_*.py"   # 16 项后端单测（临时 HOME，不碰真实配置）
python3 tools/browser_test.py          # 需要本机 Chrome：真实 daemon + 真实注入脚本 + 模拟真实 QAM DOM 的端到端点击测试
```

`device/patch/apply_perhand.py --check <driver_fht.cpp>` 可检查驱动补丁锚点。

已在本机执行的验证结果：

* 后端单测 16 项通过：门禁、备份清单哈希、主开关保留注释、强制与到期还原、0 秒不保持、单手键写入/互斥、
  双永久关闭自动关主开关、时长 clamp、还原（含备份被篡改时拒绝且不改活文件）、中/繁语言同步、
  防卡保护开/关两种重启行为、残留/损坏判定、版本门禁、HTTP API 往返。
* 浏览器端到端（无头 Chrome，模拟 GamepadUI 页面）通过：标签插在 `?` 右侧 → 首启自动开设置 →
  点击“修改并备份原配置” → 主开关真实改配置 → 双手三击开始屏蔽并显示倒计时 →
  永久开启第二只手需二次确认 → 切到 zh-Hant 界面（标题显示「攝影機手部追蹤」）→ 语言同步成功 →
  还原后配置文件逐字节恢复、标记清除、面板重新上锁。
* `node --check device/fht_qam.js` 通过。
* 驱动补丁：对 `umeframe-src/UmeFrame-main/drivers/steamvr/driver_fht.cpp` 锚点校验通过（4 处编辑），未在本机编译。

## 真机验证记录（2026-12-23，设备 10.35.78.1，Frame / SteamOS，用户 steamos，无 sudo）

已实机执行并确认：

* 安装：`sh install.sh` 后 `fht-qam.service` 为 `active (running)`，`http://127.0.0.1:17872/health` 正常；
  注入器连接 GamepadUI 的 CEF 8081，目标页面是 **`valve.steam.gamepadui.barpopup`**（QAM 所在 overlay，QAM 关闭时页面也在，
  注入脚本在其中等待 `#QuickAccess-Menu` 出现）。
* QAM 结构（真机实测）：`#QuickAccess-Menu` → `[role="tablist"]` → `[role="tab"]`（最后一个 `quickaccess_tab_6` 是 `?`）
  → `#qam-scroll` 里的内容 wrapper（stock class 每次构建会变，运行时从已渲染/隐藏 wrapper 与选中 tab 的 class 差集取得）。
  打开 QAM（底栏电池图标）后，面板出现在 `?` 右侧的标签 `fht-qam-tab`，内容 wrapper `fht-qam-panel` 与原生 wrapper 同构，
  面板 UI 在其中的 Shadow DOM 里。
* 真机端到端（在真实 QAM 的 barpopup 页面里用 CDP 真实点击，后端是真实守护进程）：
  打开标签 → 首启自动弹出设置 → 点“修改并备份原配置”（备份带 sha256 清单）→ 主开关关（`handtracking.conf` 写入 `enabled = 0`，
  保留注释）→ 主开关开 → 设置里还原（二级确认）→ `handtracking.conf`、`driver.txt` 逐字节恢复、marker 清除、面板重新上锁。
* 单手：`device/patch/apply_perhand.py` 已在设备的 `~/UmeFrame-latest-NPU-ready/source/drivers/steamvr/driver_fht.cpp` 上应用，
  在 Frame 上用 cmake + g++ 成功编译 `driver_fht.so`（aarch64），旧驱动目录已备份到
  `~/.local/share/frame-hand-tracking/backup-driver-before-qp-20261223-030435`，新驱动已安装并重启 `steamvr.service` 加载；
  `/api/state` 的 `perHand` 变为 `true`。
* 单手 API 级真机验证：永久关闭左手 → `driver.txt` 出现 `hand_off_left = 1`；取消 → `0`；
  永久开启左手 → `controllers_with_hands_left = false`；取消 → `true`；
  0 秒屏蔽不建立强制；强制左手 → 写入 `controllers_with_hands_left = false`，2 秒后到期自动回 `true`；
  左右都永久关闭 → 主开关自动关、两开关复位并置弹窗标记；最后还原 → `handtracking.conf`/`driver.txt` 与测试前 sha256 完全一致。
* 风扇面板（`/home/steamos/sf-fan-qam`、`/etc/systemd/system/sf-fan-qamd.service`）确实已装在设备上：
  守护进程启动日志会记录检测到它，并继续用 `fht-qam-*` 独立前缀注入；未修改它的任何文件/服务。

仍需人工在头显里确认的点（代码路径已通，属观感/物理行为）：

1. 实际戴头显时面板在 QAM 里的排版/缩放（QAM 面板实际尺寸下字号是否合适）；本地预览按 540px 宽调过。
2. 单手开关对真实手柄/手的物理效果：关闭左手后左手手追消失、手柄接管该侧；永久开启/强制时该侧手柄让位。
3. 与风扇面板**同时显示**两个标签的回归（设备上风扇面板的服务存在，但本次真机 QAM 的标签列表里只看到原生标签 + 本面板标签，
   未确认风扇面板当时是否在运行/注入）。
4. `fast_hands.sh set 60` 重启保护、`Open UmeFrame` 拉起 `fht_settings` 的真机触发（逻辑与命令同官方用法，未在重启场景实测）。

## 本地验证（开发机）

* 后端单测 16 项通过（含新增：还原后 `driver.txt` 逐字节一致）。
* 无头 Chrome 端到端（模拟真实 QAM DOM：`#QuickAccess-Menu` / `[role=tablist]` / `quickaccess_content_*`）通过：
  标签插在 `?` 右侧、原生标签切走时隐藏本面板并可切回、首启设置、备份、主开关、强制双手、永久开启二次确认、
  zh-Hant 界面与语言同步、还原后文件逐字节恢复并重新上锁。
* `node --check device/fht_qam.js` 通过；驱动补丁在设备上真实编译通过。


## 备份位置

备份与 marker 放在 **`~/.local/share/umeframe-quick-panel-backup/`**（独立于程序目录和 `~/.config/fht-qam/` 状态目录，误删程序目录不会带走备份）。设置面板最下方（版本号上方）显示：`备份位置：/home/steamos/.local/share/umeframe-quick-panel-backup/`。旧版本放在 `~/.config/fht-qam/backup` 的备份会在启动时自动迁移过去。正常卸载在恢复文件并清 marker 后会连同备份目录一起删除（`uninstall.sh` / 面板内卸载一致）。

## 强制一侧手追时不再闪手柄射线（驱动补丁追加）

官方驱动在手暂时丢失（手出视野/追踪抖动/`no_data`>3s）时会把该侧角色还给手柄，即使 `controllers_with_hands_<side> = false` 也一样，于是手柄射线每隔几秒冒一次。`apply_perhand.py` 追加 `force-hold-role`：强制/永久开启的一侧在生效期间即使手丢失也保持手设备角色；强制到期或关闭永久开启后恢复正常，`hand_off_<side> = 1`（永久关闭）仍优先。需重新编译并安装驱动（见 device/patch/README.md）。

## 支持的 UmeFrame 版本

- 官方仓库 <https://github.com/zymooll/UmeFrame>：官方 bundle 的 `VERSION` 为 **`v1.2.0`**（基础版本 1.2.0）。
- NPU 分叉 <https://github.com/wszyzs/UmeFrame-NPU-Temp>：**`VERSION` = `1.2.0+cdsp_hmx.6d7162`**，现有 tag **`v1.2.0-cdsp_hmx.6d7162-qp1`** —— 即 **1.2.0 后面带后缀**（`-xxx` 或 `+xxx`，启用 NPU）的版本同样支持，例如 `1.2.0-npu`、`1.2.0+cdsp_hmx`。
- 判定正则：`^\s*v?1\.2\.0(?:[-+][0-9A-Za-z][0-9A-Za-z._\-+]*)?\s*$`；不匹配的版本会弹“不兼容的 UmeFrame 版本”提示（可强制启用/勾选永久忽略）。
- 以上与推理后端无关：CPU（`ncnn_int8`/`onnx`）和 NPU（`cdsp_hmx`）共用同一份快捷面板逻辑，不需要为 NPU 单独适配或单独构建；
  驱动补丁与 tracker 补丁也只看源码版本（1.2.0 系列），与后端无关。

## 目录

```text
device/fht_qamd.py          用户级守护进程：状态机、备份/还原/标记、HTTP API、CDP 注入器、更新渠道（仅 Python 标准库）
device/fht_qam.js           构建产物：注入 QAM 的完整前端（Shadow DOM，独立前缀）
device/lang/zh|zh-Hant      同步语言时写入 UmeFrame 的修改版 UI 资产
device/fht-qam.service.in   用户级 systemd 单元模板
device/patch/               单手驱动补丁（apply_perhand.py、driver_fht_perhand.patch、README）
src/panel.html              面板 HTML/CSS 来源（来自 umeframe-qam-demo.html）
src/adapter.js              注入适配层：Shadow DOM 宿主、QAM 标签注入、后端 API、所有交互
src/i18n.json               en / zh / zh-Hant 文案
tools/build.py              生成 fht_qam.js
tools/make_hant.py + hant_pairs.json  生成正宗繁体资产
tools/browser_test.py       无头 Chrome 端到端测试
tests/test_daemon.py        后端单测
install.sh / uninstall.sh / diagnose.sh
VERSION                     当前版本（0.2.0；daemon 与更新包都读它）
tools/make_release.py       打自更新包（dist/）
tools/publish.py            提交源码 + 建 Release + 上传资产
.github/workflows/release.yml  推 v* tag 自动构建并发布（tag 带 - 为 Beta）
```

## 完整使用说明

### 1. 安装

在 Frame 上（普通 `steamos` 用户，**不需要 sudo，不改系统文件**）：

```bash
cd ~/umeframe-quick-panel      # 或解压后的源码目录
sh install.sh
```

`install.sh` 做的事：把 `device/fht_qamd.py`、`device/fht_qam.js`、`device/lang/`、`VERSION` 复制到 `~/.local/share/umeframe-quick-panel/`；写用户级 unit `~/.config/systemd/user/fht-qam.service`；`systemctl --user daemon-reload`、`enable`、`restart`；等 `127.0.0.1:17872/health` 就绪。脚本不会删 `~/.config/fht-qam/` 里的状态，也不会删备份目录。

装好后守护进程每 3 秒扫描 GamepadUI 的 CEF 调试端口（默认 8081），把前端注入所有 `valve.steam.gamepadui.barpopup` 页面（QAM 所在 overlay）。SteamVR 当时没开也没关系，起来后自动注入。

### 2. 打开面板

戴头显，按常规方式打开 QAM（点仪表板底栏的电池图标）；QAM 底栏最后一个原生 `?` 标签右侧会出现一个**手形标签**，点它展开「UmeFrame Quick Panel」。

- 标签/面板全部放在 Shadow DOM 里（`#fht-qam-root`、`#fht-qam-tab`、`#fht-qam-panel`），只用 `fht-qam-*` 前缀；只插自己的节点，不删除/不改原生 DOM；与风扇面板（`sf-fan-qam`）各自独立，同一 QAM 页可共存。
- 面板宽度按 540px 设计布局，再按 QAM 内容 wrapper 的实际宽高等比缩放（`transform: scale(k)`，0.45–1.6），窗口尺寸变化自动重算；设置弹窗按宿主高度自适应并可在内部滚动。
- 所有下拉（语言、更新渠道）是面板内自绘的展开列表，不依赖 CEF 原生 `<select>` 弹层。

### 3. 首次使用：必须先备份

- 首次打开若没有有效备份，会自动弹出设置；主面板标题下常驻红字提醒（中英双语）。
- 点设置顶部的 **Modify and Back Up Original Config / 修改并备份原配置**：先把当前 UmeFrame 文件（`handtracking.conf`、`driver.txt`、`fast_hands`、`bin/fht_settings`、`share/fht_settings/settings.rml`、`share/fht_settings/fonts/simhei.ttf` 中存在的那些）复制进备份目录并写 SHA-256 清单，再应用；成功后才解锁主开关、强制、永久开关、屏蔽时长、防卡保护、语言同步、还原、更新；按钮隐藏。
- 已有备份再点会覆盖旧备份（备份的是当前状态）。
- 门禁：无备份/未修改时，除设置齿轮、修改备份按钮、语言、打开 UmeFrame 之外全部禁用。
- 备份目录固定在 **`~/.local/share/umeframe-quick-panel-backup/`**（`manifest.json`、`files/…`、`marker`），**不在软件目录内**；设置面板最下方（版本号上方）显示 `备份位置：/home/steamos/.local/share/umeframe-quick-panel-backup/`。
- 标记（marker）只在备份后真正改过 UmeFrame 文件（主开关、强制、永久开关、语言同步）才写；只是备份不写。

### 4. 主面板功能

- **Camera Hand Tracking / 摄像头手追**（主开关）：读/写 `handtracking.conf` 的 `enabled`（1=开，0=暂停），实时生效，不持久化到面板状态。关闭时自动清空强制进度、重置并禁用“永久开启”。重新打开且 `fht-trackerd` 未运行时，会用 `systemctl --user start fht-trackerd` 拉起。
- **Force Tracking（强制手追）**：
  - `Force Left` / `Force Right`（需驱动补丁）：写 `driver.txt` 的 `controllers_with_hands_left/right = false`，该侧手优先于手柄，持续“屏蔽手柄输入时长”后自动还原；补丁版驱动在强制期间即使手暂时丢失也保持该侧角色，因此不会闪手柄射线。点下按钮时还会触发 1.5 秒找手加速（见“原理展示”）——指定侧查找间隔临时降到 35 ms（约每帧）、复核间隔 60 ms、取消隔帧，并在窗口内忽略“手柄在手暂停该侧”的限制。
  - `Force Both`（三击）：三击后 `controllers_with_hands = false`（无驱动补丁）或左右同时按侧写（有补丁）；按钮显示 0/3→3/3 三段进度与果冻动画；屏蔽期间倒计时条显示剩余秒数并禁用所有强制按钮；到时由守护进程自动还原（刷新/重开面板不丢）。
  - 0 秒屏蔽不建立强制；永久关闭那侧 / 主开关关闭时对应强制按钮禁用。
- **Controller input lockout / 屏蔽手柄输入**：显示剩余秒数与进度条，默认 5 秒，可在设置里 0–60 秒（滑块 0–10s，输入框 0–60s）。
- **Current Status 状态卡**（不可点击）：状态（Auto / 强制某侧 / 双手 / 已关闭）、后端（CDSP HMX 等，读 `umetrack_backbone`）、模型（Meta Quest 3 等）、服务（`fht-trackerd` 运行/停止）；未装 UmeFrame 时显示未安装并禁用操作。
- **Open UmeFrame / 打开 UmeFrame**：以用户会话启动 `~/.local/share/frame-hand-tracking/bin/fht_settings`。
- **Permanently Disable 永久关闭（左/右）**：需驱动补丁，写 `hand_off_left/right = 1`，该侧手追不再接管（手柄拥有该侧）；与同侧永久开启互斥。两个永久关闭都打开 → 自动 `enabled = 0`（关闭主开关）、两个开关复位、弹窗提示“左右手手追均已永久关闭，摄像头手追已自动关闭”。
- **Permanently Enable 永久开启（左/右）**：需驱动补丁，写 `controllers_with_hands_left/right = false`，持久化；与同侧永久关闭互斥；已开一侧时按另一侧第一下只进入待确认（蓝圈+提示），第二下才开。主开关关闭时重置并禁用。
- **提示文字**：说明可在 UmeFrame 修改帧率；左右手永久开启同时开启时下次重启 SteamVR / Steam / 设备会自动关掉两开关，如 UmeFrame 是 90Hz 自动改 60Hz；防卡保护可在设置关闭。

### 5. 设置面板

- 顶部：修改并备份按钮（未备份时闪烁）+ 红字双语警告（随按钮显隐）；无备份/未修改时按钮闪烁。
- **Language / 语言**：下拉选择 English / 中文（简体）/ 繁體中文（台灣），只改界面语言 `lang`，与 UmeFrame 语言 `umeLang` 分开保存；下方“同步语言到 UmeFrame”仅 `canModify && lang != umeLang` 时可点：English 用备份里的原语言文件恢复，中文用 `device/lang/zh`，繁中用 `device/lang/zh-Hant`；成功后 `umeLang = lang` 并写 marker。
- **Update channel / 更新渠道**：Stable 或 Beta（见下）。
- **Controller input lockout duration**：0–60s。
- **Anti-stuck protection / 防卡保护**：默认开；关闭需 3 秒倒计时 + 连点 3 次“确定”（每次果冻动画，确定蓝/取消红同尺寸，可取消）；关闭后下次重启不再自动关双永久开启、不再自动 90→60；再点滑块直接重开。
- **Restore / 还原**：二级确认；恢复备份里全部 UmeFrame 文件与配置快照（`umeLang`、永久开/关、`umeframeHz`），`modifiedApplied=false`，保留备份，不删 marker 之外的设置；**不恢复界面语言 `lang`**；备份清单校验失败时拒绝且不改任何文件。
- **Update / 更新**：先 `check_update`，有新版本就 `update_install`（下载→校验 SHA-256→安全解包→替换程序文件→重启服务）。
- **Uninstall / 卸载**：二级警告确认；先按备份恢复所有 UmeFrame 文件（含语言）并清 marker，再停用并删除用户服务、程序目录、状态目录，以及备份目录（`~/.local/share/umeframe-quick-panel-backup/`）。不要直接手删程序目录——那样会留下 marker 与备份，重装时面板会提示用残留备份恢复或“UmeFrame 早已被修改，请重新安装 UmeFrame”。
- 最底下两行小字：`备份位置：/home/steamos/.local/share/umeframe-quick-panel-backup/` 和 `v0.2.1 · by 无色之羽`。

### 6. 版本与重启

- 启动时读 UmeFrame 版本（`VERSION` 等候选文件或环境变量 `FHT_QAM_UME_VERSION`）；兼容规则：`^\s*v?1\.2\.0(?:[-+][0-9A-Za-z][0-9A-Za-z._\-+]*)?\s*$`，官方 `v1.2.0` 与 NPU 分叉 `1.2.0+cdsp_hmx.6d7162` / `v1.2.0-cdsp_hmx.6d7162-qp1` 等 1.2.0+后缀都算兼容；读不到按未知→兼容；不兼容时弹窗可强制启用，可勾选永久忽略（每次重启未勾选都会弹）。
- 防卡保护开启时在两种时机执行，**都是事件驱动、不做定时轮询**：① 守护进程启动（开机/服务重启）；② 常驻的 `busctl --user monitor org.freedesktop.systemd1` 收到 `steamvr_2eservice` 的 `ActiveState → active` 信号（SteamVR 重启、新会话）时执行一次。无兜底轮询；`busctl` 不存在时只有启动检查。内容：左右永久开启同时开着 → 两个都关；`fast_hands` 为 90 → 调官方 `fast_hands.sh set 60` 并写 `umeframeHz = 60`；并弹出提示。
- 主开关、强制模式/进度、待确认侧、弹窗不持久化；其余按交接文档持久化到 `~/.config/fht-qam/state.json`。

### 7. 备份 / 还原 / 残留处理

| 场景 | 行为 |
| --- | --- |
| 首次修改前 | 备份 UmeFrame 会被改的文件 + 快照（不写 marker） |
| 正常修改 | 成功后写 `backup/marker` |
| 正常还原 | 校验清单哈希 → 恢复文件 → 清 marker → `modifiedApplied=false`（保留备份） |
| 强制删除程序后重装 | 有残留备份：问是否用备份恢复（取消=关闭软件，确认=恢复并清 marker）；无备份或恢复后仍有 marker：提示“检测到 UmeFrame 早已被修改，请重新安装 UmeFrame” |
| 卸载 | 恢复文件 → 清 marker → 删程序/状态/备份目录 |

备份里只含 UmeFrame 一侧文件与快照；不含面板 UI、状态、日志、`lang`、屏蔽时长、防卡状态。

### 8. 更新渠道

- 设置里选 **Stable**（只收正式 Release）或 **Beta**（含预发布）；点“更新”会查 GitHub Releases（`wszyzs/umeframe-quick-panel`），有新版则下载 tarball、校验 SHA-256、安全解包并替换程序文件后重启服务，不降级。
- 设备无外网时可在 `~/.config/fht-qam/update-feed` 写一行局域网 `update.json` 地址（`{"channels":{"stable":{...},"beta":{...}}}`，条目含 `version`/`file` 或 `url`/`sha256`）。
- 发布：`python3 tools/make_release.py` 打包到 `dist/`，`GH_TOKEN_FILE=… python3 tools/publish.py` 推源码 + Release；推 `v*` tag 会触发 Actions 自动发布（带 `-` 的 tag 进 Beta）。

### 9. 驱动 / tracker 补丁（单侧功能）

官方 UmeFrame 只有全局 `controllers_with_hands`，没有单侧开关，也没有 tracker 单侧停用；需要应用补丁并重编（只改用户自己的源码副本，不改系统文件）：

- **驱动补丁** `device/patch/apply_perhand.py` → `drivers/steamvr/driver_fht.cpp`：
  - `controllers_with_hands_left/right`、`hand_off_left/right` 四个实时键；
  - `force-hold-role`：强制/永久开启的一侧在生效期间即使手暂时丢失也保持手设备角色，手柄不会抢回、不闪手柄射线（`hand_off_<side> = 1` 仍优先）。
  - 重编 `driver_fht` 装到 `~/.local/share/frame-hand-tracking/driver/fht/` 并重启 SteamVR（旧驱动先备份）。
- 未打补丁时面板自动降级：`perHand=false`，左/右单侧按钮置灰并提示，主开关、强制双手、语言同步、备份/还原/卸载、更新照常可用。
- 补丁与 NPU/CPU 后端无关（与 `umetrack_backbone` 选 `cdsp_hmx` 还是 `ncnn_int8`/`onnx` 无关）；官方重装或升级后需对新源码重新打补丁并重编。
- **PC 串流自动挂起/恢复（已实现）**：`streaming_hands = frame` 下串流开始后打开的手柄到不了 PC，所以串流开始前要让手柄占住角色。Frame 驱动在 `kPcStreaming` 0→1 / 1→0 时写 `~/.config/fht-qam/stream.state` 并向 `stream-events.fifo` 写一行；守护进程监听 FIFO（阻塞读，零轮询），**串流开始**时临时挂起强制与永久开启（驱动键 `controllers_with_hands_* = true`，保存快照），**串流结束**时原样恢复；串流期间这两个操作在面板置灰、后端也拒绝。永久关闭不受影响。仍需用户在开始串流前把两个手柄开着——手柄在线检查尚未实现。
- tracker 侧的“永久关闭 = 该侧整条链路停掉（不做检测/跟踪）”补丁尚未纳入本仓库；目前 `hand_off_<side>` 在驱动层让该侧手不接管，摄像头与 tracker 仍照常工作。

### 10. 文件位置

| 位置 | 内容 |
| --- | --- |
| `~/.local/share/umeframe-quick-panel/` | 程序：`fht_qamd.py`、`fht_qam.js`、`lang/`、`VERSION` |
| `~/.config/systemd/user/fht-qam.service` | 用户级服务（`Restart=always`，不受图形会话 `PartOf` 影响） |
| `~/.config/fht-qam/state.json` | 面板状态（可丢，丢后重建） |
| `~/.config/fht-qam/qam.log` | 守护进程日志 |
| `~/.config/fht-qam/update-feed` | 可选：自建/LAN 更新 feed URL |
| `~/.local/share/umeframe-quick-panel-backup/` | 备份（`manifest.json`、`files/`）与 `marker` |
| `~/.config/frame-hand-tracking/handtracking.conf`、`driver.txt`、`fast_hands` | 被修改的 UmeFrame 用户配置（都在备份里） |
| `~/.local/share/frame-hand-tracking/bin/fht_settings`、`share/fht_settings/settings.rml`、`fonts/simhei.ttf` | 被同步语言时替换的 UmeFrame 语言资产（都在备份里） |
| `~/.local/share/frame-hand-tracking/backup-driver-before-*` | 驱动二进制备份（补丁/角色保持改动前） |

### 11. 诊断与排错

`sh diagnose.sh`（只读）：服务状态、API state、目录、8081 CDP targets、日志尾部。

| 现象 | 排查 / 处理 |
| --- | --- |
| QAM 里看不到手形标签 | `systemctl --user is-active fht-qam.service`；`tail ~/.config/fht-qam/qam.log` 看是否 `CDP connected … barpopup…`；确认开的是仪表板底栏电池图标的 QAM；SteamVR 重启后守护进程会自动重新注入；仍无则看 `~/qf-probe`/diagnose 的 8081 列表 |
| 标签在但面板空白/被裁 | 前端版本 `window.__fhtQam.version`；QAM 内容 wrapper 尺寸；缩放 540→wrapper 宽，`transform: scale`；设置弹窗 max-height 100%（不是 vh） |
| 单侧按钮灰 | `perHand=false`：驱动未打补丁/未重编/被官方升级覆盖；重打 `apply_perhand.py` 重编 driver，重启 SteamVR |
| 强制一侧仍闪手柄射线 | 驱动需包含 `force-hold-role` 且已重启加载；旧日志可出现 `put down / in hand` 每 5 秒循环则说明还是旧驱动 |
| 永久关闭某侧后那侧仍有手/射线 | 看 `driver.txt` 是否有 `hand_off_<side> = 1`；日志是否还有该侧 put down/in hand 循环；driver.txt 修改后 ≤1 秒生效 |
| 强制/永久开启在串流里挡手柄 | `streaming_hands=frame` 下先关掉这类状态并开好手柄再串流（自动处理未做） |
| 更新检查失败 | 设备无外网 DNS 时 GitHub API 失败属正常；接入互联网或配置 `update-feed`（格式见 §8） |
| 版本弹窗每次重启都出现 | 未勾选“永久关闭此弹窗”；或版本不匹配正则（§6） |
| 卸载后重装提示已被修改 | 说明 marker 还在而备份没了：重新安装 UmeFrame 或恢复备份 |

### 12. 开发 / 构建 / 测试

```bash
python3 tools/build.py                 # src/{panel.html,adapter.js,i18n.json} -> device/fht_qam.js
python3 tools/make_hant.py             # 生成 device/lang/zh-Hant
python3 tools/make_preview.py          # preview.html（内嵌真实前端 + mock API）
python3 -m unittest discover -s tests -p "test_*.py"     # 22 项后端单测
python3 tools/browser_test.py          # 无头 Chrome 端到端（需本机 Chrome）
python3 tools/make_release.py          # dist/ 自更新包
GH_TOKEN_FILE=… python3 tools/publish.py   # 推送源码 + Release + 资产
node --check device/fht_qam.js
```

安全边界：只读写用户目录（`~/.config/frame-hand-tracking`、`~/.local/share/frame-hand-tracking`、`~/.config/fht-qam`、`~/.local/share/umeframe-quick-panel*`）与用户级 systemd；不碰 `/opt/steamvr`、`/etc`；驱动/tracker 补丁作用于用户自己的 UmeFrame 源码副本；不修改 UmeFrame 程序本体（语言同步按交接文档替换用户语言资产，且都在备份里可还原）。

## 鸣谢

- 本项目全程由 **大肥鱼** 构建。
