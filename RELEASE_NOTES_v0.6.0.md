# UmeFrame 快速面板 v0.6.0

v0.6.0 带来对 Framely 官方插件格式的适配，同时保留原有独立安装与 QAM 注入方式。

## 一、Framely 插件适配

- 新增 Framely 插件安装入口，遵循官方 `.framely` 插件包格式；安装 hook 通过 `install.sh --framely --yes --quiet` 安装当前用户程序与 `fht-qam.service`。
- `--framely` 模式不会执行 `systemctl --user enable`：服务只在当前会话启动，重启后由 Framely 插件的启用状态决定，不会绕过 Framely 关闭状态自动运行。
- 在 Framely 中关闭插件开关等价于**还原备份并停止 `fht-qam`**。关闭时调用 `restore_fresh`（服务不可用时使用 `fht_qamd.py --restore-only`），重新启用时从全新初始状态开始。
- 在 Framely 中卸载会调用本项目的分阶段卸载流程（`uninstall` 后轮询 `uninstall_progress`），不再直接删除未恢复的配置。

## 二、卸载进度与安全加固

- 卸载保留分阶段进度界面（停止注入 → 恢复文件 → 清理配置 → 移除服务 → 完成），并保留红色错误警告提示；无论成功还是失败都能明确反馈状态。
- 新增 `POST /api/action {"action":"restore_fresh"}` 与 `python3 fht_qamd.py --restore-only`：还原已修改文件、清除 marker、保留备份并把面板设置重置为默认值；重复调用安全。
- 全新安装尚未备份时也可以卸载：继续清理程序、服务和配置，并返回“未找到备份”的警告，不再直接报错中止。
- 卸载的 `done` 阶段在完成实际还原、配置清理、unit/程序/状态与备份移除之后上报；最终服务停止由独立清理步骤在接口响应后执行。
- 源码补丁 `device/patch/apply_qp.py` 仍为可选手动步骤，Framely 安装 hook 不会自动应用。

## 三、版本与验证

- 版本号统一更新为 `0.6.0`，并重新生成注入前端 `device/fht_qam.js` 与浏览器预览 `preview.html`。
- 守护进程单元测试 **45/45 通过**；无头浏览器端到端测试全部通过，覆盖卸载进度、红色警告提示与完成后的关闭流程。

---

# UmeFrame Quick Panel v0.6.0 (English)

v0.6.0 adds support for Framely's official plugin format while preserving the standalone installer and QAM injector.

## 1. Framely plugin support

- Added a Framely plugin installation path using the official `.framely` package format; the install hook runs `install.sh --framely --yes --quiet` to install the per-user files and `fht-qam.service`.
- `--framely` installs the unit without running `systemctl --user enable`: it starts for the current session, while boot startup follows Framely's plugin state and cannot bypass a disabled plugin.
- Turning the plugin OFF in Framely is equivalent to **restoring the backup and stopping `fht-qam`**. It calls `restore_fresh` (or `fht_qamd.py --restore-only` when the daemon is stopped); re-enabling starts from a fresh initial state.
- Uninstalling from Framely invokes this project's staged uninstall flow (`uninstall` followed by `uninstall_progress` polling) instead of leaving modified UmeFrame files behind.

## 2. Uninstall progress and hardening

- Preserved the staged uninstall progress UI (stopping injector → restoring files → cleaning config → removing service → done) and the red error banner, with clear success and failure feedback.
- Added `POST /api/action {"action":"restore_fresh"}` and `python3 fht_qamd.py --restore-only`: restore modified files, clear the marker, retain the backup, and reset panel settings to defaults; repeated calls are safe.
- A fresh install with no backup can now be uninstalled: cleanup continues for files, service, and configuration, and a “no backup found” warning is returned instead of aborting.
- The uninstall `done` phase is reported after actual restore, config cleanup, and unit/program/state/backup removal; the final service stop runs in a separate cleanup step after the API response.
- `device/patch/apply_qp.py` remains an opt-in manual step and is not applied by the Framely install hook.

## 3. Version and validation

- Updated the version to `0.6.0` and rebuilt the injected frontend `device/fht_qam.js` and browser preview `preview.html`.
- Daemon unit tests: **45/45 pass**. Headless browser E2E tests all pass, including uninstall progress, the red warning banner, and dismissal after completion.
