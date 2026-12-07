#!/usr/bin/env python3
"""
渲染层 JS bundle 补丁器：等长字节替换 + SHA256 完整性 + 四件套回滚。
目标：把客户端本地的会员门控（isVip / hasPlayEntitlement / isAdFree /
音质权益过期 / 试听判定）全部放行。

注意：本补丁只改客户端本地判定。音频 URL 由服务端 GetTrackV2 下发，
服务端门控请用 mitm_vip.py 处理。

用法：
    python patch_renderer.py --root <renderer/assets> --list
    python patch_renderer.py --root <renderer/assets> --apply RV1 RV2 RV3 --dry-run
    python patch_renderer.py --root <renderer/assets> --apply RV1 RV2 RV3
    python patch_renderer.py --root <renderer/assets> --verify
    python patch_renderer.py --root <renderer/assets> --rollback
"""
import os
import sys
import json
import shutil
import hashlib
import argparse

# key = 文件内的补丁 ID；每个文件独立维护 expect_off
PATCHES = {
    'main-p8aRJuL_.js': {
        'RV1': {
            'desc': 'commerce 初始态：isVip/isAdFree/hasPlayEntitlement 全开',
            'old': b'isAdFree:!1,isVip:!1,isFreeVip:!1,vipExpireAt:0,hasPlayEntitlement:!1,type:"free"',
            'new': b'isAdFree:!0,isVip:!0,isFreeVip:!0,vipExpireAt:0,hasPlayEntitlement:!0,type:"free"',
            'expect_off': 0x0004AD06,
        },
        'RV2': {
            'desc': 'checkQualityBenefit 恒真（音质权益过期判断放行）',
            'old': b'function checkQualityBenefit(e,t){const r=getCurrentTime()/1e3,n=e.find(v=>v.key===t);return n?n.expire_time>r:!1}',
            'new': None,  # 由 eq() 生成，见 build()
            'head': b'function checkQualityBenefit(e,t){return!0',
            'tail': b'}',
            'expect_off': 0x00136339,
        },
        # ---- 全音质 UI 解锁（去掉 SVIP 角标/徽章/toast）----
        # qualityLabelMap 的 theme 决定 QualitySelectMenu 里 SVIP 金标与 compact 布局。
        # 恒置 regular 后所有码率一视同仁，不再有 SVIP 视觉锁。
        'RV4': {
            'desc': 'qualityLabelMap.theme 恒 regular（去 SVIP 角标）',
            'old': b'theme:n.stage==="svip"?"svip":"regular"',
            'new': None,
            'head': b'theme:"regular"',
            'tail': b'',
            'expect_off': 0x0013478A,
        },
        # SoundQualityPanel 里 Badge 徽章渲染：I.stage==="svip"?createBlock(Badge):...
        'RV5': {
            'desc': 'Badge 徽章判定恒假（不渲染 SVIP 徽章）',
            'old': b'I.stage==="svip"',
            'new': None,
            'head': b'!1',
            'tail': b'',
            'expect_off': 0x0013BDA1,
        },
        # trySetQuality 末尾："SVIP专属xx生效中" toast，恒假短路掉
        'RV6': {
            'desc': 'SVIP 生效 toast 恒假（不弹开通提示）',
            'old': b'x?.stage==="svip"&&showToast',
            'new': None,
            'head': b'!1&&showToast',
            'tail': b'',
            'expect_off': 0x00134EEC,
        },
        # ---- 堵住「点音效/音质跳充值」的最后两个独立门控 ----
        # 音效面板 AudioEffectSelectMenu.handleSelect 开头：
        #   if(!b.value){ showVipDialog({upsellKey:'common_quality_and_effect_popup'}); return }
        # b 是 membership_type===SVIP 的 computed。恒真后整段充值分支不再进入。
        # （音质面板 trySetQuality 的门控已由 RV2 的 checkQualityBenefit 恒真堵住）
        'RV7': {
            'desc': '音效面板 isSvip computed 恒真（点音效不再弹充值）',
            'old': b'b=computed(()=>t.value.commerceInfo?.membership?.membership_type===MembershipTypeSVIP)',
            'new': None,
            'head': b'b=computed(()=>!0)',
            'tail': b'',
            'expect_off': 0x0013B64A,
        },
        # 面板顶部 upsell 横幅：useUpsellItem 返回 upsell_map[key]。
        # 直接返回 undefined，音质面板("quality_panel_banner")与音效面板
        # ("audio_effect_panel_banner")的「1元开通SVIP」横幅一并消失。
        'RV8': {
            'desc': 'useUpsellItem 恒返回 undefined（去掉面板顶部开通横幅）',
            'old': b'const n=toValue$1(e);if(n)return t.value.upsell?.upsell_map?.[n]',
            'new': None,
            'head': b'const n=toValue$1(e);if(n)return void 0',
            'tail': b'',
            'expect_off': 0x0006A2EA,
        },
    },
    'player-B5NzhfEd.js': {
        'RV3': {
            'desc': 'checkPlayableIsPreview 恒假（会员曲不按试听处理）',
            'old': b'checkPlayableIsPreview(e){return this.service.commerceState.value.hasPlayEntitlement?!1:e.label_info?.only_vip_playable?this.service.queueState.value.queue?.playables.limitedFreeInfos[e.key]?.limited_free?!1:!this.service.commerceState.value.hasPlayEntitlement:!1}',
            'new': None,
            'head': b'checkPlayableIsPreview(e){return!1',
            'tail': b'}',
            'expect_off': 0x0000B2C9,
        },
    },
}


def eq(old, head, tail=b''):
    """按原串长度自动补空格，生成等长替换串"""
    pad = len(old) - len(head) - len(tail)
    if pad < 0:
        raise ValueError('replacement longer than original')
    return head + b' ' * pad + tail


def build():
    out = {}
    for fn, group in PATCHES.items():
        out[fn] = {}
        for pid, p in group.items():
            q = dict(p)
            if q['new'] is None:
                q['new'] = eq(q['old'], q['head'], q['tail'])
            if len(q['old']) != len(q['new']):
                raise RuntimeError('%s/%s not equal-length' % (fn, pid))
            out[fn][pid] = q
    return out


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for c in iter(lambda: f.read(1 << 20), b''):
            h.update(c)
    return h.hexdigest()


def artifacts(path):
    return {
        'orig': path + '.orig',
        'diff': path + '.patch.diff.json',
        'verify': path + '.patch.verify.txt',
    }


def locate(data, old, expect):
    offs = []
    s = 0
    while True:
        p = data.find(old, s)
        if p < 0:
            break
        offs.append(p)
        s = p + 1
    if not offs:
        raise RuntimeError('pattern not found')
    exps = [expect] if isinstance(expect, int) else expect
    for e in exps:
        if e not in offs:
            raise RuntimeError('offset mismatch: expect 0x%x got %s' % (e, [hex(x) for x in offs]))
    return exps


def cmd_list(args):
    print('%-6s %-20s %-52s %s' % ('ID', 'FILE', 'DESC', 'OFFSET'))
    for fn, group in PATCHES.items():
        for pid, p in group.items():
            print('%-6s %-20s %-52s 0x%08X' % (pid, fn[:20], p['desc'][:52], p['expect_off']))


def cmd_apply(args, P):
    all_changes = []
    for fn, group in P.items():
        path = os.path.join(args.root, fn)
        if not os.path.exists(path):
            raise SystemExit('missing: %s' % path)
        wanted = [pid for pid in group if pid in args.apply]
        if not wanted:
            continue
        a = artifacts(path)
        if not os.path.exists(a['orig']):
            shutil.copy2(path, a['orig'])
            print('[backup] %s' % a['orig'])
        data = bytearray(open(path, 'rb').read())
        changes = []
        for pid in wanted:
            p = group[pid]
            offs = locate(data, p['old'], p['expect_off'])
            for off in offs:
                before = data[off:off + len(p['old'])]
                changes.append({'id': pid, 'file': fn, 'offset': off,
                                'before': before.decode('latin1'),
                                'after': p['new'].decode('latin1')})
                if not args.dry_run:
                    data[off:off + len(p['new'])] = p['new']
                print('[%s] %s OFF=0x%08X %s' % (pid, fn, off, p['desc']))
        if args.dry_run:
            continue
        with open(path, 'wb') as f:
            f.write(data)
        json.dump({'target': path, 'orig_sha256': sha256(a['orig']),
                   'new_sha256': sha256(path), 'changes': changes},
                  open(a['diff'], 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
        with open(a['verify'], 'w', encoding='utf-8') as f:
            f.write('patches: %s\n' % ','.join(wanted))
            for c in changes:
                f.write('0x%08X %s => %s\n' % (c['offset'], c['before'][:80], c['after'][:80]))
        print('[written] %s' % path)
        all_changes += changes
    if args.dry_run:
        print('[dry-run] no write')
    else:
        print('[done] %d change(s)' % len(all_changes))


def cmd_verify(args, P):
    for fn, group in P.items():
        path = os.path.join(args.root, fn)
        if not os.path.exists(path):
            print('%-20s MISSING' % fn)
            continue
        data = open(path, 'rb').read()
        a = artifacts(path)
        print('%-20s sha256=%s' % (fn, sha256(path)[:16]))
        if os.path.exists(a['orig']):
            print('%-20s orig   =%s' % ('', sha256(a['orig'])[:16]))
        for pid, p in group.items():
            offs = []
            s = 0
            while True:
                q = data.find(p['new'], s)
                if q < 0:
                    break
                offs.append(q)
                s = q + 1
            print('  %-5s %-9s %s' % (pid, 'PATCHED' if offs else 'ORIGINAL',
                                     ','.join('0x%08X' % x for x in offs[:3])))


def cmd_rollback(args, P):
    for fn in P:
        path = os.path.join(args.root, fn)
        a = artifacts(path)
        if os.path.exists(a['orig']):
            shutil.copy2(a['orig'], path)
            print('[rollback] %s sha256=%s' % (fn, sha256(path)[:16]))
        else:
            print('[skip] no orig for %s' % fn)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--root', required=True, help='renderer/assets directory')
    ap.add_argument('--list', action='store_true')
    ap.add_argument('--apply', nargs='+', metavar='ID')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--verify', action='store_true')
    ap.add_argument('--rollback', action='store_true')
    args = ap.parse_args()
    P = build()
    if args.list:
        cmd_list(args)
    elif args.apply:
        cmd_apply(args, P)
    elif args.verify:
        cmd_verify(args, P)
    elif args.rollback:
        cmd_rollback(args, P)
    else:
        ap.print_help()


if __name__ == '__main__':
    main()
