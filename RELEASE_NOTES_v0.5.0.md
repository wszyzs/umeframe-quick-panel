# UmeFrame 快速面板 v0.5.0

自 v0.2.1 以来最大的一次更新：**找手提速、状态机修复、升级兼容加固、自更新安全化**，共 40 项单元测试、40 万条时序断言、浏览器端到端与压力测试全部通过。面板 UI 保持原样，仅版本号更新。

## 一、找手速度（核心改进）

- **强制找手命令直达追踪器**：Force 命令由"写配置 → 轮询 → 独立线程"改为 FIFO 直达 trackerd 主循环。实测旧路径仅配置切换即耗时约 240ms，加速窗口大半被冷启动消耗；新路径命令即时生效。
- **加速窗口从首个合格帧起算**：1.5s 高电平从第一个可加速帧开始计时（命令起 4.5s 绝对上限），不再浪费在等待上；每侧连续 2 帧确认即停，零掩码即时取消。
- **强制侧手别纠正**：修复"强制右手却输出左手骨架"的错标问题。仅在严格条件下重标候选（单侧强制 + 双手柄有效 + 距强制侧手柄 <0.20m + 距另一侧 ≥0.20m + 对侧暂停），模型确认逻辑与全部阈值保持不变。
- **丢手重捕不拖慢基础追踪**：强制侧丢失时仅将重捕节拍封顶到 reacquire_ms，基础节拍不受影响。
- **配置变更即时感知**：trackerd 与 driver 配置重载接入 inotify（保留 1s 兜底轮询），配置生效延迟从秒级降到毫秒级。
- 说明：实机量化提速数据暂缺（测试期间头显休眠、0 帧率），以上为路径级改进与日志证据，不虚报数字。

## 二、状态机与稳定性修复

- 修复过期强制的重按竞态（act_force）。
- 串流开始/结束时 driver 与 tracker 两侧配置键同步挂起/恢复，恢复时尊重更新的永久关闭状态。
- 永久关闭（perm-off）优先级恒胜：强制期间关闭权限会收窄模式并取消加速；冷却归零立即结束强制并唤醒调度。
- 强制保持角色让位于 no_data 与分侧 stream_keep_out；paused|boost|hand_force 状态正确传递 controller_pos。
- 面板倒计时只更新文字，不再整页重渲染；teardown 全量清理定时器/监听器（disposed 标志），启动重试计时器纳入管理。
- trackerd 旧分离 FIFO 线程替换为主循环非阻塞有界读取（4×1024、按行解析、4096 上限、FIFO 属主/类型校验），不丢命令、不粘包、不堆积。
- 加速只调节拍，永不覆盖 paused；hand_off 恒胜。

## 三、升级兼容与可维护性

- **混合补丁状态检测**：新增 trackerd 能力探测，driver 与 tracker 均打补丁才启用分侧控制；否则自动回退全局键并清理残留 per-hand 键（幂等、保留注释）。UmeFrame 升级后不再静默失效或写脏配置。
- **升级后误点"从备份恢复"防护**：恢复前逐文件比对线上与备份；检测到 UmeFrame 已更新时跳过语言/设置资产（fht_settings/settings.rml/字体），仅恢复配置并弹出提示，不再把新版文件覆盖回旧版。配置恢复失败则整体中止（all-or-nothing）。
- **统一补丁工具** `device/patch/apply_qp.py` + `quick-panel.patch`：`--check` 明确报告冲突位置，`--generate` 可基于新版原源码重新生成补丁；行尾归一化（CRLF/LF 混合上游树均可应用）；快照回滚、拒绝 root、已应用检测。旧分步脚本标记 deprecated。
- 全部原生侵入点带 `UmeFrame Quick Panel` 注释标记（15 处），上游升级后易于重定位。
- 配置键本身随 UmeFrame 升级存活；二进制补丁失效可检测、可重放。

## 四、自更新与安装安全

- 更新下载与控制解耦（独立锁），下载期间面板操作不再被阻塞。
- 分阶段安装：临时目录 + os.replace 原子替换链，失败自动回滚；tar 成员严格校验，VERSION 必须存在。
- 发布流水线加固：expected-head 保护、非强推、blob 校验、跳过未变更文件、资产上传后尺寸+SHA256 双重核验、HANDOFF/密钥文件排除。

## 五、性能

- driver/语言文件按指纹（dev/ino/size/mtime_ns/ctime_ns）缓存，无变化跳过写盘。
- 调度器精确唤醒；FIFO 读取有界防堆积；find-boost FIFO 增加 O_NOFOLLOW 与 S_ISFIFO 校验。

## 测试

- daemon 单元测试 **40/40 通过**（v0.2.1 为 0；含竞态/串流/权限优先/取消信号/慢更新不阻塞/混合补丁回退/升级恢复防护等专项）。
- BoostTiming 确定性 C++17 测试：**400,059 断言全过**（含 10 万次快速命令）。
- 浏览器端到端（无头）**14 项全过**；压力测试 **A–G 7 项全过**，无 JS 错误。
- Frame 实机部署验证：服务 active、健康接口 0.5.0、日志无异常；旧版完整备份可回滚。

## 兼容版本与更新方式

- 官方 UmeFrame v1.2.0 与 NPU fork（1.2.0+后缀，如 1.2.0+cdsp_hmx）均支持，CPU/NPU 后端无需单独构建。
- 面板：设置 → 更新频道 → Stable → 更新。daemon 校验 SHA-256 后自替换。
- 全新安装/升级后打补丁：`python3 device/patch/apply_qp.py --check <源码目录>` 后应用，详见 device/patch/README.md。
- 注意：driver 补丁需重启 SteamVR 后加载；boost 默认关闭，面板中手动开启。

---

# UmeFrame Quick Panel v0.5.0 (English)

The biggest update since v0.2.1: **faster hand acquisition, state-machine fixes, upgrade-compatibility hardening, and safe self-update**. 40 unit tests, 400k timing assertions, headless browser E2E and stress tests all pass. Panel UI unchanged except version strings.

## 1. Hand-find speed (core)

- **Force commands go straight to the tracker**: replaced "write config → poll → detached thread" with a FIFO drained in the trackerd main loop. The old path spent ~240ms on config switching alone (measured from device logs); commands now take effect immediately.
- **Boost window starts at the first eligible frame**: 1.5s high phase counted from the first eligible frame (4.5s absolute cap from command), 2-consecutive-frame confirm per side, instant zero-mask cancel.
- **Forced-side hand relabel fix**: fixes "force right hand, get left-labeled skeletons". Relabel only under strict conditions (single side forced + both controllers valid + <0.20m to forced-side controller + ≥0.20m from the other + opposite side paused). Model confirmation logic and all thresholds unchanged.
- **Reacquire pacing never slows base tracking**: forced-missing pacing caps to reacquire_ms only.
- **Instant config awareness**: inotify watch on trackerd/driver config reload (1s fallback poll kept); config latency drops from seconds to milliseconds.
- Note: no on-device speed benchmark yet (headset idle at 0 fps during testing); claims above are path-level improvements backed by logs, no inflated numbers.

## 2. State-machine & stability fixes

- Expired-force re-press race fixed (act_force).
- Streaming start/end now suspends/restores BOTH driver and tracker keys; restore respects newer perm-off.
- Perm-off always wins: narrows mode and cancels boost during force; cooldown shrink to 0 ends force and wakes the scheduler.
- Force-hold-role yields to no_data and per-side stream_keep_out; controller_pos passed for paused|boost|hand_force.
- Countdown-only rendering; full timer/listener cleanup on teardown (disposed flag); boot retry timer tracked.
- Old detached FIFO thread replaced by bounded nonblocking main-loop drain (4×1024 reads, line parsing, 4096 cap, FIFO ownership/type checks): no lost commands, no accumulation.
- Boost only adjusts pacing, never overrides paused; hand_off always wins.

## 3. Upgrade compatibility & maintainability

- **Mixed-patch detection**: new trackerd capability probe; per-hand control only when BOTH driver and tracker are patched; otherwise falls back to global keys and cleans stale per-hand keys (idempotent, comments preserved). No silent breakage after UmeFrame upgrades.
- **Restore-after-upgrade guard**: live-vs-backup per-file comparison before restore; if UmeFrame was updated, language/settings assets (fht_settings/settings.rml/font) are skipped with a visible warning; only configs restored. Conf restore failure aborts the whole restore (all-or-nothing).
- **Unified patch tool** `device/patch/apply_qp.py` + `quick-panel.patch`: `--check` reports exact conflict locations, `--generate` regenerates against a new pristine tree; line-ending normalization handles mixed CRLF/LF upstream trees; snapshot rollback, refuses root, already-applied detection. Old step scripts deprecated.
- All native injection points carry `UmeFrame Quick Panel` comment markers (15 sites) for easy re-anchoring after upstream updates.
- Config keys survive UmeFrame upgrades; binary patch breakage is detectable and replayable.

## 4. Self-update & install safety

- Update download decoupled from control (separate lock); panel stays responsive during downloads.
- Staged install: temp dir + atomic os.replace chain with automatic rollback; strict tar member validation; VERSION required.
- Publish pipeline hardening: expected-head guard, non-force push, blob verification, unchanged-file skip, post-upload size+SHA256 verification, HANDOFF/secret exclusion.

## 5. Performance

- Driver/lang files cached by stamp (dev/ino/size/mtime_ns/ctime_ns); no-op writes skipped.
- Precise scheduler wake; bounded FIFO reads; O_NOFOLLOW + S_ISFIFO checks on the find-boost FIFO.

## Tests

- Daemon unit tests **40/40 pass** (v0.2.1 had none; includes race/stream/perm-priority/cancel/slow-update/mixed-patch-fallback/restore-guard cases).
- BoostTiming deterministic C++17 tests: **400,059 assertions pass** (incl. 100k rapid commands).
- Headless browser E2E **14/14**; stress **A–G 7/7**, zero JS errors.
- On-device deploy verified: services active, health endpoint 0.5.0, clean logs; full backup of the old version kept for rollback.

## Supported versions & updating

- Official UmeFrame v1.2.0 and the NPU fork (1.2.0+suffix, e.g. 1.2.0+cdsp_hmx) both supported; CPU/NPU backends need no separate build.
- Panel: Settings → Update channel → Stable → Update. The daemon verifies SHA-256 before replacing its own files.
- Fresh install/upgrade patching: `python3 device/patch/apply_qp.py --check <source>` then apply; see device/patch/README.md.
- Note: the driver patch loads after a SteamVR restart; boost is OFF by default, enable it in the panel.

---

Guided by GPT-6.3 Astra; built jointly by DeepSeek V4.1 Flash and GLM-5.3 Flash.
