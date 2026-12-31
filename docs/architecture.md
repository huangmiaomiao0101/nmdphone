# 系统架构与底层模块说明

本文档统一汇总 `nmdphone` 的分层架构、已落地底层组件（内核、原生 Wi-Fi、HAL、NativeBridge、构建指纹与只读审计）以及后续演进路线图。首次部署见 [部署指南](setup.md)，日常操作见 [读页与排错](usage.md)，项目交接见 [交接文档](HANDOFF.md)。

## 一、总体架构分层

```text
Windows 宿主机 (PowerShell 7 + ADB + scrcpy + 私有配置 %LOCALAPPDATA%\nmdphone\config.psd1)
  ├── 生命周期与控屏: ReDroid.ps1 / ReDroid-Open/Close/Window/Read/Diagnose.ps1 / MaoNodes.java
  ├── 只读审计与门禁: ReDroid-Audit.py (ReDroidAudit/) · ReDroid-Wifi.py (ReDroidWifi/) · tools/audit.py
  └── WSL2 Ubuntu + Docker (单个 ReDroid 16 x86_64 容器)
        ├── 内核层 (ReDroidKernel/): 容器命名空间只读视图隔离 + memfd ASHMEM_GET_SIZE 补丁
        ├── 网络层 (ReDroidWifi/staging/): mac80211_hwsim 双无线电 + hostapd/dnsmasq + AOSP 16 wpa_supplicant
        └── Android 16 运行时 (ReDroidSurface/):
              ├── route.c + bridge/   : NativeBridge 路由与 ARM64 兼容补丁 (16 KiB 页安全)
              ├── sensors_mock.c + sensors/ : Sensors AIDL V3 HAL (96 字节 Event + 50Hz 微抖动 FMQ)
              ├── health_mock.c + health/   : Health AIDL V4 HAL (真实周期状态，无 UPDATES STOPPED)
              ├── input/                    : /dev/uinput 内置多点电容触摸屏 (fts_ts) 与生命周期脚本
              ├── keymint/                  : 原生 AIDL KeyMint V4 HAL (SharedSecret/SecureClock + 本地证书链)
              └── profile/                  : 6 分区 build.prop 归一化与启动身份对齐
```

设计原则：**单一真源、零宿主机副作用、优先内核/框架/HAL 原位对齐、离线测试先于实机部署**。不引入 Magisk / KernelSU / Frida / LSPosed 等增加额外检测面的用户态 Hook 框架。

## 二、已落地核心模块

### 1. WSL2 内核补丁（`ReDroidKernel/`）
- **`maord-container-ns.patch`**：仅对非初始 PID 命名空间且 `uid >= 10000` 的容器应用进程生效（宿主机与系统服务无感），提供 10 处只读视图隔离：
  - `newuname`、`/proc/version`、`/proc/cmdline` 对齐 Android 16 GKI 视图；
  - `/proc/cpuinfo`、`/proc/stat`、`/sys/devices/system/cpu/{online,possible,present}` 统一暴露 8 核（`0-7`）ARMv8 视图，同时覆盖 ARM64 转译进程与原生 x86_64 WebView；
  - `/proc/self/maps`、`smaps` 过滤 `containerd`、`libndk_translation`、`libberberis`、`redroid`、`vulkan.pastel` 及匿名 `[anon:swiftshader_jit]` 等容器、软件渲染与转译痕迹；
  - `/proc/self/{mountinfo,mounts,mountstats}` 跳过 `/var/lib/docker/*` 与 `/.empty` 并对宿主机 bind-mount 根路径、`/system.slice/docker-*.scope`、`overlay` 根与 `/dev/sdc` 进行统一归一化；
  - `/proc/net/{tcp,tcp6}` 对容器应用进程隐藏本机 ADB 监听端口（5555）；
  - 支持运行时开关回滚：`echo 0 > /sys/module/kernel/parameters/maord_ns_view` 或启动参数 `maord_ns_view=0`。
- **`memfd.patch`**：为 Linux `mm/shmem.c` 匿名 `memfd` 补充只读 `ASHMEM_GET_SIZE` ioctl 兼容。
- 详细构建与离线校验见 [ReDroidKernel/README.md](../ReDroidKernel/README.md) 与 `tests/kernel/check.py`（5 项校验含 24 条 C 过滤断言）。

### 2. 原生 Wi-Fi 子系统（`ReDroidWifi/`）
- 使用 `mac80211_hwsim` 动态双无线电（宿主机 `g1ap0` 跑 `hostapd` + `dnsmasq`，容器 `wlan0` 跑 `wificond` + AOSP 16 x86_64 `wpa_supplicant`），彻底取代旧 `virt_wifi` 与 `framework-connectivity.jar` 补丁。
- 2026-12-28 已在 `stage_g1_hwsim.sh` 中启用真实全球单播 OUI MAC/BSSID 与 `ieee80211n=1` + `wmm_enabled=1`，避免合成 `02:00:00:00:00:00` 特征与低速 802.11g 模式；通过策略路由保障 `wlan0 VALIDATED` 成为默认网络且 `eth0` ADB 管理链路不中断。
- 详细架构、门禁与命令见 [原生 Wi-Fi 手册](wifi.md)。

### 3. NativeBridge 兼容路由（`ReDroidSurface/route.c` + `bridge/`）
- 以 16 KiB 页对齐安全的 `patch_got` 接管 `libmao16main.so`（Android 16 Berberis）关键 GOT 槽位：
  - **UC U4 WebView 只读 memfd 探测修复**：`MmapForGuest` 对带写封印的 1 页 `MAP_PRIVATE|PROT_READ|PROT_WRITE` 探测返回 `EPERM`；
  - **ARM64 Chromium seccomp 兼容**：拦截 `seccomp`/`PR_SET_SECCOMP` 避免 x86_64 内核触发 `SIGSYS (31)`；
  - **ARM64 guest `fork()` 子进程 `fdsan` 修复**：在 `hook_libc_syscall` 中对无 `CLONE_VM` 的 `clone` 子进程（返回值 `0`）单独调用 `android_fdsan_set_error_level(0)`，防止 Berberis `ResetAllExecRegions -> TinyLoader / linker64::__dl_close` 复用旧标签 fd 触发 `SIGABRT`（不影响父进程 `fdsan` 保护）；
  - **按包名隔离**：为特定应用提供独立属性映射或转译桥接路由。
- 离线验证：`tests/runtime/check.py`（32 C + 12 Python）。

### 4. Sensors AIDL V3 HAL（`ReDroidSurface/sensors_mock.c` + `sensors/`）
- 提供 6 路固定 handle 硬件传感器（加速度计、磁力计、陀螺仪、光线、距离、重力），纯 C11 核心与 Binder/FMQ 解耦，支持 `batch`/`flush`/FIFO 限流与 WakeLock 确认。
- **Android 16 V3 关键 ABI**：`@FixedSize Event` 线格式严格为 **96 字节**（`timestamp` +0、`sensorHandle` +8、`type` +12、`int8_t tag` +16、7 字节对齐填充、72 字节 payload 联合体 +24），与 `libsensorservice.so` 的 FMQ quantum 严格匹配，确保 `ISensors::initialize` 与各应用传感器注册全部返回 `OK` 并持续推送 50Hz 手持微抖动流。
- 离线验证：`tests/sensors/check.py`（19 项 C 断言）。

### 5. Health AIDL V4 HAL（`ReDroidSurface/health_mock.c` + `health/`）
- 纯 C11 电池状态协议核心与 AIDL V4 服务端，替代早期 `dumpsys battery set` 冻结方式，消除 `UPDATES STOPPED`、`health=UNKNOWN` 与 `charge_counter=0` 等异常语义。
- VINTF 清单模板位于 `ReDroidSurface/health/android.hardware.health-service.mock.xml.template`（部署时按目标路径去掉 `.template` 后缀），配套 `android.hardware.health-service.mock.rc`。
- 离线验证：`tests/runtime/check.py`。

### 6. 构建指纹归一化与调试可见性收敛（`ReDroidSurface/profile/`）
- `normalize.py` 与 `audit.py` 统一校验与对齐 6 分区 `build.prop`（`system` / `system_ext` / `product` / `vendor` / `odm` / `vendor_dlkm`），消除跨分区 `fingerprint`、`incremental`、`security_patch` 与 `release-keys` 漂移；`boot_identity_sync.sh` 负责开机同步 `Settings.Global.device_name` 与安全启动属性。
- `persist.sys.usb.config=none` + `Settings.Global.adb_enabled=0` 持久化收敛，配合 `init.usb*.rc` 保活补丁与 `ReDroid.ps1` 开机重拉 `start adbd`，对应用隐藏 USB 调试状态而不中断 TCP ADB 管理链路。
- 离线验证：`tests/profile/check.py`（9 项）与 `tests/runtime/test_profile.py`（12 项）。

### 7. 原生 `/dev/uinput` 虚拟电容触摸屏（`ReDroidSurface/input/`）
- `touch_uinput.c` 通过 WSL2 内核自带的 `evdev.ko` 与 `uinput.ko` 注册内置 I2C 多点触控 Type B 触摸屏（`fts_ts`、`INPUT_PROP_DIRECT`、自动匹配 `wm size`），提供 root 独占 Unix 域套接字用于硬件级 `TAP`/`SWIPE`/`DOWN`/`MOVE`/`UP` 注入（`deviceId > 0`、`Sources: TOUCHSCREEN`、`IsExternal: false`）。
- `touch_lifecycle.sh` 通过先建临时节点 `0660` + `chown 0:1004` 再硬链接进 `/dev/input/eventN` 彻底规避 `EventHub` `inotify` 权限竞态，已集成至 `ReDroid.ps1` `Start`/`Status`/`Stop` 生命周期。
- 离线验证：`tests/input/check.py`（4 组 C/Shell 校验）。

### 8. 原生 AIDL KeyMint V4 HAL 与本地信任根（`ReDroidSurface/keymint/`）
- `keymint_service.c` 以独立 `early_hal` 进程桥接 AOSP `/system/lib64/libkeymint.so`，向 `servicemanager` 注册远端 AIDL `IKeyMintDevice/default`（V4、`TRUSTED_ENVIRONMENT`）、`ISharedSecret/default`（V1）与 `ISecureClock/default`（V1），彻底取代旧 HIDL `keymaster@4.1` 软件兼容层，且零注入、无 `ptrace`、无额外守护进程。
- 进程内通过标准 Bionic PLT 透明兼容历史 `km_compat` `pKMblob\0` 前缀密钥块（零改动 `persistent.sqlite`），并从 `/data/vendor/keymint/`（`0700 system:system`）加载由 `gen_self_keybox.py export-der` 导出的有效未过期 ECDSA（SEC1）+ RSA（PKCS#1）DER 证书链与 32 字节 Verified Boot 摘要（签发 `deviceLocked: true`、`verifiedBootState: Verified`、`HW` 授权列表）。
- VINTF 清单模板为 `android.hardware.security.keymint-service.soft.xml.template`，配套 `android.hardware.security.keymint-service.soft.rc`。
- 离线验证：`tests/keymint/check.py`（4 组测试：仓库防写守卫、生成/验签/`export-der` 闭环、`keymint_service.c` 严格 `-Werror` 编译检查、`.rc` 与 `.xml.template` 结构校验）。

## 三、后续演进路线与物理止损边界

### 仍待评估/推进的高级能力
1. **跨层一致性与交互桥接**：`Build.SUPPORTED_ABIS` 针对应用进程（`uid >= 10000`）隐藏 `x86_64`、桌面投屏触控到 `touch_uinput` 套接字的桥接、周边 Wi-Fi 扫描列表丰富度、基带与 `MediaCodecList` 语义核查。
2. **可选 Keybox 无缝替换**：当前本地自签 10 年期 3 级 CA 已解决证书过期、解锁态与 `SOFTWARE` 级暴露；如后续具备合法 Google 根 Keybox，可直接通过 `gen_self_keybox.py export-der` 导出至 `/data/vendor/keymint/` 并冷启生效。

### 客观架构止损线
- **硬件/指令层上限**：原生 x86_64 进程 `CPUID`、二进制转译微架构时序特征、无实体摄像头的活体刷脸、真 5G 基带信令、Widevine L1 硬件 CDM。
- **高危账号红线**：在权威检测器全绿验证前，严禁在容器内登录主力高敏社交/支付账号；遇到不可逾越的转译层或活体校验上限时及时止损，交由桌面浏览器或实体机承担。
