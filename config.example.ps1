# 可选。复制为 config.local.ps1，仅在本地编辑。Windows 工具可用绝对路径。
@{
    Container = 'nmdphone'
    Distro = 'Ubuntu'
    Port = 16558
    Data = '/opt/nmdphone/data'
    Image = 'redroid/redroid:16.0.0_64only-latest'
    # ImageId = 'sha256:...'  # 可选，固定镜像 ID
    # Adb = 'adb.exe'
    # Scrcpy = 'scrcpy.exe'
    # Jdk = 'C:\Tools\jdk-17'
    # Sdk = 'C:\Android\Sdk'
    # AndroidJar = 'C:\Android\Sdk\platforms\android-35\android.jar'
    # D8Jar = 'C:\Android\Sdk\build-tools\35.0.0\lib\d8.jar'
}
