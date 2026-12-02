# TeXstudio MCP 桥接

[English](README.md) | **简体中文**

把正在运行的 **TeXstudio** 编辑器暴露给 MCP 客户端（OpenCode、Claude Desktop，
或任何支持 [Model Context Protocol](https://modelcontextprotocol.io/)
Streamable HTTP 传输的客户端）——**不打补丁、不重编译 TeXstudio**，
也**不改动你的 AI 服务商配置**。

工具在**编辑器进程内**执行，因此看到的是实时缓冲区：未保存的修改、当前选区、
光标位置。普通的文件工具只能看到磁盘上的内容。

## 工作原理

```
MCP 客户端（OpenCode、...）
     │  MCP Streamable HTTP  +  X-Bridge-Token
     ▼
 bridge.py  ───── job.json ─────▶  TeXstudio「MCP Bridge」宏
 守护进程                              后台脚本
 127.0.0.1:8766                       每 100 ms 轮询 job.json
     ◀──── res_<id>.json ────────  只用 readFile() / writeFile()
```

- **`bridge.py`** —— 一个小的 Python 守护进程，提供 MCP 端点，并通过状态目录
  （默认 `/tmp/txs_bridge`）里的 JSON 文件中转每一次工具调用，同一时刻只处理一个。
- **`texstudio_bridge.js`** —— 一个普通的 TeXstudio **脚本宏**，触发器为
  `?txs-start`，随 TeXstudio 启动自动运行并持续轮询。它只读写本地文件：
  不联网、不用 `curl`，也不会往 TeXstudio 的 Messages 面板里刷记录。

守护进程从不与 AI 服务商通信，因此 TeXstudio 自带的聊天功能（包括
OpenAI 兼容的自定义服务商）完全不受影响。代码里保留了两个旧版 HTTP 端点
（`/next`、`/result`），供更早的轮询宏使用；本仓库附带的宏只走文件协议。

## 工具列表

| 工具 | 参数 | 说明 |
|---|---|---|
| `get_filename` | — | 当前文件的绝对路径 |
| `get_text` | — | 当前缓冲区全文，**含未保存的修改** |
| `get_selection` | — | 当前选区（未选中时返回空字符串） |
| `get_cursor_position` | — | `{line, column, anchorLine, anchorColumn}`，从 0 开始 |
| `get_number_lines` | — | 总行数 |
| `get_line_text` | `line` | 某一行（0 基）的文本 |
| `get_line_length` | `line` | 某一行（0 基）的字符长度 |
| `set_cursor` | `line`, `column=0` | 移动光标 |
| `set_selection` | `start_line`, `end_line`, `start_column=0`, `end_column` | 选中一个范围；省略 `end_column` 则选到 `end_line` 行尾 |
| `replace_selected_text` | `text` | 替换选区；无选区时在光标处插入 |
| `insert_text` | `line`, `column`, `text` | 在指定位置插入，不影响当前选区 |
| `replace_range` | `start_line`, `end_line`, `text`, `start_column=0`, `end_column` | 替换一个范围，不依赖当前光标位置 |
| `get_project_files` | — | 当前项目的文件列表 |
| `save_current_document` | — | 触发 TeXstudio 的保存动作 |
| `compile_current_document` | — | 触发 TeXstudio 的编译动作（发出即忘） |

`find_text` / `find_regexp` 尚未实现：用 `get_text` 取全文，在客户端一侧搜索，
再用 `set_selection` 定位。

## 环境要求

- TeXstudio 4.x，脚本功能可用（默认开启）——已在 **4.9.10** 上验证
- Python **3.10+** —— 已在 3.14 上验证
- Linux 或 macOS（宏里的状态路径是 `/tmp/txs_bridge`）
- 任何支持 Streamable HTTP 传输的 MCP 客户端

## 安装

```bash
git clone https://github.com/pikakolendo02/texstudio-mcp.git
cd texstudio-mcp
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

| 文件 | 作用 |
|---|---|
| `bridge.py` | 守护进程（MCP 服务 + 任务中转） |
| `texstudio_bridge.js` | 需要粘贴进 TeXstudio 的宏 |
| `test_bridge.py` | 端到端测试（守护进程 + MCP 客户端 + 模拟宏） |
| `start.sh` | 幂等启动脚本（端口被占用时不会重复启动） |
| `opencode.json.example` | OpenCode 注册片段 |
| `requirements.txt` | Python 依赖 |

## 1. 启动守护进程

```bash
./start.sh
# 或者：.venv/bin/python bridge.py
```

它会打印 MCP 地址和 token。token **只生成一次**，持久化在
`~/.config/texstudio-bridge/token`（权限 0600），重启守护进程不会变。
请让守护进程保持运行。Linux 下如需开机自启，可用 systemd 用户单元
（路径按实际情况修改）：

```ini
[Unit]
Description=TeXstudio MCP bridge
After=graphical-session.target

[Service]
ExecStart=%h/texstudio-mcp/.venv/bin/python %h/texstudio-mcp/bridge.py
Restart=on-failure

[Install]
WantedBy=default.target
```

## 2. 安装 TeXstudio 宏

1. `Macros -> Edit Macros -> Add`
2. Name：`MCP Bridge`
3. Type：`Script`
4. Trigger：`?txs-start`
5. 把 [`texstudio_bridge.js`](texstudio_bridge.js) 整个粘贴进去
6. 确认宏是勾选/启用状态
7. 重启 TeXstudio（或在 Macros 菜单里手动运行一次）

首次运行时 TeXstudio 会询问读写/命令权限，读和写都选
**"Yes, allow all calls it will ever make"**。权限与脚本哈希绑定，
脚本一改就会重新询问。

宏每 100 ms 轮询一次 `job.json`（空闲 CPU 占用可忽略）。如果 TeXstudio
先于守护进程启动，它只是读不到任务文件，继续等即可。

## 3. 在 MCP 客户端里注册

**不要**粘贴 token。OpenCode 可以直接从持久化文件读取
（见 [`opencode.json.example`](opencode.json.example)）：

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "texstudio": {
      "type": "remote",
      "url": "http://127.0.0.1:8766/mcp",
      "headers": {
        "X-Bridge-Token": "{file:~/.config/texstudio-bridge/token}"
      },
      "enabled": true
    }
  }
}
```

`{file:...}` 在 OpenCode 加载配置时替换，所以新增或修改后需重启一次
OpenCode。之后重启守护进程都不用再改配置。

```bash
opencode mcp list
```

让助手调用 `get_filename` 或 `get_selection` 验证。其他 MCP 客户端同理：
指向 `http://127.0.0.1:8766/mcp`，带上请求头 `X-Bridge-Token: <token>`。

如需主动轮换 token：删除 `~/.config/texstudio-bridge/token`，重启守护进程，
再重启一次 OpenCode。如需固定 token，启动守护进程时设置
`TXS_BRIDGE_TOKEN=...`。

## 不装 TeXstudio 也能验证

```bash
.venv/bin/python test_bridge.py
```

它会在 8877 端口起一个守护进程，用真实的 MCP 客户端连接，并按文件协议模拟
TeXstudio 宏。预期输出以 `PASS` 结尾。

## 配置项

| 环境变量 | 默认值 | 含义 |
|---|---|---|
| `TXS_BRIDGE_PORT` | `8766` | 守护进程端口 |
| `TXS_BRIDGE_HOST` | `127.0.0.1` | 监听地址（保持本机） |
| `TXS_BRIDGE_STATE` | `/tmp/txs_bridge` | 任务/结果目录——须与宏里的 `STATE_DIR` 一致 |
| `TXS_BRIDGE_CONFIG_DIR` | `~/.config/texstudio-bridge` | 稳定 token 的持久化位置 |
| `TXS_BRIDGE_TOKEN` | 自动生成一次 | 固定一个显式 token，不使用持久化文件 |
| `TXS_BRIDGE_CALL_TIMEOUT` | `60` | 等待 TeXstudio 应答的秒数 |
| `TXS_BRIDGE_LONG_POLL` | `20` | 旧版 `/next` 端点的保持时长 |

## 故障排查

| 现象 | 原因 / 解决 |
|---|---|
| `401 unauthorized` | token 不匹配。token 是稳定的；确认守护进程和客户端读的是同一个文件。如果换过 token 文件，守护进程和 OpenCode 都要重启。 |
| `TeXstudio did not answer ...` | TeXstudio 没在运行、宏被禁用，或从未授予脚本权限。检查 `Macros -> Edit Macros`。 |
| `no editor is open` | 先聚焦/打开一个文档；桥接只作用于当前编辑器。 |
| `compile started` 但没反应 | TeXstudio 可能在询问主文件或要求先保存；`compile` 是发出即忘。 |
| 客户端连接卡住或报错 | HTTP 客户端把 `127.0.0.1` 也走了代理。让 localhost 绕过代理（如设置 `NO_PROXY=127.0.0.1,localhost`，或 httpx 用 `trust_env=False`）。 |
| `Address already in use` | 已有守护进程在跑——`start.sh` 会先检查端口再决定是否启动。 |
| 客户端里看不到 MCP 工具 | 改完配置要重启客户端；`{file:...}` 只在加载时解析一次。 |

## 限制与安全

- 桥接看到的是**当前缓冲区**，含未保存的修改。这正是它的意义；普通文件工具做不到。
- 看不到第二个 TeXstudio 实例，也看不到 `app.currentEditor()` 解析不到的文档
  （其他窗口抢到焦点时宏里有回退逻辑）。
- `compile_current_document` 不等待编译结束，也不返回日志。日志请用客户端自己的
  文件工具读 `.log`。
- 守护进程只绑定 `127.0.0.1`，除 `/health` 外所有路由都要求 `X-Bridge-Token`。
- 宏本身是特权脚本：可以读写文件、执行命令。只在信任本仓库的情况下安装。
  守护进程只会转发上面白名单里的工具。
- 宏随 TeXstudio 启动运行。要停止它：禁用宏并重启 TeXstudio
  （没有干净的注销 API）。

## 许可证

[MIT](LICENSE)
