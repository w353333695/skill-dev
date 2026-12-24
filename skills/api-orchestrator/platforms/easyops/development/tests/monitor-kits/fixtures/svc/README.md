# SVC 监控套件的回放样例与替身

`test_svc_monitor.py` 用这些文件把采集脚本 `development/monitor-kits/svc-monitoring/src/SVC监控.py` 跑一遍，不连接任何设备。

| 文件 | 用途 | 来源 |
|---|---|---|
| `lssystem.delim.csv` | `lssystem -delim ,` 的应答（键值对纵向格式） | IBM《SAN Volume Controller and Storwize V7000: Command-Line Interface User's Guide》6.4.0「Using the CLI」一章的示例输出，分隔符由 `:` 换成脚本用的 `,` |
| `lsmdiskgrp.delim.csv` | `lsmdiskgrp -delim ,` 的应答（表格式），一行 degraded、一行 online | 同一份手册 `lsmdiskgrp` 条目的示例输出 |
| `stub/paramiko.py` | 替身 paramiko：`exec_command` 按命令原文查 `SVC_REPLAY_FILE` 指定的 JSON，返回其中的 stdout / stderr / 退出码 | — |
| `stub/urllib2.py` | 替身 urllib2：设置了 `SVC_REPLAY_REST` 时按 URL 路径返回 JSON（REST 通道可用）；没设置时一律抛异常（REST 不可用，脚本回退 SSH） | — |
| `py3shim/StringIO.py` | 只在 Python 3 回放时放到 `PYTHONPATH`：脚本按 Python 2 的写法 `from StringIO import StringIO` | — |

没有抓包得到的真实设备应答：REST 样例由同一份表格式样例转成 JSON，在测试里现拼；「变体」样例（离线池、没有状态列
且名字带逗号的池、中文名的降级池）也是合成的，写在 `test_svc_monitor.py` 里。

真机采集出问题后，把任务页复制出来的命令原文应答按上面的格式存成样例，先复现再修。
