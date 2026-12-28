# Android 16 `IHealth` AIDL 纯 C 协议核心与实机排查清单

> 模块路径：`ReDroidSurface/health/`（[health.h](health.h) · [health.c](health.c)）  
> 配套离线测试：[tests/runtime/test_health.c](../../tests/runtime/test_health.c) · [tests/runtime/check.py](../../tests/runtime/check.py)

---

## 一、模块职责与设计边界

本目录提供与 Binder/Bionic 解耦的纯 C11 Android 16 `IHealth` 状态校验、周期单调性检查、回调通知与 M0 JSONL v1 字段映射核心，用于替代 [ReDroid.ps1](../../ReDroid.ps1) 中通过 `dumpsys battery set` 强行冻结电池状态（导致 `UPDATES STOPPED`）的权宜做法。

- **严格位掩码感知（`health_sample.present`）**：调用 `health_read` 读取未声明存在的字段时，明确返回 `HEALTH_EX_UNSUPPORTED_OPERATION (-7)`，严禁将缺失数据填零或伪造成正常数值。
- **单位与物理约束（`health_validate` / `health_check_period`）**：
  - `capacity`（%）、`charge_counter_uah`（µAh）、`current_now_ua`（µA，正负号与充放电状态一致）、`voltage_mv`（mV）、`temperature_deci_c`（0.1℃）、`status`、`health`（允许 `BATTERY_HEALTH_UNKNOWN = 1`）、`charger_online`、`timestamp_ns`（单调时钟）。
  - 周期校验拒绝时间戳倒退/停滞样本，并在连续充放电区间检出反向电量/容量漂移。
- **M0 字段映射（`health_m0`）**：直接输出 M0 冻结的 8 个电池指标（`battery.level_pct`、`battery.health`、`battery.status`、`battery.charge_counter_uah`、`battery.current_ua`、`battery.voltage_mv`、`battery.temp_decic`、`battery.updates_stopped`），缺失项带非空 `reason` 与 `null` 值。
- **回调生命周期（`health_register` / `health_unregister` / `health_publish` / `health_update`）**：支持回调内安全反注册与失效客户端（返回 `false`）自动摘除。

---

## 二、离线编译与单测

在项目根目录执行（Windows 自动调用 WSL Ubuntu `gcc`，Ubuntu 下直接调用本地 `gcc`，开启 `-std=gnu11 -Wall -Wextra -Werror`）：

```powershell
python -B tests/runtime/check.py
```

---

## 三、M5 实机排查 `android.hardware.health-service.example` 清单

在决定是否启用自建虚拟 `IHealth` HAL 之前，按以下顺序**只读排查** `nmdphone` 内置的 `/vendor/bin/hw/android.hardware.health-service.example`（已存在对应 VINTF manifest `android.hardware.health-service.example.xml`）：

1. **确认服务注册与存活**：
   - `adb -s 127.0.0.1:<port> shell service list | grep -i health`
   - `adb -s 127.0.0.1:<port> shell ps -A | grep -i health`
2. **核查原始数据源（剥离 `dumpsys battery set` 冻结干扰）**：
   - 检查容器内 `/sys/class/power_supply/` 暴露的节点（如宿主机笔记本 ACPI `AC1` / `BAT1` 或空目录）及具体属性文件（`capacity`、`status`、`health`、`voltage_now`、`temp`、`charge_now`、`current_now`）。
   - 临时只读对比 `dumpsys battery` 与 `dumpsys batteryproperties`（如存在），确认 `health=1`、`charge_counter=0` 是来自 HAL 原始节点缺失，还是仅因 `ReDroid.ps1:139` 执行了不完整的 `dumpsys battery set`。
3. **退出 `dumpsys battery set` 的验收条件**：
   - 仅当 Health HAL 路径能向 `BatteryService` 持续推送一致且合法的状态（`UPDATES STOPPED` 消失，`health`、`voltage`、`temperature`、`status`、`level` 与 `/sys/class/power_supply` 不互相冲突）时，才在 M5 移除 `ReDroid.ps1` 中的静态 `dumpsys battery set`；
   - 若宿主机 WSL2 节点缺失关键字段或暴露宿主机 PC 电源节点，则基于本目录的 `health.c` 封装独立 AIDL `IHealth` 虚拟 HAL 替换 `health-service.example`，维持单一真源数据流：`电源数据源 → Health AIDL → BatteryService → BatteryManager`。
