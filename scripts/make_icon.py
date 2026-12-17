# -*- coding: utf-8 -*-
"""生成 Sky弹琴助手 的应用图标（gradient rounded square + music note）。"""
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
S = 1024


def lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def make_base():
    c1, c2, c3 = (79, 140, 255), (124, 92, 255), (56, 189, 248)
    grad = Image.new("RGB", (S, S))
    px = grad.load()
    for y in range(S):
        for x in range(S):
            t = (x + y) / (2 * S)
            if t < 0.55:
                col = lerp(c1, c2, t / 0.55)
            else:
                col = lerp(c2, c3, (t - 0.55) / 0.45)
            px[x, y] = col
    mask = Image.new("L", (S, S), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([24, 24, S - 24, S - 24], radius=216, fill=255)
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)
    return img


def draw_symbol(img):
    d = ImageDraw.Draw(img)
    # 柔光高光
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([-260, -340, 720, 520], fill=(255, 255, 255, 46))
    img.alpha_composite(glow)
    white = (255, 255, 255, 255)
    soft = (255, 255, 255, 210)
    # 双八分音符：两个符头 + 两根符干 + 横梁
    d.ellipse([246, 640, 430, 790], fill=white)
    d.ellipse([604, 590, 788, 740], fill=white)
    d.rounded_rectangle([392, 330, 438, 716], radius=22, fill=white)
    d.rounded_rectangle([752, 280, 798, 666], radius=22, fill=white)
    beam = [(392, 330), (798, 276), (798, 372), (392, 430)]
    d.polygon(beam, fill=white)
    # 小星光点缀
    def star(cx, cy, r, col):
        pts = []
        import math
        for i in range(8):
            ang = math.pi / 4 * i
            rr = r if i % 2 == 0 else r * 0.36
            pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
        d.polygon(pts, fill=col)
    star(258, 300, 52, soft)
    star(820, 810, 40, soft)
    star(190, 500, 26, (255, 255, 255, 170))
    return img


def main():
    WEB.mkdir(exist_ok=True)
    img = draw_symbol(make_base())
    img.resize((256, 256), Image.LANCZOS).save(WEB / "icon.png")
    img.resize((256, 256), Image.LANCZOS).save(WEB / "app.ico", format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("icon written:", WEB / "icon.png", WEB / "app.ico")


if __name__ == "__main__":
    main()
