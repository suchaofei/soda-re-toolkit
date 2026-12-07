#!/usr/bin/env python3
"""
Bun .node 二进制补丁器：对 XOR 0xFF 编码的嵌入式 JS 做等长字节替换。
写回时自动按 XOR 0xFF 重新编码，保持 PE 结构与签名布局不变。

四件套：MODIFIED / DIFF / VERIFICATION / ROLLBACK

用法:
    python patch_node.py --target <main.node> --list
    python patch_node.py --target <main.node> --apply P1 --dry-run
    python patch_node.py --target <main.node> --apply P1
    python patch_node.py --target <main.node> --verify
    python patch_node.py --target <main.node> --rollback
"""
import os
import sys
import json
import shutil
import hashlib
import argparse

KEY = 0xFF


def eq(old, head, tail=b''):
    """按原串长度自动补空格，生成等长替换串（安全填充，不依赖人工计数）"""
    pad = len(old) - len(head) - len(tail)
    if pad < 0:
        raise ValueError('replacement longer than original: %r' % head)
    return head + b' ' * pad + tail


# 所有补丁均等长替换（原/新字节数一致），避免破坏字节码长度表
PATCHES = {
    # 层零：让流量经过系统代理（否则中间人层完全无效）
    'P0A': {
        'desc': '关闭 Chromium 的 no-proxy-server（等长改名，使 switch 失效）',
        'old': b'appendSwitch("no-proxy-server")',
        'new': eq(b'appendSwitch("no-proxy-server")', b'appendSwitch("system-proxy")'),
        'expect_off': 0x000B7009,
    },
    'P0B': {
        'desc': '启用 native 网络代理（enableProxyNativeNetwork false→true）',
        'old': b'enableProxyNativeNetwork: false',
        'new': eq(b'enableProxyNativeNetwork: false', b'enableProxyNativeNetwork: true'),
        'expect_off': 0x000AD187,
    },
    'P1': {
        'desc': 'isVip 强制为真',
        'old': b'const isVip = membership?.is_membership ?? false;',
        'new': eq(b'const isVip = membership?.is_membership ?? false;', b'const isVip = true', b';'),
        'expect_off': 0x00492958,
    },
    'P2': {
        'desc': 'hasPlayEntitlement 强制为真',
        'old': b'const hasPlayEntitlement = isVip;',
        'new': eq(b'const hasPlayEntitlement = isVip;', b'const hasPlayEntitlement = true', b';'),
        'expect_off': 0x004929E7,
    },
    'P3': {
        'desc': 'isAdFree 强制为真',
        'old': b'const isAdFree = (play_entitlements?.expire_at ?? 0) * 1e3 > Date.now();',
        'new': eq(b'const isAdFree = (play_entitlements?.expire_at ?? 0) * 1e3 > Date.now();', b'const isAdFree = true', b';'),
        'expect_off': 0x004928C1,
    },
    'P4': {
        'desc': '音质权益过期判断放行（两处）',
        'old': b'return item.expire_time > now;',
        'new': eq(b'return item.expire_time > now;', b'return true', b';'),
        'expect_off': [0x00491BC4, 0x00491CAE],
    },
    'P7': {
        'desc': '频控禁用魔数置 0',
        'old': b'DISABLE_MAGIC_NUMBER = 999999',
        'new': b'DISABLE_MAGIC_NUMBER = 0     ',
        'expect_off': 0x0051468E,
    },
    'P12': {
        'desc': '安全模式启动阈值拉高',
        'old': b'launchCount >= 4',
        'new': b'launchCount >= 9',
        'expect_off': 0x000B81EC,
    },
    # P13：禁用自动更新。update.ts initialize() 每 10 分钟 checkUpdate(false)，
    # 一旦拉到新版会替换 main.node / main.asar，所有静态补丁随之失效。
    # 在 checkUpdate 函数体首行直接 return false（等价于"检查完毕，无更新"），
    # 手动检查更新也走同一函数，返回 false 只显示"已是最新"，无副作用。
    # 用带函数签名的长串唯一定位（"const startTime = performance.now()" 全文件 5 处）。
    'P13': {
        'desc': 'checkUpdate 立即 return false（禁用自动更新，防补丁被覆盖）',
        'old': b'async checkUpdate(manually) {\n          const startTime = performance.now();',
        'new': eq(b'async checkUpdate(manually) {\n          const startTime = performance.now();',
                  b'async checkUpdate(manually) {\n          return false;'),
        # 该长串全局唯一，偏移随构建版本浮动 -> 用 -1 表示"唯一命中即接受"
        'expect_off': -1,
    },
}


def xform(blob):
    return blob.translate(bytes((i ^ KEY) for i in range(256)))


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def artifacts(target):
    base = target + '.patch'
    return {
        'modified': target,
        'orig': base + '.orig',
        'diff': base + '.diff.json',
        'verify': base + '.verify.txt',
    }


def locate(dec, old, expect):
    offs = []
    start = 0
    while True:
        p = dec.find(old, start)
        if p < 0:
            break
        offs.append(p)
        start = p + 1
    if not offs:
        raise RuntimeError('pattern not found')
    # -1 / None = 该模式全局唯一，接受实际命中位置（适配不同构建偏移）
    if expect is None or expect == -1 or (isinstance(expect, list) and all(e in (-1, None) for e in expect)):
        if len(offs) != 1:
            raise RuntimeError('expect unique hit, got %d: %s' % (len(offs), [hex(x) for x in offs]))
        return offs
    if isinstance(expect, int):
        expect = [expect]
    for e in expect:
        if e not in offs:
            raise RuntimeError('offset mismatch: expect 0x%x, got %s' % (e, [hex(x) for x in offs]))
    return [e for e in expect]


def cmd_list(args):
    print('%-6s %-34s %-12s %s' % ('ID', 'DESC', 'LEN', 'OFFSET'))
    for k, v in PATCHES.items():
        print('%-6s %-34s %-12d %s' % (
            k, v['desc'], len(v['old']),
            ','.join('0x%08X' % x for x in ([v['expect_off']] if isinstance(v['expect_off'], int) else v['expect_off']))))


def cmd_apply(args):
    a = artifacts(args.target)
    if not os.path.exists(a['orig']):
        shutil.copy2(args.target, a['orig'])
        print('[backup] %s' % a['orig'])
    raw = open(args.target, 'rb').read()
    dec = bytearray(xform(raw))
    changes = []
    for pid in args.apply:
        if pid not in PATCHES:
            raise SystemExit('unknown patch id: %s' % pid)
        p = PATCHES[pid]
        if len(p['old']) != len(p['new']):
            raise RuntimeError('%s not equal-length' % pid)
        offs = locate(dec, p['old'], p['expect_off'])
        for off in offs:
            before = bytes(dec[off:off + len(p['old'])])
            after = p['new']
            changes.append({'id': pid, 'offset': off, 'before': before.decode('latin1'),
                            'after': after.decode('latin1')})
            if not args.dry_run:
                dec[off:off + len(after)] = after
            print('[%s] OFF=0x%08X %s -> %s' % (pid, off, before.decode('latin1')[:60], after.decode('latin1')[:60]))
    if args.dry_run:
        print('[dry-run] no write')
        return
    newraw = xform(dec)
    with open(args.target, 'wb') as f:
        f.write(newraw)
    with open(a['diff'], 'w', encoding='utf-8') as f:
        json.dump({'target': args.target, 'orig_sha256': sha256(a['orig']),
                   'new_sha256': sha256(args.target), 'changes': changes}, f, ensure_ascii=False, indent=2)
    with open(a['verify'], 'w', encoding='utf-8') as f:
        f.write('patch ids: %s\n' % ','.join(args.apply))
        for c in changes:
            f.write('0x%08X %s => %s\n' % (c['offset'], c['before'][:80], c['after'][:80]))
    print('[written] %s' % args.target)
    print('[diff]    %s' % a['diff'])
    print('[verify]  %s' % a['verify'])


def cmd_verify(args):
    a = artifacts(args.target)
    dec = xform(open(args.target, 'rb').read())
    print('current sha256 :', sha256(args.target))
    if os.path.exists(a['orig']):
        print('original sha256:', sha256(a['orig']))
    for k, v in PATCHES.items():
        offs = []
        start = 0
        while True:
            p = dec.find(v['new'], start)
            if p < 0:
                break
            offs.append(p)
            start = p + 1
        state = 'PATCHED' if offs else 'ORIGINAL'
        print('%-6s %-10s %s' % (k, state, ','.join('0x%08X' % x for x in offs[:4])))


def cmd_rollback(args):
    a = artifacts(args.target)
    if not os.path.exists(a['orig']):
        raise SystemExit('no rollback file: %s' % a['orig'])
    shutil.copy2(a['orig'], args.target)
    print('[rollback] %s <- %s' % (args.target, a['orig']))
    print('[sha256]   %s' % sha256(args.target))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--target', required=True)
    ap.add_argument('--list', action='store_true')
    ap.add_argument('--apply', nargs='+', metavar='ID')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--verify', action='store_true')
    ap.add_argument('--rollback', action='store_true')
    args = ap.parse_args()
    if args.list:
        cmd_list(args)
    elif args.apply:
        cmd_apply(args)
    elif args.verify:
        cmd_verify(args)
    elif args.rollback:
        cmd_rollback(args)
    else:
        ap.print_help()


if __name__ == '__main__':
    main()
