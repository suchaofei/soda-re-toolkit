# -*- coding: utf-8 -*-
"""把 deploy_pure.ps1 封装成单文件 bat（v2：PowerShell 自解析，绕开 cmd echo 不可靠）。

v1 用 cmd `echo <b64>>>file` 逐行写 base64，实测在部分环境会因重定向优先级/特殊字符
导致内容缺失，解码失败。v2 改由 PowerShell 读 bat 自身、正则抽取 base64 片段再解码，
完全不经过 cmd 的 echo 重定向。

bat 主体纯 ASCII；中文提示由 PowerShell 输出；解出的临时 ps1 带 UTF-8 BOM。
"""
from pathlib import Path
import base64

ROOT = Path(__file__).resolve().parent.parent
PS1 = ROOT / 'tools' / 'deploy_pure.ps1'
OUT = ROOT.parent / '汽水音乐一键部署.bat'

ps1 = PS1.read_bytes()
if ps1.startswith(b'\xef\xbb\xbf'):
    ps1 = ps1[3:]
text = ps1.decode('utf-8')
b64 = base64.b64encode(text.encode('utf-8')).decode('ascii')
# 每行 120 字符，前缀固定标记 @SODA@
chunks = [b64[i:i + 120] for i in range(0, len(b64), 120)]

HEADER = (
    '@echo off\r\n'
    'setlocal EnableExtensions\r\n'
    'title Soda Music One-Click Deploy\r\n'
    'set "SELF=%~f0"\r\n'
    '\r\n'
    'rem ---- elevate once ----\r\n'
    'if /i "%~1"=="am_admin" goto elevated\r\n'
    'powershell -NoProfile -Command "exit [int](-not ([Security.Principal.WindowsPrincipal]'
    '[Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator))"\r\n'
    'if errorlevel 1 (\r\n'
    '  echo Requesting administrator privileges...\r\n'
    '  powershell -NoProfile -Command "Start-Process -FilePath \'%~f0\' -ArgumentList \'am_admin\' -Verb RunAs"\r\n'
    '  exit /b\r\n'
    ')\r\n'
    ':elevated\r\n'
    'if /i "%~1"=="am_admin" shift\r\n'
    '\r\n'
    'rem ---- run self-extracting PowerShell loader ----\r\n'
    'powershell -NoProfile -ExecutionPolicy Bypass -Command "'
    '$src=[IO.File]::ReadAllText($env:SELF); '
    '$rx=[regex]\'::@SODA@([A-Za-z0-9+/=]{100,})\'; '
    '$m=[regex]::Matches($src,$rx); '
    '$b=($m | ForEach-Object { $_.Groups[1].Value }) -join \'\'; '
    '$t=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b)); '
    '$p=Join-Path $env:TEMP \'soda_deploy.ps1\'; '
    '[IO.File]::WriteAllText($p,$t,(New-Object Text.UTF8Encoding $true)); '
    '& $p"\r\n'
    'set "RC=%ERRORLEVEL%"\r\n'
    'echo.\r\n'
    'if not "%RC%"=="0" (\r\n'
    '  echo [HINT] exit code %RC%. Send %%TEMP%%\\soda_deploy.log to the author.\r\n'
    '  pause\r\n'
    ') else (\r\n'
    '  echo Done. Press any key to close...\r\n'
    '  pause >nul\r\n'
    ')\r\n'
    'exit /b %RC%\r\n'
)

lines = [HEADER]
for c in chunks:
    lines.append('::@SODA@' + c + '\r\n')
body = ''.join(lines)

raw = body.encode('ascii', 'strict')
OUT.write_bytes(raw)
print('OUTPUT: %s (%.1f KB) chunks=%d b64=%d' % (OUT, OUT.stat().st_size / 1024, len(chunks), len(b64)))
