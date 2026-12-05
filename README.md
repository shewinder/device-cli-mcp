# device-cli-mcp

通过 MCP stdio 操作持久的 Telnet 终端会话。服务直接用 `telnetlib3` 连接设备，用 `pyte` 还原屏幕。登录、菜单和分页都由 agent 根据当前画面处理。设备输入只发往连接，屏幕只显示设备返回的数据。

## 在 Windows 上接入

准备 Python 3.11 或更新版本以及 `uv`。在项目目录下用 PowerShell 执行：

```powershell
uv sync --locked
Copy-Item devices.example.toml devices.toml
```

编辑 `devices.toml`，把 `lab` 的 `host` 改为实际设备地址。`port` 默认是 `23`。`encoding` 和 `enter` 建议沿用已验证的 Python 脚本参数，例如 `gbk` 和 `CR`。`enter` 支持 `CRLF`、`CR`、`LF`。`cols`、`rows` 是本地屏幕尺寸，设备请求窗口大小时也会收到这两个值。

在 MCP 客户端中添加一个 stdio 服务。下面的配置假设项目位于 `C:\work\device-cli-mcp`，请将两个绝对路径替换为实际路径。

```json
{
  "mcpServers": {
    "device-cli-mcp": {
      "command": "C:\\work\\device-cli-mcp\\.venv\\Scripts\\device-cli-mcp.exe",
      "args": ["--config", "C:\\work\\device-cli-mcp\\devices.toml"]
    }
  }
}
```

让客户端启动这个服务，即可调用 `open` 连接设备 `lab`。同一个服务进程可以持有多个独立会话。

## 工具

| 工具 | 参数 | 行为 |
| --- | --- | --- |
| `open` | `device_id`, `wait_ms=1000` | 建立连接，然后等首屏。即使设备还没输出，也返回会话 ID。 |
| `interact` | `session_id`, `actions`, `since`, `wait_ms=1000` | 按顺序发送动作并读取结果。`actions=[]` 只观察。 |
| `close` | `session_id` | 断开连接并释放输出缓冲。 |

例如，设备提示输入用户名时调用 `interact`，其中 `session_id` 和 `since` 使用上一次观察返回的 `session_id` 和 `revision`。

```json
{
  "session_id": "<session_id>",
  "since": 10,
  "actions": [{"text": "operator"}, {"key": "Enter"}],
  "wait_ms": 1500
}
```

文本按原样发送。按键支持 `Enter`、`Space`、`Tab`、`Backspace`、`Escape`、`Up`、`Down`、`Left`、`Right` 和 `Ctrl+C`。在分页处只发 `[{"key":"Space"}]`。设备处理较慢时传 `[]` 继续等，无需重发上一条输入。

`screen` 是当前可见画面，`new_output` 保留 `since` 之后收到的文本（含控制字符），因此也可读取滚出屏幕的结果。省略 `since` 时从本次调用开始观察。缓冲上限为 65,536 个字符，旧数据按块淘汰。如果返回 `truncated=true`，说明所请求的部分输出已经被淘汰。

`wait_ms` 控制连接或写入完成后等待输出的时间，范围为 0 到 30,000 毫秒。有新输出后静默约 120 毫秒就返回 `stop_reason="quiet"`；等到上限时返回 `"timeout"`。两者都需要结合画面判断命令进度。远端断开时返回 `"closed"`，此时可以用空动作读取末尾输出，再调用 `close` 释放会话。

## 本地验证

```powershell
uv run --locked python -m unittest discover -s tests -v
```

集成测试会启动本地模拟设备，并通过 MCP stdio 子进程执行登录、分页和断开操作。测试设备不需要额外配置。
