param(
    [Parameter(Mandatory)][ValidateSet("Start","Stop","Restart")][string]$Action,
    [Parameter(Mandatory)][ValidateRange(1,65535)][int]$Port
)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$HealthUri = "http://127.0.0.1:$Port/healthz"
$Expected = $env:AUTODEV_DESKTOP_RUNNER_ID
$TaskName = "AutoDevLocalRunner"
$EnvFile = Join-Path $PSScriptRoot ".env.runner"

function Get-DesktopRunnerHealth {
    try {
        $State = Invoke-RestMethod -Uri $HealthUri -TimeoutSec 2 -MaximumRedirection 0 -UseBasicParsing
    } catch { return $null }
    if ($State.status -ne "ok" -or !$State.pid -or $State.runner_id -cne $Expected) {
        throw "端口 $Port 上的执行器与当前配置不一致，请核对执行器 ID 和端口。"
    }
    return $State
}

function Assert-DesktopRunnerIdle($State) {
    if (!$State -or $State.state -ne "idle" -or $null -eq $State.active_count -or
        [int]$State.active_count -ne 0 -or @($State.current_request_ids | Where-Object { $_ }).Count -gt 0) {
        throw "执行器忙碌或状态无法确认，已取消操作。请等待任务结束后重试。"
    }
}

function Invoke-DesktopRunnerControl {
    if (!$Expected -or !(Test-Path -LiteralPath $EnvFile -PathType Leaf)) {
        throw "未读取到本机执行器配置。"
    }
    $State = Get-DesktopRunnerHealth
    if ($Action -eq "Start" -and $State) { return "执行器已在线。" }

    $Python = @(".venv-runner\Scripts\python.exe", ".venv\Scripts\python.exe") |
        ForEach-Object { Join-Path $ProjectRoot $_ } |
        Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
    if ($Action -ne "Stop" -and !$Python) {
        throw "缺少执行器 Python 环境，请先运行 local-runner\install.ps1。"
    }
    $Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    $Entry = Join-Path $PSScriptRoot "task-entry.ps1"
    $UseTask = $Task -and $Task.State -ne "Disabled" -and
        $Task.Actions.Count -eq 1 -and $Task.Actions[0].Arguments -match [regex]::Escape($Entry)

    if ($Action -ne "Start") {
        Assert-DesktopRunnerIdle $State
        $RunnerPid = [int]$State.pid
        $Process = Get-CimInstance Win32_Process -Filter "ProcessId=$RunnerPid"
        $Listener = Get-NetTCPConnection -LocalAddress "127.0.0.1" -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        if (!$Listener -or $Listener.OwningProcess -ne $RunnerPid -or
            $Process.CommandLine -notmatch '(?i)(^|\s)-m\s+app\.local_runner_main(?:\s|$)') {
            throw "无法确认本机进程和监听端口归属，已取消操作。"
        }
        $Verified = Get-DesktopRunnerHealth
        Assert-DesktopRunnerIdle $Verified
        if ($Verified.pid -ne $RunnerPid) { throw "执行器已经切换，请刷新状态后重试。" }
        if ($UseTask -and $Task.State -eq "Running") { Stop-ScheduledTask -TaskName $TaskName }
        if (Get-Process -Id $RunnerPid -ErrorAction SilentlyContinue) {
            Stop-Process -Id $RunnerPid -ErrorAction Stop
            Wait-Process -Id $RunnerPid -Timeout 10 -ErrorAction SilentlyContinue
        }
        if (Get-DesktopRunnerHealth) { throw "执行器仍在线，请检查计划任务和执行器日志。" }
        if ($Action -eq "Stop") { return "执行器已停止。" }
    }
    if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
        throw "本机端口 $Port 已被占用，未启动新的进程。"
    }
    if ($UseTask) {
        Start-ScheduledTask -TaskName $TaskName
    } else {
        $env:AUTODEV_ENV_FILE = $EnvFile
        $Child = Start-Process -FilePath $Python -ArgumentList "-m","app.local_runner_main" -WorkingDirectory $ProjectRoot -WindowStyle Hidden -PassThru
    }
    $Deadline = (Get-Date).AddSeconds(45)
    do {
        Start-Sleep -Milliseconds 500
        $Health = Get-DesktopRunnerHealth
        if ($Health) { return "执行器已就绪 · PID $($Health.pid)" }
        if ($Child -and $Child.HasExited) { throw "执行器启动后退出，请检查配置与执行器日志。" }
    } while ((Get-Date) -lt $Deadline)
    throw "等待执行器启动超时，请检查执行器日志。"
}

$Lock = [Threading.Mutex]::new($false, "Local\AutoDevDesktop-$Port")
$Acquired = $false
try {
    try { $Acquired = $Lock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $Acquired = $true }
    if (!$Acquired) { throw "另一窗口正在操作执行器，请稍后重试。" }
    Invoke-DesktopRunnerControl
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
} finally {
    if ($Acquired) { $Lock.ReleaseMutex() }
    $Lock.Dispose()
}
