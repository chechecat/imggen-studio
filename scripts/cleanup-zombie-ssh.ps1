# 清理僵死的 SSH 客户端进程。
#
# 背景（2026-12-10）：本地 ssh 调用不带 keepalive，链路断掉（容器关机、隧道断）
# 时 ssh 会一直挂到很久也不退出，累积过 11 个 ssh + 13 个 powershell，
# 最久挂了 84 分钟。~/.ssh/config 的 ACL 只有 Read，无法从那里加 ServerAlive，
# 所以在本地做定期回收。
#
# 判定规则（保守）：
#   1. 只处理 ssh.exe
#   2. 运行时长超过 AgeMinutes（默认 20 分钟）
#   3. 且父进程是 powershell/pwsh（即由命令包装器启动的，不是用户手动交互的）
#   4. 且该 ssh 的 CPU 时间在两次采样间没有增长（真正在传数据的会增长）
# 满足全部 4 条才杀，避免误杀正在传输的长任务。
param(
    [int]$AgeMinutes = 20,
    [string]$ProcessName = "ssh",
    [switch]$DryRun,
    [string]$LogPath = "$env:LOCALAPPDATA\Temp\ssh-zombie-cleanup.log"
)

function Write-Log($msg) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
    # 日志超过 200KB 就轮转，避免无限增长
    if (Test-Path $LogPath) {
        if ((Get-Item $LogPath).Length -gt 200KB) {
            Move-Item $LogPath "$LogPath.1" -Force
        }
    }
    Add-Content -Path $LogPath -Value $line -ErrorAction SilentlyContinue
}

$now = Get-Date
$candidates = @()

$now = Get-Date
$candidates = @()

# 排除自身及祖先链：避免在测试/自调用时把自己杀掉
$selfIds = @()
try {
    $cur = $PID
    for ($i = 0; $i -lt 5 -and $cur; $i++) {
        $selfIds += $cur
        $ci = Get-CimInstance Win32_Process -Filter "ProcessId = $cur" -ErrorAction SilentlyContinue
        if (-not $ci) { break }
        $cur = $ci.ParentProcessId
    }
} catch { }

foreach ($p in (Get-Process -Name $ProcessName -ErrorAction SilentlyContinue)) {
    if ($selfIds -contains $p.Id) { continue }
    $age = ($now - $p.StartTime).TotalMinutes
    if ($age -lt $AgeMinutes) { continue }

    # 父进程必须是 shell 包装器（说明是脚本/命令调起的，不是用户手工会话）
    $parentName = ''
    try {
        $parent = Get-CimInstance Win32_Process -Filter "ProcessId = $($p.Id)" -ErrorAction Stop
        if ($parent) {
            $pp = Get-Process -Id $parent.ParentProcessId -ErrorAction SilentlyContinue
            if ($pp) { $parentName = $pp.ProcessName }
        }
    } catch { }

    if ($parentName -notmatch '^(powershell|pwsh)$') { continue }

    $candidates += [pscustomobject]@{
        Id         = $p.Id
        AgeMinutes = [math]::Round($age, 1)
        CpuStart   = $p.CPU
        Parent     = $parentName
    }
}

if ($candidates.Count -eq 0) {
    Write-Log "无候选（阈值 ${AgeMinutes} 分钟）"
    return
}

# 二次采样：CPU 时间还在增长说明在真干活，跳过
Start-Sleep -Seconds 3
$toKill = @()
foreach ($c in $candidates) {
    $p = Get-Process -Id $c.Id -ErrorAction SilentlyContinue
    if (-not $p) { continue }
    $delta = $p.CPU - $c.CpuStart
    if ($delta -gt 0.05) {
        Write-Log "跳过 pid=$($c.Id)（CPU 增长 $([math]::Round($delta,3))s，仍在工作）"
        continue
    }
    $toKill += $c
}

if ($toKill.Count -eq 0) {
    Write-Log "候选 $($candidates.Count) 个，但都在活动，未清理"
    return
}

foreach ($c in $toKill) {
    if ($DryRun) {
        Write-Log "[dry-run] 将清理 pid=$($c.Id) 已运行 $($c.AgeMinutes) 分钟"
    } else {
        try {
            Stop-Process -Id $c.Id -Force -ErrorAction Stop
            Write-Log "已清理 pid=$($c.Id) 已运行 $($c.AgeMinutes) 分钟"
        } catch {
            Write-Log "清理 pid=$($c.Id) 失败: $($_.Exception.Message)"
        }
    }
}
