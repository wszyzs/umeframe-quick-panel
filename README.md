# UmeFrame Quick Panel · v0.1

在 Steam Frame 的 **快速设置菜单（QAM）** 底栏 `?` 右侧加一个手追标签，点开后是「摄像头手追」控制面板。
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
