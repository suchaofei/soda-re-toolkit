# 汽水音乐 - 静态补丁守护（PowerShell 版，登录自启，零外部依赖）
# 由「启动文件夹」里的 SodaPatchGuard.vbs 以隐藏窗口方式拉起。
# 职责：轮询 main.node / main.asar 的 SHA256，发现被更新覆盖即用 golden 副本恢复。
# 与 patch_guard.py 共用同一份 .guard/state.json 与 .guard/*.golden。
# -Once: 只跑一轮就退出（用于安装后自检 / 手动验证），默认常驻轮询。

param([switch]$Once)

$ErrorActionPreference = 'SilentlyContinue'
$Here     = $PSScriptRoot
$GuardDir = Join-Path $Here '.guard'
$State    = Join-Path $GuardDir 'state.json'
$Log      = Join-Path $Here 'guard_ps1.log'
$Interval = 20
$AppRoot  = 'D:\Users\Administrator\AppData\Local\Programs\Soda Music'

function Write-Log($msg) {
    $line = ('{0}  {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg)
    Add-Content -Path $Log -Value $line -Encoding UTF8
}

function Get-Sha256($path) {
    return (Get-FileHash -Path $path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Find-Resources {
    if (-not (Test-Path $AppRoot)) { return $null }
    $best = $null; $bestKey = $null
    foreach ($d in Get-ChildItem -Path $AppRoot -Directory) {
        $segs = $d.Name.Split('.')
        $nums = @()
        $ok = $true
        foreach ($s in $segs) {
            if ($s -match '^\d+$') { $nums += [int]$s } else { $ok = $false; break }
        }
        if ($ok -and $nums.Count -gt 0 -and (Test-Path (Join-Path $d.FullName 'resources'))) {
            # 构造可比较的定长键
            $key = ($nums | ForEach-Object { $_.ToString('D6') }) -join '.'
            if ($null -eq $bestKey -or $key -gt $bestKey) { $bestKey = $key; $best = $d.FullName }
        }
    }
    if ($best) { return (Join-Path $best 'resources') }
    return $null
}

function Test-Writable($path) {
    try {
        $fs = [System.IO.File]::Open($path, 'Open', 'ReadWrite', 'None')
        $fs.Close()
        return $true
    } catch { return $false }
}

Write-Log 'guard.ps1 daemon start'

if (-not (Test-Path $State)) {
    Write-Log 'no state.json, nothing to guard (run: python patch_guard.py snapshot)'
} else {
    $st = Get-Content -Path $State -Raw -Encoding UTF8 | ConvertFrom-Json
    $expected = @{
        node = @{ sha = $st.node.sha256; golden = $st.node.golden }
        asar = @{ sha = $st.asar.sha256; golden = $st.asar.golden }
    }

    while ($true) {
        try {
            $res = Find-Resources
            if ($res) {
                $targets = @{
                    node = (Join-Path $res 'app.asar.unpacked\main.node')
                    asar = (Join-Path $res 'main.asar')
                }
                foreach ($key in @('node','asar')) {
                    $p = $targets[$key]
                    $e = $expected[$key]
                    if (-not (Test-Path $p) -or -not $e.sha) { continue }
                    $cur = Get-Sha256 $p
                    if ($cur -eq $e.sha) { continue }
                    Write-Log ("DRIFT {0}: {1} -> {2}" -f $key, $e.sha.Substring(0,12), $cur.Substring(0,12))
                    $g = Join-Path $GuardDir ("{0}.golden" -f $key)
                    if ((Test-Path $g) -and (Test-Writable $p)) {
                        try {
                            Copy-Item -Path $g -Destination $p -Force
                            $after = Get-Sha256 $p
                            if ($after -eq $e.sha) {
                                Write-Log ("RESTORE {0} <- golden OK" -f $key)
                            } else {
                                Write-Log ("RESTORE {0} golden mismatch, needs patcher (run patch_guard.py ensure)" -f $key)
                            }
                        } catch {
                            Write-Log ("RESTORE {0} copy failed: {1}" -f $key, $_.Exception.Message)
                        }
                    } else {
                        Write-Log ("RESTORE {0} PENDING: golden missing or target busy" -f $key)
                    }
                }
            }
            Set-Content -Path (Join-Path $GuardDir 'heartbeat.txt') -Value (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') -Encoding UTF8
        } catch {
            Write-Log ("loop error: {0}" -f $_.Exception.Message)
        }
        if ($Once) { Write-Log 'guard.ps1 -Once finished'; break }
        Start-Sleep -Seconds $Interval
    }
}
