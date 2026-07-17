# Codex 打开后电脑和鼠标卡顿：禁用 GPU 加速

验证环境：Windows 11、Codex Desktop `26.715.2305.0`。其他版本的进程名或安装路径可能不同。

## 适用现象

- 一打开 Codex，鼠标移动和桌面动画就明显卡顿。
- CPU、内存和磁盘并未满载，显示器刷新率也正常。
- Codex 日志反复出现 `ResizeObserver`、`render-process-gone` 或 `unresponsive`。

这台电脑最终定位到 Codex 的 Electron/Chromium GPU 渲染路径异常。修复方法是不改应用数据，只用 `--disable-gpu` 启动 Codex。

## 一键创建低延迟快捷方式

1. 先正常打开一次 Codex。
2. 打开 PowerShell，执行：

```powershell
$exe = Get-Process ChatGPT -ErrorAction SilentlyContinue |
  Where-Object Path |
  Select-Object -First 1 -ExpandProperty Path

if (-not $exe) {
  throw '未找到 Codex 进程，请先打开 Codex 后重试。'
}

$link = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Codex 低延迟模式.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($link)
$shortcut.TargetPath = $exe
$shortcut.Arguments = '--disable-gpu'
$shortcut.WorkingDirectory = Split-Path $exe
$shortcut.IconLocation = "$exe,0"
$shortcut.Description = 'Codex without Chromium GPU acceleration'
$shortcut.Save()

$check = $shell.CreateShortcut($link)
if ($check.Arguments -ne '--disable-gpu') {
  throw '快捷方式创建失败。'
}

"已创建：$link"
```

3. 完全退出 Codex，包括托盘进程。
4. 双击桌面的“Codex 低延迟模式”启动。

## 固定到任务栏

Windows 11 通常禁止后台脚本直接修改任务栏。先把快捷方式注册到开始菜单：

```powershell
$source = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Codex 低延迟模式.lnk'
$target = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Codex Low Latency.lnk'
Copy-Item -LiteralPath $source -Destination $target -Force
```

然后按 `Win`，搜索 **Codex Low Latency**，右键选择 **固定到任务栏**。要固定这个低延迟快捷方式，不要固定普通 Codex。

## 验证

启动后在 PowerShell 执行：

```powershell
Get-CimInstance Win32_Process -Filter "Name='ChatGPT.exe'" |
  Where-Object { $_.CommandLine -match '--disable-gpu' } |
  Select-Object ProcessId, CommandLine
```

能看到包含 `--disable-gpu` 的进程即表示生效。再观察鼠标和窗口动画是否恢复顺滑。

## 回滚

完全退出 Codex，改用原来的 Codex 图标启动即可。需要删除快捷方式时执行：

```powershell
Remove-Item -LiteralPath (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Codex 低延迟模式.lnk') -ErrorAction SilentlyContinue
Remove-Item -LiteralPath (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Codex Low Latency.lnk') -ErrorAction SilentlyContinue
```

该方案不会修改 Codex 配置、聊天记录或应用安装文件。

## 若仍然卡顿

优先更新 Intel/AMD 核显驱动，并临时关闭 NVIDIA Overlay、动态壁纸等图形叠加程序。不要在未确认根因前清理 Codex 数据。
