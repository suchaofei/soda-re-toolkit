#!/usr/bin/env python3
"""直接在 .asar 二进制内定位并补丁渲染层 bundle（等长替换，不改 asar 头）。

asar 文件格式：头部 JSON + 数据区；每个文件的 offset 相对数据区起点。
本工具不重建 asar，只在原始字节上做等长 patch，因此头部的 size/hash 均可保持。
但注意：asar 头部没有文件 hash，Electron 读取时不校验内容，所以等长修改是安全的。

用法:
    python patch_asar.py --asar <main.asar> --apply RV1 RV2 RV3 --dry-run
    python patch_asar.py --asar <main.asar> --apply RV1 RV2 RV3
    python patch_asar.py --asar <main.asar> --verify
    python patch_asar.py --asar <main.asar> --rollback
"""
import os
import sys
import json
import shutil
import struct
import hashlib
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from patch_renderer import build as build_renderer, artifacts as renderer_artifacts  # noqa: E402


def asar_header(path):
    with open(path, 'rb') as f:
        head = f.read(16)
    if len(head) < 16:
        raise RuntimeError('bad asar header')
    pickle_size = struct.unpack_from('<I', head, 4)[0]
    with open(path, 'rb') as f:
        f.seek(16)
        raw = f.read(pickle_size).decode('utf-8', 'replace')
    hdr, _ = json.JSONDecoder().raw_decode(raw)
    return hdr, 16 + pickle_size


def walk(node, prefix=''):
    for name, meta in node.get('files', {}).items():
        p = prefix + '/' + name
        if 'files' in meta:
            yield from walk(meta, p)
        else:
            yield p, meta


def file_offset(hdr, data_off, inner):
    """inner 可以是 /assets/main-xxx.js 或纯 basename"""
    want = inner.lstrip('/')
    for p, meta in walk(hdr):
        cur = p.lstrip('/')
        if cur == want or os.path.basename(cur) == want:
            return data_off + int(meta['offset']), int(meta['size'])
    raise RuntimeError('file not found in asar: %s' % inner)


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for c in iter(lambda: f.read(1 << 20), b''):
            h.update(c)
    return h.hexdigest()


def artifacts(path):
    return {
        'orig': path + '.asarpatch.orig',
        'diff': path + '.asarpatch.diff.json',
    }


def cmd_apply(args, P):
    asar = args.asar
    hdr, data_off = asar_header(asar)
    a = artifacts(asar)
    if not os.path.exists(a['orig']):
        shutil.copy2(asar, a['orig'])
        print('[backup] %s' % a['orig'])

    data = bytearray(open(asar, 'rb').read())
    changes = []
    for inner, group in P.items():
        wanted = [pid for pid in group if pid in args.apply]
        if not wanted:
            continue
        base, size = file_offset(hdr, data_off, inner)
        for pid in wanted:
            p = group[pid]
            off = data.find(p['old'], base, base + size)
            if off < 0:
                print('[MISS] %s %s pattern not found in asar' % (inner, pid))
                continue
            before = bytes(data[off:off + len(p['old'])])
            if not args.dry_run:
                data[off:off + len(p['new'])] = p['new']
            changes.append({'id': pid, 'file': inner, 'offset': off,
                            'before': before.decode('latin1'),
                            'after': p['new'].decode('latin1')})
            print('[%s] %s OFF=0x%08X (asar abs) %s' % (pid, inner, off, p['desc']))
    if args.dry_run:
        print('[dry-run] no write')
        return
    with open(asar, 'wb') as f:
        f.write(data)
    json.dump({'target': asar, 'data_off': data_off,
               'orig_sha256': sha256(a['orig']), 'new_sha256': sha256(asar),
               'changes': changes},
              open(a['diff'], 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    print('[done] %d change(s), sha256 %s -> %s' %
          (len(changes), sha256(a['orig'])[:16], sha256(asar)[:16]))


def cmd_verify(args, P):
    asar = args.asar
    hdr, data_off = asar_header(asar)
    data = open(asar, 'rb').read()
    a = artifacts(asar)
    print('asar      : %s' % asar)
    print('sha256    : %s' % sha256(asar)[:16])
    if os.path.exists(a['orig']):
        print('orig sha  : %s' % sha256(a['orig'])[:16])
    for inner, group in P.items():
        try:
            base, size = file_offset(hdr, data_off, inner)
        except RuntimeError:
            print('%-28s MISSING IN ASAR' % inner[:28])
            continue
        for pid, p in group.items():
            offs = []
            s = base
            while True:
                q = data.find(p['new'], s, base + size)
                if q < 0:
                    break
                offs.append(q)
                s = q + 1
            print('  %-4s %-9s %s' % (pid, 'PATCHED' if offs else 'ORIGINAL',
                                     ','.join('0x%08X' % x for x in offs[:3])))


def cmd_rollback(args):
    asar = args.asar
    a = artifacts(asar)
    if os.path.exists(a['orig']):
        shutil.copy2(a['orig'], asar)
        print('[rollback] %s sha256=%s' % (asar, sha256(asar)[:16]))
    else:
        print('[skip] no orig')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--asar', required=True)
    ap.add_argument('--apply', nargs='+', metavar='ID')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--verify', action='store_true')
    ap.add_argument('--rollback', action='store_true')
    args = ap.parse_args()
    P = build_renderer()
    if args.apply:
        cmd_apply(args, P)
    elif args.verify:
        cmd_verify(args, P)
    elif args.rollback:
        cmd_rollback(args)
    else:
        ap.print_help()


if __name__ == '__main__':
    main()
