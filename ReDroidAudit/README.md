# ReDroid 只读审计 · M0 JSONL v1

本工具检查安卓运行状态。发布隐私检查见 [release](../docs/release.md)。从项目根目录运行。仅使用 Python 标准库。离线验收命令为 `python -B tests/audit/check.py`，测试自行构建合成样本。

```text
python -B ReDroid-Audit.py collect --fixture baseline -o baseline.jsonl
python -B ReDroid-Audit.py collect --fixture current -o current.jsonl
python -B ReDroid-Audit.py validate current.jsonl
python -B ReDroid-Audit.py diff baseline.jsonl current.jsonl -o summary.md
python -B ReDroid-Audit.py parse-trace export --boot-id boot-1 -o trace.jsonl
```

每次运行用一个 UTF-8 无 BOM 的 JSONL 文件承载四表，按 `table` 区分。省略 `-o` 则写标准输出。指定文件时只新建，拒绝覆盖。证据引用相对于本次输入目录。导入时可指定 `--run-id`，缺省生成 UUID。`captured_at` 缺省取本次审计的 UTC 时间，原始事件时间只取自 trace。

## 离线输入

[合成样本](../tests/audit/fixtures.py) 给出了完整格式。每份 fixture 包含以下相对路径。

```text
snapshot.json
cgroup/{cpuset.cpus.effective,cpu.stat,memory.current,memory.peak,memory.events,memory.pressure}
proc/meminfo
proc/pressure/{cpu,memory,io}
instances/nmdprobe/             可选，存在时自动解析
```

`snapshot.json` 必须提供 `online` 布尔值、`device_id` 和 `boot_id`，可携带 `captured_at`。电池、Wi-Fi、默认网络按点号拆成两级对象，例如 `{"battery":{"level_pct":88}}`。电池状态和健康度用 Android 整数枚举。网络传输类型用字符串数组。服务快照位于 `services.system_server` 和 `services.surfaceflinger`，各含整数 `pid` 和 `start_ticks`。仅提取白名单字段，未得到的观测值置为 `null` 并给出原因。

资源文件使用 [cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html) 和 [PSI](https://docs.kernel.org/accounting/psi.html) 的文本格式。内存大小统一换算为字节，页计数单列。压力平均值按百分比记录，累计时间单位为微秒。

## 静态 trace

`parse-trace` 接收导出根目录或其 `instances/nmdprobe` 子目录，设备默认 `nmdphone`，可由 `--device-id` 指定。请传入导出时的 `--boot-id`，可用 `--captured-at` 保留原 UTC 时间。只解析静态文本，拒绝直接使用内核伪文件系统。

- 使用 [ftrace](https://docs.kernel.org/trace/ftrace.html) 的 `trace`、`trace_clock` 及 `per_cpu/cpuN/stats`。CPU 清单来自 `cpus` 文本（例如 `0-3,7`），也可用 trace 头的 `#P:N` 表示连续编号的 N 个 CPU。
- 逐 CPU 检查 `overrun` 和 `dropped events`，并输出 `subject=nmdprobe` 总计。缺失计数不参与补零。丢事件、计数不符、溢出、缺少 CPU、时钟未知或行无法解析等情况都会产生 `trace.complete=false`。
- 事件按源时钟的整数纳秒稳定排序。保留事件名和选定数值字段。进程退出、再次派生或样本中的 `start_ticks` 改变可识别 PID 重用。没有这些证据时无法排除重用。进程更名本身不触发重用判断。
- 跨时钟对齐可提供 `clock.json`，例如 `{"source_domain":"BOOTTIME","target_domain":"MONOTONIC","offset_ns":-500,"error_ns":17}`。对齐结果等于源时间加偏移量，误差界记录为 `clock_error_ns`。缺少校准时保留原时钟，不推算跨时钟顺序。

## 判定与边界

差分要求两侧各一次运行、设备集合相同，按设备、表、来源、主体及字段对齐。普通内存用量、电量变化只作记录。已知跨启动或累计计数回退时，不以 PID 和累计值断言本次故障。

| 优先级从高到低 | 含义 |
| --- | --- |
| 4 | 设备离线、缺少输入或身份、输出不可写等前置条件不足 |
| 3 | JSONL 或版本不符合契约，或同项单位、值类型不兼容 |
| 1 | 当前明确 FAIL、同次开机核心服务身份变化、OOM kill 增加、网络能力丢失或电池更新停止 |
| 2 | 证据缺失、UNKNOWN、UNSUPPORTED、观测不完整、基线失败或不可比 |
| 0 | 通过，允许记录一般变化 |

`validate` 同时检查行契约、序号和证据状态。单次采集保留 OOM 累计原值，增量由 `diff` 判定。未提供整个可选 trace 目录时，普通采集只审计快照与资源。如需明确检查缺失的 trace，请使用 `parse-trace`。

`collect --live --init-pid N` 仅适用于已经运行的 Linux 环境。N 为指定容器 init 在宿主的 PID。需要已有的 nsenter、目标只读查询工具及相应权限。只执行固定命令并读现有 proc、cgroup 文件。不会启动 WSL、Docker、ADB、容器或应用，不探测网络、不更改 tracing。Android 输出格式不同或字段不可用时保留未知值。离线验收只使用模拟命令响应，验证线上实例时须显式指定宿主 PID，并用 --device-id 传入预期容器标记，默认 nmdphone。输出只应保存在仓库外。
