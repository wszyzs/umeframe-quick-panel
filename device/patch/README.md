# UmeFrame 源码补丁与安装（Quick Panel v0.7.0）

## 为什么需要

官方 UmeFrame 的 `driver.txt` 只有全局 `controllers_with_hands = true|false`，没有左/右手开关。
Quick Panel 的 **强制左手/右手、永久关闭左/右手、永久开启左/右手** 需要按侧控制，同时还要让驱动、tracker 和找手加速配合工作。

当前 v0.7.0 使用 [`quick-panel-zymooll.patch`](quick-panel-zymooll.patch) 适配 `zymooll/UmeFrame` 主线（Minty245 v1.2.0 官方版用 [`quick-panel-minty.patch`](quick-panel-minty.patch)），由 [`apply_qp.py`](apply_qp.py) 检查、应用和生成。补丁只改用户自己的 UmeFrame **源码副本**；编译安装也只写入 `~/.local/share/frame-hand-tracking/`，不碰 `/opt/steamvr`、`/etc` 或任何系统文件。已退役的 `wszyzs/UmeFrame-NPU-Temp` 变体不再支持，其旧 `quick-panel.patch` 已移除。

## 0.7 自动差分下载（用户端零编译）

普通用户不需要手动编译：面板 0.7 起读取已安装 UmeFrame 的 `VERSION` 与原始二进制 sha256，原生握手不匹配时在设置页显示「检测到 UmeFrame vX.Y.Z，点击下载适配补丁」。

- 索引：先查随包内置的 `prebuilt/patch-index.json`（`device/patch/prebuilt/`，内置 Minty245 v1.2.0 官方二进制的 `ci-ubuntu-22.04-arm` 差分，以及 `zymooll` 主线在 Frame 原生编译的 `frame-native` 差分），未命中再查专用 prerelease 标签 `patches` 上的 `patch-index.json`（`.github/workflows/patch-build.yml` 每日构建并滚动发布，含上述两组 REAL 条目及 `zymooll` 的 `ci-ubuntu-22.04-arm` 辅助条目）。
- 下载（`patch_download`）：按 `variant + version + flavor` 与**原版二进制 sha256** 选中条目 → 取内置差分或下载差分 → 校验差分 sha256 → `bspatch`（纯 Python stdlib `bz2`，无第三方依赖）→ 校验结果 patched sha256 → 暂存到面板自己的 `patch-stage/`。**全程不写 UmeFrame 安装目录**。
- 安装：只有用户在设置页点击现有的『修改并备份原配置』（`backup_apply`）才会先备份（跟踪清单已扩展到 `driver_fht.so` + `fht-trackerd`）→ 成对替换 → 校验 → 启用单手。还原 / 卸载按备份内容回滚二进制；若替换后 UmeFrame 又被更新，还原会跳过已被外部替换的二进制并给出提示。
- 无适配 / 离线：显示「UmeFrame vX.Y.Z 暂无适配补丁，单手功能不可用，其它功能正常」+「检查更新」（`patch_check` 重新拉取在线索引，网络失败只降级不报错）；不动二进制，全局功能照常。
- 替换二进制后需要重启 `fht-trackerd.service` / `steamvr.service` 才生效（与手动编译安装相同）。
- 索引/差分字段与校验规则详见 [`prebuilt/README.md`](prebuilt/README.md)。

Framely 安装 hook 不会自动应用源码补丁，仍由用户在需要单侧功能时手动运行 `apply_qp.py`。

## 与 Framely 插件配合

- Framely 安装 hook 使用 `sh install.sh --framely --yes --quiet` 安装并启动 `fht-qam.service`，但不执行 `systemctl --user enable`；重启后由 Framely 插件的启用状态决定是否启动。
- Framely 关闭插件开关等价于还原备份并停止 `fht-qam`：优先调用 `POST /api/action {"action":"restore_fresh"}`，服务不可用时使用 `python3 fht_qamd.py --restore-only`；重新启用从全新初始状态开始。
- Framely 卸载会调用本项目的分阶段流程（`uninstall` 后轮询 `uninstall_progress`）；没有备份时仍会清理并给出警告。
- 本目录的源码补丁始终是可选手动流程，不会被 Framely 的安装、启用或卸载 hook 自动执行。

补丁覆盖以下 6 个源码文件：

- `drivers/steamvr/driver_fht.cpp`
- `src/daemon/trackerd.cpp`
- `src/backends/backend.h`
- `src/backends/umetrack/umetrack_backend.cpp`
- `src/common/qp_boost.h`（新增）
- `src/common/qp_config_watch.h`（新增）

## 统一应用补丁

在 Frame 上以普通用户身份执行，不要在 `sudo` / root 下运行。需要 `python3` 和 `git` 命令（只调用 `git apply`，UmeFrame 源码目录不必是 Git 仓库）。

```bash
cd ~/umeframe-quick-panel

# 只检查，不写入源码
python3 device/patch/apply_qp.py --check ~/UmeFrame-src

# 应用补丁（幂等：已完整应用时直接提示 nothing to do）
python3 device/patch/apply_qp.py ~/UmeFrame-src
```

Minty245 v1.2.0 源码使用独立补丁，直接执行 `git apply --check device/patch/quick-panel-minty.patch`，再执行 `git apply device/patch/quick-panel-minty.patch`。

`apply_qp.py` 的行为：

- `--check` 分别做正向和反向 `git apply --check`，不修改源码；输出可以干净应用、已完整应用或状态不明确。
- 应用前先拒绝符号链接、重命名和不在允许列表内的补丁路径；成功后做反向校验，失败时回滚本次改过的文件。
- 源码混有 CRLF/LF 时，会在临时目录统一为 LF 后再应用并验证；命中的补丁文件会以 LF 写回，其它文件不动。
- 如果补丁既不能正向应用也不能反向应用（例如不同版本源码、局部手改或旧分步补丁的半成品状态），脚本拒绝写入，并打印正向/反向检查命令和输出。请换一份干净的 UmeFrame 源码重新打补丁。

维护者可用以下命令重建补丁（两个目录都必须是源码根目录）：

```bash
python3 device/patch/apply_qp.py --generate PRISTINE_SOURCE_ROOT MODIFIED_SOURCE_ROOT
```

它只比较上述 6 个文件，原子重写同目录的 `quick-panel-zymooll.patch`；没有差异、路径是符号链接或参数错误时拒绝生成。

### 旧分步脚本已弃用

以下旧脚本和旧补丁已被 `quick-panel-zymooll.patch` / `quick-panel-minty.patch` 取代，**不要在新流程中继续使用，也不要和统一补丁叠加**：

| 旧文件 | 已并入统一补丁的内容 |
| --- | --- |
| `apply_find_boost.py`、`find_boost.patch` | 1.5 s 找手加速、延长阶段与取消 |
| `apply_fast_find2.py` | 快速找手、候选优先与并行检测 |
| `apply_perhand.py`、`driver_fht_perhand.patch` | 驱动单侧键、`force-hold-role` |
| `apply_role_debounce.py` | 角色切换防抖、PC 串流事件 |
| `apply_tracker_handoff.py`、`trackerd_handoff.patch` | tracker 单侧关闭与交接 |
| `apply_hand_force.py` | tracker `hand_force_left/right` 强制掩码 |
| `apply_force_accept.py` | tracker/backend 强制候选与接受逻辑 |

如果你的源码之前用旧脚本逐步打过，请从干净的 UmeFrame 源码重新执行 `apply_qp.py`，不要继续在旧结果上叠加。

## 混合补丁状态与自动回退

驱动和 tracker 必须同时具备 v0.7.0 补丁能力，单侧功能才可用。守护进程会直接探测已安装二进制，而不是只看配置：

- 驱动：`driver_supports_perhand()` 在 `driver_fht.so` 中查找 `hand_off_` 与 `controllers_with_hands_` 标记。
- tracker：`tracker_supports_handoff()` 在 `bin/fht-trackerd` 中查找 `hand_off_left` 与 `hand_force_left` 标记。

只打了一半、仍装着旧版驱动或旧版 tracker 时，面板把 `perHand` 置为不可用，单侧按钮置灰并在后端拒绝。此时会自动退回全局控制：

- “强制双手”写全局 `controllers_with_hands = false`，结束时恢复 `true`。
- `driver.txt` 中残留的 `controllers_with_hands_left/right`、`hand_off_left/right` 会被移除。
- `handtracking.conf` 中残留的 `hand_off_left/right`、`hand_force_left/right` 会被清理为 `0`，同时保留其它配置与注释。

因此升级驱动/tracker 时应成对安装；面板不会在混合状态下留下半套单侧键继续生效。

## 功能说明

### 驱动键（`driver.txt`）

| 键 | 取值 | 作用 |
| --- | --- | --- |
| `controllers_with_hands_left` / `controllers_with_hands_right` | `true`/`false` | 按侧覆盖全局 `controllers_with_hands`；`false` = 该侧手追优先，手柄让位 |
| `hand_off_left` / `hand_off_right` | `0`/`1` | `1` = 该侧手部永久不接管，手柄拥有该侧 |
| `role_flap_window_s` / `role_flap_count` / `role_flap_settle_ms` | 默认 `20` / `2` / `4000` | 角色切换防抖：同一侧窗口内切换超过阈值后，手柄放下需静置更久再由手接管，避免触发 SteamVR 的输入绑定切换上限 |

`force-hold-role` 在最终 yield 决策后加：

```cpp
if (!cwh_side_[s] && !hand_off_[s]) yield[s] = false;
```

强制或永久开启的一侧即使暂时丢失手部，也会保持手设备角色，手柄射线不会再反复冒出；`hand_off_<side> = 1` 仍然优先，照常让手柄接管该侧。强制到期或关闭永久开启后，`cwh_side_` 恢复 `true`，行为回到官方默认。

串流事件 `qp_stream_event(bool)` 仅在非 Windows 生效：PC 串流开始/结束时写 `~/.config/fht-qam/stream.state`，并向 `~/.config/fht-qam/stream-events.fifo` 写一行。

### tracker 键（`handtracking.conf`）

- `hand_off_left/right = 1`：该侧并入 `BackendInput::paused`，不再执行 finder、跟踪或输出（CPU/NPU 通用），另一侧不受影响。
- `hand_force_left/right = 1`：强制/永久开启期间覆盖“控制器在手暂停”，让手优先接管该侧。

配置由 `qp_config_watch.h` 监听，改完约 1 秒内生效，不需要重启 SteamVR；改动驱动代码本身或替换二进制后，需要重启对应服务。

### 找手加速（默认关闭）

面板设置里的找手加速默认关闭。开启后点强制左/右/双手时，守护进程向 `~/.config/fht-qam/find-events.fifo` 写 `"<mask> <ms>\n"`（mask：1=左、2=右、3=双手，1500 ms）。

`fht-trackerd` 用阻塞 FIFO 读取（零轮询）。前 1.5 秒对指定缺失侧把查找间隔降到 60 ms、被拒候选复核降到 60 ms、取消 half-rate 隔帧并临时忽略 `pause_when_controllers_active`；该侧有手柄位置时，优先尝试距手柄 0.45 m 内的候选（没有手柄位置则保持原顺序）。1.5 秒仍未确认时进入延长阶段，以 100 ms 间隔继续查找，最多到 4.5 秒绝对上限；确认到手（连续合格帧）或收到取消命令即停止。

该加速只在 umetrack/meta 后端生效；tracker 未打对应补丁时 FIFO 不存在，守护进程会静默跳过。

## 编译与安装

以下命令在 Frame 上以普通用户执行。先应用统一补丁，再配置和编译：

```bash
cd ~/UmeFrame-src
cmake -S . -B ~/qf-driver-build -DCMAKE_BUILD_TYPE=Release \
      -DOPENVR_INCLUDE_DIR=/opt/steamvr/tools/hellovr_vulkan_linux/src/openvr/headers \
      -DFHT_BUILD_TESTS=OFF -DFHT_BUILD_SETTINGS=OFF -DFHT_BUILD_STEAMVR_DRIVER=ON \
      -DFHT_ONNXRUNTIME_DIR=$HOME/.local/share/frame-hand-tracking/onnxruntime \
      -DFHT_NCNN_DIR=$HOME/.local/share/frame-hand-tracking/ncnn

cmake --build ~/qf-driver-build -j4 --target fht-trackerd
cmake --build ~/qf-driver-build -j4 --target driver_fht
```

先备份并停止服务，再替换：

```bash
ROOT="$HOME/.local/share/frame-hand-tracking"
STAMP="$(date +%Y%m%d-%H%M%S)"

# tracker
systemctl --user stop fht-trackerd.service
[ ! -e "$ROOT/bin/fht-trackerd" ] || cp -a "$ROOT/bin/fht-trackerd" "$ROOT/backup-fht-trackerd-$STAMP"
cp -a ~/qf-driver-build/fht-trackerd "$ROOT/bin/fht-trackerd"
chmod 755 "$ROOT/bin/fht-trackerd"
systemctl --user start fht-trackerd.service

# 驱动
[ ! -e "$ROOT/driver/fht" ] || cp -a "$ROOT/driver/fht" "$ROOT/backup-fht-$STAMP"
rm -rf "$ROOT/driver/fht"
cp -a ~/qf-driver-build/fht "$ROOT/driver/fht"
systemctl --user restart steamvr.service
```

## 验证

```bash
# 源码应显示已完整应用
python3 device/patch/apply_qp.py --check ~/UmeFrame-src
# 期望：OK: quick-panel-zymooll.patch is already fully applied ...

# 两个二进制都应包含单侧补丁标记
grep -c hand_off_left "$HOME/.local/share/frame-hand-tracking/driver/fht/bin/linuxarm64/driver_fht.so"
grep -c hand_force_left "$HOME/.local/share/frame-hand-tracking/bin/fht-trackerd"
```

打开面板后，单侧强制/永久开关不再置灰；也可以在 `driver.txt` 和 `handtracking.conf` 中检查 `hand_off_*`、`hand_force_*` 与 `controllers_with_hands_*` 是否随操作更新。未打补丁或只打了半套补丁时，面板仍可使用主开关、“强制双手”、备份/还原、语言同步和防卡保护。

## 还原守卫与回滚

Quick Panel 的“还原”/“卸载”会先校验备份哈希。若 UmeFrame 在备份后已升级（当前版本与备份记录的版本不一致），还原会跳过备份中的语言/设置资源（`bin/fht_settings`、`share/fht_settings/settings.rml`、`fonts/simhei.ttf`），只恢复 `handtracking.conf`、`driver.txt`、`fast_hands` 三个配置文件，避免旧版界面资源覆盖新版 UmeFrame。同版本还原仍会完整恢复所有跟踪文件。

还原只处理 UmeFrame 配置与语言资源，**不会**改动或回滚编译出的驱动/tracker 二进制。要回滚二进制：

```bash
ROOT="$HOME/.local/share/frame-hand-tracking"

# 用对应的 backup-* 目录恢复
rm -rf "$ROOT/driver/fht"
cp -a "$ROOT/backup-fht-<stamp>" "$ROOT/driver/fht"
cp -a "$ROOT/backup-fht-trackerd-<stamp>" "$ROOT/bin/fht-trackerd"

systemctl --user restart steamvr.service
systemctl --user restart fht-trackerd.service
```

源码回滚请使用打补丁前的干净副本；不要对已经混入旧分步补丁的目录继续叠加统一补丁。
