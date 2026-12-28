# ReDroid (`nmdphone`) 真机级拟真与反风控待做路线图

> 更新日期：2026-12-26（已吸收 Codex `xhigh` 与 DS1214 `max` 三方架构评审结论）  
> 总思考清单与蓝图：[nmdphone 真机拟真总思考清单与架构蓝图](nmdphone-真机拟真总思考清单与架构蓝图.md)  
> 详细调研：[八大国产 App 风控深度调研](六大国产App风控深度调研-2026-12-26.md)

---

## 一、已落地基线（Phase 0）

- [x] **机型与构建指纹**：6 分区 `build.prop` 统一伪装为 Xiaomi 14（`23127PN0CC` / `houji` / `user/release-keys` / `ro.debuggable=0`）
- [x] **GPU 线程感知伪装**：`libGLESv2_angle.so` 对 App/SDK/WebGL 返回 `Qualcomm / Adreno (TM) 750`，`RenderThread` 透传无花屏
- [x] **50Hz 手持微抖动传感器 HAL**：`sensors_mock.c` 持续推送加速度、陀螺仪、磁力计、光线、距离微抖动流
- [x] **双层 Wi-Fi 伪装**：WSL2 `bzImage-wifi`（`CONFIG_VIRT_WIFI=y`）真 `wlan0` + `framework-connectivity.jar` 三合一补丁（实测京东 `netType=wifi`）
- [x] **Syscall 层基础隐藏（`route.c`）**：隐藏 `/.dockerenv`、`/sys/fs/selinux/enforce=1`、`/proc/cpuinfo`→ARMv8、`/proc/self/maps` 实时过滤、`uname(2)` GKI、JD `seccomp` 修复、小黑盒进程级 `qemu=1` 隔离
- [x] **内置 ARM64 Chromium 隔离**：京东 `DongCore` 与拼多多 `Meco` 均已隔离回退原生 System WebView
- [x] **国内直连网络**：`nmdphone` 已恢复国内直连出口

---

## 二、自底向上六层工程待做清单（L0 → L5，零返工拓扑）

> 注：经三方评审，**不再引入 KernelSU + SUSFS**（避免多余 Root 检测面），也不在 `route.c` 内放 `/data/local/tmp` 开关探针；改由**宿主机 eBPF 零痕迹观测 + 自编 WSL2 6.18 最小容器命名空间内核补丁 + 无 KSU 独立 `TEESimulator`**统一闭环。

### L0：唯一事实库 + 宿主机零痕迹可观测基线（先看清再动手）
- [ ] **固化真实小米 14 唯一事实清单**：锁定单一 HyperOS 版本的 `fingerprint`、`incremental`、`security_patch`、`vbmeta_digest`、`device_name`、小米合法 MAC OUI 与硬件标识。
- [ ] **核查 WSL2 `6.18 LTS (patch 2)` 内核 eBPF 能力并部署宿主机零痕迹探针**：验证 `CONFIG_BPF_SYSCALL` / `CONFIG_KPROBES` / `CONFIG_FTRACE`，从 Ubuntu 宿主机按容器 App UID 采集 `openat2`/`stat`/`readlink`/`ioctl`/`prctl`/`uname`/`binder` 与 **`ENOENT` 负探针**（容器内 0 文件/0 进程/0 Hook），逐一摸清 6 款 App 真实探测面。
- [ ] **建立四表只读差分体检脚本**：固定输出环境表、能力表、时序表、故障表，每次改动一键回归，消灭“修 A 破 B”。
- [ ] **离线预检 Mao 提供的 `keybox.xml`**：校验是否吊销、证书链完整性以及与 L0 唯一真源的一致性。

### L1：WSL2 6.18 最小容器命名空间内核补丁（同时覆盖 ARM64 与原生 x86_64 WebView）
- [ ] **统一 CPU 核数为 8 核**：评估 `.wslconfig` 设为 `processors=8`，消除 `/sys/devices/system/cpu`、`/proc/stat`、`availableProcessors()` 报 24 核与 8 核 `cpuinfo` 的跨层矛盾。
- [ ] **内核层 procfs/sysfs 容器命名空间虚拟化**：按容器 pidns / UID 净化 `/proc/version`、`/proc/cmdline`、`/proc/bootconfig`、`/proc/cpuinfo`、`/proc/self/mounts`、`mountinfo`、`maps`/`smaps`/`smaps_rollup`，彻底消灭 `readlink /proc/self/fd/*` 暴露 `memfd` 与隐藏路径的问题。
- [ ] **屏蔽宿主机虚拟化与 PC 硬件痕迹**：逐项核验屏蔽 `/dev/kvm`、PC `sda/sdb/sdc`、笔记本 `AC1/BAT1`、`cooling_device`、`dmi/hypervisor/config.gz/kallsyms`，并明确 SELinux 一致性决策。

### L2：Framework 与 HAL 单一真源对齐
- [ ] **闭环 Wi-Fi 状态**：在 `framework-wifi.jar` / `framework-connectivity.jar` 统一 `WifiManager`（`ENABLED`）、`WifiInfo`、`getScanResults()` 与 `LinkProperties=wlan0`，并评估自定义家庭网段（`192.168.31.x`）与合法小米 MAC OUI。
- [ ] **修复属性与设备身份漏点**：同步 `Settings.Global.device_name=Xiaomi 14`、补齐 `ro.boot.verifiedbootstate`/`flash.locked`/`vbmeta.device_state`/`ro.crypto.state`、清洗 `org.chromium.webview_shell` 与调试/自定义属性痕迹。
- [ ] **修复电池、传感器、ABI 与硬件语义**：修正 `ReDroid.ps1` 冻结电池导致的 `health=1`/`UPDATES STOPPED`/`Charge counter=0`；补齐 `sensors_mock.c` `batch`/`flush`；在 `UID >= 10000` 隔离隐藏 `Build.SUPPORTED_ABIS` 中的 `x86_64`；谨慎评估基带版本号与 `MediaCodecList` 对齐边界。

### L3：硬件信任根（`TEESimulator` + `keybox.xml`）
- [ ] **验证并部署无 KSU 独立版 `JingMatrix/TEESimulator`**：支持 Android 16 KeyMint 4.0 + `MODULE_HASH` tag 724，直接对接 `keystore2` 与校验通过的 `keybox.xml`，签发与 L0/L2 严格自洽的硬件证书链。
- [ ] **Widevine DRM 策略定型**：不伪造会握手露馅的假 L1，明确 L3/无 L1 影响边界。

### L4：精简 `route.c`
- [ ] **剥离冗余路径/maps 过滤**：待 L1 内核层接管 procfs/sysfs 后，将 `route.c` 瘦身回纯粹的兼容胶水（`seccomp`、`u4ashmem`、小黑盒隔离等）。

### L5：权威基准验收、实机回归与止损收尾
- [ ] **四大检测器全绿验收**：依次通过 **Momo → Hunter → NativeDetector → KeyAttestation**（测完卸载/隐藏检测器包名）。
- [ ] **全量回归与京东复测**：复测小黑盒/小红书/拼多多/抖音稳定性，并复测京东登录。
- [ ] **严格执行淘宝 / 微信 / QQ 止损线**：四大检测器未全绿前严禁登录主力微信/QQ；淘宝 Berberis `SI_KERNEL` 与物理活体刷脸等硬上限不陷入无止境猜补丁，按需转本机 Edge / 实体备用机承担。
