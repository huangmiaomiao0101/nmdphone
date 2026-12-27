# 发布前的隐私检查

普通使用、部署和离线测试无需配置发布身份。以下步骤供这个仓库的发布者使用。审计只读本地文件和 Git 对象，不访问远端。需要 Python 3.10 或更高版本和 Git。钩子使用 Git for Windows 自带的 sh，文件须保持 LF 换行。

## 每个发布用克隆配置一次

1. 在仓库外的 `$env:LOCALAPPDATA\nmdphone\private-markers.txt` 中填写本机需要拦截的姓名、账户、设备标识、私有目录片段等。用 UTF-8，每行一个。也可用进程环境变量 `NMD_PRIVATE_MARKERS`，用竖线或换行分隔。两处取并集，忽略空项和首尾空白，按 Unicode 规范化后做不区分大小写的子串匹配。不要把清单或真实敏感值写进仓库、命令历史或测试样例。
2. 用 `git var GIT_AUTHOR_IDENT` 和 `git var GIT_COMMITTER_IDENT` 在本地确认作者及提交者。该仓库只接受发布身份 `nmdphone <nmdphone@users.noreply.github.com>`，附注标签的创建者也适用。仅有权使用这个身份的维护者可以发布。
3. 检查现有 `git config --get core.hooksPath`，避免覆盖其他钩子配置。在仓库根目录用 PowerShell 选定 Python 并启用钩子。Git 克隆不会自动启用这些钩子。

```powershell
git config --local nmdphone.python (Get-Command python -CommandType Application | Select-Object -First 1 -ExpandProperty Source)
git config --local core.hooksPath .githooks
git hook run pre-commit
```

没有指定 `nmdphone.python` 时钩子用 PATH 中的 `python`。检查输出中的 `private_markers` 是否符合本机清单，确认 `hits=0` 并核对退出码。缺少标记时所有发布检查都会拒绝放行，通用规则仍可用于只读检查。

## 每次发布

| 在根目录运行 | 检查范围 |
|---|---|
| `python -B tools/audit.py` | 工作区内已跟踪及未忽略的未跟踪文件 |
| `python -B tools/audit.py --head` | 工作区，以及 HEAD 自身的提交信息、身份和文件快照 |
| `python -B tools/audit.py --index` | 完整暂存快照和拟提交身份，等同于 pre-commit |
| `python -B tools/audit.py --push HEAD` | 从 HEAD 追溯全部父提交，可再传其他待推送的本地分支或标签 |
| `python -B -m unittest discover -s tests/release -v` | 临时仓库中的离线回归测试，含 Git 钩子演练，要求 Git 支持 `git hook run --to-stdin` |

工作区模式和 `--head` 输出 `non-release`。本地未跟踪的 `build/`、`config.local.ps1` 等由 Git 忽略。强制暂存、已跟踪或曾提交过的私有及构建路径仍会被检查。提交前同时用 `git diff --cached` 人工检查改动。

pre-commit 读取暂存区，磁盘上的同名文件可能已经变化。最终提交说明在生成提交后检查。pre-push 将 Git 给出的所有更新行传给 `--pre-push`，同时检查本地和目标引用名，删除引用不引入对象。新建分支、强推和普通更新都遍历每个拟发布目标的全部可达历史，包含合并父提交、附注标签、提交头和说明、每个目录及文件名和文件内容。后续删除、重命名或本地替代引用都无法消除旧对象的命中。浅克隆缺失历史时请先在本机备齐完整历史。

## 遇到拦截

- 退出码 0 表示当前范围检查通过，1 表示命中规则，2 表示检查未完成或缺少必要配置。非零时停止发布。定位时参考对象 ID、行号和类别。敏感路径会隐藏，不输出命中的原文。
- 检查只接受小于 1 MiB 的 UTF-8 普通文本文件。二进制、链接、子模块、冲突条目、缺失或异常对象均会阻止发布。只在本机保存截图、日志、账户数据、构建产物和密钥。
- 暂存区命中时移出私有文件或修正后重新暂存。历史命中时先在本地逐条核查受影响的提交，修正所有尚未发布的相关历史后再运行完整检查。已经公开的敏感内容须另行处理泄露风险。
- 本地钩子可以被跳过，规则也可能漏掉未列入清单或经过编码的内容。发布前人工复核完整变更、身份及目标引用。
