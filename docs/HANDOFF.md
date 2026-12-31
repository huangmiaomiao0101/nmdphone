# nmdphone 项目交接文档

> 最后更新：2026-12-30  
> 适用对象：接手 `nmdphone` 开发、测试、排障或发布的开发者与 Agent。  
> 说明：本文档为公开仓库交接手册，不含任何私人设备名、端口、宿主机路径、账号、手机号或凭证。本机私有运行参数保存在仓库外的 `$env:LOCALAPPDATA\nmdphone\config.psd1`（及可选本机 Git 忽略的 `AGENTS.md`）。

---

## 一、项目定位与当前状态

`nmdphone` 是在 Windows 11 + WSL2 Ubuntu + Docker 上运行**单个 ReDroid 16（x86_64）Android 容器**的完整工程仓，包含：

- **Windows 控制面**（PowerShell 7 + ADB + `MaoNodes.java` 控件树操作 + `scrcpy` 投屏）；
- **WSL2 内核层补丁**（容器命名空间只读视图隔离 + `memfd` `ASHMEM_GET_SIZE` 兼容）；
- **原生 Wi-Fi 编排与门禁**（`mac80211_hwsim` + `hostapd` + `dnsmasq` + Android 16 `wpa_supplicant`，G0→G5）；
- **Android 16 运行时与 HAL 源码**（NativeBridge 路由补丁、96 字节 Sensors AIDL V3、Health AIDL V4、6 分区构建指纹归一化）；
- **只读基线审计与发布前隐私门禁**（M0 JSONL v1 差分工具、`tools/audit.py`、`.githooks`）。

当前仓库已完成目录与文档精简（移除历史探索实验文件与重叠文档），所有现役源码、文档与离线测试均为单一真源，可直接进行离线回归验证或按需对接运行容器。

---

## 二、精简后仓库结构与文档地图

```text
nmdphone/
├── README.md                     # 入口速查与常用命令
├── Config.ps1 / Apps.psd1        # 外部私有配置加载器与受管应用注册表
├── config.example.ps1            # 私有配置模板（复制到 %LOCALAPPDATA%\nmdphone\config.psd1）
├── ReDroid.ps1                   # 容器启停与预检主入口（Preflight / Start / Status / Stop）
├── ReDroid-{Open,Close,Window,Read,Diagnose}.ps1  # 单应用切换、清场、投屏、只读页、诊断
├── MaoNodes.{java,ps1} / MaoNodes-Build.ps1 / MaoNetCheck.java  # 控件树工具与 DEX 构建
├── ReDroidKernel/                # WSL2 6.18 LTS 内核补丁（maord-container-ns.patch + memfd.patch）与构建脚本
├── ReDroidSurface/               # Android 16 现役底层源码
│   ├── route.c + bridge/         # NativeBridge 路由、16 KiB 页安全 GOT 补丁与 ARM64 兼容修复
│   ├── sensors_mock.c + sensors/ # Sensors AIDL V3 HAL（96 字节 Event + 50Hz 微抖动）
│   ├── health_mock.c + health/   # Health AIDL V4 HAL（真实电池周期状态 + VINTF 模板）
│   ├── input/                    # 原生 /dev/uinput 多点电容触摸屏（fts_ts）守护进程与生命周期脚本
│   ├── keymint/                  # 原生 AIDL KeyMint V4 HAL（含 SharedSecret/SecureClock）与本地 Keybox/DER 工具
│   └── profile/                  # 6 分区 build.prop 归一化、审计与启动身份同步
├── ReDroidWifi/ + ReDroid-Wifi.py   # 原生 Wi-Fi 编排（staging/）与 G0→G5 状态机门禁
├── ReDroidAudit/ + ReDroid-Audit.py # M0 JSONL v1 只读基线采集、差分与 tracefs 解析
├── docs/                         # 6 份零重叠核心文档（见下表）
├── tests/                        # 10 组离线回归测试（不启动真实业务容器）
├── tools/audit.py                # 工作区 / 暂存区 / Git 历史隐私检查器
└── .githooks/                    # pre-commit 与 pre-push 自动隐私门禁
```

| 文档 | 何时阅读 |
| --- | --- |
| [交接文档](HANDOFF.md)（本文） | 首次接手项目，快速掌握现状、已排雷死路、红线与验收命令 |
| [首次部署](setup.md) | 在新机器初始化 WSL2、Docker、SDK、私有配置与新建容器 |
| [读页与排错](usage.md) | 日常单应用控屏、控件树操作、故障诊断与 `ReDroid-Audit.py` 只读审计 |
| [原生 Wi-Fi 手册](wifi.md) | 启用/诊断/回收 `mac80211_hwsim` 原生 Wi-Fi 与 G0→G5 门禁 |
| [系统架构与路线图](architecture.md) | 深入修改内核补丁、HAL、NativeBridge 补丁或推进下一阶段演进 |
| [发布前隐私检查](release.md) | 配置本地 Git 钩子、隐私词典与公开发布前历史扫描 |
| [内核补丁说明](../ReDroidKernel/README.md) | 离线套用与编译 WSL2 6.18 LTS 内核补丁 |

---

## 三、已落地并实测验证的能力基线

1. **WSL2 6.18 LTS 容器隔离内核（`ReDroidKernel/`）**
   - `maord-container-ns.patch` 仅对非初始 PID 命名空间且 `uid >= 10000` 的容器应用进程提供 10 处只读视图隔离（`uname`/GKI 版本、`cpuinfo`/`stat`/sysfs 8 核 ARMv8 统一视图、`maps`/`smaps` 容器/转译及匿名 `[anon:swiftshader_jit]`/`vulkan.pastel` VMA 过滤、`mounts`/`mountinfo`/`mountstats` 宿主机路径/Docker overlay/cgroup slice/`/dev/sdc` 归一化，以及 `/proc/net/{tcp,tcp6}` 隐藏 ADB 监听端口），支持运行期 `/sys/module/kernel/parameters/maord_ns_view` 动态回滚。
   - 2026-12-30 已在 D 盘临时 ext4 环回镜像完成二期内核全量重编并冷启部署（零 C 盘增量），实机应用视角实测 `mountinfo`/`mounts`/`mountstats` 泄露 `0/0/0`、`/proc/net/{tcp,tcp6}` 端口 5555 泄露 `0/0`、`[anon:swiftshader_jit]` 过滤实测 `0/0`（宿主机与 root 视图均无损，动态开关回滚验证通过）。
   - `memfd.patch` 为匿名 `memfd` 提供只读 `ASHMEM_GET_SIZE` 兼容。
2. **原生 Wi-Fi 链路（`ReDroidWifi/`）**
   - `mac80211_hwsim` 双无线电 + `hostapd` + `dnsmasq` + Android 16 x86_64 `wpa_supplicant`（G0→G5 闭环），无需旧版 `virt_wifi` 与框架魔改。
   - 2026-12-28 已在 `stage_g1_hwsim.sh` 中补齐真实全球单播 OUI MAC/BSSID 与 `ieee80211n=1` + `wmm_enabled=1`，修复冷启动前自动加载 `xt_comment` 模块，支持自定义 `--ssid`，并确保 `wlan0 VALIDATED` 优于 `eth0` 成为默认网络而不中断 ADB。
3. **Sensors AIDL V3 HAL 96 字节 ABI 对齐（`ReDroidSurface/sensors_mock.c`）**
   - 2026-12-28 修正 Android 16 `@FixedSize Event` 结构体布局为严格 **96 字节**（此前 104 字节导致 FMQ quantum 校验失败），`ISensors::initialize` 与主流购物/内容应用传感器注册全部返回 `OK` 并稳定输出 50Hz 微抖动流。
4. **NativeBridge ARM64 兼容补丁（`ReDroidSurface/route.c` + `bridge/`）**
   - 16 KiB 页对齐安全 GOT 接管；
   - UC U4 WebView 只读 `memfd` 探测兼容；
   - ARM64 Chromium `seccomp` 兼容；
   - 2026-12-28 新增 **ARM64 guest `fork()` 子进程专用 `fdsan` 修复**：在 `hook_libc_syscall` 中仅对无 `CLONE_VM` 的 `clone` 子进程（返回 `0`）执行 `android_fdsan_set_error_level(0)`，根除转译进程 `fork()` 后因旧 fd 标签触发的 `SIGABRT`，同时保留父进程完整 `fdsan` 检查。
5. **Health AIDL V4 HAL、构建指纹与输入/调试收敛（`ReDroidSurface/health/`、`profile/`、`input/`）**
   - 以原生 AIDL V4 服务替代静态冻结电量，消除异常状态字段；
   - 6 分区 `build.prop` 归一化校验与开机设备身份同步；
   - 持久化 `debug.stagefright.ccodec=4` 避免 `scrcpy` 视频编码兼容性异常，并移除泄露的 `ro.berberis.version` 属性；
   - 2026-12-30 落地 **`ReDroidSurface/input/` 原生 `/dev/uinput` 虚拟电容触摸屏（`fts_ts`）**：利用现役 WSL2 内核自带的 `evdev.ko` + `uinput.ko`（无需重编内核），以 `BUS_I2C` + `INPUT_PROP_DIRECT` + 多点触控 Type B 注册内置触摸屏，并通过 `/dev/.nmd_ts_tmp` → `chown 0:1004` → 硬链接进 `/dev/input/eventN` 消除 `EventHub` `inotify` 权限竞态；已集成到 `ReDroid.ps1` `Start`/`Status`/`Stop` 全生命周期并支持 Unix 域套接字 `TAP`/`SWIPE`/`DOWN`/`MOVE`/`UP` 硬件级触摸注入（`deviceId > 0`、`Sources: TOUCHSCREEN`、`IsExternal: false`）；
   - 2026-12-30 落地 **`adb_enabled=0` + `persist.sys.usb.config=none` 持久化收敛**：配合 `init.usb*.rc` 保活补丁与 `ReDroid.ps1` `Wait-NmdDevice` 周期重拉 `start adbd`，冷重启后 `global adb_enabled=0`、`sys.usb.config=none`、`sys.usb.state=none` 全部持久化生效且 TCP ADB 控屏不受影响。
6. **原生 AIDL KeyMint V4 HAL 与本地信任根（`ReDroidSurface/keymint/`）**
   - 2026-12-30 新增零注入、无额外守护进程的纯原生 AIDL KeyMint V4 服务 `keymint_service.c`（以独立 `early_hal` 进程注册 `IKeyMintDevice/default` V4、`ISharedSecret/default` V1 与 `ISecureClock/default` V1），替代旧版 HIDL `keymaster@4.1` 软件兼容层。
   - 在 HAL 进程内通过 Bionic PLT 透明提供三项能力（零改动 `keystore2` 进程、零修改 `persistent.sqlite`）：
     1. 自动剥离旧 `libkm_compat.so` 密钥块 8 字节 `pKMblob\0` 前缀，历史系统/应用密钥 100% 无损兼容；
     2. 从容器内私有目录 `/data/vendor/keymint/`（`0700 system:system`）加载由 `gen_self_keybox.py export-der` 导出的有效未过期 ECDSA（SEC1）+ RSA（PKCS#1）DER 证书链；
     3. 加载 32 字节 Verified Boot 摘要与密钥，对外签发 `KeyMint 4.0`、`TRUSTED_ENVIRONMENT (TEE)`、`deviceLocked: true`、`verifiedBootState: Verified` 与硬件强制标签（`HW`）。
   - `gen_self_keybox.py` 支持本地自签 10 年期 3 级 X.509 v3 Keybox XML 生成、离线验签与 `export-der` 导出（内置 Git 仓库写入防护），后续若持有真实 OEM Keybox 亦可直接 `export-der` 原地替换而无需改动 HAL 代码。

---

## 四、当前未决问题与已排雷死路（接手必看）

以下结论均经实机排查与日志验证，**接手后切勿重复走已被证伪的弯路**。

### 1. 高风控购物应用的人机验证 / 滑块校验与权威检测器基线（2026-12-30 阶段二验收后）
- **实机权威检测器基线**：
  - `ApplistDetector V2.4`：**8/8 全绿**（异常环境、PM 4 项、Libc/Syscall、Xposed、Magisk 均未发现）；
  - `Ruru V1.1.1`：**12/12 全绿**（全项未发现，零退化）；
  - `KeyAttestation v1.8.4`：**已全面升级为 `KeyMint 4.0` / `可信环境 (TEE)` / `引导加载程序已锁定`（`deviceLocked: true`、`verifiedBootState: Verified`、非零 32 字节 `verifiedBootKey` 与 `verifiedBootHash`、全部核心授权项 `HW`、10 年未过期 4 级有效证书链，彻底消除已过期的 AOSP 软件认证根指纹）**；仅因本地自签 CA 非 Google 硬件预置根证书而提示“未知根证书”（无 Google 硬件 Keybox 条件下的客观上限）；
  - `NativeTest v30` 与 `NativeRootDetector v7.7.0`：两款纯 ARM64 强对抗检测器在 Berberis 下均于启动数秒内命中同一签名 `SIGSEGV (SEGV_ACCERR)`（经 `libc.so syscall` 转发），属转译层对抗边界现象。
- **已排雷的 KeyMint 路线（不要走回头路）**：
  - 实测验证 `TEESimulator` 的 `LSPlt` 在 Android 16 x86_64 `keystore2`（采用 `DT_ANDROID_RELA` 压缩重定位表与 `R_X86_64_GLOB_DAT`）上无法命中 `AIBinder_transact` GOT 槽位，且会引入额外 `app_process` 守护进程、`/data/adb/` 路径与本机管理端口；已彻底弃用并卸载，统一收敛为 `ReDroidSurface/keymint/` 纯原生 AIDL KeyMint V4 HAL 方案。
- **已修复落地项**：二期内核隐身隔离（`bzImage-stealth` 重编部署，`mountinfo`/`tcp`/`tcp6`/`swiftshader_jit` 全部实测归零）、纯原生 AIDL KeyMint V4 HAL + 本地 10 年未过期证书链 + `Locked/Verified` 信任根、传感器 96 字节 ABI、真实 OUI MAC/BSSID + 802.11n WMM 原生 Wi-Fi、风控子线程 `fork()` `fdsan SIGABRT`、运行期 `adb_enabled=0` + `sys.usb.state=none` 持久化、以及原生 `/dev/uinput` 内置电容触摸屏（`fts_ts`，`deviceId > 0`）均已实机落地并经冷重启验证。待适时由用户在投屏窗口人工复测滑块验证（严禁脚本自动过验证码）。
- **剩余可选演进项**（按需推进）：
  1. **桌面交互输入桥接**：当前 `uinput` 守护进程已消除零触摸屏硬件异常并支持套接字注入，后续如需手动投屏拖拽也走 `deviceId > 0`，可将桌面端触控事件桥接至 `touch_uinput` 套接字；
  2. **真实 Google 根证书替换入口**：若未来持有合法有效 OEM Keybox，可直接运行 `gen_self_keybox.py export-der` 替换 `/data/vendor/keymint/` 下的 DER 文件并冷重启即可生效；
  3. **应用视角 ABI 收敛**：评估针对 `uid >= 10000` 隐藏 `Build.SUPPORTED_ABIS` 中的 `x86_64`。

### 2. 部分大型 ARM64 电商应用冷启动偶发段错误（`SIGSEGV`）
- **现状**：`fork()` 子进程 `fdsan SIGABRT` 已彻底归零；冷启动直接进入主界面的成功率提升至约 4/6，进入主界面后长时间运行与登录状态稳定。剩余约 2/6 冷启动偶发发生在安全组件后台线程（`libsgmainso` `DaemonThread`）的 `SIGSEGV (SI_KERNEL)`，重开一次即可正常进入。
- **已穷尽并明确证伪的路线（不要再浪费时间重试）**：
  - 调整 Berberis 执行模式 `mode=0/1/2/3`（包括纯解释器 `interpret-only`，同样会在启动约 25 秒处命中同一签名崩溃）；
  - 组合关闭 Berberis 优化开关（`disable-heavy-opts`、`disable-reg-map`、`disable-intrinsic-inlining`、`accurate-sigsegv`、`top-byte-ignore`）均无改善；
  - 绑定单核 CPU 亲和性无效；
  - 将该应用路由至旧版 `r14` 转译桥接：会 8/8 必现 `libpie_dynamic.so -> DetachCurrentThread` 处 `Cannot process signal 11` 中止，属于严格退化方案，不可回切。
- **后续合理方向**：若确需根治剩余偶发崩溃，应从 Android 16 Berberis 信号分发/TLS 状态或应用自身反调试探针（特定 `syscall`/内存映射/信号处理链）的最小化抓痕切入，而不是继续盲试转译器开关。

### 3. 下一阶段演进优先级（详见 [系统架构与路线图](architecture.md)）
1. **跨层属性与交互桥接**：针对 `uid >= 10000` 应用进程收敛 `Build.SUPPORTED_ABIS`、评估桌面投屏触控到 `touch_uinput` 套接字的桥接；
2. **可选 Keybox 升级**：如后续获得有效 Google 硬件根 Keybox，直接通过 `gen_self_keybox.py export-der` 更新 `/data/vendor/keymint/` 并冷启即可无缝升级。

---

## 五、接手操作红线与防回归约束

1. **单应用独占与清场纪律**：同一时刻只运行一款受管应用。切换应用前先停其余应用；任务结束或异常退出后务必执行 `.\ReDroid-Close.ps1` 并确认受管应用零残留。关闭 `scrcpy` 窗口或返回桌面都不算清场。
2. **严禁破坏运行中容器与持久化数据**：未经容器所有者明确授权，严禁重建/删除容器、清空 `/data` 目录、重装应用或清空应用登录数据。
3. **严禁在容器内执行 `stop && start` 重启 Android 框架**：该操作会导致 `vendor.health-default` 等自定义 HAL 回调句柄陈旧进而引发系统服务异常；需要重启 Android 时应通过 `.\ReDroid.ps1 Stop` + `.\ReDroid.ps1 Start`（整容器重起）。
4. **严禁自动绕过人机验证或访问控制**：遇到滑块、图形验证码、短信确认或扫码登录时，交由用户在投屏窗口亲自操作。
5. **公私分离与发布守则**：
   - 本机容器名、端口、宿主机路径、无线 SSID、密钥与截图全部保留在仓库外（`$env:LOCALAPPDATA\nmdphone\`）；
   - 本仓库 Git 身份固定为 `nmdphone <nmdphone@users.noreply.github.com>`；
   - 任何改动在提交前必须通过 `tools/audit.py --index`（`hits=0`），推送前必须通过 `tools/audit.py --push HEAD`（`hits=0`）；**未经维护者明确同意严禁执行 `git push`**。
6. **避免触发隐私规则误报的编写习惯**：
   - 文档与注释中版本号避免写四段数字（如用 `6.18 LTS` 代替四段内核号，避免被 IPv4 规则判为公网 IP）；
   - 代码与文档避免出现常见凭据或账号字段的赋值写法（如 `token` / `secret` / `password` / `uid` 紧跟 `=` 或 `:` 后接非空字符串）以及匹配密钥前缀的长串；
   - VINTF 等 XML 模板在仓库内使用 `.xml.template` 后缀（`.xml` 路径会被隐私审计拦截）。

---

## 六、接手首日检查与全套离线验收命令

以下命令全部为离线/只读检查，**不触碰运行容器、不修改应用数据**。在仓库根目录使用 PowerShell 7 执行：

```powershell
# 1. 工作区隐私审计（必须 hits=0）
python -B tools/audit.py

# 2. 发布门禁与 Git 钩子离线回归
python -B -m unittest discover -s tests/release -v

# 3. 生命周期、只读审计、原生 Wi-Fi、内核补丁、虚拟触摸、KeyMint、构建指纹离线测试
pwsh -NoProfile -File .\tests\lifecycle\Test-Lifecycle.ps1
python -B tests/audit/check.py
python -B tests/wifi/check.py
python -B tests/wifi/check_staging.py
python -B tests/kernel/check.py
python -B tests/input/check.py
python -B tests/keymint/check.py
python -B tests/profile/check.py

# 4. Android 16 C/Python 运行时与 96 字节 Sensors ABI 离线测试（在 WSL Ubuntu 执行）
wsl -u root -- python3 -B "$(wsl wslpath -u (Get-Location).Path)/tests/runtime/check.py"
wsl -u root -- python3 -B "$(wsl wslpath -u (Get-Location).Path)/tests/sensors/check.py"

# 5. 提交与推送前门禁（确认 hits=0 且 private_markers > 0）
python -B tools/audit.py --index
python -B tools/audit.py --push HEAD
```

如在测试完成后无需继续使用 WSL2，请执行 `wsl.exe --shutdown` 并确认发行版已回到 `Stopped` 状态。
