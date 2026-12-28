# 八大国产 App 风控体系深度调研与真机级拟真总蓝图

> 更新日期：2026-12-26  
> 目标愿景：**打造一台除运行在 x86 Windows 11 + WSL2 + ReDroid 16 之外，软硬件指纹、行为流与安全证书链尽可能与小米 14 真机一致的隐身容器**  
> 覆盖范围：**T0 淘宝 / 京东 → T1 小红书 / 抖音 → T2 拼多多 / 小黑盒 → 远期最高危 微信 / QQ**  
> 实施清单：[ReDroid 反风控与真机拟真路线图](ReDroid-反风控待做事项.md)

---

## 一、风控纵深全景与四大验收基准

国产大厂 App 的端侧风控早已超越登录瞬间——**即便当前小红书、抖音、拼多多、小黑盒已成功登录，后台仍在持续采集设备画像**，任何单点破绽（如 `/proc/self/mounts`、空 Wi-Fi 扫描、无基带、无 Key Attestation、纯软解 MediaCodec）都可能在后续浏览、领券、下单、发帖或高敏操作时触发“秋后算账”（限流、砍单、强制刷脸甚至封号）。

```mermaid
flowchart TD
    L1["L1 网络与账号层<br/>国内家庭宽带IP / 真实wlan0 / WifiInfo+周边BSSID / 运营商基带"] --> L2["L2 Java 框架与硬件抽象层<br/>Build.SUPPORTED_ABIS / 50Hz微抖动Sensor / MediaCodec / Widevine DRM"]
    L2 --> L3["L3 Native 与 Syscall 层<br/>/proc/cpuinfo / /proc/self/maps / /proc/self/mounts / TracerPid / GL_RENDERER / uname"]
    L3 --> L4["L4 内核与硬件信任根<br/>WSL2 KernelSU + SUSFS VFS隐藏 / TEESimulator(KeyMint 4.0 + keybox.xml)"]
    L4 --> Check["权威基准验收<br/>Momo + Hunter + NativeDetector + KeyAttestation"]
```

### 行业四大真机级检测基准（后续验收标尺）
1. **Momo**：查 `su`/Magisk/KSU 残留、`/proc/self/mounts` 未卸载的 `bind-mount` 挂载点、SELinux 状态、`ro.debuggable`、Zygisk/Frida 注入。
2. **Hunter**：查模拟器/容器属性、传感器动态流、Telephony 基带与默认号、QEMU/虚拟节点、多开沙箱、`TracerPid`、端口扫描。
3. **NativeDetector（牛头人检测）**：查 Inline Hook、PLT/GOT 劫持、绕过 libc 的裸 `SVC #0` 系统调用直扫敏感文件、`/proc/self/wchan`。
4. **KeyAttestation / NativeTest**：查 Android 硬件级密钥认证证书链（KeyMint 4.0 + `MODULE_HASH` tag 724）、Bootloader 上锁状态、应用列表（Applist）。

> **核心架构原则**：为通过 NativeDetector 与腾讯/阿里系检测，**不引入 Frida / LSPosed / Magisk 等易被内存扫描发现的用户态 Hook 框架**，坚持 **内核态（WSL2 + KernelSU + SUSFS）+ 系统框架原位改造 + `TEESimulator`（`keystore2` 层）+ `route.c` 无侵入 syscall 层**。

---

## 二、8 大国产 App × 15 维检测项深度矩阵

> 图例：`🔴 强检测/高危` · `🟡 中检测/加权评分` · `⚪ 弱/无明显阻断`

| 检测维度 | T0 淘宝 | T0 京东 | T1 小红书 | T1 抖音 | T2 拼多多 | T2 小黑盒 | 高危 微信 | 高危 QQ | `nmdphone` 现状 |
|---|---|---|---|---|---|---|---|---|---|
| **1. 国内直连 IP / 机房 ASN** | 🔴 | 🔴 | 🟡 | 🔴 | 🟡 | 🟡 | 🔴 | 🔴 | ✅ 已解决 |
| **2. 网络类型 (`wlan0` + `WIFI`)** | 🔴 | 🔴 | 🟡 | 🟡 | 🟡 | ⚪ | 🔴 | 🔴 | ✅ 已解决 (`virt_wifi` + `fake_wifi`) |
| **3. `WifiInfo` SSID/BSSID & 周边扫描** | 🔴 | 🔴 | 🟡 | 🟡 | 🟡 | ⚪ | 🔴 | 🔴 | ❌ 未补齐（当前扫描列表为空） |
| **4. 机型与 `build.prop` 指纹** | 🔴 | 🔴 | 🔴 | 🔴 | 🔴 | 🟡 | 🔴 | 🔴 | ✅ Xiaomi 14 (`user/release-keys`) |
| **5. GPU (`Adreno 750`)** | 🔴 | 🔴 | 🔴 | 🟡 | 🔴 | 🟡 | 🔴 | 🟡 | ✅ 线程感知伪装（无花屏） |
| **6. 50Hz 传感器微抖动** | 🔴 | 🔴 | 🔴 | 🟡 | 🔴 | 🟡 | 🔴 | 🔴 | ✅ 50Hz FMQ 实时微抖动 |
| **7. `/proc/cpuinfo` (ARMv8)** | 🔴 | 🔴 | 🟡 | 🔴 | 🟡 | 🟡 | 🔴 | 🔴 | ✅ `route.c` 重定向 ARM64 进程 |
| **8. `/proc/self/maps` 转译痕迹** | 🔴 | 🔴 | 🟡 | 🔴 | 🟡 | 🟡 | 🔴 | 🔴 | ✅ `route.c` `memfd` 实时过滤 |
| **9. `/proc/self/mounts` 挂载点** | 🔴 | 🟡 | 🟡 | 🔴 | 🟡 | ⚪ | 🔴 | 🔴 | ❌ **新发现盲区**（暴露 `bind-mount`/overlay） |
| **10. `Build.SUPPORTED_ABIS` / `native.bridge`** | 🔴 | 🔴 | 🟡 | 🔴 | 🟡 | ⚪ | 🔴 | 🔴 | ❌ 仍暴露 `x86_64` 与 `libndk_translation.so` |
| **11. 原生 x86_64 WebView 进程特征** | 🔴 | 🔴 | ⚪ | ⚪ | 🟡 | ⚪ | 🟡 | 🟡 | ⚠️ 不经 `route.c`，需内核态 SUSFS 覆盖 |
| **12. `TelephonyManager` 基带/SIM** | 🔴 | 🔴 | 🟡 | 🟡 | 🟡 | ⚪ | 🔴 | 🔴 | ❌ 未模拟（无卡/空运营商） |
| **13. `MediaCodec` 硬件编解码列表** | 🟡 | 🟡 | 🟡 | 🔴 | 🟡 | ⚪ | 🟡 | 🟡 | ❌ 暴露 `c2.android.*`/`OMX.google.*` 软解 |
| **14. Widevine DRM & TEE Key Attestation** | 🔴 | 🔴 | 🟡 | 🟡 | 🟡 | ⚪ | 🔴 | 🔴 | ❌ 待接入 Mao `keybox.xml` + `TEESimulator` |
| **15. 转译器指令/时序/信号兼容** | 🔴 崩溃 | 🟡 | 🟡 | 🟡 | 🟡 | 🟡 | 🔴 时序检测 | 🟡 | ⚠️ 淘宝 `libsgmainso` 在 Berberis 崩 |

---

## 三、八大 App 核心风控拆解与隐蔽风险

### T0：淘宝（`com.taobao.taobao`）与 京东（`com.jingdong.app.mall`）
- **淘宝（无线保镖 `libsgmainso` + AVMP/LiteVM + UMID + `x-sign`/`x-sgext`）**：
  - 全维度最高强度巡检，且 `libsgmainso` 自定义 ARM64 信号处理器校验 `ucontext_t`。在 Android 16 + Berberis 36.1 下 `DaemonThread-6` 固定 5 秒触发 `SIGSEGV (SI_KERNEL)`，引起 `crash_dump64` `ptrace` 冻死主进程。
  - **突破方向**：单容器 Android 16 Berberis 下属转译器底层兼容上限；如需在虚拟容器内完整运行淘宝，需评估独立 Android 11~13 + Intel Houdini 容器，或走已授权 Edge 网页版/真机。
- **京东（`libJDMobileSec.so` + `jma` + `jcap` WASM + `eid`/`fp`）**：
  - `netType=wifi` + 国内直连已突破滑块 `16807`；当前卡在过滑块后“设备安全风险要求刷脸”。
  - **核心待补点**：`/proc/self/mounts`、Java 层 `Build.SUPPORTED_ABIS`（`x86_64`）、`WifiInfo`/周边扫描、`Telephony` 运营商、`TEESimulator` + `keybox.xml`。

### T1：小红书（`com.xingin.xhs`）与 抖音（`com.ss.android.ugc.aweme`）
- **小红书（`libshield.so` / `libxyass.so` / `libmini.so` + `x-s`/`x-s-common`/`x-mini-*`）**：
  - 当前登录成功仅说明通过了基础准入；后台持续采集设备指纹、多端设备互斥（`DeviceOfflineRemindActivity`）、`/proc/self/maps` 与传感器一致性。补齐 `/proc/mounts`、ABI 与 Key Attestation 可大幅降低后续限流/异常下线概率。
- **抖音（`libmetasec_ml.so` / msssdk + `X-Argus`/`X-Ladon`/`X-Gorgon`/`X-Khronos`/`X-Medusa`）**：
  - 字节系“六神”签名将设备指纹 Protobuf 序列化后多层加密上报，对 `MediaCodec`（视频编解码特征）、`/proc/self/mounts`、`Build.SUPPORTED_ABIS`、传感器和行为轨迹极为敏感。当前虽经“短信 + 原设备扫码”登通，但补全硬件编解码/ABI/TEE/挂载隐藏对长期防风控（防限流、防二次刷脸）至关重要。

### T2：拼多多（`com.xunmeng.pinduoduo`）与 小黑盒（`com.max.xiaoheihe`）
- **拼多多（`libpdd_secure.so` OLLVM + `anti_content` `0a` + Meco）**：
  - 隔离 `app_meco_64` 后已稳定登录与浏览；但拼多多对**下单、领大额券、百亿补贴**的风控权重远高于登录（俗称“黑号/砍单”），强依赖设备画像闭环（Wi-Fi 扫描、基带、传感器、TEE 与纯净住宅 IP）。
- **小黑盒（`com.max.xiaoheihe`，商业加固 + 商城/饰品交易风控）**：
  - 当前通过 `route.c` 每进程 `MAP_FIXED` 隔离 `ro.kernel.qemu=1` 已全功能可用；后续涉及黑盒商城/饰品/抽奖时仍需保证无 Root/Hook 痕迹与稳定设备指纹。

### 远期最高危：微信（`com.tencent.mm`）与 QQ（`com.tencent.mobileqq`）
> [!CAUTION]
> **封号红线警告**：微信与 QQ 的风控策略是**事后连带封号/冻结**而非单纯拒绝登录。在 `nmdphone` 通过 **Momo + Hunter + NativeDetector + KeyAttestation** 全套真机基准验证之前，**严禁登录主力微信/QQ 账号**。

- **微信（`libwechatnormsg.so` + 腾讯御安全 / TuringShield）**：
  - Native 层重度 OLLVM 混淆，直读 `/proc/self/status` (`TracerPid`)、`/proc/self/mounts`、`/proc/self/maps`、`/proc/cpuinfo`、`/sys/` 硬件节点；
  - 社区实测微信还会检测 **ARM→x86 指令翻译时序延迟、PC 跳变特征、任务调度离散度** 及硬件 Keystore 证书链；
  - 一旦设备指纹被标记为虚拟环境，登录/加好友/支付极易触发阶梯封号。
- **QQ（`QSec` / `turing` / `feKit`）**：
  - Java + Native 双重校验，强检 Root/Hook/linker/maps/传感器/基带/Wi-Fi 环境，命中后易直接冻结账号并要求刷脸解封。

---

## 四、零侵入 Syscall 探针方案（抓出每个 App 到底在偷看什么）

与其盲猜风控检测点，可直接利用已掌控的 `route.c` 搭建**按需启停的零注入探针**：

1. **开关机制**：仅当 `/data/local/tmp/.mao_probe_pkg` 存在且匹配当前进程包名时开启日志，删除该文件即 0 痕迹、0 开销。
2. **抓取维度**：
   - `openat` / `newfstatat` / `faccessat`：记录所有探测 `/proc/*`、`/sys/*`、`/dev/*`、`/vendor/*`、`/system/bin/su`、`magisk`、`qemu` 的路径与返回值；
   - `prctl` / `uname` / `socket` / `ioctl`：记录反调试、架构探测与网卡探测行为；
   - 配合框架层只读日志，统计 `SystemProperties.get` 高频查询的 `ro.*` 键名。
3. **闭环用法**：逐个启动 6 款 App（每次只开 1 款），导出该 App 的“实际探测清单”，对照清单逐条补齐 `nmdphone` 的伪装缺口。

---

## 五、终极真机拟真四阶段架构（结合用户提供的 `keybox.xml`）

1. **Phase 1（知己知彼）**：在 `route.c` 上线按需开关探针，实抓 6 款 App 启动与登录期的真实探测路径清单。
2. **Phase 2（用户态与框架层全补齐）**：
   - `route.c` 增加 `/proc/self/mounts` 与 `/proc/mounts` 实时过滤（隐藏 `bind-mount`、`overlay`、`docker` 痕迹）；
   - `framework.jar` 原位隐藏 `Build.SUPPORTED_ABIS` 中的 `x86_64`（对 `UID >= 10000` 报 `arm64-v8a`）；
   - `framework-wifi.jar` 补齐 `WifiManager.getConnectionInfo()`（稳定 SSID/BSSID/RSSI）与 `getScanResults()`（合理周边 Wi-Fi 列表）；
   - 补齐 `TelephonyManager`（中国联通/移动运营商占位）与 `MediaCodecList`（弱化 `OMX.google` 软解特征）。
3. **Phase 3（内核态 + 硬件信任根，接入 Mao 的 `keybox.xml`）**：
   - 在自编 WSL2 `6.18 LTS (patch 2)` 内核移植 **KernelSU + SUSFS**，实现连原生 x86_64 System WebView 也完全看不破的 VFS 内核级路径/挂载/属性隐藏；
   - 部署兼容 Android 16（KeyMint 4.0 + `MODULE_HASH` tag 724）的 **`JingMatrix/TEESimulator`**（或 `TrickyStore`），导入 Mao 提供的有效 `keybox.xml`，在 `keystore2` 层实现真机级 Key Attestation 硬件证书链。
4. **Phase 4（权威基准验收）**：
   - 用 **Momo / Hunter / NativeDetector / KeyAttestation** 四大检测器全绿验收；
   - 复测京东、小红书、抖音、拼多多、小黑盒全功能稳定性，再审慎评估小号测试微信/QQ。
