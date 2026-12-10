# 酒鬼女神的酒诡 · 文字游玩 MCP

用 ChatGPT 桌面端的本机 Work 会话玩 Windows Steam 实机。MCP 直接读取游戏内存，并通过游戏自己的键鼠操作推进局面。游玩时用文字读取对话、选项、酒组、已揭晓的杯面、醉酒度、酒诡、结算和探索提示。

## 在 Work 中游玩

本机安装的插件名为 **酒鬼女神的酒诡**，MCP 服务名为 `pukey-goddess`。在桌面端新开 Work 聊天，执行位置选择本机，选择或提及该插件，然后发送这段话。

> 用「酒鬼女神的酒诡」插件继续当前存档。先读 game_state，只用 MCP 返回的文字局面和操作游玩。酒组和酒诡按文字说明决定，选杯使用杯号。每次操作后根据新局面行动。

如果新会话中还没有该插件，重启桌面端后再打开。游戏未运行时可以调用 `game_start`。键盘操作可以发给后台游戏窗口。探索转动视角和使用过场跳过按钮时，插件会尝试让游戏窗口取得焦点。

## 工具

| 工具 | 用途 |
| --- | --- |
| `game_health` | 检查进程、内存读取权限及版本匹配。 |
| `game_state` | 返回阶段、实况、对话、焦点、选项及当前可用的操作。 |
| `game_act` | 使用最近一次的 `state_id` 执行操作，并返回新状态。 |
| `game_start` | 通过 Steam 启动游戏，或读取已经运行的游戏。 |

- 对话用 `confirm`。有 `menu.options` 或 `cups` 时，用 `choose` 加 `target` 选择对应编号。明示方向时可附上 `direction`。也可先用方向键移动焦点，再用 `confirm`。
- 选酒时 `drinks` 列出这一组酒的度数。洗牌后重新以 `cups` 和 `revealed` 为准。已揭晓的杯子用 `alcohol` 显示应用杯子倍率后的度数。与酒本身的度数不同时，也会显示 `base_alcohol`。
- 探索时 `move` 用 `direction` 与毫秒数 `duration_ms`。用 `look` 的 `dx` 和 `dy` 微调视角，正数分别向右、向下。出现 `search.interaction` 文字时可 `interact`。
- `transition` 表示游戏处在动画或切换中，等画面变化后重新读取。遇到 `stale_state` 或 `confirm_not_observed` 时，先读新局面，再决定下一步。
- `skill_target` 表示正在选择酒诡目标，用方向键移动焦点，再用 `confirm` 确认。普通饮用用 `select_cup` 的杯号。
- `coin_flip` 阶段用 `choose` 选择「抛硬币」。如果回报 `coin_flip_not_observed`，先重新读取局面。窗口布局未校准时，可用游戏画面中央的硬币。
- `comic` 阶段用 `confirm` 读下一句台词。若菜单列出「跳过」，可按它的编号打开游戏自己的跳过确认。在未校准的窗口比例下，请使用游戏画面上的按钮。
- 游玩时采用主播式解说。读到新台词时先表达反应，每次游戏操作前先在聊天里说明行动和简短理由，再调用 `game_act`。每次操作后查看新状态，不能将多个游戏决策合并执行。

## 安装到另一台电脑

需要 Windows、Steam 游戏本体和可从命令行启动的 64 位 Python 3.11 或更高版本。解压时保留 `.agents` 和 `pukey_mcp`。在解压目录执行以下命令。

```powershell
codex plugin marketplace add (Get-Location).Path
codex plugin add pukey-goddess@pukey-local
```

MCP 根据 Steam 库定位游戏。也可从游戏根目录直接检查。

```powershell
python -B .\pukey_mcp\pukey_mcp.py --check
python -B .\pukey_mcp\pukey_mcp.py --state
```

自动定位不到时，直接启动服务器可用 `--game-dir` 指定 Steam 游戏根目录。旧版按偏移读数的 `--profile` 仍可用于诊断。

## 支持的游戏版本

已校准 Steam 版 1.0.0，Shipping EXE 的 SHA-256 为 `498b3bd52c0a5b8131d474858ada084de1a419ed41862414fde3948dd8784297`。Steam 更新后若出现 `build_mismatch`，需要重新校准。
