"""生成「拾文 / WenPick」应用图标。

设计：深墨蓝圆角底 + 扇开的文章页 + 「文」字 + 青蓝「10」徽标（一页十篇）。
运行：python assets/make_icon.py
输出：assets/icon-*.png 与 assets/icon.ico
"""
from __future__ import annotations

import os

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
S = 2048          # 超采样画布
FINAL = 1024      # 输出主图尺寸
FONT_PATH = r"C:\Windows\Fonts\msyhbd.ttc"   # 微软雅黑 Bold
FONT_PATH2 = r"C:\Windows\Fonts\msyh.ttc"


def lerp(c1, c2, t):
    return tuple(int(a + (b - a) * t) for a, b in zip(c1, c2))


def gradient_bg(size: int) -> Image.Image:
    top, bottom = (10, 16, 34), (26, 58, 133)
    img = Image.new("RGB", (size, size))
    px = img.load()
    for y in range(size):
        t = y / (size - 1)
        # 轻微的非线性，底部更亮
        c = lerp(top, bottom, t ** 0.85)
        for x in range(size):
            px[x, y] = c
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    r = int(size * 0.55)
    cx, cy = int(size * 0.78), int(size * 0.85)
    gd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(14, 165, 233, 40))
    img = Image.alpha_composite(img.convert("RGBA"), glow)
    return img


def rounded_mask(size: int, radius: int) -> Image.Image:
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return m


def page_layer(size: int, color=(255, 255, 255, 255)) -> Image.Image:
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle([520, 340, 1560, 1720], radius=90, fill=color)
    return layer


def make() -> Image.Image:
    img = gradient_bg(S)
    img.putalpha(rounded_mask(S, int(S * 0.215)))

    # 页面堆叠（下、右各错开一点，小尺寸也干净）
    for dx, dy, col in ((64, 72, (200, 214, 238, 255)), (32, 36, (226, 235, 249, 255))):
        layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        ImageDraw.Draw(layer).rounded_rectangle(
            [520 + dx, 340 + dy, 1560 + dx, 1720 + dy], radius=90, fill=col
        )
        img = Image.alpha_composite(img, layer)

    # 主页面 + 轻微阴影
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [540, 380, 1580, 1760], radius=90, fill=(0, 0, 0, 90)
    )
    shadow = shadow.filter(__import__("PIL.ImageFilter", fromlist=["GaussianBlur"]).GaussianBlur(40))
    img = Image.alpha_composite(img, shadow)
    img = Image.alpha_composite(img, page_layer(S))

    d = ImageDraw.Draw(img)
    # 页面顶部装饰条
    d.rounded_rectangle([620, 430, 1460, 470], radius=20, fill=(14, 165, 233, 235))

    # 「文」字
    font = ImageFont.truetype(FONT_PATH, 560)
    text = "文"
    box = d.textbbox((0, 0), text, font=font)
    tw, th = box[2] - box[0], box[3] - box[1]
    d.text((1040 - tw / 2 - box[0], 980 - th / 2 - box[1]), text, font=font,
           fill=(18, 34, 84, 255))

    # 正文线条
    bars = ((420, 1330), (330, 1420), (240, 1510))
    for w, y in bars:
        d.rounded_rectangle([1040 - w / 2, y, 1040 + w / 2, y + 34], radius=17,
                            fill=(183, 197, 219, 255))

    # 「10」徽标（一页十篇）
    cx, cy, r = 1490, 1620, 215
    badge = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    bd = ImageDraw.Draw(badge)
    for i in range(r, 0, -1):
        t = i / r
        col = lerp((34, 211, 238), (2, 132, 199), 1 - t) + (255,)
        bd.ellipse([cx - i, cy - i, cx + i, cy + i], fill=col)
    img = Image.alpha_composite(img, badge)
    d = ImageDraw.Draw(img)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 255, 255, 230), width=14)
    f2 = ImageFont.truetype(FONT_PATH2, 190)
    t2 = "10"
    b2 = d.textbbox((0, 0), t2, font=f2)
    d.text((cx - (b2[2] - b2[0]) / 2 - b2[0], cy - (b2[3] - b2[1]) / 2 - b2[1]),
           t2, font=f2, fill=(255, 255, 255, 255))

    return img.resize((FINAL, FINAL), Image.LANCZOS)


def main() -> None:
    icon = make()
    icon.save(os.path.join(HERE, "icon-1024.png"))
    for s in (256, 128, 64, 48, 32, 16):
        icon.resize((s, s), Image.LANCZOS).save(os.path.join(HERE, f"icon-{s}.png"))
    icon.save(os.path.join(HERE, "icon.ico"),
              sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("saved:", HERE)


if __name__ == "__main__":
    main()
