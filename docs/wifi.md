# 可选的原生 Wi-Fi

默认配置关闭 `NativeWifi`。按照[部署指南](setup.md)准备单个 ReDroid 容器后，只有在内核、宿主机和镜像均支持下列条件时才启用。仓库提供会话管理和离线检查工具，不附带内核模块、镜像、固件或网络凭据。

## 运行条件

| 位置 | 需要满足的条件 |
| --- | --- |
| WSL2 内核 | 启用 cfg80211 和 mac80211，提供和当前内核版本、ABI 匹配的 `mac80211_hwsim.ko` 模块。脚本需要独占加载两块虚拟无线电 |
| Ubuntu | 以 root 运行 Bash，使用本机 Docker Engine 的 `/var/run/docker.sock`、独立容器网络命名空间及可用的默认 Docker bridge。需要 Python 3.9+ 的 pidfd 支持、iproute2、iw、hostapd、dnsmasq-base、dnsutils、iptables、kmod、util-linux、coreutils、awk、grep |
| 宿主网络 | 现有 IPv4 转发已启用，只有一个明确的 IPv4 默认出口，iptables 支持 comment、conntrack 和 MASQUERADE。宿主和容器均不能占用 `192.168.247.0/24`。保留 `g1ap0`、`wlan0`、`wlan1` 及 hwsim 设备名给本会话 |
| Android | 镜像已集成 Wi-Fi 框架、wificond、可用的 wpa_supplicant、AIDL `ISupplicant/default`、匹配的 VINTF 和 init 配置。需支持 `cmd wifi` 启用和连接，且没有已有的 `wlan0`。通用镜像可能缺组件 |
| 管理链路 | `androidboot.maord` 等于所配置的容器名。容器内 adbd 监听 TCP 5555，Docker 在宿主 `127.0.0.1` 上发布并监听配置端口，容器 `eth0` 能直接回到宿主的 bridge 地址 |

每次仅运行一个会话。脚本把一块虚拟无线电留在 Ubuntu 供 hostapd 使用，另一块移入容器供 Android 的 `wlan0` 扫描和关联。独立的 dnsmasq 在 `g1ap0` 提供 DHCP 和 DNS，地址池为 `192.168.247.20–99`，网关为 `192.168.247.1`。外部 DNS 按宿主现有解析器配置转发。不会开启全局转发、改写宿主 DNS 或替换默认路由。

```text
WSL2 内核 (mac80211_hwsim 双无线电 + 同 netgroup)
  ├── PHY-AP  (Ubuntu g1ap0): hostapd (802.11n + WMM, 全球单播 OUI) + dnsmasq (DHCP/DNS)
  └── PHY-STA (容器内 wlan0): wificond + Android 16 wpa_supplicant (ISupplicant)
        → WifiService → IpClient → ConnectivityService / netd → NetworkMonitor (VALIDATED)
```

### G0→G5 单调验收门禁（与 `ReDroidWifi/plan.py` 一致）

前置门禁未通过时后续门禁判 `NOT_APPLICABLE`；触发 `adb_lost`、`management_leak`、`boot_loop`、`service_crash` 或 `host_network_changed` 时立即回滚：

| Gate | 核心验证项 | 失败回滚动作 |
| --- | --- | --- |
| **G0** | 五层只读盘点（内核、镜像、服务/HAL、nl80211、VINTF、init rc） | 停止暂存，补齐盘点 |
| **G1** | `mac80211_hwsim` 动态双 PHY、同 netgroup、netns 隔离、AP 扫描、ADB 可达 | 仅释放本会话测试 AP、无线电与命名空间 |
| **G2** | `wpa_supplicant` ABI、VINTF/init/SELinux、无 Vendor HAL 下 STA 扫描关联 | 整包回退暂存镜像与配置 |
| **G3** | DHCP 获址、DNS 解析、策略路由、切默认网期间 ADB 不中断、`VALIDATED` | 恢复策略规则、路由与 DNS 并复检 ADB |
| **G4** | 多网络/VPN 叠加、断线重连与恢复期间 ADB 连续性 | 停止故障注入，恢复上一稳定配置 |
| **G5** | 移除旧 `virt_wifi` / 框架补丁后的冷启动、长稳压测与零核心服务重启 | 停止晋级，按快照整体还原 |

## 启动、检查和回收

在 Windows 的私有配置文件中将 `NativeWifi` 设为 `$true`，或仅在当前 PowerShell 进程中使用环境变量。以下假定已部署匹配的控件 DEX。

```powershell
$env:NMD_NATIVEWIFI = 'true'
.\ReDroid.ps1 Start
.\ReDroid.ps1 Status
.\ReDroid.ps1 Stop
```

- `Start` 等 Android 就绪后调用[统一入口](../ReDroidWifi/staging/bringup_native_wifi.sh)。已健康的会话不会重新载入模块或断开连接。脚本生成本次会话的 WPA2 密码并通过标准输入传给容器。请勿启用 Bash 跟踪或分享 `/run/redroid-wifi-g1/session` 下的文件。
- `Status` 和 `Preflight` 只检查当前会话。健康表示无线电及进程归属、Wi-Fi 关联、地址、DHCP 监听、本地 DNS 测试记录、转发规则和管理回程通过检查。Android 的外部连通性、默认网络 `VALIDATED` 和切换期间 ADB 是否持续可用，还需分别验证。
- `Stop` 确认同一容器已退出后回收宿主资源。先移除带会话标记的 NAT 和转发规则，再回收 dnsmasq、AP 地址、hostapd 和虚拟无线电。容器运行中发生错误时，也会尝试回滚自身创建的管理策略规则。应用数据和 Android 已保存的联网设置保留。
- 出现回滚错误时，保持原配置和容器不变，核查错误后重试 `Stop`。容器被替换、端口不同、会话记录不匹配或资源被其他任务占用时，脚本拒绝接管。勿清空状态目录、批量结束进程或强制卸载其他任务的模块。成功回收后再更改配置或关闭此功能。

### Linux 入口

Windows 自动传入容器名和端口。手动诊断时，在仓库根目录的 Ubuntu 终端执行，参数须与实际部署一致。以下示例使用默认值。预检需要容器已运行。

```bash
sudo bash ReDroidWifi/staging/bringup_native_wifi.sh --dry-run --container nmdphone --adb-port 16558
sudo bash ReDroidWifi/staging/bringup_native_wifi.sh --status --container nmdphone --adb-port 16558
```

| 模式 | 行为 |
| --- | --- |
| `--dry-run` 或省略模式 | 只检查前提或报告已有会话状态 |
| `--status` | 只读。返回 0 表示健康，1 表示检查失败，2 表示没有会话，4 表示参数、依赖或归属不符合要求 |
| `--apply` | 在已运行的目标容器上建立会话，或修复同一会话缺失的规则和关联 |
| `--rollback` | 按记录回收。可在同一容器已退出时重试，无会话时安全返回 |

## 诊断和离线测试

以下示例只用本地合成样例。Windows 运行暂存测试需要 Git for Windows 的 Bash，Linux 使用 Bash。测试仅在临时目录内模拟网络和设备，不启动 WSL、Docker 或 Android。

```powershell
python -B tests/wifi/check.py
python -B tests/wifi/check_staging.py
python -B ReDroid-Wifi.py check-state --fixture tests/wifi/fixtures/sequence.json
python -B ReDroid-Wifi.py gate-report --fixture tests/wifi/fixtures/gate-g2.json --through G2
```

`check-state` 从同一次启动的连续采样中比对 Wi-Fi、ConnectivityService 和路由，标准输出为 JSONL，标准错误为诊断摘要。固定的 `inventory` 示例刻意保留未知项，返回 2。在 Ubuntu 中显式执行 `sudo python3 -B ReDroid-Wifi.py inventory --live-readonly --container nmdphone` 才会读取运行中容器。工具会核对容器 ID 和 Android 启动标记。请将真实采样和报告保存在仓库外。

`gate-report` 依次检查盘点、双无线电、Android 关联、获址与默认网络、重连、长时间运行六个阶段。缺少前置证据时，后续阶段不通过。退出码 0 表示检查通过，1 表示失败，2 表示未知或不支持，3 表示证据格式错误，4 表示参数、输入或目标不可用。

镜像维护者可用 [G2 离线校验](../ReDroidWifi/staging/stage_g2_supplicant.sh)检查自备的 x86_64 supplicant 包，包内应包含 `wpa_supplicant`、`manifest.xml`、`init.rc`、`system-libs.txt`，最后一项逐行列出目标镜像支持的库名。如下命令只预检，需替换为自己的路径。

```bash
bash ReDroidWifi/staging/stage_g2_supplicant.sh --dry-run --bundle-dir /lab/bundle --stage-dir /lab/staging --container nmdphone
```

显式 `--apply` 仅生成离线文件树，暂存目录须私有且权限为 0700，父目录须已存在。用 `--rollback --stage-dir /lab/staging --container nmdphone` 恢复此前的暂存内容。此流程不会部署到设备，实际镜像集成和系统服务启动需单独验证。
