# 可选兼容性实验

日常控制不加载本目录。源码和哈希清单用于离线研究，不是可直接安装的 Android 运行库。

- 在 Ubuntu 从仓库根运行 `bash ReDroidSurface/ReDroid-BuildSurface.sh --check`，需要 g++。链接时设置 NMD_LIBDIR 为 ABI 匹配的 x86_64 Android 库绝对目录，准备 libgui、libndk_translation、libnativewindow、libyuv、libc、liblog、libdl 的 .so 文件，再去掉 --check。输出在本目录 build 下，不部署到系统。
- android.cpp 和 surface.cpp 是窗口适配源码，status.cpp 转发原生状态。unified.cpp 与 unified_egl.cpp 仅保留通用初始化和转发。原有特定应用实现依赖未公开实验文件，已移除。未纳入 route.c、sensors_mock.c、设备伪装或修改安全窗口的逻辑。
- maody-runtime.json 与 r14.sha 是历史版本的文件清单（设备标记已改为默认名称），不能证明当前官方镜像匹配。runtime.py 只适用于持有对应可信归档的维护者。没有 maody-runtime.tar.xz 时不能验证或还原。linker_metadata.py、relocate.py 限特定输入版本，禁止用其他来源的二进制替换校验值。
- ReDroid-Probe.py 用于已安装相应 Android 转译器的测试机，在设备临时目录写入指令测试程序，不属于日常启动步骤。
- kernel/memfd.patch 是 Linux mm/shmem.c 的可选兼容改动，仅为匿名 memfd 增加只读大小查询。先在匹配源码树用 `patch --dry-run -p0 mm/shmem.c < /path/to/memfd.patch` 校验，再审阅实际差异。未提供预编译内核，不要将补丁直接用于未知内核。发布修改过的内核前请核实上游许可义务。
