# Codex 问答先重连多次：禁用模型 WebSocket，直接使用 HTTP

验证环境：Codex Desktop `26.715.2305.0`、Codex CLI `0.145.0-alpha.18`、本机 HTTP 代理 `127.0.0.1:17891`。

## 适用现象与根因

提交问题后先显示多次重连，最后又能正常回答。日志中可看到：

```text
codex_core::client  falling back to HTTP
```

这说明模型请求先尝试 WebSocket，但代理或网络无法建立该连接，随后才降级到能正常工作的 HTTP。不要把 `stream_max_retries = 5` 改成 `0`；那只是减少重试，不能选择正确传输协议。

## 修复

### 1. 备份配置

```powershell
$config = Join-Path $HOME '.codex\config.toml'
$backup = "$config.backup-$(Get-Date -Format yyyyMMdd-HHmmss)"
Copy-Item -LiteralPath $config -Destination $backup
"备份：$backup"
```

如果文件不存在，先创建 `%USERPROFILE%\.codex\config.toml`。

### 2. 修改 `config.toml`

在文件最上方、任何 `[section]` 之前添加或修改：

```toml
model_provider = "openai_http"
```

然后添加以下 provider；如果已存在同名表，只修改现有表，不要重复定义：

```toml
[model_providers.openai_http]
name = "OpenAI ChatGPT HTTP"
base_url = "https://chatgpt.com/backend-api/codex"
wire_api = "responses"
requires_openai_auth = true
supports_websockets = false
```

关键项是 `supports_websockets = false`。`requires_openai_auth = true` 会继续使用 Codex 中已登录的 ChatGPT 账号，不需要填写 API Key。

### 3. 使用本机代理时

把端口替换成新电脑代理软件的实际端口，然后设置当前 Windows 用户环境变量：

```powershell
$proxy = 'http://127.0.0.1:17891'
[Environment]::SetEnvironmentVariable('HTTP_PROXY', $proxy, 'User')
[Environment]::SetEnvironmentVariable('HTTPS_PROXY', $proxy, 'User')
[Environment]::SetEnvironmentVariable('ALL_PROXY', $proxy, 'User')
[Environment]::SetEnvironmentVariable('NO_PROXY', '127.0.0.1,localhost', 'User')
```

若希望 Codex 启动的命令也继承代理，可在 `config.toml` 中保留：

```toml
[shell_environment_policy.set]
HTTP_PROXY = "http://127.0.0.1:17891"
HTTPS_PROXY = "http://127.0.0.1:17891"
ALL_PROXY = "http://127.0.0.1:17891"
NO_PROXY = "127.0.0.1,localhost"
```

注意：TOML 表名不能重复。如果配置里已有 `[shell_environment_policy.set]`，把四个键合并进去。

### 4. 重启

完全退出 Codex，包括系统托盘中的进程，再重新打开。运行中的 Codex 不会自动切换 provider。

## 验证

重新提一个简短问题，应该直接开始回答，不再先重连。命令行可做最小测试：

```powershell
$codex = Get-ChildItem "$env:LOCALAPPDATA\OpenAI\Codex\bin" -Filter codex.exe -Recurse -ErrorAction SilentlyContinue |
  Sort-Object LastWriteTime -Descending |
  Select-Object -First 1 -ExpandProperty FullName

if (-not $codex) {
  throw '未找到 codex.exe，请直接在桌面版 Codex 中测试。'
}

& $codex exec --ephemeral --skip-git-repo-check --sandbox read-only '只回复 HTTP_OK'
```

输出应显示：

```text
provider: openai_http
HTTP_OK
```

## 回滚

用备份恢复：

```powershell
Copy-Item -LiteralPath '备份文件的完整路径' -Destination (Join-Path $HOME '.codex\config.toml') -Force
```

或者删除顶层 `model_provider = "openai_http"` 和整个 `[model_providers.openai_http]` 表，然后重启 Codex。

## 仍看到 WebSocket 重连时

日志中的下面这类错误属于“设备远程控制”，不是模型问答协议：

```text
codex_app_server_transport::transport::remote_control::websocket
```

如果不用手机或其他设备远程接管 Codex，可在 Codex 设置里关闭 **Remote Control / 远程控制**。这不会影响上面的 HTTP 模型请求配置。
