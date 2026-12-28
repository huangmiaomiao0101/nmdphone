# `nmdphone` 真机级拟真：零返工总思考清单与系统架构蓝图

> 生成日期：2026-12-26  
> 协同参与：AGY（主规划与实机全栈审计）× Codex（`gpt-6.3-astra xhigh`，系统工程与耦合架构评审）× DS1214（`deepseek/deepseek-flash max`，风控盲区与跨层矛盾评审）  
> 核心原则：**终结“干了 A 发现缺 B、修 A 意外破 B”的碎片化试错，坚持“唯一真源 + 先零痕迹全量观测 + 自底向上拓扑改造 + 明确架构止损线”**

---

## 一、三方头脑风暴的 4 条颠覆性核心共识

1. **最大架构债务不是“少做了一个补丁”，而是“同一状态有多份相互打架的数据源”**
   - 过去每次改完一个点，往往制造出新的**跨层逻辑矛盾**（例如 `ConnectivityManager` 报 Wi-Fi 但 `WifiManager` 报 `DisabledState`；`route.c` 报 8 核 ARM 但 `/sys/devices/system/cpu` 报 24 核；`route.c` 伪造 `uname(2)` 但 `/proc/version` 裸露 `WSL2` 与电脑主机名；`route.c` 重定向 `/proc/cpuinfo` 到 `.cpuinfo_arm64` 但 `readlink /proc/self/fd/*` 反手暴露了隐藏路径和 `memfd:maps`）。
   - **解法**：先固化一份 **小米 14 某真实 HyperOS 发行版的“唯一事实清单（Single Source of Truth）”**，所有层级（内核、HAL、Framework、TEE）只读这份唯一真源，严禁各自拍脑袋写死。

2. **架构大反转：不引入 KernelSU + SUSFS，改用“自编 WSL2 6.18 最小命名空间内核补丁”**
   - KernelSU 是为无内核源码的实体机授权 `su` 设计的，引入它反而增加 Root 框架检测面；SUSFS 主打隐藏 Root 挂载，并不负责整套容器 `procfs/sysfs` 内容虚拟化；`TEESimulator` 直接在 `keystore2` 层工作，容器内拥有宿主机 root，**本身不需要 KernelSU**。
   - **更优解**：我们已完全掌控本机 WSL2 `6.18 LTS (patch 2)` 内核源码树（6 分钟编译）。直接在内核按 **Docker 容器 PID/mnt namespace** 做最小只读虚拟化，**一举同时覆盖 ARM64 转译进程 + 原生 x86_64 System WebView**，且无 `bind-mount`、无 FUSE、无 `readlink /proc/self/fd` 破绽！

3. **抛弃用户态 / `route.c` 探针，改用“宿主机 eBPF / kprobe 零侵入探针”**
   - `route.c` 抓不到原生 x86_64 WebView 进程，且 `/data/local/tmp` 开关文件本身可被扫描；Frida/uprobe/ptrace 会直接触发反调试。
   - **更优解**：从宿主机 Ubuntu 侧通过 **内核 eBPF / tracepoint / kprobe** 按容器内目标 App UID 抓取 `openat2`/`newfstatat`/`faccessat`/`readlinkat`/`uname`/`ioctl`/`prctl`/`binder_transaction`，ringbuf 直接回传宿主机。容器内 **0 文件、0 进程、0 fd、0 socket、0 Hook**；重点保留 **`ENOENT` 负探针**（暴露真机原本有而容器缺失的节点）。

4. **划清“可攻克区”与“物理止损线”，不做无底洞硬刚**
   - **能彻底拉齐真机**：网络状态一致性、内核/proc/sys/dev 文本与节点、CPU 核数与电池状态、安全启动/基带/设备名属性、ABI/媒体编解码语义、`TEESimulator` + 有效 `keybox.xml` 硬件证书链。
   - **物理与架构止损线**：原生 x86_64 `CPUID` (`Microsoft Hv`) 与指令微架构、淘宝 `libsgmainso` 在 Android 16 Berberis 36.1 下的 `SI_KERNEL` 信号上下文兼容缺陷、微信对指令翻译时序/PC 跳变的深层检测、无真摄像头的活体刷脸、真 5G 基带信令与 Widevine L1。

---

## 二、零返工全局思考清单（8 大域 × 32 项，逐条核查）

> 状态标记：`[实]` 本机全栈体检已确认现状 · `[矛]` 存在跨层自相矛盾 · `[盲]` 本轮新挖出的隐蔽项 · `[止]` 架构止损边界

### 域 1：身份与唯一真源（Single Source of Truth）
- [ ] **1.1 固化真实小米 14 完整事实库** `[必做前置]`
  - 确定唯一目标机型版本（如 `Xiaomi 14 / houji / OS2.0.206.0.WNCCNXM`），锁定：`fingerprint`、`incremental`、`security_patch`、`vbmeta_digest`、`SOC_MODEL/BOARD/HARDWARE`、`device_name`、MAC OUI（小米合法前缀而非随机容器 MAC）。
- [ ] **1.2 修复 `Settings.Global.device_name`** `[实][盲]`
  - 现状：`global.device_name = redroid16_x86_64_only`（明牌暴露！）。归属：开机初始化同步设为 `Xiaomi 14`。
- [ ] **1.3 补齐安全启动与加密属性** `[实][矛]`
  - 现状：`ro.boot.verifiedbootstate`、`ro.boot.flash.locked`、`ro.boot.vbmeta.device_state`、`ro.crypto.state` 全空，后续若接入 `TEESimulator` 宣称 Bootloader Locked 会直接自相矛盾。
- [ ] **1.4 清理自定义与调试痕迹属性** `[实]`
  - 现状：`ro.boot.maord=nmdphone`、`ro.boot.use_memfd=1`、`persist.sys.usb.config=adb`、`sys.usb.state=adb`、`ro.hardware.gralloc/hwcomposer=redroid`。核查每项在开机完成后隐藏/改写是否影响 `adbd` 或图形合成（`gralloc/hwcomposer` 不可盲改 `resetprop`，需评估只对 App 隐藏）。
- [ ] **1.5 系统应用列表清洗** `[实][盲]`
  - 现状：存在 `org.chromium.webview_shell`（"WebView Browser Tester"，典型 AOSP 模拟器/开发板特征包）；评估安全禁用/隐藏，并核查是否缺失常见系统包特征。
- [ ] **1.6 唯一硬件标识持久一致性（序列号 / `android_id` / MAC / 蓝牙地址）** `[盲]`
  - 核查 `ro.serialno`、`ro.boot.serialno`、`Settings.Secure.android_id`、`wlan0` MAC、蓝牙 MAC 是否存在全零、容器主机名或默认固定值，确保跨重启稳定持久化且符合真机格式。

### 域 2：Linux 内核、`/proc`、`/sys` 与 `/dev`（宿主机自编 6.18 内核层统一解决）
- [ ] **2.1 统一 CPU 核数（消除 24 核 vs 8 核矛盾）** `[实][矛]`
  - 现状：`.wslconfig` 未限制核数，导致 `/sys/devices/system/cpu`、`/proc/stat`、`Runtime.availableProcessors()` 均为 **24 核**，与 8 核 `cpuinfo` 直接打架。
  - 解法：`.wslconfig` 评估设为 `processors=8`（一步让 `cpu/online=0-7`、`/proc/stat`、`availableProcessors()` 天然 8 核一致，再补齐 `cpufreq`/`topology` 视图）。
- [ ] **2.2 净化 `/proc/version` 与 `/proc/cmdline` 与 `/proc/bootconfig`** `[实][盲]`
  - 现状：`/proc/version` 含 `microsoft-standard-WSL2-maord+ (root@LAPTOP-44HLNLO5)`；`/proc/cmdline` 含 `WSL_ROOT_INIT=1 hv_utils nr_cpus=24 WSL_ENABLE_CRASH_DUMP=1`；`/proc/bootconfig` 缺失。
  - 解法：在 WSL2 内核中对容器 pidns 返回统一 Android GKI `version`/`cmdline`（同时覆盖原生 x86_64 进程，取代 `route.c` 的半套 `uname`）。
- [ ] **2.3 净化 `/proc/self/mounts` 与 `/proc/self/mountinfo`** `[实][矛]`
  - 现状：首行暴露 `overlay / ... lowerdir=/var/lib/containerd/io.containerd.snapshotter.v1.overlayfs/...`；同时暴露 `framework-connectivity.jar` 的 `bind-mount`。
  - 解法：在内核 procfs 层对容器内非 root UID 过滤敏感挂载路径与 `containerd`/`overlay` 选项（或直接把 `framework-connectivity.jar` 改写方式避免运行时可见 `bind-mount`）。
- [ ] **2.4 消除 `maps` / `smaps` / `smaps_rollup` / `readlink /proc/self/fd` 反暴露** `[实][矛]`
  - 现状：`route.c` 用 `memfd` 过滤了 `/proc/self/maps`，但漏了 `smaps`/`smaps_rollup`/`map_files`/`task/*/maps`，且 `readlink /proc/self/fd/*` 会直接暴露 `memfd:maps` 和 `/vendor/etc/.cpuinfo_arm64`。
  - 解法：将 `cpuinfo`/`maps`/`smaps` 过滤上移至内核层按容器 UID 生效，彻底消灭重定向路径和 `memfd` 痕迹。
- [ ] **2.5 移除虚拟化设备节点与 PC 硬件痕迹** `[实][盲]`
  - 现状：容器 `/dev` 暴露 `/dev/kvm`；`/sys/block` 暴露 PC 盘 `sda/sdb/sdc`；`/sys/class/power_supply` 暴露笔记本 `AC1`/`BAT1` 与 24 个 ACPI `cooling_device`；`/sys/class/input` 缺少触摸屏设备名；`/sys/firmware/devicetree` 为空。
  - 解法：逐项核对容器内移除 `/dev/kvm` 的安全性，在内核/容器启动层屏蔽 `AC1`/`BAT1`/`dmi`/`hypervisor`/`config.gz`/`kallsyms` 对非 root App 的可见性。
- [ ] **2.6 SELinux 一致性决策** `[实][矛]`
  - 现状：`route.c` 将 `/sys/fs/selinux/enforce` 伪装为 `1`，但容器进程 `/proc/self/attr/current` 与文件 `security.selinux` xattr 均无真实 MAC 标签（`ls -Z` 甚至显示 `HACKED`）。
  - 思考点：必须核查“半套 `enforce=1` + 无标签”在 Momo/NativeDetector 中是否反而触发“伪造 SELinux”高危告警，决定是内核层补齐一致性标签视图还是统一降级策略。

### 域 3：网络栈彻底闭环（消灭 Wi-Fi 精神分裂）
- [ ] **3.1 统一 `ConnectivityManager` ↔ `WifiManager` ↔ `LinkProperties` ↔ `wlan0`** `[实][矛]`
  - 现状：`ConnectivityManager` 报 `WIFI`，但 `dumpsys wifi` 仍是 `DisabledState`（`WifiManager.isWifiEnabled() == false`、`getWifiState() == 1`、`getScanResults() == []`、`LinkProperties` 仍写 `eth0`）。
  - 解法：在 `framework-wifi.jar` / `framework-connectivity.jar` 协同补齐 `WifiManager` 状态（`WIFI_STATE_ENABLED`）、`WifiInfo`（固定合法 Xiaomi 路由风格 SSID/BSSID/RSSI/IP/LinkSpeed）、`getScanResults()`（合理周边热点列表），并确保 `LinkProperties` 接口名指向 `wlan0`。
- [ ] **3.2 净化 `/proc/net/arp`、`eth0` 残留与网段特征** `[实][盲]`
  - 现状：`/proc/net/arp` 暴露 `172.17.0.1 ... eth0`（典型 Docker 默认桥接网段）；MAC 地址为随机非合法 OUI；IPv6 EUI-64 泄漏 MAC。
  - 思考点：评估 Docker 自定义网段（改为常见家庭路由器 `192.168.31.x`，小米路由器默认段！）、固定合法小米 OUI MAC 地址、屏蔽 `eth0` 残留的成本与收益。
- [ ] **3.3 长期保持国内家庭宽带直连出口** `[实]`
  - 现状：已恢复国内直连（`api.m.jd.com` → `<domestic-cdn-ip>`），需在体检脚本中常驻校验出口 IP 与延迟，严防代理规则误漂移到海外机房 ASN。

### 域 4：硬件抽象层（HAL）与外设真实感
- [ ] **4.1 修复电池状态三源打架** `[实][矛]`
  - 现状：`ReDroid.ps1:139` 调用 `dumpsys battery set` 冻结了电池，导致 `UPDATES STOPPED`、`health=1 (UNKNOWN)`、`Charge counter=0`、`Max charging voltage=0`，与 `/sys/class/power_supply` (`AC1/BAT1`) 矛盾。
  - 解法：核查正确设置 `health=2 (GOOD)`、`voltage=4150`、`temperature=310`、`charge_counter` 合理值，或评估在 Battery HAL 层模拟自然电量缓慢波动而非永久 `UPDATES STOPPED`。
- [ ] **4.2 补齐 `sensors_mock.c` 协议完整度** `[盲]`（Codex 提示）
  - 现状：50Hz 微抖动事件已能正常推送，但缺少完整 `batch` / `flush` / 唤醒事件确认语义，高敏应用或长时间运行可能触发等待超时。
- [ ] **4.3 `TelephonyManager` 基带与运营商一致性** `[实]`
  - 现状：`ro.baseband=unknown`、`ro.radio.noril=yes`、`hasIccCard=false`。
  - 思考点：国内手机完全无 SIM 卡在低敏场景可接受（平板/Wi-Fi 备用机），但高敏登录（京东/淘宝/微信）易加权扣分；评估只在 `build.prop` 补齐真实高通基带版本号，还是在 Framework 层提供稳定运营商信息（注意避免伪造出 `hasIccCard=true` 但无蜂窝信号/无 CellInfo 的新矛盾！）。
- [ ] **4.4 `MediaCodecList` 与图形/Vulkan 一致性** `[实][矛]`
  - 现状：`GL_RENDERER` 已伪装 `Adreno (TM) 750`，但 `MediaCodec` 全是 `OMX.google.*` 软解，且 Vulkan / ANGLE 名称未同步检查。
  - 思考点：绝不伪造“声明有硬解但实际调用崩溃”的假 Codec，需核查哪些只读枚举查询可安全对齐、哪些必须诚实降级。
- [ ] **4.5 摄像头、蓝牙、NFC、振动与时钟/内存稳定性** `[盲]`
  - 现状：无摄像头（`getCameraIdList=[]`）、蓝牙地址默认、无触摸屏 `/proc/bus/input/devices` 节点；Codex 指出还需关注 **Windows 休眠恢复后的单调时钟漂移** 与 **WSL 回收 / PSI / LMKD 内存压力叠加**。

### 域 5：双进程视角分裂（ARM64 Berberis vs 原生 x86_64）
- [ ] **5.1 解决 `Build.SUPPORTED_ABIS` 与 `native.bridge` 暴露** `[实][矛]`
  - 现状：21 条 `x86_64`/`berberis` 属性裸露，`Build.SUPPORTED_ABIS[0] = "x86_64"`。
  - 耦合警告：绝不能在启动期全局改坏 `ro.product.cpu.abilist`，否则破坏 Zygote、PackageManager 选库与 System WebView 加载！必须仅在 App 进程读取 `Build` / `SystemProperties`（`UID >= 10000`）时做隔离映射，并全量回归 6 款 App 与 APK 安装。
- [ ] **5.2 正视原生 x86_64 System WebView 的双宇宙矛盾** `[实][矛]`
  - 现状：隔离京东 `DongCore` 与拼多多 `Meco` 后，页面跑在原生 x86_64 System WebView 中，它不走 `route.c`，会直接读到宿主内核、`/proc/self/auxv` (`AT_PLATFORM=x86_64`) 和 `Linux x86_64`。
  - 解法：procfs/sysfs 虚拟化全部上移至内核层统一覆盖 WebView；WebView JS 层 UA/platform 一致性单独核查（评估能否通过 WebView 标志或轻量配置对齐）。
- [ ] **5.3 检查 `route.c` 三条执行路径与页大小债务** `[实]`
  - 现状：`route.c` 存在默认 Berberis 36.1 与 `r14` 两条转译路径（加上原生 x86_64 共三条）；且多处硬编码 4096 页大小。内核层接管 procfs/sysfs 后，应将 `route.c` 精简回纯粹的兼容胶水。

### 域 6：硬件信任根（接入 Mao 提供的 `keybox.xml`）
- [ ] **6.1 预检 `keybox.xml` 有效性** `[必做前置]`
  - 正式部署前必须先离线校验 Mao 提供的 `keybox.xml`：① 是否已被 Google 吊销；② 证书链算法（ECDSA/RSA）是否完整；③ 签发机型/安全补丁/VerifiedBoot 状态是否与域 1 唯一真源严格对齐（否则 KeyAttestation 直接标红）。
- [ ] **6.2 验证 `JingMatrix/TEESimulator` 无 KSU 独立部署方案** `[关键核查]`
  - 核实最新版 `TEESimulator`（支持 Android 16 KeyMint 4.0 + `MODULE_HASH` tag 724）在 `nmdphone` 中直接通过 init/root 注入 `keystore2` 运行的可行性，避免引入 Magisk / KernelSU / Zygisk 等额外 Root 检测面。
- [ ] **6.3 Widevine DRM 策略决策** `[止]`
  - 绝不强行把无硬件 CDM 的环境假装成 Widevine L1（加密握手必露馅）；明确评估“诚实无 L1 / 补齐 L3”对国内 8 款 App 的实际影响。

### 域 7：零注入可观测闭环（先看清再动手，消灭猜盲盒）
- [ ] **7.1 搭建宿主机 eBPF / tracepoint 零痕迹探针** `[Phase 1 核心]`
  - 核查当前 WSL2 `6.18 LTS (patch 2)` 内核是否已开启 `CONFIG_BPF_SYSCALL` / `CONFIG_KPROBES` / `CONFIG_FTRACE`；从宿主机 Ubuntu 侧按容器 UID 抓全目标 App 启动/登录时的 `openat2`/`stat`/`readlink`/`ioctl`/`prctl`/`uname`/`binder` 与 **`ENOENT` 负探针**。
- [ ] **7.2 建立四表自动化只读差分体检脚本** `[Phase 1 核心]`（Codex 建议）
  - 固定输出 **环境表 + 能力表 + 时序表 + 故障表**，对比“真机基线 vs `nmdphone` 现状”，每次改动后一键跑差分，确保零“修 A 破 B”。
- [ ] **7.3 引入四大权威检测器作为客观验收标尺**
  - 按顺序安装并跑分：**Momo → Hunter → NativeDetector → KeyAttestation**，把所有告警项直接纳入核查表清零（测完即卸载或隐藏检测器自身包名，避免被 App Applist 扫到）。

### 域 8：架构止损线与八大 App 务实分层
- [ ] **8.1 明确不可逾越的物理止损线** `[止]`
  - 原生 x86_64 `CPUID` (`Microsoft Hv`)、二进制转译微架构时序/PC 跳变、淘宝 `libsgmainso` 在 Android 16 Berberis 36.1 下的 `SI_KERNEL` 信号上下文兼容缺陷、无真摄像头活体刷脸、真 5G 基带信令。
- [ ] **8.2 严格遵守微信 / QQ 防封红线** `[止]`
  - 四大检测器未全绿前**严禁登录主力微信/QQ**；即使全绿后，鉴于微信存在指令翻译时序检测与事后连带封号机制，高敏主力号/支付仍优先走实体二手机。
- [ ] **8.3 止损判据（何时停止折腾 x86 转译）** `[止]`
  - 完成 **域 7 零痕迹探针 + 域 1~6 一致性改造 + 四大检测器验收** 后，若淘宝/京东或微信仍因不可伪造的 x86 转译缺陷或活体刷脸被拒，立刻止损——保留 `nmdphone` 稳定运行已全通的 4 款（或扩展至京东），高敏/崩溃 App 交由 **本机 Edge / 实体备用机 / 原生 ARM64 云主机** 承担，绝不陷入无止境猜补丁循环。

---

## 三、唯一推荐的自底向上执行拓扑（不返工路线）

```mermaid
flowchart LR
    S0["L0 事实库 + 宿主机 eBPF 探针<br/>先看清真机差值与 6 App 实探路径"] --> S1["L1 WSL2 6.18 最小内核补丁<br/>8核 / version / cmdline / mounts / maps / 节点隐藏"]
    S1 --> S2["L2 Framework 原位一致化<br/>WifiManager + Connectivity + Battery + Build ABI + device_name"]
    S2 --> S3["L3 TEESimulator + keybox.xml<br/>冻结属性后接入 KeyMint 4.0 证书链"]
    S3 --> S4["L4 精简 route.c<br/>剥离重复过滤，仅留兼容胶水"]
    S4 --> S5["L5 四大检测器 + 实机回归<br/>Momo / Hunter / NativeDetector / KeyAttestation + App 验收"]
```
