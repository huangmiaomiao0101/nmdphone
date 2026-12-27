# 默认值。可将以下哈希表另存为 $env:LOCALAPPDATA\nmdphone\config.psd1，只保留需要覆盖的项。
# NMD_CONFIG 可指定其他 .psd1 文件。仅使用静态值，工具路径推荐使用绝对路径。
@{
    Container = 'nmdphone'
    Distro = 'Ubuntu'
    Port = 16558
    Data = '/opt/nmdphone/data'
    Image = 'redroid/redroid:16.0.0_64only-latest'
    # ImageId = 'sha256:...'  # 可选，固定完整镜像 ID
    NativeWifi = $false
    # WifiSsid = 'HomeWifi_5G'  # 可选，原生 Wi-Fi 测试 AP 名称（默认 ReDroid-Lab）
    BuildDir = 'build'  # 相对路径以仓库根目录为基准
    # Adb = 'adb.exe'
    # Scrcpy = 'scrcpy.exe'
    # Jdk = 'C:\Tools\jdk-17'
    # Sdk = 'C:\Android\Sdk'
    # AndroidJar = 'C:\Android\Sdk\platforms\android-35\android.jar'
    # D8Jar = 'C:\Android\Sdk\build-tools\35.0.0\lib\d8.jar'
}
