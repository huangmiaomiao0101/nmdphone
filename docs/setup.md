# 首次部署

## 1. 准备环境

- Windows x64，开启虚拟化，安装 [WSL2 和 Ubuntu](https://learn.microsoft.com/zh-cn/windows/wsl/install)、PowerShell 7。在 Ubuntu 安装 [Docker Engine](https://docs.docker.com/engine/install/ubuntu/)，启用服务。脚本调用 Ubuntu 中的 docker，不依赖其他发行版的守护进程。
- 先按 [ReDroid 要求](https://github.com/remote-android/redroid-doc) 检查 Binder 和 binderfs。Android 16 的图形、编码路径还可能需要 DMA-BUF system heap。以下在 Ubuntu 检查。

```bash
uname -r
grep binder /proc/filesystems
ls -l /dev/binder* /dev/dma_heap/system
sudo docker info
```

若 Binder 为模块，先检查对应内核的 binder_linux 模块是否已加载。没有支持时，按 [WSL 内核配置](https://learn.microsoft.com/zh-cn/windows/wsl/wsl-config) 使用自行审查、版本匹配的内核和模块。自定义内核影响所有 WSL2 发行版，切换前保存其他任务。仓库的 `ReDroidKernel/memfd.patch` 与 `ReDroidKernel/maord-container-ns.patch` 仅适用于匹配的内核源码，不能代替 Binder、DMA-BUF 或完整内核。详见 [架构与底层模块说明](architecture.md) 与 [内核补丁说明](../ReDroidKernel/README.md)。

## 2. 配置 Windows 工具

安装 JDK 17 或兼容版本、Android SDK 命令行工具以及可选的 [scrcpy](https://github.com/Genymobile/scrcpy)。将 java、javac、adb、scrcpy 加入 PATH，设置 ANDROID_HOME 指向 SDK 根目录。用 [sdkmanager](https://developer.android.com/tools/sdkmanager) 安装依赖，按提示自行审阅许可。

推荐把私有配置保存在仓库外的静态数据文件 `$env:LOCALAPPDATA\nmdphone\config.psd1`（仅写需要覆盖的字段），避免把本机路径放进仓库目录。

```powershell
sdkmanager "platform-tools" "platforms;android-35" "build-tools;35.0.0"
New-Item -ItemType Directory -Force "$env:LOCALAPPDATA\nmdphone" | Out-Null
Copy-Item .\config.example.ps1 "$env:LOCALAPPDATA\nmdphone\config.psd1" -NoClobber
.\MaoNodes-Build.ps1
```

`MaoNodes-Build.ps1` 默认编译到配置项 `BuildDir`（默认 `build/classes.dex`），同时包含 MaoNodes 和 MaoNetCheck。首次部署或更新 DEX 时，先核对 `.\ReDroid.ps1 Preflight`，再显式执行 `.\ReDroid.ps1 Start -Deploy`（或容器运行后执行 `.\MaoNodes-Build.ps1 -Deploy`）；后续哈希一致时直接 `.\ReDroid.ps1 Start` 即可复用。

配置优先级为 `NMD_字段大写` 环境变量、`$env:NMD_CONFIG` 指定的 `.psd1` 文件、`$env:LOCALAPPDATA\nmdphone\config.psd1`、旧版 `config.local.ps1`、以及 [config.example.ps1](../config.example.ps1) 默认值。示例 `$env:NMD_PORT='16558'`、`$env:NMD_NATIVEWIFI='true'`。`Jdk`、`Sdk` 默认读取 `JAVA_HOME`、`ANDROID_HOME` 或 `ANDROID_SDK_ROOT`；`AndroidJar`、`D8Jar`、`Adb`、`Scrcpy`、`BuildDir` 均可指定绝对路径，路径含空格也可。启用可选原生 Wi-Fi 见 [可选的原生 Wi-Fi](wifi.md)。

## 3. 创建一台新设备

在 Ubuntu 终端运行一次，使用全新的数据目录和未占用的端口。Docker 特权容器权限很高，只用可信镜像，不挂载个人目录，不向局域网开放 ADB。首次创建后保持 Ubuntu 终端打开直至 Start 完成。

```bash
sudo docker run -d --name nmdphone --privileged \
  -v /opt/nmdphone/data:/data -p 127.0.0.1:16558:5555 \
  redroid/redroid:16.0.0_64only-latest \
  androidboot.maord=nmdphone androidboot.use_memfd=1 \
  androidboot.redroid_gpu_mode=guest
```

如修改 Container、Port、Data、Image，创建参数须同步修改，包括 `androidboot.maord`。容器名使用小写英文字母开头的字母数字组合。可用 `sudo docker inspect -f '{{.Image}}' nmdphone` 取得本地镜像 ID 填入 ImageId，固定检查该构建。latest 标签会变化。

回到 Windows 仓库目录执行：

```powershell
.\ReDroid.ps1 Preflight
.\ReDroid.ps1 Start -Deploy
.\ReDroid.ps1 Status
. .\Config.ps1
& $adb -s $serial shell getprop ro.boot.maord
& $adb -s $serial shell getprop ro.product.cpu.abilist
```

状态应为 running 和 1，设备标记应等于配置的 Container。Start 只启用已存在的容器。按需从可信来源获取兼容 APK，用 `& $adb -s $serial install .\app.apk` 安装。仅有 ARM 原生库的应用可能无法在 x86_64 镜像上运行。先验证一款兼容应用，再尝试其他应用。

## 4. 验收、关机与发布检查

参照 [README](../README.md) 运行一次打开、读页、清场。重启后检查应用数据是否仍在。Stop 不删除数据，也不会全局关闭 WSL（若启用 `NativeWifi`，Stop 会同步回收宿主机虚拟无线电和转发规则）。若标签、挂载、端口或标记不符，先查 docker inspect，勿清空数据或取消校验。准备向公开仓库提交变更前，请按 [发布前的隐私检查](release.md) 启用本地钩子并核验。
