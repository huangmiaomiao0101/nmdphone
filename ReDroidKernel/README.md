# ReDroidKernel — WSL2 `6.18 LTS` 容器内核补丁集

本目录包含面向 WSL2 6.18 LTS 内核源码树的两份只读兼容与隔离补丁：

- **`maord-container-ns.patch`**：容器命名空间视图隔离补丁，将原用户态 `memfd` / `.cpuinfo` 补丁下沉至内核层，同时覆盖 ARM64 转译进程与原生 x86_64（如 System WebView）应用进程。
- **`memfd.patch`**：为 `mm/shmem.c` 匿名 `memfd` 补充只读 `ASHMEM_GET_SIZE` ioctl 兼容（校验方式：`patch --dry-run -p0 mm/shmem.c < ReDroidKernel/memfd.patch`）。

## 作用域守卫（零宿主机影响）

所有改动统一受 `include/linux/maord_ns_view.h` 中的 `maord_ns_view_active()` 保护：

1. 内核开关 `maord_ns_view != 0`（支持运行时与启动参数双回滚）
2. 非初始 PID 命名空间：`task_active_pid_ns(current) != &init_pid_ns`
3. 容器应用 UID：`from_kuid_munged(current_user_ns(), current_uid()) >= 10000`

WSL2 宿主机进程与 Android 系统守护进程（`uid < 10000`）始终读取原生宿主机视图。

## 10 个内核 Hook 点

| 文件 | 函数 | 隔离行为（仅对容器应用 UID 生效） |
|---|---|---|
| `include/linux/maord_ns_view.h` | `maord_ns_view_active()` | 统一命名空间 + UID 守卫、路径/匿名 VMA/挂载根/端口过滤辅助函数 |
| `kernel/sys.c` | `newuname` + `core_param` | 定义 `maord_ns_view` 参数；返回 Android 16 GKI `release`/`version` |
| `fs/proc/version.c` | `version_proc_show` | 与 `newuname` 对齐的 `/proc/version` |
| `fs/proc/cmdline.c` | `cmdline_proc_show` | 返回整洁 Android verified-boot cmdline，过滤宿主机参数 |
| `arch/x86/kernel/cpu/proc.c` | `show_cpuinfo` / `c_start` | 8 核（`0-7`）ARMv8 视图，无需 `memfd`/`.cpuinfo` 临时文件 |
| `fs/proc/stat.c` | `show_stat` | 仅输出 `cpu0`..`cpu7`，不改变宿主机 24 核调度算力 |
| `drivers/base/cpu.c` | `show_cpus_attr` / `print_cpus_kernel_max` | `/sys/devices/system/cpu/{online,possible,present}` 输出 `0-7` |
| `fs/proc/task_mmu.c` | `show_map` / `show_smap` | 过滤 `memfd:`、`.cpuinfo`、`containerd`、`libndk_translation`、`libberberis`、`vulkan.pastel`、`redroid` 及匿名 `[anon:swiftshader_jit]` 等软件渲染/转译 VMA 映射 |
| `fs/proc_namespace.c` | `show_vfsmnt` / `show_mountinfo` / `show_vfsstat` | 隐藏 `/var/lib/docker/` 与 `/.empty` 绑定挂载、归一化 `/opt/<d1>/<d2>` 宿主机数据根路径、将 `overlay`/`/dev/sd*` 统一映射为 `erofs`/`/dev/block/dm-*` 并隐藏 overlay 选项 |
| `net/ipv4/tcp_ipv4.c` · `net/ipv6/tcp_ipv6.c` | `tcp4_seq_show` / `tcp6_seq_show` | 隐藏 `/proc/net/tcp` 与 `/proc/net/tcp6` 中的 5555（`adbd`）端口条目 |

## 回滚方式

1. **实时关闭（免重启）**：`echo 0 > /sys/module/kernel/parameters/maord_ns_view`
2. **启动参数关闭**：在 `.wslconfig` 的 `kernelCommandLine` 中追加 `maord_ns_view=0`
3. **内核文件回滚**：原 `bzImage-wifi` 与 `maord-wifi.vhdx` 不被覆盖，随时切回即可

## 验证与构建

```powershell
# 离线静态校验 + 只读 git apply --check
python tests/kernel/check.py
```

```bash
# WSL2 内核增量编译（输出到 /opt/nmdphone-kernel/out/bzImage-stealth）
bash ReDroidKernel/build-kernel.sh --build
```
