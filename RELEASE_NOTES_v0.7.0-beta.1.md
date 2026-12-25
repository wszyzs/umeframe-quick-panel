# UmeFrame 快速面板 v0.7.0-beta.1（测试版）

> ## ⚠️ 测试版（Beta）
> 核心流程已通过 177 项单元测试与浏览器端到端测试，但尚未完成实机完整验证，可能存在未知问题。请先备份，遇到问题欢迎反馈。

本版是 v0.6.7 之后的首个 0.7 测试版（Release 标签 `v0.7.0-beta.1`，GitHub 预发布）。包版本号整体为 `0.7.0-beta.1`：`VERSION`、`manifest.json`、Framely 清单、前端版本显示与更新资产名（`umeframe-quick-panel-0.7.0-beta.1.tar.gz`、`ume.umeframe-quick-panel-0.7.0-beta.1.framely`）一致采用预发布版本，从而让仍在 0.6.7 的旧更新器可直接识别本包，并让后续正式版 `0.7.0` 按 semver 自动覆盖本测试版。二进制补丁握手常量 `QP_PATCH_VERSION` 与补丁产物相互独立，继续保持 `0.7.0`（已构建验证的差分包无需重做）。相较 v0.6.7，本版新增了差分补丁自动下载与两步安装、原生 `zymooll/UmeFrame` 变体支持（取代已删除的 `wszyzs/UmeFrame-NPU-Temp`）、CI 差分补丁流水线与 `patches` 预发布，以及一轮面向安全与崩溃恢复的加固。

## 一、差分补丁消费端（bsdiff）与两步安装

- 守护进程内置纯 Python 标准库 bspatch 差分消费端，按已安装二进制的原始 SHA-256 精确选择条目；合成结果必须同时通过原版哈希、差分哈希与修改版哈希三重校验。
- 设置页按需出现补丁入口（握手正常时隐藏）：
  - `offer`：显示检测到的 UmeFrame 版本、后端与差分大小；
  - `downloading`：四阶段进度（下载差分 / 校验原版 / 合成补丁 / 校验结果）；下载与合成只写入面板自己的 `patch-stage/` 暂存目录，不触碰 UmeFrame 安装目录；
  - `ready`：提示点击「修改并备份原配置」启用；
  - 成功提示：提醒重启 `fht-trackerd.service` / SteamVR 生效。
- **两步安装**：下载不等于安装；只有用户显式点击「修改并备份原配置」才会先备份（备份清单 v2 纳入 `driver_fht.so` + `fht-trackerd`）→ 成对替换 → 校验结果；还原 / 卸载按备份回滚二进制。
- **内置差分优先（离线可用）**：`device/patch/prebuilt/` 随面板包分发，内含两对真实 1.2.0 二进制差分——Minty245 v1.2.0 官方原版（CI 原版锚定 `ci-ubuntu-22.04-arm`）与 zymooll/UmeFrame `182f3b4b58` 的 Frame 原生构建（`frame-native`）；仅凭内置包即可在完全离线时完成 offer → 下载 → ready → 应用。未命中再查询专用 `patches` Release 的 `patch-index.json`；均无适配或离线时显示「暂无适配补丁」并保留「检查更新」，不碰二进制、其它功能照常。
- **0.7.0 握手校验**：所有内置差分的修改版二进制内嵌 `QP_PATCH_VERSION=0.7.0`；新增单元测试从每个内置修改版产物中独立提取握手，并与守护进程期望版本比对（实测 minty / zymooll 共 4/4 通过）。

## 二、变体支持：zymooll/UmeFrame 取代已删除的 NPU-Temp

- `wszyzs/UmeFrame-NPU-Temp` 仓库已删除退役；原作者 **zymooll/UmeFrame** 主线现已原生支持 CDSP HMX NPU（裸机 Hexagon v75 CDSP HMX FP16 主干 + 活动槽掩码，并可自动回退 CPU `ncnn_fp16`）。本版支持的变体改为：
  - **`zymooll`**：`zymooll/UmeFrame` 主分支（仅源码安装，走官方 `frame_install.sh`；仓库没有 `VERSION` 文件，面板显示 `unknown` 属正常；存在 `.git` 时按提交锚定显示为 `1.2.0+cdsp_hmx.<7位提交>`，例如 `1.2.0+cdsp_hmx.182f3b4`）；
  - **`minty`**：`Minty245/UmeFrame` 官方最新版 v1.2.0（CPU 后端）。
- 变体检测顺序：索引条目的原版二进制哈希匹配（权威）→ 已暂存 / 已应用条目 → 源码目录 git remote → README 标记 → 目录名；旧 `npz` / NPU-Temp 安装会被识别为退役并降级为未知变体（只显示暂无适配，不提供补丁，不碰二进制）。
- **Frame 原生风味锚定**：原生 Frame 自编译产物按原始二进制 SHA-256 精确匹配；`patches` Release 索引会在 CI / 内置条目之外并列记录 `frame-native` 风味条目（`pristine sha256` 仍是唯一权威门禁，版本与变体字符串只作展示元数据）。
- 前端三语言（en / zh / zh-Hant）补丁条目展示变体标签：「原作者 zymooll NPU 版」/「Minty245 社区版」。
- 源码补丁按变体拆分：`device/patch/quick-panel-zymooll.patch`（`apply_qp.py` 默认）与 `device/patch/quick-panel-minty.patch`；旧 `quick-panel.patch` 与旧分步脚本退役。README 与安装文档已同步更新（含 `~/UmeFrame-src` 示例）。

## 三、CI 差分补丁流水线

- `.github/workflows/patch-build.yml` 按变体构建原版与修改版 arm64 二进制、生成 bsdiff 差分与哈希索引，并发布到固定专用 Release（tag `patches`，不参与 latest），面板更新与补丁产物解耦。
- 面板包内置 `device/patch/prebuilt/`（`patch-index.json` + 差分文件）；发布、自更新、Framely 打包与安装流程均同步携带该目录。

## 四、安全与可靠性加固（审阅整改）

- **安装路径固定**：差分索引与暂存清单中的 `install_path` 只允许精确白名单映射（`fht-trackerd` → `bin/fht-trackerd`；`driver_fht.so` → `driver/fht/bin/linuxarm64/driver_fht.so`），严格规范化 POSIX 相对路径，拒绝 `..`、绝对路径、反斜杠、重复目标和符号链接 / junction 越出 UmeFrame 根目录。
- **资源上限与网络守卫**：补丁索引 ≤ 1 MB 且条目数 ≤ 128；单个差分下载 ≤ 2 MB（超限 `Content-Length` 与读取过程双重拒绝）；bspatch 接收预期输出大小并设 64 MB 硬上限，在分配前拒绝超限头部；bzip2 解压改为分块有界；自更新包下载 ≤ 64 MB；所有网络抓取仅允许 http(s) 且拒绝 loopback / 私网 / link-local 等地址，连接层校验实际对端 IP 并复查每次重定向（用户显式配置的局域网 `update-feed` 及其同源下载除外）。
- **崩溃窗口保留回滚资格**：应用暂存补丁前先持久化 `modifiedApplied`、`backupSnapshot`、`patchAppliedFiles`（预期修改版哈希）、`patchAppliedEntry` 并写入 marker，再写二进制；即使写完二进制后崩溃，重启后仍可凭备份回滚已打补丁的二进制；若尚未写入二进制，还原时对已与备份一致的二进制安全 no-op。
- **单一操作锁**：补丁下载 / 应用、还原路径、自更新安装与卸载共用一把操作锁串行化，冲突返回 `operation_in_progress`；下载与暂存提交、二进制替换前复查取消标记；卸载会先取消并等待进行中的补丁下载线程退出，再恢复文件与删除安装树。
- **patchMismatch 安全模式可经暂存补丁恢复**：在旧握手补丁导致的安全模式中，下载并校验好适配补丁后，「修改并备份原配置」按钮会重新可用（仅限 `safeModeReason=patchMismatch` 且补丁 ready）；「备份缺失」安全模式仍保持只读。
- **0.6.7 旧补丁迁移引导**：命中已知 0.6.7 时代补丁二进制哈希且握手不匹配时，不再静默只显示「暂无适配」，而是显示专门的引导状态：「当前二进制由 0.6.7 旧版面板打过补丁，无法直接升级。请重新安装 UmeFrame 后再试。」
- **还原告警合并**：UmeFrame 更新后还原时，若语言 / 设置资源与已打补丁二进制同时被跳过，告警会同时包含两类信息，不再丢失二进制跳过提示。
- **还原告警本地化**：仅二进制被跳过时的告警（`UmeFrame binaries were updated…`）不再直接显示英文原文，已补齐 en / zh / zh-Hant 三语言翻译（还原弹窗与 toast 均生效）。
- **更新流程与版本规则**：本版发布 tag `v0.7.0-beta.1`、包 `VERSION`、资产文件名与 `update.json` 版本统一为 `0.7.0-beta.1`（二进制补丁握手仍为 `0.7.0`）。旧 0.6.7 更新器可按 tag 名称找到资产且 `VERSION` 与 tag 一致；安装本测试版后，正式版 `0.7.0` 按 semver 高于 `0.7.0-beta.1`，可自动更新。面板默认通过 GitHub Releases API 列表解析最新版本（Stable 跳过预发布，Beta 包含预发布），以 Release 内 `update.json` 为权威元数据，获取失败时回退到 tag 归一化版本与资产 digest；新版更新器仍兼容 tag 与包核心版本不一致的旧布局。`update-feed` 写 `tag:vX.Y.Z-beta.N` 可固定解析指定 GitHub Release。
- **已知限制（0.6.7 自动升级）**：0.6.7 的旧更新器只复制程序与语言文件，不会复制本版新增的内置补丁目录 `device/patch/prebuilt/`。因此从 0.6.7 自动升级上来的安装，离线内置补丁暂不可用（联网从 `patches` 源下载补丁不受影响）；需要离线内置补丁时，请用本版 `.framely` 全新安装一次即可。

## 五、验证

- 单元测试：177/177 通过（含差分往返、新内置差分握手 4/4、内置包离线全流程、路径固定与符号链接 / junction 逃逸、规模上限与 URL 守卫、崩溃窗口跨重启还原、操作锁与取消、安全模式恢复、旧补丁迁移引导、变体检测、semver 预发布排序、beta 包升级/正式版覆盖/旧布局兼容、更新源回退/固定 tag、发布工具 `--tag`/`--notes` 与非 `--prepared` 频道传递）。
- 浏览器端到端测试：全部通过（含「延后 → 进入 patchMismatch 安全模式 → 下载 → ready → 应用 → 安全模式清除」流程、变体 meta 文案、二进制还原告警翻译）。
- `tools/build.py`、`tools/make_preview.py` 重建同步（`device/fht_qam.js` 185,640 B，`preview.html` 201,503 B）；`node --check` 与 Python 编译检查通过；`tools/make_release.py --channel beta` 重新生成 `dist/umeframe-quick-panel-0.7.0-beta.1.tar.gz`（13,109,533 B，sha256 `ce7c6f96…`），`dist/update.json` version `0.7.0-beta.1` / channel `beta`；`tools/publish.py --tag v0.7.0-beta.1 --notes RELEASE_NOTES_v0.7.0-beta.1.md --prepared --dry-run` 校验一致。
- 本测试版尚未完成实机完整验证；请先备份，遇到问题欢迎反馈。
