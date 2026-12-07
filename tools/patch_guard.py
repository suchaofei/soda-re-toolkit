#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
汽水音乐 - 静态补丁守护（幂等 / 自动恢复 / 登录自启）

背景
----
main.node 与 main.asar 里的会员态、音质门控补丁是**静态等长字节替换**。
P13 已让应用内 checkUpdate() 立即 return false，堵住应用内自动更新；
但 SodaMusicLauncher.exe 仍可能在启动时整包替换 resources/ 目录，
把补丁覆盖回原始文件。本守护负责发现并恢复。

四道防线
--------
1. P13（应用内禁用 checkUpdate）—— 主防线
2. golden 整文件副本：打完补丁后快照，检测到漂移直接整文件恢复（最稳，不依赖偏移）
3. 补丁器重打：golden 缺失时，按 patch_node.py / patch_asar.py 重新定位并写入
4. 登录自启：当前用户启动文件夹写 VBS（隐藏窗口），开机即守护

用法
----
    python patch_guard.py snapshot      # 打完补丁后生成 golden + state.json（安装时调一次）
    python patch_guard.py ensure        # 单次检查并恢复（幂等，可反复跑）
    python patch_guard.py daemon        # 常驻，每 INTERVAL 秒 ensure 一次
    python patch_guard.py status        # 打印当前状态
    python patch_guard.py install-task  # 注册登录自启（启动文件夹 VBS，免提权）
    python patch_guard.py remove-task   # 移除登录自启

设计要点
--------
- 幂等：sha256 命中期望值就直接跳过，不重复写、不改文件 mtime
- 免提权：安装目录在用户 AppData 下，当前用户可写；启动文件夹 VBS 也不需要管理员
- 不打断听歌：恢复动作只在目标文件可写（进程未占用）时执行；
  被占用则记 pending，下一轮重试，绝不 taskkill 掉用户正在听的汽水
- 自动发现版本目录：安装根目录 3.9.0 → 3.10.0 这类升级后，
  优先对最新版本的 resources/ 生效（路径自动跟随）

日志：tools/guard.log  状态：tools/.guard/state.json
"""
import os
import sys
import json
import time
import shutil
import hashlib
import argparse
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
STATE_DIR = HERE / '.guard'
STATE_FILE = STATE_DIR / 'state.json'
LOG_FILE = HERE / 'guard.log'
HEARTBEAT = STATE_DIR / 'heartbeat.txt'

APP_ROOT = Path(r'D:\Users\Administrator\AppData\Local\Programs\Soda Music')

NODE_PATCHES = ['P1', 'P2', 'P3', 'P4', 'P7', 'P12', 'P13']
ASAR_PATCHES = ['RV1', 'RV2', 'RV3', 'RV4', 'RV5', 'RV6']

INTERVAL = int(os.environ.get('GUARD_INTERVAL', '20'))
STARTUP_VBS = 'SodaPatchGuard.vbs'


def startup_dir():
    """当前用户启动文件夹（免管理员、无需外部命令）。"""
    appdata = os.environ.get('APPDATA')
    if appdata:
        return Path(appdata) / r'Microsoft\Windows\Start Menu\Programs\Startup'
    return Path.home() / r'AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup'


def startup_vbs_path():
    return startup_dir() / STARTUP_VBS


def build_vbs():
    # 登录自启走 PowerShell 守护（系统自带，零依赖），不依赖本机特定 Python 运行时路径
    ps1 = HERE / 'guard.ps1'
    cmd = ('powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass '
           '-File "%s"' % ps1)
    # VBS 字符串内引号用 "" 转义；0 = 隐藏窗口，False = 不等待
    return ('Set W = CreateObject("WScript.Shell")\r\n'
            'W.Run "%s", 0, False\r\n' % cmd.replace('"', '""'))


def log(msg):
    line = '%s  %s' % (time.strftime('%Y-%m-%d %H:%M:%S'), msg)
    try:
        STATE_DIR.mkdir(exist_ok=True)
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass
    print(line, flush=True)


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for c in iter(lambda: f.read(1 << 20), b''):
            h.update(c)
    return h.hexdigest()


def find_resources():
    """自动发现最新版本目录下的 resources/。返回 (resources, version_dir)。"""
    if not APP_ROOT.exists():
        return None, None
    vers = []
    for d in APP_ROOT.iterdir():
        if not d.is_dir():
            continue
        # 版本目录形如 3.9.0，取数字段做排序键
        parts = []
        ok = True
        for seg in d.name.split('.'):
            if seg.isdigit():
                parts.append(int(seg))
            else:
                ok = False
                break
        if ok and parts and (d / 'resources').is_dir():
            vers.append((tuple(parts), d))
    if not vers:
        return None, None
    vers.sort(key=lambda x: x[0])
    vdir = vers[-1][1]
    return vdir / 'resources', vdir


def targets():
    res, vdir = find_resources()
    if not res:
        return []
    node = res / 'app.asar.unpacked' / 'main.node'
    asar = res / 'main.asar'
    return [
        {'key': 'node', 'path': node, 'patches': NODE_PATCHES, 'tool': 'patch_node.py'},
        {'key': 'asar', 'path': asar, 'patches': ASAR_PATCHES, 'tool': 'patch_asar.py'},
    ]


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding='utf-8'))
        except Exception:
            return {}
    return {}


def save_state(st):
    STATE_DIR.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding='utf-8')


def writable(path):
    """目标可写？（Windows 上被进程 mmap 占用时无法打开写）"""
    try:
        with open(path, 'r+b'):
            return True
    except Exception:
        return False


def run_patcher(t):
    """补丁器重打（golden 缺失或恢复后哈希仍不对时）。返回 (ok, out)。"""
    p = t['path']
    tool = HERE / t['tool']
    if t['key'] == 'node':
        cmd = [sys.executable, str(tool), '--target', str(p), '--apply'] + t['patches']
    else:
        cmd = [sys.executable, str(tool), '--asar', str(p), '--apply'] + t['patches']
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding='gbk', errors='replace', timeout=120)
        out = (r.stdout or '') + (r.stderr or '')
        # 补丁器成功标志：node 输出 [written]，asar 输出 [done]
        ok = (r.returncode == 0 and '[written]' in out) or '[done]' in out
        return ok, out
    except Exception as e:
        return False, str(e)


def cmd_snapshot(args):
    """打完补丁后调用：保存期望哈希 + golden 整文件副本。"""
    st = load_state()
    tg = targets()
    if not tg:
        log('snapshot FAIL: 找不到 resources 目录')
        return 1
    STATE_DIR.mkdir(exist_ok=True)
    for t in tg:
        p = t['path']
        if not p.exists():
            log('snapshot SKIP %s missing: %s' % (t['key'], p))
            continue
        cur = sha256(p)
        golden = STATE_DIR / ('%s.golden' % t['key'])
        shutil.copy2(p, golden)
        st[t['key']] = {'sha256': cur, 'path': str(p), 'golden': str(golden),
                        'patches': t['patches'], 'version': str(find_resources()[1])}
        log('snapshot %s sha256=%s golden=%s' % (t['key'], cur[:16], golden.name))
    st['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    save_state(st)
    log('snapshot done -> %s' % STATE_FILE)
    return 0


def _restore_one(t, expect, version_changed=False):
    """单文件恢复：优先 golden 整文件覆盖，失败则补丁器重打。

    version_changed=True（版本目录升级）时不使用旧 golden 覆盖新版本文件，
    直接走补丁器按新文件重新定位，避免把新版本二进制换回旧版本。
    """
    p = t['path']
    golden = Path(expect.get('golden', '')) if expect.get('golden') else None

    if version_changed:
        log('RESTORE %s version changed -> skip golden, use patcher on new build' % t['key'])
    elif golden and golden.exists() and writable(p):
        try:
            shutil.copy2(golden, p)
            if sha256(p) == expect['sha256']:
                log('RESTORE %s <- golden OK' % t['key'])
                return True
            log('RESTORE %s golden copied but sha mismatch, fallback to patcher' % t['key'])
        except Exception as e:
            log('RESTORE %s golden copy failed: %s, fallback to patcher' % (t['key'], e))

    # golden 不可用 / 版本变化导致串偏移变化 -> 补丁器按当前文件重新定位
    if writable(p):
        ok, out = run_patcher(t)
        tail = out.strip().splitlines()[-3:] if out.strip() else []
        if ok and 'pattern not found' not in out:
            # 新构建偏移变化后 sha 与旧期望值不同是正常的，补丁器成功即算恢复
            log('RESTORE %s <- patcher OK (ok=%s)' % (t['key'], ok))
            return True
        if sha256(p) == expect['sha256']:
            log('RESTORE %s <- patcher OK (sha matched)' % t['key'])
            return True
        log('RESTORE %s patcher not converged (ok=%s): %s' % (t['key'], ok, ' | '.join(tail)))
        return False

    log('RESTORE %s PENDING: target busy (app running), retry next round' % t['key'])
    return False


def cmd_ensure(args):
    """幂等检查并恢复。"""
    st = load_state()
    if not st or 'node' not in st:
        log('ensure: no state.json, run snapshot first')
        return 0
    _, vdir = find_resources()
    version_changed = str(vdir) != str(st.get('node', {}).get('version', ''))
    if version_changed:
        log('ensure: version dir changed -> %s (re-patch on new build)' % vdir)
    changed = False
    for t in targets():
        expect = st.get(t['key'])
        if not expect:
            continue
        p = t['path']
        # 版本目录升级：state 里存的是旧路径，用当前发现的最新路径
        if not p.exists():
            log('ensure %s target missing: %s (version changed?)' % (t['key'], p))
            continue
        cur = sha256(p)
        if cur == expect['sha256'] and not version_changed:
            continue
        log('DRIFT %s: %s -> %s (expected %s)' %
            (t['key'], expect['sha256'][:12], cur[:12], expect['sha256'][:12]))
        if _restore_one(t, expect, version_changed=version_changed):
            changed = True
        # 无论成功与否都继续检查另一个文件
    if version_changed and changed:
        # 新构建补丁成功后刷新 golden，避免每轮都判定 DRIFT
        log('ensure: version changed & restored -> refresh snapshot')
        cmd_snapshot(args)
    try:
        HEARTBEAT.write_text(time.strftime('%Y-%m-%d %H:%M:%S'), encoding='utf-8')
    except Exception:
        pass
    if changed:
        log('ensure: restored.')
    return 0


def cmd_daemon(args):
    log('daemon start (interval=%ds, pid=%d)' % (INTERVAL, os.getpid()))
    while True:
        try:
            cmd_ensure(args)
        except Exception as e:
            log('daemon loop error: %s' % e)
        time.sleep(INTERVAL)


def cmd_status(args):
    st = load_state()
    res, vdir = find_resources()
    print('app version dir : %s' % (vdir or 'NOT FOUND'))
    print('state file      : %s' % (STATE_FILE if STATE_FILE.exists() else 'MISSING'))
    print('golden files    : %s' % ', '.join(
        f.name for f in STATE_DIR.glob('*.golden')) if STATE_DIR.exists() else 'none')
    if HEARTBEAT.exists():
        print('last heartbeat  : %s' % HEARTBEAT.read_text(encoding='utf-8').strip())
    for t in targets():
        p = t['path']
        exp = st.get(t['key'], {}).get('sha256', '-')
        cur = sha256(p)[:16] if p.exists() else 'MISSING'
        print('%-5s cur=%s expect=%s %s' %
              (t['key'], cur, exp[:16], 'OK' if p.exists() and sha256(p) == exp else 'DRIFT'))
    print('startup vbs     : %s' % ('REGISTERED' if startup_vbs_path().exists() else 'NOT registered'))
    return 0


def cmd_install_task(args):
    """注册登录自启：往当前用户启动文件夹写一个隐藏窗口的 VBS（无需管理员/外部命令）。"""
    try:
        d = startup_dir()
        d.mkdir(parents=True, exist_ok=True)
        vbs = startup_vbs_path()
        vbs.write_text(build_vbs(), encoding='ascii')
        log('install-task: startup vbs written -> %s' % vbs)
        log('install-task: takes effect at next logon; current session patch already applied')
    except Exception as e:
        log('install-task: FAILED %s' % e)
        return 1
    return 0


def cmd_remove_task(args):
    try:
        vbs = startup_vbs_path()
        if vbs.exists():
            vbs.unlink()
        log('remove-task: startup vbs removed')
    except Exception as e:
        log('remove-task: FAILED %s' % e)
        return 1
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('cmd', choices=['snapshot', 'ensure', 'daemon', 'status',
                                     'install-task', 'remove-task'])
    args = ap.parse_args()
    return {
        'snapshot': cmd_snapshot, 'ensure': cmd_ensure, 'daemon': cmd_daemon,
        'status': cmd_status, 'install-task': cmd_install_task,
        'remove-task': cmd_remove_task,
    }[args.cmd](args)


if __name__ == '__main__':
    sys.exit(main())
