# 清理卡死的本地进程（ssh 客户端 / 挂死的网络请求 shell）。
#
# 背景（2026-12-10）：
# 1. 本地 ssh 不带 keepalive，链路断掉（容器关机、隧道断）时 ssh 会一直挂着不退，
#    累积过 11 个 ssh + 13 个 powershell，最久 84 分钟。
#    ~/.ssh/config 的 ACL 只有 Read，无法从那里加 ServerAlive，所以本地兜底回收。
# 2. Windows PowerShell 5.1 的 Invoke-WebRequest 不加 -UseBasicParsing 会用到 IE
#    引擎，只要 IE 首次配置没完成就会无限挂起，且 -TimeoutSec 完全不起作用。
#    实测：不加时挂 84 分钟无任何输出；加了 1.47 秒返回 200。
#
# 判定规则（保守，全部满足才杀）：
#   1. 进程名在目标列表里
#   2. 运行时长超过 AgeMinutes
#   3. 父进程是 powershell/pwsh（由命令包装器启动，不是用户手工会话）
#   4. 两次采样间 CPU 时间几乎不增长（真在干活的会增长）
#   5. 对 powershell 额外要求：命令行里出现网络请求关键字，防止误杀 agent 自己的 shell
param(
    [int]$AgeMinutes = 20,
    [string[]]$ProcessName = @('ssh'),
    [switch]$DryRun,
    [string]$LogPath = "$env:LOCALAPPDATA\Temp\ssh-zombie-cleanup.log"
)

$NET_PATTERN = 'Invoke-WebRequest|Invoke-RestMethod|System\.Net\.Http|HttpClient|curl|wget'

# 用 powershell -File 调用时，`-ProcessName ssh,powershell` 会作为单个字符串传进来，
# 不会自动变成数组。不拆的话 Get-Process -Name "ssh,powershell" 什么都拿不到，
# 表现为永远「无候选」。
$ProcessName = @($ProcessName | ForEach-Object { $_ -split ',' } |
                Where-Object { $_.Trim() } | ForEach-Object { $_.Trim() })

function Write-Log($msg) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
    if (Test-Path $LogPath) {
        if ((Get-Item $LogPath).Length -gt 200KB) {
            Move-Item $LogPath "$LogPath.1" -Force
        }
    }
    Add-Content -Path $LogPath -Value $line -ErrorAction SilentlyContinue
}

$now = Get-Date
$candidates = @()

# 排除自身及祖先链，避免自调用时把自己杀掉
$selfIds = @()
try {
    $cur = $PID
    for ($i = 0; $i -lt 6 -and $cur) {
        $selfIds += $cur
        $ci = Get-CimInstance Win32_Process -Filter "ProcessId = $cur" -ErrorAction SilentlyContinue
        if (-not $ci) { break }
        $cur = $ci.ParentProcessId
    }
} catch { }

foreach ($name in $ProcessName) {
    foreach ($p in (Get-Process -Name $name -ErrorAction SilentlyContinue)) {
        if ($selfIds -contains $p.Id) { continue }

        $age = ($now - $p.StartTime).TotalMinutes
        if ($age -lt $AgeMinutes) { continue }

        $parentName = ''
        $cmdLine = ''
        try {
            $info = Get-CimInstance Win32_Process -Filter "ProcessId = $($p.Id)" -ErrorAction Stop
            if ($info) {
                $cmdLine = [string]$info.CommandLine
                $pp = Get-Process -Id $info.ParentProcessId -ErrorAction SilentlyContinue
                if ($pp) { $parentName = $pp.ProcessName }
            }
        } catch { }

        if ($parentName -notmatch '^(powershell|pwsh)$') { continue }

        if ($name -match '^(powershell|pwsh)$' -and $cmdLine -notmatch $NET_PATTERN) { continue }

        $candidates += [pscustomobject]@{
            Id         = $p.Id
            Name       = $name
            AgeMinutes = [math]::Round($age, 1)
            CpuStart   = $p.CPU
            Parent     = $parentName
        }
    }
}

if ($candidates.Count -eq 0) {
    Write-Log "无候选（阈值 ${AgeMinutes} 分钟，目标 $($ProcessName -join ',')）"
    return
}

# 二次采样：CPU 还在增长说明在真干活
Start-Sleep -Seconds 3
$toKill = @()
foreach ($c in $candidates) {
    $p = Get-Process -Id $c.Id -ErrorAction SilentlyContinue
    if (-not $p) { continue }
    $delta = $p.CPU - $c.CpuStart
    if ($delta -gt 0.05) {
        Write-Log "跳过 pid=$($c.Id) $($c.Name)（CPU 增长 $([math]::Round($delta,3))s，仍在工作）"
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
        Write-Log "[dry-run] 将清理 pid=$($c.Id) $($c.Name) 已运行 $($c.AgeMinutes) 分钟"
    } else {
        try {
            Stop-Process -Id $c.Id -Force -ErrorAction Stop
            Write-Log "已清理 pid=$($c.Id) $($c.Name) 已运行 $($c.AgeMinutes) 分钟"
        } catch {
            Write-Log "清理 pid=$($c.Id) 失败: $($_.Exception.Message)"
        }
    }
}
