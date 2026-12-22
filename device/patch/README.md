# 单手控制驱动补丁（可选）

## 为什么需要

官方 UmeFrame 的 `driver.txt` 只有全局 `controllers_with_hands = true|false`，没有左/右手开关。
Quick Panel 交接文档里的 **强制左手/右手、永久关闭左/右手、永久开启左/右手** 需要按侧控制。
官方没有接口，所以这里给 `drivers/steamvr/driver_fht.cpp` 加 4 个实时键（与 `controllers_with_hands` 同级，改完 ≤1 秒生效，不用重启 SteamVR）：

| driver.txt 键 | 取值 | 作用 |
| --- | --- | --- |
| `controllers_with_hands_left` / `controllers_with_hands_right` | `true`/`false` | 按侧覆盖全局 `controllers_with_hands`；`false` = 该侧手追优先，手柄让位（永久开启 / 强制该侧） |
| `hand_off_left` / `hand_off_right` | `0`/`1` | `1` = 该侧手部永久不接管（手柄拥有该侧）（永久关闭） |

补丁只改用户自己的 UmeFrame **源码副本**，重新编译后装到 `~/.local/share/frame-hand-tracking/driver/fht/`，不碰 `/opt/steamvr`、`/etc` 或任何系统文件。

## 应用

两种方式任选其一（都在 Frame 上、普通用户身份执行）：

```bash
# 方式一：脚本（推荐，幂等；已打过会显示 already patched）
python3 device/patch/apply_perhand.py ~/UmeFrame-src/drivers/steamvr/driver_fht.cpp

# 方式二：unified diff
cd ~/UmeFrame-src && patch -p0 < /path/to/device/patch/driver_fht_perhand.patch
```

`--check` 只检查锚点；`--diff` 输出 unified diff。补丁针对当前 `release/UmeFrame-latest-NPU-6d7162-20261222/source` 与
`umeframe-src/UmeFrame-main` 两份源码的 `driver_fht.cpp` 做过锚点校验；其它版本若锚点变了，脚本会明确报 `anchor not found`，不会写坏文件。

## 重新编译并安装驱动

```bash
# 和官方 install_sf.sh 相同的构建方式（在 Frame 上）
cd ~/UmeFrame-src
cmake -S . -B ~/qf-driver-build -DCMAKE_BUILD_TYPE=Release \
      -DOPENVR_INCLUDE_DIR=/opt/steamvr/tools/hellovr_vulkan_linux/src/openvr/headers \
      -DFHT_BUILD_TESTS=OFF -DFHT_BUILD_SETTINGS=OFF -DFHT_BUILD_STEAMVR_DRIVER=ON \
      -DFHT_ONNXRUNTIME_DIR=$HOME/.local/share/frame-hand-tracking/onnxruntime \
      -DFHT_NCNN_DIR=$HOME/.local/share/frame-hand-tracking/ncnn
cmake --build ~/qf-driver-build -j4 --target driver_fht

ROOT=$HOME/.local/share/frame-hand-tracking
cp -a "$ROOT/driver/fht" "$ROOT/backup-fht-$(date +%Y%m%d-%H%M%S)"   # 先备份
rm -rf "$ROOT/driver/fht"
cp -a ~/qf-driver-build/fht "$ROOT/driver/fht"
systemctl --user restart steamvr.service   # 让 SteamVR 重新加载驱动
```


### 强制/永久开启一侧时手柄射线闪烁（force-hold-role）

官方驱动里手一旦“丢失”（手出视野、追踪抖动、`no_data` 超过 3 秒）就会把该侧角色还给手柄，手柄随即接管并出现手柄射线；
即使 `controllers_with_hands_<side> = false` 也一样，因为该开关只阻止“控制器在手里时让位”，不阻止 lost 时让位。
补丁的第二段（`force-hold-role`）在最终 yield 决策后加：

```cpp
if (!cwh_side_[s] && !hand_off_[s]) yield[s] = false;
```

即 **强制/永久开启的一侧，在开关生效期间即使手暂时丢失也保持手设备的角色**（deviceIsConnected=true、不会把手柄拉进来），
所以手柄的激光射线不会再一阵一阵冒出来；`hand_off_<side> = 1`（永久关闭）仍然优先，照常让手柄接管该侧。
强制到期 / 关闭永久开启后，`cwh_side_` 恢复 true，行为回到官方默认。

## 验证

```bash
# 驱动 .so 里是否已有新键（Quick Panel 也用同样的检测自动启用单手开关）
grep -c hand_off_left $HOME/.local/share/frame-hand-tracking/driver/fht/bin/linux_arm64/driver_fht.so

# 打开面板：单侧开关不再置灰；或在 driver.txt 里手动写 hand_off_left = 1 看左手是否消失
```

未打补丁时 Quick Panel 仍可用：主开关、强制双手（全局 `controllers_with_hands=false`）、备份/还原、语言同步、
防卡保护都正常；左/右单侧按钮会置灰并显示提示。

## 回滚

用上面 `backup-fht-*` 目录覆盖回 `$ROOT/driver/fht` 并重启 SteamVR 即可；Quick Panel 的“还原”只还原配置，不动驱动二进制。

### PC 串流会话事件（stream-event）

驱动补丁还加了 `qp_stream_event(bool)`（仅非 Windows）：在 `kPcStreaming` 0→1 / 1→0 的边沿写
`~/.config/fht-qam/stream.state`（`1`/`0`）并向 `~/.config/fht-qam/stream-events.fifo` 写一行。面板守护进程用阻塞读监听 FIFO
（零轮询）：PC 串流开始时临时挂起“强制/永久开启”（保存快照，驱动键回到 `controllers_with_hands_* = true`，让手柄在 Steam Link
建 PC 设备时占住角色），串流结束时恢复；守护进程重启时用 `stream.state` 对账。串流期间面板置灰并拒绝这两类操作。

### 强制按钮找手加速（apply_find_boost.py）

`apply_find_boost.py <源码根目录>` 给 `backend.h`（`BackendInput::boost`）、`trackerd.cpp`（FIFO 监听线程 + 填 `boost` + 窗口内忽略
`pause_when_controllers_active`）和 `umetrack_backend.cpp`（缺失侧查找间隔 35 ms、被拒候选复核间隔 60 ms、取消 half-rate 隔帧）打补丁。
面板点强制左/右/双手时守护进程写 `find-events.fifo`（mask 1=左 2=右 3=双手，1500 ms）。

为什么从 60 ms 调到 35 ms：60 ms 大约等于每 2 帧一次，只把“已有一只手找另一只手”的 125 ms reacquire 缩短了一点，体感不明显；
更大的延迟来自被拒候选 140–400 ms 的复核间隔，以及握着控制器时该侧被 `pause_when_controllers_active` 暂停（boost 根本不去找手）。
现在 35 ms 约等于每帧一次（1.5 秒内最多约 30 次 finder，finder 在后台线程约 11–20 ms），复核间隔降到 60 ms，窗口内临时取消暂停；
只在该侧仍缺失时才查，1.5 秒后恢复原节奏。仅在 umetrack/meta 后端生效。
