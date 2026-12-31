# nmdphone

在 Windows 上以单个 ReDroid 16 容器运行 Android。PowerShell 7 通过 ADB 调用 Java 控件工具，日常读页无需截图；手动操作使用 scrcpy。

**首次安装请读 [部署指南](docs/setup.md)，接手项目请读 [交接文档](docs/HANDOFF.md)。** 仓库仅提供控制脚本、只读审计、原生 Wi-Fi 编排、WSL2 内核补丁、Android 16 HAL/兼容层源码、离线测试与发布前隐私检查，未打包预编译内核、系统镜像、ARM 转译库、应用或账户数据。

## 目录结构

| 路径 | 职责 |
| --- | --- |
| `ReDroid.ps1` / `ReDroid-*.ps1` / `MaoNodes*` | 生命周期启停、投屏、控件操作、读页、诊断与 DEX 构建 |
| `ReDroidKernel/` | WSL2 6.18 容器命名空间视图隔离补丁、`memfd.patch` 与离线构建脚本 |
| `ReDroidSurface/` | Android 16 现役底层源码：`route.c` + `bridge/`、`sensors/`、`health/`、`input/`、`keymint/`、`profile/` |
| `ReDroidWifi/` + `ReDroid-Wifi.py` | 原生 Wi-Fi（`mac80211_hwsim` + `wpa_supplicant` + `hostapd`）编排与 G0→G5 门禁 |
| `ReDroidAudit/` + `ReDroid-Audit.py` | M0 JSONL v1 只读基线差分与离线 tracefs 解析 |
| `docs/` | 统一文档中心（部署、用法、Wi-Fi、架构、隐私发布、交接） |
| `tests/` | 全套离线回归测试（`audit`/`input`/`kernel`/`keymint`/`lifecycle`/`profile`/`release`/`runtime`/`sensors`/`wifi`） |
| `tools/audit.py` | 工作区、暂存区与 Git 历史隐私检查器（配合 `.githooks`） |

## 日常命令

在仓库根目录使用 PowerShell 7。一次只运行一款受管应用。

```powershell
.\ReDroid.ps1 Preflight        # 只读核对容器、镜像、挂载、端口与 DEX 哈希
.\ReDroid.ps1 Start            # 首次部署或更新 DEX 时使用 Start -Deploy
.\ReDroid.ps1 Status
try {
    .\ReDroid-Open.ps1 heybox -CheckSeconds 8
    .\MaoNodes.ps1 -App heybox -Steps @(@{op='find'; id='iv_home_search'; waitMs=3000})
} finally {
    .\ReDroid-Close.ps1
}
.\ReDroid.ps1 Stop
```

| 任务 | 命令 |
| --- | --- |
| 手动投屏 / 只看画面 / 排查黑屏 | `.\ReDroid-Window.ps1` · `-ViewOnly` · `-CheckDisplay` |
| 近十分钟系统诊断 | `.\ReDroid-Diagnose.ps1 -Minutes 10` |
| 结束全部受管应用（保留数据） | `.\ReDroid-Close.ps1` |
| 离线生命周期测试 | `pwsh -NoProfile -File .\tests\lifecycle\Test-Lifecycle.ps1` |
| 离线审计与 Wi-Fi 测试 | `python -B tests/audit/check.py` · `python -B tests/wifi/check.py` · `python -B tests/wifi/check_staging.py` |
| 离线内核/输入/KeyMint/HAL/兼容层测试 | `python -B tests/kernel/check.py` · `python -B tests/input/check.py` · `python -B tests/keymint/check.py` · `python -B tests/profile/check.py` · `python -B tests/runtime/check.py` · `python -B tests/sensors/check.py` |
| 发布前隐私检查与回归 | `python -B tools/audit.py` · `python -B -m unittest discover -s tests/release -v` |

关闭投屏不会结束应用。手动操作期间暂停后台脚本，结束后再清场。请勿共享包含敏感信息的页面、控制台与日志。

## 文档索引

[交接文档](docs/HANDOFF.md) · [首次部署](docs/setup.md) · [读页与排错](docs/usage.md) · [原生 Wi-Fi 手册](docs/wifi.md) · [系统架构与路线图](docs/architecture.md) · [发布前隐私检查](docs/release.md)
