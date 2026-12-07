#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在屏幕 BMP 里自动定位一个"横向输入框"（浅灰圆角边框、白底）并输出其中心坐标。

思路：
1. 只在指定矩形内扫描。
2. 把"浅灰色"像素（边框色，约 #d0d7de）当作特征——纯白页面/黑字都不算。
3. 统计每行 gray 像素个数，count 很大的行 = 水平边框线。
4. 找一对间距 18~50px 的边框行 = 输入框的上下边。
5. 在该对行之间取 gray 像素的 x 范围 = 左右边。
6. 输出中心点 (x, y)。

用法: python find_input.py <bmp> <x0> <y0> <x1> <y1>
"""
import sys
import struct


def load_bmp(path):
    d = open(path, 'rb').read()
    if d[:2] != b'BM':
        raise ValueError('not BMP')
    off = struct.unpack_from('<I', d, 10)[0]
    w = struct.unpack_from('<i', d, 18)[0]
    h = struct.unpack_from('<i', d, 22)[0]
    bpp = struct.unpack_from('<H', d, 28)[0]
    bottom_up = h > 0
    h = abs(h)
    if bpp != 32:
        raise ValueError('need 32bpp, got %d' % bpp)
    stride = w * 4
    px = d[off:off + stride * h]
    return w, h, stride, px, bottom_up


def get(px, stride, w, h, bottom_up, x, y):
    row = (h - 1 - y) if bottom_up else y
    i = row * stride + x * 4
    b, g, r = px[i], px[i + 1], px[i + 2]
    return r, g, b


def is_border(px, stride, w, h, bu, x, y):
    r, g, b = get(px, stride, w, h, bu, x, y)
    # 浅灰边框：三通道接近且落在 195..240（白 255 排除，字/深色排除）
    if abs(r - g) > 12 or abs(g - b) > 12:
        return False
    return 200 <= r <= 242


def main():
    path, x0, y0, x1, y1 = sys.argv[1], *map(int, sys.argv[2:6])
    w, h, stride, px, bu = load_bmp(path)

    # 每行 gray 计数
    rows = []
    for y in range(y0, min(y1, h)):
        c = 0
        for x in range(x0, min(x1, w)):
            if is_border(px, stride, w, h, bu, x, y):
                c += 1
        rows.append((y, c))

    span = x1 - x0
    line_rows = [y for y, c in rows if c > span * 0.55]
    if len(line_rows) < 2:
        print('FAIL: 未找到足够的水平边框行，最多计数=%d' %
              max(c for _, c in rows))
        return 1

    # 相邻边框行配对（间距 18..60）
    pair = None
    for i in range(len(line_rows)):
        for j in range(i + 1, len(line_rows)):
            gap = line_rows[j] - line_rows[i]
            if 18 <= gap <= 60:
                pair = (line_rows[i], line_rows[j])
                break
        if pair:
            break
    if not pair:
        print('FAIL: 边框行未配对，行=%s' % line_rows[:10])
        return 1

    top, bot = pair
    # 在上下边之间找 x 范围
    xs = []
    for y in (top, bot):
        for x in range(x0, min(x1, w)):
            if is_border(px, stride, w, h, bu, x, y):
                xs.append(x)
    if not xs:
        print('FAIL: 边框行上无 gray 像素')
        return 1
    left, right = min(xs), max(xs)
    cx, cy = (left + right) // 2, (top + bot) // 2
    print('BOX top=%d bottom=%d left=%d right=%d  CENTER=(%d,%d)' %
          (top, bot, left, right, cx, cy))
    return 0


if __name__ == '__main__':
    sys.exit(main())
