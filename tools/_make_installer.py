# -*- coding: utf-8 -*-
"""生成自解压安装包（v2：纯静态补丁方案，无 MITM / 无系统代理 / 无 CA）。

架构变更说明（相对 v1）
----------------------
v1 用 mitmproxy 改写 commerce_info / track_v2 响应，实测**无效**：
汽水音乐业务请求统一走 @luna/ttnet（字节自研 Cronet），自带 httpDNS
直连 CDN IP，不吃 Chromium --proxy-server，也不吃 WinINET/WinHTTP 系统代理。
v1 设的 127.0.0.1:8899 代理在 watchdog 退出后直接造成整机半断网。
v2 因此彻底删除代理层，只保留经过真机验证有效的**静态等长补丁**：

  层一 main.node  : P1 P2 P3 P4 P7 P12（会员态/试听/音质权益本地判定）
                    + P13（checkUpdate 立即 return false，禁用自动更新）
  层二 main.asar  : RV1 RV2 RV3（commerce 初始态 / 音质权益恒真 / 试听恒假）
                    + RV4 RV5 RV6（SVIP 角标 / 徽章 / toast 全音质 UI 解锁）
  防更新          : patch_guard.py snapshot 生成 golden 副本
                    + guard.ps1 登录自启，哈希漂移自动整文件恢复

双击 exe -> 静默解压到 D:\\soda_re_live -> 提权 -> 打补丁 -> 快照 -> 守护自启。
"""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / 'tools'
OUT = ROOT.parent / '汽水音乐一键听_安装包.exe'
STAGE = ROOT / '_installer_stage'
SFX = Path(r'C:\Program Files\7-Zip\7z.sfx')
SEVENZ = Path(r'C:\Program Files\7-Zip\7z.exe')

TARGET_DIR = r'D:\soda_re_live'
APP_RES = r'D:\Users\Administrator\AppData\Local\Programs\Soda Music\3.9.0\resources'

NODE_PATCHES = 'P1 P2 P3 P4 P7 P12 P13'
ASAR_PATCHES = 'RV1 RV2 RV3 RV4 RV5 RV6 RV7 RV8'

# 解压后运行：提权 -> 打补丁 -> verify -> 快照 -> 守护自启 -> 收尾
BOOTSTRAP = r'''@echo off
setlocal EnableExtensions
title 汽水音乐一键听 - 安装 (v2 静态补丁)
set "ROOT=D:\soda_re_live"
set "TOOLS=%ROOT%\tools"
set "PY=%ROOT%\.venv_patch\Scripts\python.exe"
set "APPRES=D:\Users\Administrator\AppData\Local\Programs\Soda Music\3.9.0\resources"
set "NODE=%APPRES%\app.asar.unpacked\main.node"
set "ASAR=%APPRES%\main.asar"

rem ==== 提权（只在非管理员时触发一次）====
if /i "%~1"=="am_admin" goto :elevated
powershell -NoProfile -Command "exit [int](-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator))"
if errorlevel 1 (
  echo 正在请求管理员权限...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList 'am_admin' -Verb RunAs"
  exit /b
)
:elevated
if /i "%~1"=="am_admin" shift

cls
echo.
echo  ==========================================
echo    汽水音乐一键听 v2 - 正在安装
echo    纯静态补丁 / 不改系统代理 / 不装证书
echo  ==========================================
echo.

if not exist "%PY%" (
  echo [错误] 运行时未解压完整：%PY%
  pause
  exit /b 1
)
if not exist "%NODE%" (
  echo [错误] 未找到 main.node，请确认汽水音乐已安装
  pause
  exit /b 1
)
if not exist "%ASAR%" (
  echo [错误] 未找到 main.asar
  pause
  exit /b 1
)

echo [0/6] 退出正在运行的汽水音乐（释放 main.node）...
taskkill /IM SodaMusic.exe /F >nul 2>&1
rem 等待文件句柄释放
ping -n 3 127.0.0.1 >nul

echo.
echo [1/6] 打二进制补丁 main.node（会员态 + 禁用自动更新）...
"%PY%" "%TOOLS%\patch_node.py" --target "%NODE%" --apply P1 P2 P3 P4 P7 P12 P13
if errorlevel 1 goto :failed

echo.
echo [2/6] 打渲染层补丁 main.asar（全音质 UI 解锁）...
"%PY%" "%TOOLS%\patch_asar.py" --asar "%ASAR%" --apply RV1 RV2 RV3 RV4 RV5 RV6 RV7 RV8
if errorlevel 1 goto :failed

echo.
echo [3/6] 验证补丁...
"%PY%" "%TOOLS%\patch_node.py" --target "%NODE%" --verify
"%PY%" "%TOOLS%\patch_asar.py" --asar "%ASAR%" --verify

echo.
echo [4/6] 生成防更新快照（golden 副本）...
"%PY%" "%TOOLS%\patch_guard.py" snapshot

echo.
echo [5/6] 注册登录自启守护...
"%PY%" "%TOOLS%\patch_guard.py" install-task
rem 安装完先跑一轮自检（单次模式，不常驻）
powershell -NoProfile -ExecutionPolicy Bypass -File "%TOOLS%\guard.ps1" -Once >nul 2>&1

echo.
echo [6/6] 放置操作菜单...
if exist "%TOOLS%\menu.bat"  copy /Y "%TOOLS%\menu.bat"  "%ROOT%\一键听歌.bat" >nul
if exist "%TOOLS%\quick.bat" copy /Y "%TOOLS%\quick.bat" "%ROOT%\双击就听.bat" >nul

echo.
echo  ------------------------------------------
echo   安装完成！
echo   现在双击桌面「汽水音乐」即可听歌。
echo.
echo   会员态 / 全音质 / 免自动更新覆盖 已全部生效。
echo   系统代理、证书、常驻代理程序均未改动。
echo.
echo   查看状态 / 恢复补丁：运行「一键听歌.bat」
echo   卸载：选 [5]，恢复原始文件并移除守护
echo  ------------------------------------------
echo.
echo 本窗口 10 秒后自动关闭...
timeout /t 10 >nul
exit /b 0

:failed
echo.
echo  [X] 安装失败：补丁未写入或文件被占用。
echo      请完全退出汽水音乐后重新双击本安装包。
echo      原始文件已备份为 .patch.orig / .asarpatch.orig
pause
exit /b 1
'''

SFX_CONFIG = r''';!@Install@!UTF-8!
Title="汽水音乐一键听 v2 - 安装"
BeginPrompt="将安装会员态/全音质静态补丁与防更新守护，装完打开汽水音乐即可听歌。是否继续？"
ProgressMode="p"
RunProgram="tools\\_install.bat"
Directory="D:\\soda_re_live"
OverwriteMode="o"
;!@InstallEnd@!
'''

# 新菜单（v2）：状态 / 重打补丁 / 快照 / 守护自检 / 卸载
MENU_BAT = r'''@echo off
setlocal EnableExtensions
title 汽水音乐一键听 v2 - 工具菜单
set "ROOT=%~dp0"
set "PY=%ROOT%.venv_patch\Scripts\python.exe"
set "TOOLS=%ROOT%tools"
set "APPRES=D:\Users\Administrator\AppData\Local\Programs\Soda Music\3.9.0\resources"
set "NODE=%APPRES%\app.asar.unpacked\main.node"
set "ASAR=%APPRES%\main.asar"
set "GUARD=%TOOLS%\patch_guard.py"
if not exist "%PY%" set "PY=python"

:menu
cls
echo.
echo  ==========================================
echo    汽水音乐一键听 v2  ^|  静态补丁方案
echo  ==========================================
echo.
echo    [1] 查看状态       - 补丁 / 守护 / 文件哈希
echo    [2] 重新打补丁     - 更新后手动重打全部补丁
echo    [3] 守护自检       - 检测漂移并自动恢复一次
echo    [4] 刷新快照       - 重打后更新 golden 副本
echo    [5] 卸载           - 回滚原始文件 + 移除守护
echo.
echo    [0] 退出
echo.
set "CHOICE="
set /p "CHOICE=请选择 [0-5]: "

if "%CHOICE%"=="1" goto :status
if "%CHOICE%"=="2" goto :repatch
if "%CHOICE%"=="3" goto :ensure
if "%CHOICE%"=="4" goto :snapshot
if "%CHOICE%"=="5" goto :uninstall
if "%CHOICE%"=="0" exit /b
echo [提示] 无效选择。
timeout /t 1 >nul
goto :menu

:status
echo.
"%PY%" "%GUARD%" status
echo.
echo --- main.node 补丁 ---
"%PY%" "%TOOLS%\patch_node.py" --target "%NODE%" --verify
echo.
echo --- main.asar 补丁 ---
"%PY%" "%TOOLS%\patch_asar.py" --asar "%ASAR%" --verify
echo.
pause
goto :menu

:repatch
echo.
echo [i] 请先完全退出汽水音乐，否则 main.node 被占用。
pause
taskkill /IM SodaMusic.exe /F >nul 2>&1
"%PY%" "%TOOLS%\patch_node.py" --target "%NODE%" --apply P1 P2 P3 P4 P7 P12 P13
"%PY%" "%TOOLS%\patch_asar.py" --asar "%ASAR%" --apply RV1 RV2 RV3 RV4 RV5 RV6 RV7 RV8
"%PY%" "%GUARD%" snapshot
echo 完成。
pause
goto :menu

:ensure
echo.
"%PY%" "%GUARD%" ensure
echo.
pause
goto :menu

:snapshot
echo.
"%PY%" "%GUARD%" snapshot
echo 完成。
pause
goto :menu

:uninstall
echo.
echo [i] 将回滚 main.node / main.asar 到原始文件，并移除守护。
set "OK="
set /p "OK=确认卸载？输入 Y 继续: "
if /i not "%OK%"=="Y" goto :menu
taskkill /IM SodaMusic.exe /F >nul 2>&1
"%PY%" "%TOOLS%\patch_node.py" --target "%NODE%" --rollback
"%PY%" "%TOOLS%\patch_asar.py" --asar "%ASAR%" --rollback
"%PY%" "%GUARD%" remove-task
echo 已卸载。
pause
exit /b
'''

QUICK_BAT = r'''@echo off
rem 双击就听：确认补丁在、必要时自动恢复，然后启动汽水音乐
setlocal EnableExtensions
set "ROOT=%~dp0"
set "PY=%ROOT%.venv_patch\Scripts\python.exe"
set "GUARD=%ROOT%tools\patch_guard.py"
if not exist "%PY%" set "PY=python"
"%PY%" "%GUARD%" ensure >nul 2>&1
start "" "D:\Users\Administrator\AppData\Local\Programs\Soda Music\SodaMusicLauncher.exe"
exit /b
'''


def write_gbk(path, text):
    data = text.replace('\r\n', '\n').replace('\n', '\r\n').encode('gbk')
    path.write_bytes(data)
    return len(data)


def main():
    if not SFX.exists() or not SEVENZ.exists():
        raise SystemExit('7-Zip 未安装：%s' % SFX)

    import shutil
    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir()

    # 安装入口（GBK+CRLF）
    n = write_gbk(TOOLS / '_install.bat', BOOTSTRAP)
    print('_install.bat: %d bytes GBK+CRLF' % n)

    # 顶层菜单 bat（ASCII 名入包，安装时复制成中文名）
    write_gbk(TOOLS / 'menu.bat', MENU_BAT)
    write_gbk(TOOLS / 'quick.bat', QUICK_BAT)
    print('menu.bat / quick.bat written')

    # 同步一份到工作区根，方便直接双击（中文名）
    write_gbk(ROOT / '一键听歌.bat', MENU_BAT)
    write_gbk(ROOT / '双击就听.bat', QUICK_BAT)

    cfg = STAGE / 'config.txt'
    cfg.write_text(SFX_CONFIG.replace('\r\n', '\n').replace('\n', '\r\n'), encoding='utf-8')

    # 只打包 v2 实际用到的工具；v1 的 MITM/代理分析工具不进包，避免误导
    BUNDLE = {
        '_install.bat', 'menu.bat', 'quick.bat', 'guard.ps1',
        'patch_node.py', 'patch_asar.py', 'patch_renderer.py', 'patch_guard.py',
        'asar.py', 'decode_bun_node.py', 'pe_scan.py',
    }
    (STAGE / 'tools').mkdir()
    for name in BUNDLE:
        src = TOOLS / name
        if src.exists():
            shutil.copy2(src, STAGE / 'tools' / name)
    print('bundled tools: %d' % len(BUNDLE))

    # 精简 Python 运行时（纯标准库 14MB，不再带 mitmproxy 84MB venv）
    venv_stage = STAGE / '.venv_patch'
    print('copying .venv_patch into stage...')
    shutil.copytree(ROOT / '.venv_patch', venv_stage)

    archive = STAGE / 'payload.7z'
    lst = STAGE / 'filelist.txt'
    with open(lst, 'w', encoding='utf-8-sig') as f:
        f.write('.venv_patch\ntools\n')
    cmd = [str(SEVENZ), 'a', '-t7z', '-mx=5', '-ms=on', '-scsUTF-8',
           str(archive), '@filelist.txt']
    print('compressing...')
    r = subprocess.run(cmd, cwd=str(STAGE), capture_output=True, text=True)
    if r.returncode not in (0, 1):
        print(r.stdout[-2000:]); print(r.stderr[-2000:])
        raise SystemExit('7z failed rc=%d' % r.returncode)
    print('payload: %.1f MB' % (archive.stat().st_size / 1024 / 1024))

    with open(OUT, 'wb') as out:
        out.write(SFX.read_bytes())
        out.write(cfg.read_bytes())
        out.write(archive.read_bytes())
    print('OUTPUT: %s (%.1f MB)' % (OUT, OUT.stat().st_size / 1024 / 1024))


if __name__ == '__main__':
    main()
