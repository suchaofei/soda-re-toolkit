# 汽水音乐 免会员/全音质 一键部署（纯 PowerShell，零第三方依赖）
# 与 Python 版 patch_node/patch_asar/patch_guard 完全等价：
#   node 层 XOR 0xFF 解码后等长替换；asar 层按文件范围等长替换。
# 所有补丁按"唯一字符串命中"定位，不写死偏移 —— 换小版本也能打。
# 幂等：已打过（旧串消失/新串存在）自动跳过，可反复运行。
param(
    [switch]$Uninstall,
    [switch]$Quiet,
    [string]$ResPath = ''   # 仅测试用：覆盖 resources 目录，模拟别的机器
)

$ErrorActionPreference = 'Stop'
$Log = Join-Path $env:TEMP 'soda_deploy.log'

function Say($msg, $color = 'Gray') {
    $line = '[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $msg
    Add-Content -Path $Log -Value $line -Encoding UTF8
    if (-not $Quiet) { Write-Host $msg -ForegroundColor $color }
}

# ---------- SHA256 ----------
function Get-Sha256($path) {
    return (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
}
function Get-Sha256Bytes([byte[]]$bytes) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    return ([BitConverter]::ToString($sha.ComputeHash($bytes)) -replace '-', '').ToLowerInvariant()
}

# ---------- 定位安装目录 ----------
function Find-Resources {
    $roots = @()
    # 1) 常规位置
    foreach ($base in @(
        (Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Programs\Soda Music'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Soda Music'),
        "$env:ProgramFiles\Soda Music",
        "${env:ProgramFiles(x86)}\Soda Music"
    )) { if ($base -and (Test-Path -LiteralPath $base)) { $roots += $base } }

    # 2) 注册表：卸载信息里的 InstallLocation（最可靠，跨盘符管用）
    foreach ($hk in @(
        'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
        'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
        'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
    )) {
        try {
            Get-ItemProperty $hk -ErrorAction SilentlyContinue |
                Where-Object { $_.DisplayName -like '*汽水*' -or $_.DisplayName -like '*Soda*' } |
                ForEach-Object {
                    if ($_.InstallLocation -and (Test-Path -LiteralPath $_.InstallLocation)) {
                        $roots += $_.InstallLocation
                    }
                }
        } catch {}
    }

    # 3) 兜底：各盘符常见 AppData 路径
    foreach ($drv in (Get-PSDrive -PSProvider FileSystem -ErrorAction SilentlyContinue).Root) {
        foreach ($sub in @('Users\Administrator\AppData\Local\Programs\Soda Music',
                           'Program Files\Soda Music')) {
            $c = Join-Path $drv $sub
            if (Test-Path -LiteralPath $c) { $roots += $c }
        }
    }

    # 在候选根下找"数字版本目录\resources"，取版本最大者
    $found = @()
    foreach ($root in ($roots | Select-Object -Unique)) {
        $dirs = Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue
        foreach ($d in $dirs) {
            $segs = $d.Name.Split('.')
            $nums = @(); $ok = $true
            foreach ($s in $segs) { if ($s -match '^\d+$') { $nums += [int]$s } else { $ok = $false; break } }
            if (-not ($ok -and $nums.Count -gt 0)) { continue }
            $res = Join-Path $d.FullName 'resources'
            if (Test-Path -LiteralPath $res) {
                $key = ($nums | ForEach-Object { $_.ToString('D6') }) -join '.'
                $found += [pscustomobject]@{ Key = $key; Res = $res }
            }
        }
        # 有的安装器直接把 resources 放根下
        $resDirect = Join-Path $root 'resources'
        if (Test-Path -LiteralPath $resDirect) {
            $found += [pscustomobject]@{ Key = '000000'; Res = $resDirect }
        }
    }
    if ($found.Count -eq 0) { return $null }
    return ($found | Sort-Object Key -Descending | Select-Object -First 1).Res
}

# ---------- 通用：唯一/多处等长替换 ----------
# 返回 @{ Text=新文本; Count=替换次数 }
function Apply-Literal($text, $old, $new, [int]$maxCount = 1) {
    if ($old.Length -ne $new.Length) { throw "not equal-length: $($old.Length) vs $($new.Length) :: $old" }
    $cnt = 0
    while ($true) {
        $idx = $text.IndexOf($old, [StringComparison]::Ordinal)
        if ($idx -lt 0) { break }
        if ($maxCount -gt 0 -and $cnt -ge $maxCount) { break }
        $text = $text.Substring(0, $idx) + $new + $text.Substring($idx + $old.Length)
        $cnt++
    }
    return [pscustomobject]@{ Text = $text; Count = $cnt }
}

function Pad-New($old, $head, $tail = '') {
    $pad = $old.Length - $head.Length - $tail.Length
    if ($pad -lt 0) { throw "replacement longer than original: $head" }
    return $head + (' ' * $pad) + $tail
}

# ---------- 补丁表 ----------
# node（明文 JS，文件内是 XOR 0xFF 编码）
$NODE_PATCHES = @(
    @{ Id='P1';  Old='const isVip = membership?.is_membership ?? false;'; Head='const isVip = true'; Tail=';' },
    @{ Id='P2';  Old='const hasPlayEntitlement = isVip;';                   Head='const hasPlayEntitlement = true'; Tail=';' },
    @{ Id='P3';  Old='const isAdFree = (play_entitlements?.expire_at ?? 0) * 1e3 > Date.now();'; Head='const isAdFree = true'; Tail=';' },
    @{ Id='P4';  Old='return item.expire_time > now;';                       Head='return true'; Tail=';'; Max=2 },
    @{ Id='P7';  Old='DISABLE_MAGIC_NUMBER = 999999';                        Fixed='DISABLE_MAGIC_NUMBER = 0     ' },
    @{ Id='P12'; Old='launchCount >= 4';                                     Fixed='launchCount >= 9' },
    @{ Id='P13'; Old="async checkUpdate(manually) {`n          const startTime = performance.now();"; Head="async checkUpdate(manually) {`n          return false;"; Tail='' }
)

# asar（明文 bundle）
$ASAR_PATCHES = @(
    @{ Id='RV1'; Old='isAdFree:!1,isVip:!1,isFreeVip:!1,vipExpireAt:0,hasPlayEntitlement:!1,type:"free"'; Fixed='isAdFree:!0,isVip:!0,isFreeVip:!0,vipExpireAt:0,hasPlayEntitlement:!0,type:"free"' },
    @{ Id='RV2'; Old='function checkQualityBenefit(e,t){const r=getCurrentTime()/1e3,n=e.find(v=>v.key===t);return n?n.expire_time>r:!1}'; Head='function checkQualityBenefit(e,t){return!0'; Tail='}' },
    @{ Id='RV3'; Old='checkPlayableIsPreview(e){return this.service.commerceState.value.hasPlayEntitlement?!1:e.label_info?.only_vip_playable?this.service.queueState.value.queue?.playables.limitedFreeInfos[e.key]?.limited_free?!1:!this.service.commerceState.value.hasPlayEntitlement:!1}'; Head='checkPlayableIsPreview(e){return!1'; Tail='}' },
    @{ Id='RV4'; Old='theme:n.stage==="svip"?"svip":"regular"';                                                                 Head='theme:"regular"'; Tail='' },
    @{ Id='RV5'; Old='I.stage==="svip"';                                                                                        Head='!1'; Tail='' },
    @{ Id='RV6'; Old='x?.stage==="svip"&&showToast';                                                                            Head='!1&&showToast'; Tail='' },
    @{ Id='RV7'; Old='b=computed(()=>t.value.commerceInfo?.membership?.membership_type===MembershipTypeSVIP)';                  Head='b=computed(()=>!0)'; Tail='' },
    @{ Id='RV8'; Old='const n=toValue$1(e);if(n)return t.value.upsell?.upsell_map?.[n]';                                        Head='const n=toValue$1(e);if(n)return void 0'; Tail='' }
)

function Resolve-New($p) {
    if ($p.ContainsKey('Fixed')) { return $p.Fixed }
    return (Pad-New $p.Old $p.Head $(if ($p.ContainsKey('Tail')) { $p.Tail } else { '' }))
}

# ---------- node 补丁 ----------
function Patch-Node($path) {
    $raw = [System.IO.File]::ReadAllBytes($path)
    $enc = [System.Text.Encoding]::GetEncoding(28591)   # latin1：一字节一字符
    $xored = New-Object byte[] $raw.Length
    for ($i = 0; $i -lt $raw.Length; $i++) { $xored[$i] = [byte]($raw[$i] -bxor 0xFF) }
    $text = $enc.GetString($xored)

    $applied = @()
    foreach ($p in $NODE_PATCHES) {
        $new = Resolve-New $p
        $max = if ($p.ContainsKey('Max')) { [int]$p.Max } else { 1 }
        $r = Apply-Literal $text $p.Old $new $max
        $text = $r.Text
        if ($r.Count -gt 0) { $applied += ('{0}:{1}' -f $p.Id, $r.Count); Say ("  [node] {0} x{1}" -f $p.Id, $r.Count) 'Green' }
        else { Say ("  [node] {0} skip (already/already-patched)" -f $p.Id) 'DarkGray' }
    }

    if ($applied.Count -eq 0) { return @{ Changed=$false; Applied=$applied } }
    # 写回：文本 -> latin1 字节 -> XOR -> 原字节镜像
    $mid = $enc.GetBytes($text)
    $out = New-Object byte[] $raw.Length
    for ($i = 0; $i -lt $raw.Length; $i++) { $out[$i] = [byte]($mid[$i] -bxor 0xFF) }
    if ($out.Length -ne $raw.Length) { throw 'node length mismatch' }
    # 备份一次
    if (-not (Test-Path -LiteralPath ($path + '.orig'))) { Copy-Item -LiteralPath $path -Destination ($path + '.orig') -Force }
    [System.IO.File]::WriteAllBytes($path, $out)
    return @{ Changed=$true; Applied=$applied }
}

# ---------- asar 头解析 ----------
# asar 头布局（小端）：[0]=4(长度前缀大小) [4]=pickle_size [8]=json_size [12]=hash? [16..]=JSON(UTF-8)
# 数据区起点 = 16 + pickle_size。纯字节读取，不用 BinaryReader（其内部缓冲会与 Position 冲突）。
function Get-AsarLayout($asarPath) {
    $fs2 = [System.IO.File]::Open($asarPath, 'Open', 'Read', 'ReadWrite')
    try {
        $hb = New-Object byte[] 16
        $got = 0
        while ($got -lt 16) {
            $n = $fs2.Read($hb, $got, 16 - $got)
            if ($n -le 0) { break }
            $got += $n
        }
        if ($got -lt 16) { throw 'asar header too short' }
        $pickleSize2 = [BitConverter]::ToUInt32($hb, 4)
        $jsonSize2 = [BitConverter]::ToUInt32($hb, 8)
        $jb = New-Object byte[] ([int]$jsonSize2)
        $fs2.Position = 16
        $got = 0
        while ($got -lt $jsonSize2) {
            $n = $fs2.Read($jb, $got, [int]$jsonSize2 - $got)
            if ($n -le 0) { break }
            $got += $n
        }
        $jsonText = [System.Text.Encoding]::UTF8.GetString($jb)
        # 声明的 jsonSize 可能多含尾部 \x00 填充（紧邻数据区 PNG），ConvertFrom-Json 会撞上二进制。
        # 截到最后一个 '}' 为止即为完整 JSON。
        $lastBrace = $jsonText.LastIndexOf('}')
        if ($lastBrace -gt 0) { $jsonText = $jsonText.Substring(0, $lastBrace + 1) }
        $dataOff2 = 16 + [int64]$pickleSize2
        $total2 = $fs2.Length
        $hdrObj = $jsonText | ConvertFrom-Json
        return @{ Header = $hdrObj; DataOff = $dataOff2; Total = $total2 }
    } finally { $fs2.Dispose() }
}

function Walk-AsarFiles($node, $prefix = '') {
    $out = @()
    foreach ($prop in $node.files.PSObject.Properties) {
        $p = $prefix + '/' + $prop.Name
        $meta = $prop.Value
        if ($null -ne $meta.files) { $out += Walk-AsarFiles $meta $p }
        else { $out += [pscustomobject]@{ Path=$p; Offset=[int64]$meta.offset; Size=[int64]$meta.size } }
    }
    return $out
}

# ---------- asar 补丁 ----------
function Patch-Asar($path) {
    $layout = Get-AsarLayout $path
    $files = Walk-AsarFiles $layout.Header
    $jsFiles = $files | Where-Object { $_.Path -like '*.js' -and $_.Size -gt 1000 }

    $all = [System.IO.File]::ReadAllBytes($path)
    $enc = [System.Text.Encoding]::GetEncoding(28591)
    $text = $enc.GetString($all)

    $applied = @()
    foreach ($p in $ASAR_PATCHES) {
        $new = Resolve-New $p
        $max = if ($p.ContainsKey('Max')) { [int]$p.Max } else { 1 }
        # 只在该串实际所在的 .js 文件范围内替换
        $done = $false
        foreach ($f in $jsFiles) {
            $start = [int]($layout.DataOff + $f.Offset)
            $len = [int]$f.Size
            if ($start -lt 0 -or ($start + $len) -gt $text.Length) { continue }
            $slice = $text.Substring($start, $len)
            if ($slice.IndexOf($p.Old, [StringComparison]::Ordinal) -ge 0) {
                $r = Apply-Literal $slice $p.Old $new $max
                if ($r.Count -gt 0) {
                    $text = $text.Substring(0, $start) + $r.Text + $text.Substring($start + $len)
                    $applied += ('{0}:{1}' -f $p.Id, $r.Count)
                    Say ("  [asar] {0} x{1} in {2}" -f $p.Id, $r.Count, $f.Path) 'Green'
                    $done = $true
                    break
                }
            }
        }
        if (-not $done) { Say ("  [asar] {0} skip" -f $p.Id) 'DarkGray' }
    }

    if ($applied.Count -eq 0) { return @{ Changed=$false; Applied=$applied } }
    if (-not (Test-Path -LiteralPath ($path + '.orig'))) { Copy-Item -LiteralPath $path -Destination ($path + '.orig') -Force }
    [System.IO.File]::WriteAllBytes($path, $enc.GetBytes($text))
    return @{ Changed=$true; Applied=$applied }
}

# ---------- 校验 ----------
function Test-NodePatched($path) {
    $raw = [System.IO.File]::ReadAllBytes($path)
    $enc = [System.Text.Encoding]::GetEncoding(28591)
    $xored = New-Object byte[] $raw.Length
    for ($i = 0; $i -lt $raw.Length; $i++) { $xored[$i] = [byte]($raw[$i] -bxor 0xFF) }
    $t = $enc.GetString($xored)
    $res = @()
    foreach ($p in $NODE_PATCHES) {
        $new = Resolve-New $p
        $ok = $t.IndexOf($new, [StringComparison]::Ordinal) -ge 0
        $res += [pscustomobject]@{ Id=$p.Id; Ok=$ok }
    }
    return $res
}
function Test-AsarPatched($path) {
    $all = [System.IO.File]::ReadAllBytes($path)
    $t = [System.Text.Encoding]::GetEncoding(28591).GetString($all)
    $res = @()
    foreach ($p in $ASAR_PATCHES) {
        $new = Resolve-New $p
        $res += [pscustomobject]@{ Id=$p.Id; Ok=($t.IndexOf($new, [StringComparison]::Ordinal) -ge 0) }
    }
    return $res
}

# ---------- 守护（VBS 自启 + 内联 PowerShell 巡检） ----------
$GUARD_PS1 = @'
param([switch]$Once)
$ErrorActionPreference = 'SilentlyContinue'
$Here = $PSScriptRoot
$GuardDir = Join-Path $Here '.guard'
$State = Join-Path $GuardDir 'state.json'
$Log = Join-Path $Here 'guard_ps1.log'
$AppRoot = $env:SODA_RES
function WLog($m){ Add-Content -Path $Log -Value ('{0}  {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'),$m) -Encoding UTF8 }
function Sha($p){ (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() }
function Writable($p){ try{ $fs=[IO.File]::Open($p,'Open','ReadWrite','None'); $fs.Close(); $true }catch{ $false } }
if (-not (Test-Path $State)) { WLog 'no state'; exit }
$st = Get-Content $State -Raw -Encoding UTF8 | ConvertFrom-Json
$map = @{ node=@{sha=$st.node.sha256; golden=$st.node.golden; file=(Join-Path $AppRoot 'app.asar.unpacked\main.node')};
          asar=@{sha=$st.asar.sha256; golden=$st.asar.golden; file=(Join-Path $AppRoot 'main.asar')} }
while ($true) {
    foreach ($k in @('node','asar')) {
        $e = $map[$k]
        if (-not (Test-Path $e.file) -or -not $e.sha) { continue }
        if ((Sha $e.file) -eq $e.sha) { continue }
        WLog ("DRIFT {0}" -f $k)
        if ((Test-Path $e.golden) -and (Writable $e.file)) {
            Copy-Item -LiteralPath $e.golden -Destination $e.file -Force
            if ((Sha $e.file) -eq $e.sha) { WLog ("RESTORE {0} OK" -f $k) } else { WLog ("RESTORE {0} mismatch" -f $k) }
        } else { WLog ("RESTORE {0} PENDING" -f $k) }
    }
    if ($Once) { break }
    Start-Sleep -Seconds 20
}
'@

# ---------- 主流程 ----------
$res = if ($ResPath) { $ResPath } else { Find-Resources }
if (-not $res -or -not (Test-Path -LiteralPath $res)) { Say '未找到汽水音乐安装目录（Programs\Soda Music\*\resources）' 'Red'; exit 2 }
$node = Join-Path $res 'app.asar.unpacked\main.node'
$asar = Join-Path $res 'main.asar'
Say ("安装目录: {0}" -f $res) 'Cyan'

# 退出汽水，释放文件占用
Get-Process SodaMusic -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

if ($Uninstall) {
    foreach ($p in @($node, $asar)) {
        if (Test-Path -LiteralPath ($p + '.orig')) {
            Copy-Item -LiteralPath ($p + '.orig') -Destination $p -Force
            Say ("回滚 {0}" -f (Split-Path $p -Leaf)) 'Yellow'
        }
    }
    $vbs = Join-Path ([Environment]::GetFolderPath('Startup')) 'SodaPatchGuard.vbs'
    if (Test-Path $vbs) { Remove-Item $vbs -Force }
    Say '卸载完成（原始文件已恢复，守护已移除）' 'Green'
    exit 0
}

# 1) 打补丁
Say '--- 打二进制补丁 main.node ---' 'Cyan'
$rn = Patch-Node $node
Say '--- 打渲染层补丁 main.asar ---' 'Cyan'
$ra = Patch-Asar $asar

# 2) 校验
Say '--- 校验 ---' 'Cyan'
$vn = Test-NodePatched $node
$va = Test-AsarPatched $asar
$bad = @($vn + $va | Where-Object { -not $_.Ok })
$vn | ForEach-Object { Say ("  node {0,-4} {1}" -f $_.Id, $(if($_.Ok){'PATCHED'}else{'ORIGINAL'})) $(if($_.Ok){'Green'}else{'Red'}) }
$va | ForEach-Object { Say ("  asar {0,-4} {1}" -f $_.Id, $(if($_.Ok){'PATCHED'}else{'ORIGINAL'})) $(if($_.Ok){'Green'}else{'Red'}) }

# 3) 快照 golden + state
$toolDir = Join-Path $env:LOCALAPPDATA 'SodaOneClick'
New-Item -ItemType Directory -Path $toolDir -Force | Out-Null
$guardDir = Join-Path $toolDir '.guard'
New-Item -ItemType Directory -Path $guardDir -Force | Out-Null
Copy-Item -LiteralPath $node -Destination (Join-Path $guardDir 'node.golden') -Force
Copy-Item -LiteralPath $asar -Destination (Join-Path $guardDir 'asar.golden') -Force
$shN = Get-Sha256 $node; $shA = Get-Sha256 $asar
$state = [ordered]@{
    node = [ordered]@{ sha256=$shN; path=$node; golden=(Join-Path $guardDir 'node.golden'); version=$res }
    asar = [ordered]@{ sha256=$shA; path=$asar; golden=(Join-Path $guardDir 'asar.golden'); version=$res }
    updated_at = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
}
$state | ConvertTo-Json -Depth 6 | Set-Content -Path (Join-Path $guardDir 'state.json') -Encoding UTF8

# 4) 释放守护脚本 + 自启 VBS
$guardPs1 = Join-Path $toolDir 'guard.ps1'
Set-Content -Path $guardPs1 -Value $GUARD_PS1 -Encoding UTF8
$env:SODA_RES = $res
$vbsPath = Join-Path ([Environment]::GetFolderPath('Startup')) 'SodaPatchGuard.vbs'
$vbs = 'Set W = CreateObject("WScript.Shell")' + "`r`n" +
       ('W.Run "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File ""' + $guardPs1 + '""", 0, False') + "`r`n"
Set-Content -Path $vbsPath -Value $vbs -Encoding ASCII

Say '' 
if ($bad.Count -eq 0) {
    Say ("部署完成。node={0} asar={1}" -f $shN.Substring(0,16), $shA.Substring(0,16)) 'Green'
    Say '现在双击桌面「汽水音乐」即可听歌；守护已在登录时自动校验补丁。' 'Green'
} else {
    Say ("部分补丁未生效: {0}" -f (($bad | ForEach-Object { $_.Id }) -join ',')) 'Yellow'
    Say '可能是版本差异导致字符串未命中，请把本窗口日志发给作者。' 'Yellow'
}
exit 0
