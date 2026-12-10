# 酒鬼女神的酒诡 · 文字游玩 MCP

在 ChatGPT 桌面端的本机 Work 会话里，用文字游玩 Windows Steam 游戏《酒鬼女神的酒诡》。插件读取游戏进程中的局面，并通过游戏窗口发送键盘和鼠标输入。可以读对话、选酒、出牌和探索。

## 安装

需要 Windows、Steam 游戏本体、ChatGPT 桌面端和 Codex CLI，并确保命令行可运行 64 位 Python 3.11 或更新版本。

克隆本仓库，或从 [GitHub Releases](https://github.com/shirayuki1145141919801-max/pukey-goddess-mcp/releases/latest) 下载并解压源码 ZIP。在包含 `.agents` 和 `pukey_mcp` 的目录运行以下命令。

```powershell
codex plugin marketplace add (Get-Location).Path
codex plugin add pukey-goddess@pukey-local
```

在 ChatGPT 桌面端新开 Work 会话，执行位置选本机，提及 **酒鬼女神的酒诡** 插件并请它继续当前存档。游戏尚未启动时，可以让插件通过 Steam 启动。

插件已校准 Steam 游戏 1.0.0。查看[工具用法和兼容信息](pukey_mcp/README.md)。

## 本地验证

```powershell
python -B -m unittest discover -s pukey_mcp -p 'test_*.py'
python -B .\pukey_mcp\pukey_mcp.py --check
```

第二条命令需要游戏正在运行。

## 贡献者

- [shirayuki1145141919801-max](https://github.com/shirayuki1145141919801-max) 维护项目并发布 v1.0.4。
- [Codex](https://github.com/codex) 协助整理源码、验证插件并发布 v1.0.4。

## 许可证

插件源码采用 [MIT 许可证](LICENSE)。
