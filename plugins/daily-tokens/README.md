# 每日 Token 用量

在本机打开一张离线看板，对比 Codex 每天、每个项目和各个模型的 Token 用量。支持 Windows、macOS 和 Linux 上的 Python 脚本，无需 API Key、第三方 Python 包或常驻服务。

![用虚构数据生成的看板预览](examples/preview.png)

## 使用

推荐使用 **Python 3.14 或更新版本**，可直接读取压缩日志。Python 3.10 至 3.13 只能统计未压缩的日志，跳过的文件会在看板提示。

**在 Codex 里使用**。先确保当前电脑可以通过 Git 读取此仓库，再运行下面的命令。

```sh
codex plugin marketplace add rain71010/sSkills
codex plugin add daily-tokens@sskills
```

如果已将仓库下载到本地，可以从仓库根目录运行 `codex plugin marketplace add .` 来登记本地来源，再执行上面的第二条命令。保留本地来源目录。开启新的对话，试试「我每个项目分别用了多少 Token？」。

**直接打开看板**。在 Windows 双击本文件夹的 `查看每日用量.cmd`，或进入 `plugins/daily-tokens` 后运行下面的命令。部分系统中命令名为 `python3`。

```sh
python -B skills/daily-tokens/scripts/usage.py --output daily-tokens.html --open
```

打开已有 HTML 可看上次快照。再次运行统计命令或双击启动文件即可更新数据。仅想体验界面时，可运行 `python -B examples/demo.py --output demo.html`。这个样例使用虚构数据，不读取你的日志。

## 查看和导出

- 点击日期范围选择今天、本周、本月、上月或任意起止日期，包含首尾两天。也可以选择 7 天、14 天、30 天或全部历史。
- 点击项目行，再切换到「模型用量」即可对比这个项目使用的模型。点击一天的柱形可更新表格中的当日用量。再次点击选中的行可取消筛选。
- 「排除缓存」从总量中扣除命中的输入。输入缓存命中率按命中 Token 数除以输入总量计算。
- 每日 CSV 遵循两个筛选框。分组 CSV 导出当前对比表中各项目或模型有用量的日期。两种导出都包含原始合计与排除缓存后的合计。
- 「匿名副本」将项目名称替换成编号，下载可独立打开的 HTML。副本保留所有历史日期、模型名称、用量和会话数量，导出范围不随界面筛选缩小。分享前请检查内容。

## 存储与定期清理

每次统计都会检查过期文件，关闭后不运行后台任务。Windows 使用 `%LOCALAPPDATA%\daily-tokens`，其余系统使用 `$XDG_CACHE_HOME/daily-tokens` 或 `~/.cache/daily-tokens`。

| 文件 | 保留规则 |
| --- | --- |
| 统计缓存 `rollouts.json` | 上限 8 MiB。优先复用近期日志，移除已消失日志的条目。文件超过 7 天后在下次运行时重建。 |
| 自动报告 `latest.html` | 只更新同一份。超过 7 天后在下次运行时回收。目录不可写时使用临时目录。 |
| 写入中断的临时文件 | 下次运行时回收超过 24 小时的插件临时文件。 |

不会删除 Codex 原始日志、手动保存的 HTML、下载的 CSV 或其他插件文件。双击启动文件会在本目录更新同一个 `daily-tokens.html`。需要手动清空统计缓存时，运行 `python -B skills/daily-tokens/scripts/usage.py --clean`。加 `--no-cache` 可以绕过缓存完成一次全量扫描。

## 数据来源与限制

- 读取 `CODEX_HOME`（默认 `~/.codex`）下 `sessions` 和 `archived_sessions` 中的 JSONL 和 Zstandard 压缩日志。可用 `--home` 指定其他 Codex 数据目录。
- 按本地日期汇总每次响应，包含有记录的自动审核和上下文压缩。模型名缺失时回退到当前轮次的模型设置。旧版日志使用累计快照的增量补充，跳过重复和继承记录。
- 只读查询本机 Codex 项目分配和项目根目录。子会话继承上级项目。没有分配信息时按最具体的工作区根目录或工作文件夹名归类。历史归属会随当前项目分配变化。
- 自动报告包含项目和模型的显示名。缓存仅保存文件指纹及按日期、模型统计的数字，不保存聊天、工作路径或线程 ID。脚本和看板不联网。通过 Codex 查询时，汇总结果会返回给当前对话。
- 统计只覆盖本机现存日志，无法据此推算账单或订阅剩余额度。日均包含无记录的日期。总量已包含缓存命中和推理输出。

## 开发验证

在插件目录下运行 `python -B -m unittest discover -s tests -v`。测试使用合成日志和临时数据库。命令行的 `--summary` 返回项目与模型历史汇总，`--json` 返回含逐日明细的完整结果。
