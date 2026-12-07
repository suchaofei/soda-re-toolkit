#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯标准库 Windows 抓屏：ctypes + GDI，输出 32-bit BMP。
不依赖 PIL / pywin32 / .NET，避免运行时缺库。
用法: python grab_screen.py <输出路径.bmp>
"""
import sys
import ctypes
from ctypes import wintypes

gdi = ctypes.WinDLL('gdi32', use_last_error=True)
user = ctypes.WinDLL('user32', use_last_error=True)

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
BI_RGB = 0


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ('biSize', wintypes.DWORD), ('biWidth', wintypes.LONG),
        ('biHeight', wintypes.LONG), ('biPlanes', wintypes.WORD),
        ('biBitCount', wintypes.WORD), ('biCompression', wintypes.DWORD),
        ('biSizeImage', wintypes.DWORD), ('biXPelsPerMeter', wintypes.LONG),
        ('biYPelsPerMeter', wintypes.LONG), ('biClrUsed', wintypes.DWORD),
        ('biClrImportant', wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [('bmiHeader', BITMAPINFOHEADER), ('bmiColors', wintypes.DWORD * 3)]


def grab(path):
    # 屏幕尺寸
    user.GetSystemMetrics.argtypes = [ctypes.c_int]
    w = user.GetSystemMetrics(0)
    h = user.GetSystemMetrics(1)

    hdc_screen = user.GetDC(None)
    hdc_mem = gdi.CreateCompatibleDC(hdc_screen)
    hbm = gdi.CreateCompatibleBitmap(hdc_screen, w, h)
    gdi.SelectObject(hdc_mem, hbm)
    gdi.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, 0, 0, SRCCOPY)

    # 32bpp 自顶向下（负高度）
    stride = ((w * 32 + 31) // 32) * 4
    size = stride * h
    buf = ctypes.create_string_buffer(size)

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h  # top-down
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB
    bmi.bmiHeader.biSizeImage = size

    ok = gdi.GetDIBits(hdc_mem, hbm, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
    if not ok:
        raise RuntimeError('GetDIBits failed: %d' % ctypes.get_last_error())

    gdi.DeleteObject(hbm)
    gdi.DeleteDC(hdc_mem)
    user.ReleaseDC(None, hdc_screen)

    import struct
    import zlib
    raw = buf.raw[:size]
    if path.lower().endswith('.png'):
        # BGRA -> RGB，每行前置 filter byte 0，写最小 PNG
        rows = bytearray()
        for y in range(h):
            rows.append(0)
            line = raw[y * stride:(y + 1) * stride]
            for x in range(w):
                b, g, r = line[x * 4], line[x * 4 + 1], line[x * 4 + 2]
                rows += bytes((r, g, b))
        def chunk(tag, data):
            return (struct.pack('>I', len(data)) + tag + data +
                    struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff))
        png = b'\x89PNG\r\n\x1a\n'
        png += chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
        png += chunk(b'IDAT', zlib.compress(bytes(rows), 6))
        png += chunk(b'IEND', b'')
        with open(path, 'wb') as f:
            f.write(png)
    else:
        # BITMAPFILEHEADER (14 bytes) + INFOHEADER + 像素
        fh = struct.pack('<2sIHHI', b'BM', 14 + ctypes.sizeof(BITMAPINFOHEADER) + size,
                         0, 0, 14 + ctypes.sizeof(BITMAPINFOHEADER))
        with open(path, 'wb') as f:
            f.write(fh)
            f.write(bytes(bmi.bmiHeader))
            f.write(raw)
    print('saved %s  %dx%d' % (path, w, h))


def grab_region(path, left, top, right, bottom, scale=1):
    """抓取指定矩形并可选整数放大，输出 PNG。坐标是屏幕绝对像素。"""
    import struct, zlib
    full = grab.__globals__  # noqa
    # 直接复用 grab 的 GDI 逻辑，先抓全屏到内存再裁
    gdi = ctypes.WinDLL('gdi32', use_last_error=True)
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.GetSystemMetrics.argtypes = [ctypes.c_int]
    sw, sh = user.GetSystemMetrics(0), user.GetSystemMetrics(1)
    hdc = user.GetDC(None); mem = gdi.CreateCompatibleDC(hdc)
    hbm = gdi.CreateCompatibleBitmap(hdc, sw, sh); gdi.SelectObject(mem, hbm)
    gdi.BitBlt(mem, 0, 0, sw, sh, hdc, 0, 0, SRCCOPY)
    stride = ((sw * 32 + 31) // 32) * 4
    buf = ctypes.create_string_buffer(stride * sh)
    bmi = BITMAPINFO(); hdr = bmi.bmiHeader
    hdr.biSize = ctypes.sizeof(BITMAPINFOHEADER); hdr.biWidth = sw
    hdr.biHeight = -sh; hdr.biPlanes = 1; hdr.biBitCount = 32
    hdr.biCompression = BI_RGB; hdr.biSizeImage = stride * sh
    gdi.GetDIBits(mem, hbm, 0, sh, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
    gdi.DeleteObject(hbm); gdi.DeleteDC(mem); user.ReleaseDC(None, hdc)

    w, h = right - left, bottom - top
    ow, oh = w * scale, h * scale
    rows = bytearray()
    raw = buf.raw
    for y in range(top, bottom):
        line = raw[y * stride:(y + 1) * stride]
        for _ in range(scale):
            rows.append(0)
            for x in range(left, right):
                b, g, r = line[x * 4], line[x * 4 + 1], line[x * 4 + 2]
                rows += bytes((r, g, b)) * scale
    def chunk(tag, data):
        return (struct.pack('>I', len(data)) + tag + data +
                struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff))
    png = b'\x89PNG\r\n\x1a\n'
    png += chunk(b'IHDR', struct.pack('>IIBBBBB', ow, oh, 8, 2, 0, 0, 0))
    png += chunk(b'IDAT', zlib.compress(bytes(rows), 6))
    png += chunk(b'IEND', b'')
    open(path, 'wb').write(png)
    print('saved %s  %dx%d (region %d,%d-%d,%d scale=%d)' %
          (path, ow, oh, left, top, right, bottom, scale))


if __name__ == '__main__':
    a = sys.argv[1:]
    if len(a) >= 5 and a[1].lstrip('-').isdigit():
        grab_region(a[0], int(a[1]), int(a[2]), int(a[3]), int(a[4]),
                    int(a[5]) if len(a) > 5 else 1)
    else:
        grab(a[0] if a else r'D:\WorkBuddy\soda_re\screen.bmp')
