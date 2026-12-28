# ReDroid 16 (`nmdphone`) 原生 Wi-Fi 子系统架构与 G0→G5 落地手册

> 2026-12-27 · [启停入口](../ReDroid.ps1) · [离线生命周期检查](../tests/runtime/check.py) · [门禁工具](../ReDroid-Wifi.py) · [Wi-Fi 测试](../tests/wifi/check.py)

---

## 一、原生 Wi-Fi 路线

**`nmdphone` 的 STA 使用 `mac80211_hwsim` 双无线电、AOSP 16 x86_64 `wpa_supplicant` 和 Ubuntu 上的独立 AP。** 容器内的 `wlan0` 负责扫描、关联和业务流量，Docker `eth0` 保留给管理链路。旧的 `virt_wifi` 包装接口不参与这条链路。

下文区分原始镜像盘点、G1–G3 实机联调要点和正式门禁。日常启停只管理 Wi-Fi 会话，G2 组件须已部署。移除旧框架补丁属于 G5 维护操作。

---

## 二、G0 原始基线

下表记录集成前的缺口。`ReDroid-Wifi.py inventory` 默认读取内置基线，不能据此判断当前会话是否已连接。

| 层级 | 已确认存在 | 确认缺失 / 待补齐 |
|---|---|---|
| WSL2 内核（`6.18-LTS-maord+`） | `CONFIG_CFG80211=y`、`CONFIG_MAC80211=y`、`CONFIG_VIRT_WIFI=y`、`CONFIG_MAC80211_HWSIM=m` | 需实机校验 `maord-wifi.vhdx` 内模块 `vermagic`、依赖与 `modprobe mac80211_hwsim` 加载结果 |
| Android 镜像（`redroid:16.0.0_64only`） | `com.android.wifi.apex`、`com.android.tethering.apex`、`/system/bin/wificond`、`/vendor/etc/permissions/android.hardware.wifi.xml` | 缺失 `wpa_supplicant`（AIDL `ISupplicant`）、缺失 `android.hardware.wifi*` HAL、缺失对应 VINTF 与 init rc |
| 宿主机测试 AP | Ubuntu 宿主机可安装发行版标准 `hostapd` + DHCP/DNS（无需 Android Hostapd HAL） | 尚未部署独立测试网段与回滚脚本 |

---

## 三、G1–G3 实机打通要点

```text
WSL2 内核 (mac80211_hwsim 双无线电 + 共同 netgroup)
   ├── PHY-AP (Ubuntu g1ap0): hostapd + dnsmasq (DHCP/DNS)
   └── PHY-STA (容器内 wlan0): wificond + Android 16 wpa_supplicant (ISupplicant)
          → WifiService → IpClient → ConnectivityService / netd → NetworkMonitor
          → Framework API (WifiManager / ConnectivityManager / LinkProperties 单一真源)
```

### G1 动态发现双 PHY

`CONFIG_VIRT_WIFI=y` 时，`virt_wifi` 可能已占用 PHY 编号。加载 `mac80211_hwsim radios=2` 后，按 `/sys/class/ieee80211/phy*/device` 与 `/sys/class/mac80211_hwsim/hwsim*` 的实际指向识别本会话的两块无线电，用 `iw dev` 和接口的 `phy80211` 链接核对映射。不能假定它们一定是 `phy0`、`phy1`，也不能接管已有的 `wlan0@eth0`。

在同一 netns 创建双 PHY，保持相同的 hwsim netgroup。先让 STA 在宿主侧扫到 `hostapd` 的测试 SSID，再把整个 STA PHY 移入容器 netns，核对 `wlan0` 并复扫。AP 留在 Ubuntu 的 `g1ap0`。回收时沿用会话记录的设备归属，不按编号卸载。

### G2 无 Vendor HAL 的 STA 已验证通过

实机使用 AOSP 16 x86_64 `wpa_supplicant` 提供 AIDL `ISupplicant/default`。在没有 Vendor `IWifi` HAL 的配置下，Android Wi-Fi 框架通过 `wificond` 和 supplicant 完成 STA 扫描与关联。迁移镜像时须重核 ELF 依赖、Bionic/linker namespace、AIDL 版本与 hash、VINTF、init rc 和 SELinux。

证据包中 `image`、`services`、`vintf`、`init_rc` 的 `wifi_hal` 均为 `false`，同时记录 `checks.sta_without_vendor_hal_verified=true` 及实际扫描、关联结果。无 Vendor HAL 仍需 Supplicant HAL。内置 `gate-g2.json` 是有 Vendor HAL 的离线样例，不能代替实机证据。

### G3 获址与 ADB 连续性

`dnsmasq` 只服务 AP 网段，Android 在 `wlan0` 上经 DHCP 获址。核对租约、DNS、策略路由和默认网络，保留 `eth0` 的管理地址与宿主机回程路由。切网前、中、后持续检查 `127.0.0.1:<port>`，并用 `check-state` 排查 `ADB_ETH0_ROUTE_LOST` 和 `WIFI_ON_MANAGEMENT_INTERFACE`。G3 放行还要求最终 Wi-Fi 默认网络达到 `VALIDATED`。一次 ADB 复核或本地 DNS 应答只能证明该次检查成功。

---

## 四、G0→G5 单调验收门禁与回滚策略

本手册与 [ReDroidWifi/plan.py](../ReDroidWifi/plan.py) 保持严格一致；前置门禁未通过时，后续门禁一律判 `NOT_APPLICABLE`，出现任一 `FAIL` 或事件触发（`adb_lost` / `management_leak` / `boot_loop` / `service_crash` / `host_network_changed`）立即执行对应回滚：

| Gate | 核心验证项 | 失败回滚动作 |
|---|---|---|
| **G0** | 五层只读盘点完整（内核、镜像、服务/HAL、接口/nl80211、VINTF、init rc） | 停止暂存，补齐只读盘点 |
| **G1** | `mac80211_hwsim` 模块 ABI、双 PHY、同 netgroup、netns 隔离、AP 扫描、ADB 可达、回滚就绪 | 恢复管理访问，仅释放测试 AP、虚拟无线电与命名空间 |
| **G2** | `wpa_supplicant` ABI、VINTF 兼容、init/SELinux、`sta_without_vendor_hal_verified`、原生框架、Android 扫描与关联 | 整包回退暂存的 vendor 镜像与 init/VINTF 配置 |
| **G3** | DHCP 获址、DNS 解析、策略路由、切换默认网络期间 ADB 不中断、`VALIDATED` 状态 | 恢复策略规则、路由与 DNS，复检 ADB |
| **G4** | 合法 VPN 多网络叠加、断线自动重连、恢复期间 ADB 稳定 | 停止故障注入，恢复上一稳定网络配置 |
| **G5** | 移除旧 `framework-connectivity.patched.jar` 补丁后的冷启动、长稳压测、零核心服务重启、回滚预演 | 停止晋级，恢复已验证的试运行前镜像与网络快照 |

---

## 五、日常启停与清理

在项目根目录使用 PowerShell 7。统一入口为 `ReDroidWifi/staging/bringup_native_wifi.sh`，由配套的 Linux 分支提供。`ReDroid.ps1` 按自身所在目录查找文件，借助 `ConvertTo-WslPath` 将 Windows 盘符路径映射到 `/mnt/<小写盘符>/...`。含空格或中文的脚本路径作为一个参数传递。

```powershell
.\ReDroid.ps1 -Action Start
.\ReDroid.ps1 -Action Status
.\ReDroid.ps1 -Action Stop
```

- **Start** 在生命周期锁内等待 Android 核心服务就绪，验证 `MaoNodes.dex` 的 SHA-256，再确认同一容器仍在运行。随后通过 `Invoke-Client` 执行 `wsl.exe -d Ubuntu -u root --exec bash <wsl_script> --apply --container nmdphone`，限时 180 秒。入口幂等拉起 G1 和 G3 并连接。仅当 `adb -s 127.0.0.1:<port> shell getprop ro.boot.maord` 仍返回 `nmdphone` 才报告就绪。调用失败、超时或设备不符时 Start 报错，先查 Status，再按需执行 Stop 清理。
- **Stop** 对运行中的容器先同步数据、校验身份、执行 `docker stop` 并确认同一 ID 已退出。随后通过同一 WSL 入口执行 `--rollback --container nmdphone`，限时 45 秒。Linux 端按 **G3 → G1** 回收本会话的 `dnsmasq`、AP 地址、`hostapd` 和 `mac80211_hwsim`。回滚异常只告警，继续原有 ADB 收尾。若 Ubuntu 在线且容器已停止，可重复执行 Stop 重试回收。无会话时应安全返回。遇到告警须核对会话资源是否仍在，勿全局杀进程或强卸其他任务的模块。
- **排障** 可用 `.\ReDroid.ps1 -Action Start -SkipWifi`。开关只对本次调用有效，显式给 Stop 传入也会跳过 Wi-Fi 清理。脚本文件缺失时两种动作均跳过 Wi-Fi 步骤。恢复文件后可再次执行不带开关的 Stop 清理遗留会话。
- **Status** 只读，保留原输出。运行状态下的 `1` 代表 Android 核心服务就绪，不代表 Wi-Fi 已连接或已通过 G3。Ubuntu 离线时 Status 和 Stop 均返回 `Ubuntu offline`，不会唤醒发行版。

## 六、G5 移除旧框架补丁

1. G4 通过后，记录试运行前的镜像、容器可写层、网络配置、启动脚本及挂载清单。核对原版 `framework-connectivity.jar` 的版本和 SHA-256。旧版备份见 [setup.md](setup.md) 中的 `<host-work-dir>/stealth-tools/wifi-spoof/framework-connectivity.orig.jar`，只用于匹配的镜像。
2. 保存工作、清场并执行 Stop，确认宿主会话已回收。在离线维护副本中撤掉 `/vendor/bin/post-fs-data.redroid.sh` 对 `framework-connectivity.patched.jar` 的 `mount --bind` 及相关复制步骤，核对旧的 `virt_wifi` 建链逻辑不会再占用 `wlan0`。保留其他启动逻辑和原始备份。若原先只做了绑定挂载，取消挂载来源即可让下次冷启动加载镜像原件。
3. 用默认 Start 冷启动。检查 `/proc/1/mountinfo` 中没有该 JAR 的旧绑定挂载，并核对实际加载路径的哈希与同版本原件一致。复验 Wi-Fi 扫描、关联、获址、DNS、默认路由、`VALIDATED`、VPN 切换和 ADB 连续性。
4. 长稳期间核查核心服务无重启，完成回滚预演，归档 `cold_boot`、`soak`、`no_service_restarts`、`rollback_rehearsed` 证据后再评估 G5。失败则停止晋级，按快照整体还原镜像、启动配置与网络并复核 ADB。日常 Stop 的 Wi-Fi 回滚不恢复框架文件。

## 七、常用只读验证命令

```powershell
# 1. 全量离线单测（34 项，覆盖分裂态/DHCP/DNS/路由/VPN/状态迁移与 G0-G5 门禁）
python -B tests/wifi/check.py

# 2. 查看内置 G0 基线盘点与缺口
python -B ReDroid-Wifi.py inventory

# 3. 用离线样本校验跨层状态机并输出 M0 JSONL v1（stdout）+ 诊断摘要（stderr）
python -B ReDroid-Wifi.py check-state --fixture tests/wifi/fixtures/split.json

# 4. 评估门禁证据包（退出码遵循 M0 优先级 4→3→1→2→0）
python -B ReDroid-Wifi.py gate-report --fixture tests/wifi/fixtures/gate-g2.json --through G2

# 5. G1–G3 暂存与回滚离线测试
python -B tests/wifi/check_staging.py

# 6. 运行时离线验收，先跑 Python、PowerShell AST 和模拟 Wi-Fi 调用，再用本地或 WSL GCC 跑 C 套件
python -B tests/runtime/check.py
```

## 八、Linux 分阶段暂存入口

以下命令用于隔离环境分阶段预检。日常启停只调用统一入口，不能用下列单阶段脚本代替停机后的回收。两条命令默认只预检，显式 `--apply` 才写入。

```bash
bash ReDroidWifi/staging/stage_g2_supplicant.sh --dry-run --bundle-dir /lab/bundle --system-libs /lab/system-libs.txt --stage-dir /lab/g2 --container lab
bash ReDroidWifi/staging/stage_g3_ap_network.sh --dry-run --container lab
```

- G2 输入为 `wpa_supplicant`、`manifest.xml`、`init.rc` 和目标镜像每行一个 SONAME 的库清单。暂存根目录须私有（0700），其父目录须已存在。示例只生成 `/lab/g2/lab` 离线文件树，备份在同级 `.lab.g2`。回滚只传 `--rollback --stage-dir /lab/g2 --container lab`，无需原包。镜像集成、APEX 打包、SELinux 和 Android 关联另行验收。
- G3 需 root、支持 pidfd 的 Python 3、`dnsmasq`、`dig` 和同目标的活动 G1 会话。仅给 `g1ap0` 配置 `192.168.247.1/24`，验证 DHCP 监听和本地 `g3.test` 解析。网段冲突即停止。脚本不启用转发或 NAT，实际获租、外部 DNS、ADB 连续性与 `VALIDATED` 仍需实测。按 **G3 → G1** 顺序使用相同容器名回滚。
