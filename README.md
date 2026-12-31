# sSkills
一些小插件

| 插件 | 用途 |
| --- | --- |
| [Token 悬浮窗](plugins/token-meter/README.md) | 在对话中查本机 Codex 用量，在 Windows 桌面按会话、项目和模型看实时速度。 |

## 本地安装

下载或克隆本仓库，在仓库根目录运行以下命令。已添加过此本地来源时，只需安装目标插件。

```powershell
codex plugin marketplace add .
codex plugin add token-meter@sskills
```

在新对话中说「查看当前 Token 消耗速度」。桌面悬浮窗需要 Python 和 PySide6，详见[插件说明](plugins/token-meter/README.md)。
