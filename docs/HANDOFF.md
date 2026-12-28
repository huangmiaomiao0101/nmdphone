# nmdphone 项目交接文档

> 最后更新：2026-12-28  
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
│   └── profile/                  # 6 分区 build.prop 归一化、审计与启动身份同步
├── ReDroidWifi/ + ReDroid-Wifi.py   # 原生 Wi-Fi 编排（staging/）与 G0→G5 状态机门禁
├── ReDroidAudit/ + ReDroid-Audit.py # M0 JSONL v1 只读基线采集、差分与 tracefs 解析
├── docs/                         # 6 份零重叠核心文档（见下表）
├── tests/                        # 8 组离线回归测试（不启动真实业务容器）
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
   - `maord-container-ns.patch` 仅对非初始 PID 命名空间且 `uid >= 10000` 的容器应用进程提供 8 处只读视图隔离（`uname`/GKI 版本、`cpuinfo`/`stat`/sysfs 8 核 ARMv8 统一视图、`maps`/`smaps`/`mounts`/`mountinfo` 容器与转译痕迹过滤），支持运行期 `/sys/module/kernel/parameters/maord_ns_view` 动态回滚。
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
5. **Health AIDL V4 HAL 与 6 分区构建指纹（`ReDroidSurface/health/`、`profile/`）**
   - 以原生 AIDL V4 服务替代静态冻结电量，消除异常状态字段；
   - 6 分区 `build.prop` 归一化校验与开机设备身份同步；
   - 持久化 `debug.stagefright.ccodec=4` 避免 `scrcpy` 视频编码兼容性异常，并移除泄露的 `ro.berberis.version` 属性。

---

## 四、当前未决问题与已排雷死路（接手必看）

以下结论均经实机排查与日志验证，**接手后切勿重复走已被证伪的弯路**。

### 1. 高风控购物应用的人机验证 / 滑块校验
- **现状**：传感器 96 字节 ABI 失败、合成 Wi-Fi BSSID（`02:00:00:00:00:00`）、802.11g 模式以及风控子线程 `fork()` 后的 `fdsan SIGABRT` 均已修复落地；需要用户在投屏窗口中人工重测滑块验证以确认最新实机通过率（严禁使用脚本自动过验证码）。
- **剩余已知次要特征**（若人工复测仍触发拦截，按此优先级继续排查）：
  1. `scrcpy` 注入触摸事件的 `deviceId=-1`（可评估宿主机 `uinput` 虚拟触摸屏或直接在宿主机输入层注入）；
  2. 运行期 `adb_enabled=1` 可见性收敛；
  3. `/proc/<pid>/maps` 中残留的 `[anon:swiftshader_jit]` 软件渲染映射；
  4. 缺少真实硬件级 Key Attestation 证书链（见下方路线图）。

### 2. 部分大型 ARM64 电商应用冷启动偶发段错误（`SIGSEGV`）
- **现状**：`fork()` 子进程 `fdsan SIGABRT` 已彻底归零；冷启动直接进入主界面的成功率提升至约 4/6，进入主界面后长时间运行与登录状态稳定。剩余约 2/6 冷启动偶发发生在安全组件后台线程（`libsgmainso` `DaemonThread`）的 `SIGSEGV (SI_KERNEL)`，重开一次即可正常进入。
- **已穷尽并明确证伪的路线（不要再浪费时间重试）**：
  - 调整 Berberis 执行模式 `mode=0/1/2/3`（包括纯解释器 `interpret-only`，同样会在启动约 25 秒处命中同一签名崩溃）；
  - 组合关闭 Berberis 优化开关（`disable-heavy-opts`、`disable-reg-map`、`disable-intrinsic-inlining`、`accurate-sigsegv`、`top-byte-ignore`）均无改善；
  - 绑定单核 CPU 亲和性无效；
  - 将该应用路由至旧版 `r14` 转译桥接：会 8/8 必现 `libpie_dynamic.so -> DetachCurrentThread` 处 `Cannot process signal 11` 中止，属于严格退化方案，不可回切。
- **后续合理方向**：若确需根治剩余偶发崩溃，应从 Android 16 Berberis 信号分发/TLS 状态或应用自身反调试探针（特定 `syscall`/内存映射/信号处理链）的最小化抓痕切入，而不是继续盲试转译器开关。

### 3. 下一阶段演进优先级（详见 [系统架构与路线图](architecture.md)）
1. **无 Root 方案的硬件信任根**：评估 `TEESimulator`（支持 Android 16 KeyMint 4.0 与 `MODULE_HASH`）配合离线预检通过的 `keybox.xml`（注意 `.xml` 文件严禁进入本仓库）；
2. **输入与图形痕迹收敛**：`uinput` 虚拟触摸屏设备、`/proc/<pid>/maps` 过滤 `[anon:swiftshader_jit]`；
3. **跨层属性与权威基线**：针对 `uid >= 10000` 应用进程收敛 `Build.SUPPORTED_ABIS`、补齐权威检测器（Momo / Hunter / NativeDetector / KeyAttestation）回归基线。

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

# 3. 生命周期、只读审计、原生 Wi-Fi、内核补丁、构建指纹离线测试
pwsh -NoProfile -File .\tests\lifecycle\Test-Lifecycle.ps1
python -B tests/audit/check.py
python -B tests/wifi/check.py
python -B tests/wifi/check_staging.py
python -B tests/kernel/check.py
python -B tests/profile/check.py

# 4. Android 16 C/Python 运行时与 96 字节 Sensors ABI 离线测试（在 WSL Ubuntu 执行）
wsl -u root -- python3 -B "$(wsl wslpath -u (Get-Location).Path)/tests/runtime/check.py"
wsl -u root -- python3 -B "$(wsl wslpath -u (Get-Location).Path)/tests/sensors/check.py"

# 5. 提交与推送前门禁（确认 hits=0 且 private_markers > 0）
python -B tools/audit.py --index
python -B tools/audit.py --push HEAD
```

如在测试完成后无需继续使用 WSL2，请执行 `wsl.exe --shutdown` 并确认发行版已回到 `Stopped` 状态。
