# 读页与排错

六个预设代号为小黑盒 heybox、小红书 xhs、拼多多 pdd、京东 jd、淘宝 taobao 和抖音 douyin。只需安装想使用的应用。Open 会停止其余已安装的受管应用。互斥锁保护单次调用，多步操作仍应由一个任务独占。

## 从首页进入搜索

以下示例仅填写公开搜索词。页面可能因版本而异。先确认控件唯一匹配，输入后回读再决定是否继续。遇到登录、隐私提示或人机验证时由设备所有人手动处理。

```powershell
try {
    .\MaoNodes.ps1 -App heybox -Launch -Steps @(
        @{op='find'; id='iv_home_search'; waitMs=3000},
        @{op='click'; id='iv_home_search'},
        @{op='find'; id='et_search_edit'; waitMs=3000},
        @{op='fill'; id='et_search_edit'; value='示例'},
        @{op='list'; limit=20}
    )
} finally {
    .\ReDroid-Close.ps1
}
```

MaoNodes 支持 list、find、click、fill 和 scroll。accepted 仅表示动作被接收。ReDroid-Read 对当前已显示页面做只读筛选，支持 heybox、pdd、xhs、douyin。例如在已打开的公开页面运行 `.\ReDroid-Read.ps1 xhs -Mode Content -Top 3`。控件树可能包含个人信息，请勿将原始输出发布到公共仓库。

## 排错

- ADB 离线时先看 `.\ReDroid.ps1 Preflight`、`.\ReDroid.ps1 Status` 和 Ubuntu 内的 docker logs，再核对端口、设备标记和内核支持。设备离线时不要对其他设备重复输入。
- 登录页黑屏时运行 CheckDisplay。受保护画面须由用户在受支持的界面处理。客户端重连逻辑按 scrcpy 5.1 的参数识别，其他版本需要手动检查残留窗口。
- 清场核对 [Apps.psd1](../Apps.psd1) 中已安装的受管应用进程和核心服务。核心服务重启时先排查图形服务与 Binder，再切换应用。不要用清数据解决系统服务异常。
- Diagnose 默认只汇总本地日志。加 `-Network` 会对代码列出的外部站点做 DNS、TCP、TLS 连通性测试，不提交表单。
- 原生 Wi-Fi 诊断与门禁检查见 [可选的原生 Wi-Fi](wifi.md)（入口 `ReDroid-Wifi.py`）。

## 只读审计（`ReDroid-Audit.py` · M0 JSONL v1）

`ReDroid-Audit.py` 仅依赖 Python 标准库，以单份 UTF-8 JSONL 文件承载四张表（`env` / `cap` / `timeline` / `fault`，按 `table` 字段区分），用于只读基线采集、差分回归与离线 tracefs 解析。指定输出文件时只新建不覆盖；完整私有采样请保存在仓库外（参见 [发布前的隐私检查](release.md)）。

```powershell
python -B ReDroid-Audit.py collect --fixture baseline -o baseline.jsonl
python -B ReDroid-Audit.py collect --fixture current -o current.jsonl
python -B ReDroid-Audit.py validate current.jsonl
python -B ReDroid-Audit.py diff baseline.jsonl current.jsonl -o summary.md
python -B ReDroid-Audit.py parse-trace export --boot-id boot-1 -o trace.jsonl
python -B tests/audit/check.py
```
