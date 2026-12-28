# nmdphone

在 Windows 上以单个 ReDroid 16 容器运行 Android。PowerShell 通过 ADB 调用 Java 控件工具，日常读页无需截图。手动操作时用 scrcpy。

**首次安装请读 [部署指南](docs/setup.md)**。需要可运行 ReDroid 的 WSL2 内核、Ubuntu 内的 Docker Engine、PowerShell 7、JDK 和 Android SDK。仓库提供控制工具、只读审计、可选原生 Wi-Fi 管理与发布前隐私检查源码，未打包内核、系统镜像、ARM 转译库、应用或账户数据。应用能否正常启动取决于镜像 ABI 和应用版本。

## 已部署后的日常命令

在仓库根目录打开 PowerShell 7。一次只操作一个应用。下例要求先安装对应应用。

```powershell
.\ReDroid.ps1 Preflight        # 只读核对容器、镜像、挂载、端口与 DEX 哈希
.\ReDroid.ps1 Start            # 首次部署或更新控件 DEX 时使用 Start -Deploy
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
|---|---|
| 启动前只读预检 | `.\ReDroid.ps1 Preflight` |
| 手动投屏 | `.\ReDroid-Window.ps1` |
| 只看画面 | `.\ReDroid-Window.ps1 -ViewOnly` |
| 检查投屏与安全窗口 | `.\ReDroid-Window.ps1 -CheckDisplay` |
| 近十分钟系统诊断 | `.\ReDroid-Diagnose.ps1 -Minutes 10` |
| 结束应用，保留数据 | `.\ReDroid-Close.ps1` |
| 离线生命周期测试 | `pwsh -NoProfile -File .\tests\lifecycle\Test-Lifecycle.ps1` |
| 离线审计与 Wi-Fi 测试 | `python -B tests/audit/check.py` · `python -B tests/wifi/check.py` · `python -B tests/wifi/check_staging.py` |
| 离线内核/HAL/兼容层测试 | `python -B tests/kernel/check.py` · `python -B tests/profile/check.py` · `python -B tests/runtime/check.py` · `python -B tests/sensors/check.py` |
| 工作区只读隐私检查 | `python -B tools/audit.py` |

关闭投屏不会结束应用。手动操作期间暂停脚本，结束后再清场。请勿共享包含敏感信息的页面、控制台和日志。受保护窗口可能显示黑屏，工具不关闭系统保护。

[控件操作与故障排查](docs/usage.md) · [可选的原生 Wi-Fi](docs/wifi.md) · [Wi-Fi 架构设计](docs/wifi-architecture.md) · [发布前的隐私检查](docs/release.md) · [内核隔离补丁](ReDroidKernel/README.md) · [可选兼容源码说明](ReDroidSurface/runtime.md) · [设备拟真架构蓝图](docs/device-emulation-blueprint.md) · [反检测待做清单](docs/anti-detection-backlog.md) · [App 兼容调研](docs/app-compat-research.md)
