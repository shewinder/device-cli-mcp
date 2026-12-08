# device-cli-mcp

通过 MCP stdio 或 Streamable HTTP 操作持久的 Telnet 和 SSH 终端会话。服务用 `telnetlib3` 或 `AsyncSSH` 连接设备，用 `pyte` 还原屏幕。登录、菜单和分页都由 agent 根据当前画面处理。设备输入只发往连接，屏幕只显示设备返回的数据。

## 在 Windows 上接入

准备 Python 3.11 或更新版本以及 `uv`。在项目目录下用 PowerShell 执行：

```powershell
uv sync --locked
```

在 MCP 客户端中添加一个 stdio 服务。请将下面的可执行文件路径替换为实际路径。

```json
{
  "mcpServers": {
    "device-cli-mcp": {
      "command": "C:\\work\\device-cli-mcp\\.venv\\Scripts\\device-cli-mcp.exe"
    }
  }
}
```

让客户端启动服务后，把设备的 IP 地址或主机名告诉 agent 即可。例如“连接 192.0.2.10 的 2323 端口”，对应的 `open` 参数如下。

```json
{"host": "192.0.2.10", "port": 2323, "protocol": "telnet"}
```

Telnet 只需 `host`，`protocol` 默认 `telnet`，端口默认 `23`。每次连接也可以指定 `encoding`（默认 `utf-8`）、`enter`（`CRLF`、`CR` 或 `LF`，Telnet 默认 `CRLF`，SSH 默认 `CR`）、`term`（默认 `vt100`）和屏幕尺寸 `cols`、`rows`（默认 80 × 24）。同一个服务进程可以持有多个独立会话。

SSH 连接使用 `open` 传入设备地址、用户名和密码，默认端口为 `22`。成功后使用返回的 `session_id` 调用 `interact`，设备菜单和分页状态会跨调用保留。

```json
{"host":"192.0.2.10","protocol":"ssh","username":"operator","password":"<设备密码>"}
```

支持普通密码认证及单次英文 Password/Passcode 提示的 keyboard-interactive 认证。MCP 服务使用运行账户的 `~/.ssh/known_hosts` 验证设备主机密钥，也可以用服务启动参数 `--ssh-known-hosts <文件路径>` 指定 OpenSSH 格式文件。默认 `strict` 模式要求预先登记密钥。认证成功后打开交互式 PTY；设备 CLI 自己的二次登录提示会出现在首屏。

临时设备较多时，在 MCP 服务的启动参数中加 `--ssh-host-key-policy accept-new`，例如 stdio 配置中添加 `"args": ["--ssh-host-key-policy", "accept-new"]`。服务首次连接时信任并保存设备提供的密钥，以后自动核对。非标准端口使用 `[主机]:端口` 记录。若同一地址和端口换了设备，先核对新设备密钥再更新对应记录。agent 每次仍只需传目标和凭据。

## Streamable HTTP

需要让远程 MCP 客户端访问时，启动 HTTP 服务：

```powershell
uv run --locked device-cli-mcp --transport streamable-http --host 0.0.0.0 --port 8000
```

MCP 端点是 `http://<服务地址>:8000/mcp`。服务默认监听 `127.0.0.1`，只有显式指定 `--host 0.0.0.0` 或具体网卡地址时才会接受其他机器的连接。HTTP 模式使用有状态的 MCP 会话，设备连接会在多次 HTTP 请求之间保持。每个 MCP 会话管理自己的设备连接，MCP 会话结束时释放这些连接。

HTTP 模式下，`session_id` 仍然是设备终端会话的标识，MCP 客户端还会维护自己的 HTTP 会话。不要把 HTTP 请求切换到另一个 MCP 客户端后继续使用原来的 `session_id`。当前实现适合单进程部署。

## 工具

设备会话默认空闲 **1800 秒（30 分钟）** 后自动断开并释放缓冲。从 `open` 或最近一次 `interact` 返回时开始计时，包括 `actions=[]` 的只读调用。正在执行的调用会暂停计时；设备主动发送的日志不会延长空闲时间。服务约每秒检查一次，过期的 `session_id` 需要重新 `open`。stdio 和 HTTP 均可通过启动参数 `--session-idle-timeout 600`（兼容旧名 `--telnet-idle-timeout`） 改为 10 分钟，设为 `0` 可关闭设备会话空闲回收。该参数独立于 `wait_ms` 和 MCP HTTP 会话的超时。

| 工具 | 参数 | 行为 |
| --- | --- | --- |
| `open` | `host`, `protocol="telnet"`, 可选 `port`, `wait_ms=1000`，可选终端参数见上文 | 建立连接，然后等首屏。即使设备还没输出，也返回会话 ID。 |
| `interact` | `session_id`, `actions`, `since`, `wait_ms=1000`, `quiet_ms=120` | 按顺序发送动作并读取结果。`actions=[]` 只观察。 |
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

`wait_ms` 是连接或写入完成后的观察上限（0–30,000 毫秒）。用 `interact` 提交以回车结束的单行命令时，如果只收到命令本身、它的前缀或换行，工具会继续等待。所有回显仍包含在 `new_output` 中。出现其他文本后，默认连续 120 毫秒没有新增输出就返回 `stop_reason="quiet"`。

`interact.quiet_ms` 可设为 0–30,000 毫秒。对于会先打印进度再停顿几秒的命令，可以传 `"quiet_ms": 0, "wait_ms": 5000`，收集整个 5 秒窗口的输出。到达上限返回 `"timeout"`，设备断开会提前返回 `"closed"`。如果命令还在运行，用 `actions=[]` 和上次的 `revision` 作为 `since` 续读，避免重复执行。远端断开后仍可读取末尾输出，再调用 `close` 释放会话。

## 本地验证

```powershell
uv run --locked python -m unittest discover -s tests -v
```

集成测试会启动本地模拟设备，并通过 MCP stdio 子进程执行登录、分页和断开操作。测试设备不需要额外配置。
