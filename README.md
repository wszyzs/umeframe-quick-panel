# UmeFrame Quick Panel
[中文](README.md) · [English](README.en.md)

在 Steam Frame 的 **快速设置菜单（QAM）** 底栏最后一个原生标签（`?` 帮助）右侧加一个手追标签，点开后是「摄像头手追」控制面板。
功能与交互按 `umeframe-qam-handoff.md`（v0.1 · by 无色之羽）实现。

官方 UmeFrame 没有 QAM 扩展接口 → 用与 `steam-frame-fan-panel` 相同的办法：从 **GamepadUI 的 CEF 调试端口（约 8081）注入**一份前端脚本，
目标页面是 QAM 所在的 `valve.steam.gamepadui.barpopup` overlay；注入脚本把标签克隆到 `#QuickAccess-Menu` 的 `?` 标签右侧、在 `#qam-scroll` 里加自己的内容 wrapper（与原生 wrapper 同 class 结构），面板 UI 放在其中的 Shadow DOM；面板状态交给用户级守护进程读写 **用户自己的** UmeFrame 配置文件。
**不修改 `/opt/steamvr`、`/etc` 或任何系统文件**；不动 UmeFrame 程序本体；备份/还原/卸载全部带 SHA-256 校验。

## 功能对照（交接文档 → 实现）

| 交接文档 | 实现 |
| --- | --- |
| 主面板标题/副标题/无备份红字常驻 | `fht_qam.js` 内 Shadow DOM 面板；首启无备份自动打开设置，不再弹“无备份”弹窗 |
| 主开关“摄像头手追”读实际状态、不持久化 | 读/写 `~/.config/frame-hand-tracking/handtracking.conf` 的 `enabled`（实时生效）；后端每次 `/api/state` 现读文件；关主开关时清空强制进度、重置并禁用“永久开启” |
| 强制左/右/双手 | 双手：驱动 `controllers_with_hands = false`（限时，到点还原）。左/右：需驱动补丁的 `controllers_with_hands_<side> = false`；无补丁时置灰提示 |
| 双手三击 + 3 段进度 0/3→3/3 + 果冻动画 | 前端三击累计，后端只认最终 `force` 动作，倒计时由守护进程执行（刷新/重开面板不丢） |
| 屏蔽条 5s 默认、0 秒不保持选中 | `force {mode, endsAt, totalMs}`；0 秒直接拒绝建立强制 |
| 状态卡：状态/后端/模型/服务 | 读 `handtracking.conf`（`umetrack_backbone`、`backend`、`umetrack_model`）+ `systemctl --user is-active fht-trackerd` |
| 下滑首项“打开 UmeFrame” | `POST open_umeframe` 以用户会话启动 `~/.local/share/frame-hand-tracking/bin/fht_settings` |
| 永久关闭 左/右，互斥、双开弹窗 | 写驱动 `hand_off_left/right = 0\|1`；双开 → 自动 `enabled = 0`、重置两开关、弹窗；旧状态在启动时同样处理 |
| 永久开启 左/右，互斥、第二只手需二次确认 | 写 `controllers_with_hands_left/right = false`；待确认态（蓝圈+提示）纯前端，其它操作取消；主开关关时重置并禁用 |
| 设置：修改并备份原配置（闪、成功隐藏） | `backup_apply`：先按 `TRACKED_FILES` 复制当前 UmeFrame 文件 + 哈希清单，再应用；无备份/未修改时按钮闪烁、红色双语警告随按钮显隐；已有备份再点覆盖 |
| 门禁：无有效备份时除齿轮/修改/语言/打开 UmeFrame 外全部置灰 | 后端每个改 UmeFrame 的动作都校验 `modifiedApplied && backupExists && manifest_valid()`；前端同步置灰 |
| 语言 `lang` 与 `umeLang` 分开；语言同步按钮 | `lang` 只存插件；`lang_sync` 时：English → 从备份恢复原始语言文件；中文 → `device/lang/zh`；繁中 → `device/lang/zh-Hant`（正宗台湾用语，见 §7） |
| 还原：二级确认、只恢复 `umeLang` 不改 `lang`、清标记、保留备份 | `restore`：先校验清单哈希，全部成功才写；恢复文件与快照；`modifiedApplied=false`；保留备份；不删 UI 语言 |
| 卸载：确认弹窗、先用备份恢复再移除插件 | `uninstall`：恢复 → 清标记 → 自删除 install 目录与 `~/.config/fht-qam`（含备份）并停用 user 服务 |
| 防卡保护：默认开、3s 倒计时+3 次确认+果冻、关闭后 90Hz/双开不再自动处理 | `protectionDisabled` 持久化；守护进程启动时（即 SteamVR/设备重启后）执行：双永久开启→都关；`fast_hands` 为 90→调用官方 `fast_hands.sh set 60` |
| 屏蔽时长 0–10s 滑块 / 0–60s 输入 clamp | `set_cooldown` 后端 clamp 0..60000ms |
| 版本不兼容弹窗（中上英下、强制启用、每次重启提示、勾选永久忽略） | 读 `~/.local/share/frame-hand-tracking/VERSION`（兼容 `1.2.0`；未知视为兼容）；`ignoreVersionWarning` 持久化，未勾选每次启动弹 |
| 备份只含 UmeFrame 一侧会被改的文件 | `handtracking.conf`、`driver.txt`、`fast_hands`、`bin/fht_settings`、`share/fht_settings/settings.rml`、`fonts/simhei.ttf`；不含 UI/日志/清单/`lang`/屏蔽时长/防卡状态 |
| 标记只在备份后真正用了会改 UmeFrame 文件的功能才写 | `set_master` / `force` / `set_perm_*` / `lang_sync` 成功后才写 `~/.local/share/umeframe-quick-panel-backup/marker`；`backup_apply` 不写 |
| 残留备份 / 已被修改 检测 | 启动状态计算 `residual`（marker+backup 且未 applied）/`damaged`（marker 且无 backup），对应弹窗与 `restore_residual` |
| 持久化/不持久化清单 | 状态文件 `~/.config/fht-qam/state.json` 仅存交接文档 §4 列出的字段；主开关/强制模式/进度/待确认/弹窗不持久化 |
| 与风扇面板互斥 | 只用自己前缀 `#fht-qam-root` / `window.__fhtQam` / `.fht-qam-*`，幂等注入、只插不删原生节点、不共享 timer/全局；不改风扇面板的服务/文件；检测到它时只写一行日志 |

## 安装（在 Steam Frame 上，普通 `steamos` 用户，无需 sudo）

```bash
# 把本目录拷到 Frame，例如 ~/umeframe-quick-panel
cd ~/umeframe-quick-panel
sh install.sh
```

安装内容（全在用户目录）：

```text
~/.local/share/umeframe-quick-panel/   代码（fht_qamd.py、fht_qam.js、lang/）
~/.config/fht-qam/                     状态 state.json、日志 qam.log（可丢）
~/.local/share/umeframe-quick-panel-backup/   备份（manifest.json、files/）与 marker；独立于程序/状态目录，设置面板最下方显示该路径
~/.config/systemd/user/fht-qam.service 用户级服务（Restart=on-failure）
```

`install.sh` 会等守护进程的 `/health` 就绪。之后戴头显打开 QAM，在 `?` 右侧点手形标签即可。
若装的时候 SteamVR 没开，守护进程会每 3 秒重试 CDP 连接，SteamVR 起来后自动注入，不需要重装。

**单手开关**（强制左/右、永久关闭/开启左/右）需要先应用可选驱动补丁，见 [`device/patch/README.md`](device/patch/README.md)。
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

## 界面缩放

面板按 540px 设计宽度排版；注入 QAM 后按真实内容 wrapper 的宽度等比缩放（`transform: scale(k)`，k = wrapper宽/540，限制 0.45–1.6），不改变设计布局，不再把字号/行压扁挤在一起；QAM 尺寸变化时自动重算。

## 强制一侧手追时不再闪手柄射线（驱动补丁追加）

官方驱动在手暂时丢失（手出视野/追踪抖动/`no_data`>3s）时会把该侧角色还给手柄，即使 `controllers_with_hands_<side> = false` 也一样，于是手柄射线每隔几秒冒一次。`apply_perhand.py` 追加 `force-hold-role`：强制/永久开启的一侧在生效期间即使手丢失也保持手设备角色；强制到期或关闭永久开启后恢复正常，`hand_off_<side> = 1`（永久关闭）仍优先。需重新编译并安装驱动（见 device/patch/README.md）。

## 支持的 UmeFrame 版本

- 官方仓库 <https://github.com/zymooll/UmeFrame>：官方 bundle 的 `VERSION` 为 **`v1.2.0`**（基础版本 1.2.0）。
- NPU 分叉 <https://github.com/wszyzs/UmeFrame-NPU-Temp>：**`VERSION` = `1.2.0+cdsp_hmx.6d7162`**，现有 tag **`v1.2.0-cdsp_hmx.6d7162-qp1`** —— 即 **1.2.0 后面带后缀**（`-xxx` 或 `+xxx`，启用 NPU）的版本同样支持，例如 `1.2.0-npu`、`1.2.0+cdsp_hmx`。
- 判定正则：`^\s*v?1\.2\.0(?:[-+][0-9A-Za-z][0-9A-Za-z._\-+]*)?\s*$`；不匹配的版本会弹“不兼容的 UmeFrame 版本”提示（可强制启用/勾选永久忽略）。
- 以上与推理后端无关：CPU（`ncnn_int8`/`onnx`）和 NPU（`cdsp_hmx`）共用同一份快捷面板逻辑，不需要为 NPU 单独适配或单独构建；
  驱动补丁与 tracker 补丁也只看源码版本（1.2.0 系列），与后端无关。

## 更新渠道（Stable / Beta）

面板设置里新增 **更新渠道**：

| 渠道 | 对应 GitHub Release | 说明 |
| --- | --- | --- |
| **Stable**（默认） | 正常发布（非 pre-release） | 只收稳定版 |
| **Beta** | 勾了 pre-release 的发布（tag 形如 `v0.2.1-beta.1`） | 连同预发布一起收，取版本号最高的一个 |

* “更新”按钮现在是真的更新：`check_update` 调 GitHub Releases API（仓库默认 `UPDATE_REPO_DEFAULT`，可用环境变量 `FHT_QAM_UPDATE_REPO=owner/repo` 覆盖，也在 `state.json` 之外可配），按当前渠道挑版本、和已安装版本做 semver 比较；有新版本时下载 `umeframe-quick-panel-<ver>.tar.gz`，**先校验 SHA-256**（GitHub Release asset 的 digest，缺失则读 release 里的 `update.json`），再安全解包（只允许 `VERSION` 与 `device/`，拒绝路径穿越/链接），原子替换 `~/.local/share/umeframe-quick-panel/` 里的 `fht_qamd.py`、`fht_qam.js`、`lang/` 和 `VERSION`，最后重启用户级 `fht-qam.service`。备份在 `~/.local/share/umeframe-quick-panel-backup/`（marker 同目录）、状态在 `~/.config/fht-qam/`，更新不会碰它们，也不会碰 UmeFrame 文件。
* 检查结果显示在设置面板版本号上方：`Update available: vX` / `You are on the latest version of this channel`；无更新时点更新只提示已是最新。
* 打包：`python3 tools/make_release.py` 生成 `dist/umeframe-quick-panel-<ver>.tar.gz`、`dist/update.json`、`dist/SHA256SUMS`。
* 发布：`GH_TOKEN=... python3 tools/publish.py`（或 `--prerelease` 发 beta）：用 Git Data API 提交全部源码到 `main`，创建 `v<ver>` Release 并上传 tarball / `update.json` / `SHA256SUMS`；`UPDATE_REPO_DEFAULT` 会自动改成发布账号。推一个 `v*` tag 也会触发 `.github/workflows/release.yml` 自动打包发布（tag 带 `-` 自动标 pre-release → Beta 渠道）。
* 本地测试：`tests/test_daemon.py` 覆盖版本比较、双渠道选择、draft/prerelease 过滤、digest/update.json 校验、安装（文件替换、VERSION 更新、update.tmp 清理）、错误校验和与路径穿越拒绝。


**仓库与发布**：<https://github.com/wszyzs/umeframe-quick-panel> ・
稳定版 Release <https://github.com/wszyzs/umeframe-quick-panel/releases/tag/v0.2.0> ・
Beta 预发布 <https://github.com/wszyzs/umeframe-quick-panel/releases/tag/v0.2.1-beta.1>（同代码，仅版本号不同，用于验证 Beta 渠道）。

真机验证（Frame 10.35.78.1，无外网）：通过 `~/.config/fht-qam/update-feed` 指向局域网 `update.json`（格式见上），
在面板/API 切到 Beta → `check_update` 找到 0.2.1-beta.1 → `update_install` 下载并校验 SHA-256 → 替换 `~/.local/share/umeframe-quick-panel/`
并自动重启服务，`/api/state.version` 变为 `0.2.1-beta.1`；切回 Stable 后因已装版本更高显示“已是最新”，不降级。
设备当前无外网 DNS（仅 10.35.78.0/24 AP 网段），默认走 GitHub API 的检查会报名称解析失败；联网后或配置 LAN feed 即可。


**性能约定**：面板打开时前端每 1.2 秒请求一次 `/api/state`（此时读 `fast_hands`、配置等小文件）；面板关闭后守护进程不读 UmeFrame 文件、不轮询 `systemctl`；唯一的后台定时器只比较内存里的强制到期时间戳，强制创建/结束时立即唤醒。运行中把 UmeFrame 切到 90Hz 就随它去——不会自动干预，只有下次重启才由防卡保护把 90 降回 60；面板打开期间检测到 90Hz 会把模式类控件置灰并拒绝后端操作，切回 60/Off 自动恢复。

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
  - `Force Left` / `Force Right`（需驱动补丁）：写 `driver.txt` 的 `controllers_with_hands_left/right = false`，该侧手优先于手柄，持续“屏蔽手柄输入时长”后自动还原；补丁版驱动在强制期间即使手暂时丢失也保持该侧角色，因此不会闪手柄射线。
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

- GitHub 仓库：<https://github.com/wszyzs/umeframe-quick-panel>；Stable 取最新非预发布 Release，Beta 取最新（含预发布）Release；按 semver 比较（`v0.2.1 > v0.2.1-beta.1 > v0.2.0`），不降级。
- `check_update` 默认查 GitHub Releases API（`UPDATE_REPO_DEFAULT`，可用环境变量 `FHT_QAM_UPDATE_REPO` 覆盖）；若存在 `~/.config/fht-qam/update-feed`（一行 URL）或环境变量 `FHT_QAM_UPDATE_FEED`，则改用该 feed 的 `update.json`（`{"channels":{"stable":{...},"beta":{...}}}`，条目含 `version`、`file`/`url`、`sha256`）。设备没有外网时可指向局域网 HTTP 服务。
- `update_install`：下载 `umeframe-quick-panel-<ver>.tar.gz` → 校验 SHA-256（release asset digest 或 update.json）→ 仅允许包内 `VERSION` 与 `device/` 且拒绝 `..`/链接 → 原子替换安装目录下的 `fht_qamd.py`、`fht_qam.js`、`lang/`、`VERSION` → 1 秒后 `systemctl --user restart fht-qam.service`。不碰备份、状态、UmeFrame 文件。
- 打包：`python3 tools/make_release.py` → `dist/umeframe-quick-panel-<ver>.tar.gz`、`dist/update.json`、`dist/SHA256SUMS`。
- 发布：`GH_TOKEN_FILE=… python3 tools/publish.py`（`--prerelease` 发 Beta）或推 `v*` tag 触发 `.github/workflows/release.yml`。

### 9. 驱动 / tracker 补丁（单侧功能）

官方 UmeFrame 只有全局 `controllers_with_hands`，没有单侧开关，也没有 tracker 单侧停用；需要应用补丁并重编（只改用户自己的源码副本，不改系统文件）：

- **驱动补丁** `device/patch/apply_perhand.py` → `drivers/steamvr/driver_fht.cpp`：
  - `controllers_with_hands_left/right`、`hand_off_left/right` 四个实时键；
  - `force-hold-role`：强制/永久开启的一侧在生效期间即使手暂时丢失也保持手设备角色，手柄不会抢回、不闪手柄射线（`hand_off_<side> = 1` 仍优先）。
  - 重编 `driver_fht` 装到 `~/.local/share/frame-hand-tracking/driver/fht/` 并重启 SteamVR（旧驱动先备份）。
- 未打补丁时面板自动降级：`perHand=false`，左/右单侧按钮置灰并提示，主开关、强制双手、语言同步、备份/还原/卸载、更新照常可用。
- 补丁与 NPU/CPU 后端无关（与 `umetrack_backbone` 选 `cdsp_hmx` 还是 `ncnn_int8`/`onnx` 无关）；官方重装或升级后需对新源码重新打补丁并重编。
- 官方 `streaming_hands = frame` 时串流开始后打开的手柄到不了 PC：串流前先开两个手柄；强制/永久开启这类“手优先于手柄”的状态在串流期间会挡手柄，目前需手动先关掉再串流（自动串流挂起与手柄在线检查尚未实现）。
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
