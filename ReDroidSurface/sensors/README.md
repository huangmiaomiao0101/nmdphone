# Android 16 ISensors V3 离线核心

本目录只实现六个固定 handle 的协议状态、同步 FMQ 校验和单读单写环。无 Binder、Bionic、线程库或设备依赖。M5 负责 Parcel、目标 ABI 编码、实际映射、EventFlag 唤醒和电源管理。本次没有改动 [sensors_mock.c](../sensors_mock.c) 或构建入口。

## 离线验收

在项目根目录执行。Windows 有本地 GCC 时直接使用，否则脚本在 WSL Ubuntu 中从项目根目录重入。Ubuntu 也可直接运行第二条命令。

```powershell
python -B tests/sensors/check.py
```

```sh
python3 -B tests/sensors/check.py
```

[check.py](../../tests/sensors/check.py) 使用 `-std=gnu11 -Wall -Wextra -Werror -O2`，把 GCC 临时文件和程序放在 `tests/sensors/.build-*`，退出时清理。编译或执行失败、用例数为零、用例重复和计数不符都会使验收失败。[测试程序](../../tests/sensors/test_sensors.c) 提供内存映射、虚拟时钟、模拟 Wake Lock 和两条 FMQ 的完整调用示例。

## M5 接入

1. 一起编译 `sensors_core.c` 和 `sensors_fmq.c`。进程启动时调用 `sensors_create(&ops, sensors_profiles)`，检查返回值。表的索引为 `handle - 1`。保留现有名称和厂商等字段，列表、配置和测试共用同一组周期与 FIFO 上限。
2. `ops.lock/unlock` 使用同一把互斥锁，`now_ns` 读取 `clock_gettime(CLOCK_BOOTTIME)`，`sample` 按 handle 返回标量 x 或向量与精度。获取锁失败时 `acquire` 返回 false，释放使用同名 `SensorsHAL_WAKEUP_nmd`。回调在互斥区内执行，不得重入核心或阻塞等待 FMQ。
3. 事务 6 依次解析 Event、Wake Lock 两份 descriptor 和 callback。逐项检查 Parcel 读操作、字段边界、数组计数和 fd，在复制进定长数组之前拒绝超长输入。用真实文件长度填写 `files[].bytes`，对同一对象的重复 fd 做归一化或拒绝。传入 `sysconf(_SC_PAGESIZE)` 的有效返回值，调用 `sensors_initialize(core, &io, &events, &acks, page_size)`。输入 fd 由适配层持有并负责关闭。
4. `io.open` 同步接收两份临时映射计划。按每项的 fd、offset、length 做共享映射，保留原始基址与长度，分别调用 `sensors_ring_bind`。它按 delta 定位 grantor 并重置读写指针和标志字。绑定前确保对端尚未读写。两个队列都需要四个 grantor，按读指针、写指针、数据、EventFlag 排列。数据区长度必须是 quantum 的正整数倍。映射可以共享页面，实际可用字节不允许重合。
5. `ops.event_size` 必须来自目标 V3 Event 编码器的实际槽宽，独立于传入的 quantum。测试队列传输逻辑结构体，描述符用例另用 104 字节样本测试跨页计算。切勿直接把逻辑结构体、样本大小或 direct report 的 104 字节常量当作目标 Event 的 ABI。Wake Lock 槽宽固定为 `sizeof(int32_t)`。
6. `io.try_write` 将逻辑事件编码为目标 Event，调用 `sensors_ring_write` 后唤醒 `READ_AND_PROCESS`。仅在没有提交时返回 false，以免重复发包。完成事件使用原 handle、类型 0、payload 标签 3 和 `meta.what = 1`。标量标签为 4，向量标签为 0。`io.try_ack` 用 `sensors_ring_read` 消费一条有符号确认数。环只负责数据和原子字节游标，EventFlag 等待、清位与唤醒由适配层处理。
7. 每次重新初始化都先释放旧 Wake Lock，调用 `io.close_direct` 关闭所有直报通道，再由 `io.close` 释放两个队列、映射和 callback。清空活动、待处理事件、配置和统计后才能启用新队列。无效描述符让核心处于未初始化状态。部分映射失败也会调用 `close`，适配层应记录每次成功的映射，逐一解除。先停止并收回所有调用者，再执行 `sensors_destroy`。跨线程等待旧 EventFlag 的代码也须在解除映射前退出。

| 事务 | 调用 | 返回处理 |
| --- | --- | --- |
| 1 | `sensors_activate(core, h, enabled)` | 停用立即丢弃未发布的数据与标记 |
| 2 | `sensors_batch(core, h, period_ns, latency_ns)` | 保存生效周期和最大延迟，保留队列 |
| 4 | `sensors_flush(core, h)` | 异步插入完成标记，立即返回 |
| 5 | `sensors_profiles[h - 1]` | 结合现有 SensorDef 序列化列表 |
| 6 | `sensors_initialize(...)` | 仅两条队列均可用时成功 |

返回 0 表示成功，-3 对应 `EX_ILLEGAL_ARGUMENT`，-5 对应 `EX_ILLEGAL_STATE`。由 Binder 适配层写入 AIDL status。六款设备不声明直报支持，`close_direct` 为生命周期清理接口。

## 调度与背压

- 调用 `sensors_poll` 完成一次非阻塞处理，返回下一次 **绝对** BOOTTIME 纳秒时刻。`SENSORS_IDLE` 表示只等通知。工作线程可使用 `CLOCK_BOOTTIME` 绝对 timerfd 配合可唤醒的等待机制。配置变更、激活、flush、`sensors_changed`、`EVENTS_READ` 和 `DATA_WRITTEN` 都应唤醒工作线程重新计算期限。不要在等待期间持有核心互斥锁。
- handle 1/2/3/6 的周期范围依次为 2.5–500、10–500、2.5–500、5–500 ms。非负越界周期按 Android 批处理规则钳制，负周期或负延迟报错。FIFO 上限依次为 3000、600、3000、300。原有数据保留采样时间，降低延迟时提前上报，增加延迟不推迟已承诺的期限。普通迟到保留采样相位，迟到至少 1 秒从当前时间重新定相。每轮每个 handle 至多采一次，不合成休眠期间的样本。
- handle 4/5 的延迟声明为 0/0，按变化触发，激活后先发一次。采样周期作为两次变化采样的最小间隔。FIFO 为零，保留一个尚未提交的写请求，阻塞期间合并后续变化通知。5 的 flags 为 3。
- 每个 flush 在本 handle 已采集数据尾部计数。空队列同样保留每个标记。FMQ 满时保留头部，等待读通知或 1 ms 后重试。`backpressure` 统计未提交尝试，`dropped` 只统计连续传感器 FIFO 也满时放弃的新样本。可用 `sensors_get_state` 和 `sensors_get_stats` 读取快照。
- 唤醒型事件提交前先持锁并增加未确认数，提交失败回滚。正确认数逐项扣减，超额确认饱和到零，无效确认记入统计。最后一次成功提交后满 1 秒仍有未确认事件即释放。停用采样后仍需处理确认与超时。

协议依据见 [Android 16 ISensors.aidl](https://android.googlesource.com/platform/hardware/interfaces/+/refs/heads/android16-release/sensors/aidl/android/hardware/sensors/ISensors.aidl)、[V3 Event.aidl](https://android.googlesource.com/platform/hardware/interfaces/+/refs/heads/android16-release/sensors/aidl/aidl_api/android.hardware.sensors/3/android/hardware/sensors/Event.aidl)、[批处理规范](https://source.android.com/docs/core/interaction/sensors/batching) 和 [libfmq 描述符](https://android.googlesource.com/platform/system/libfmq/+/refs/heads/android16-release/base/fmq/MQDescriptorBase.h)。
