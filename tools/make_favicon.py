#!/usr/bin/env python3
"""
Generate the favicon set from the Manifest design tokens.

The mark is the same postmark stamp used for `.brand-mark` in the nav —
ink-navy ground, brass ring, monospace "EP", rotated 8 degrees — so the
browser tab and the header show the same object rather than two things
that merely share a colour.

Everything is drawn at 4x and downsampled, because a 3px ring rasterised
directly at 32px has visibly ragged edges.

    python tools/make_favicon.py
"""

import os

from PIL import Image, ImageDraw, ImageFont

INK = (11, 18, 32, 255)      # --bg
BRASS = (217, 164, 65, 255)  # --brass

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "C:/Windows/Fonts/consolab.ttf",
    "C:/Windows/Fonts/consola.ttf",
]


def load_font(size):
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def draw_mark(size, rounded=True, transparent_bg=False):
    """Render the stamp at `size` pixels square."""
    scale = 4
    canvas = size * scale
    image = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    # Ground
    if not transparent_bg:
        radius = int(canvas * 0.16) if rounded else 0
        if rounded:
            draw.rounded_rectangle([0, 0, canvas - 1, canvas - 1], radius=radius, fill=INK)
        else:
            draw.rectangle([0, 0, canvas - 1, canvas - 1], fill=INK)

    # The stamp is drawn on its own layer so it can be rotated cleanly.
    layer = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    pen = ImageDraw.Draw(layer)

    inset = canvas * 0.16
    width = max(2, int(canvas * 0.045))
    pen.ellipse(
        [inset, inset, canvas - inset, canvas - inset],
        outline=BRASS, width=width,
    )

    font = load_font(int(canvas * 0.32))
    text = "EP"
    box = pen.textbbox((0, 0), text, font=font)
    pen.text(
        ((canvas - (box[2] - box[0])) / 2 - box[0],
         (canvas - (box[3] - box[1])) / 2 - box[1]),
        text, font=font, fill=BRASS,
    )

    layer = layer.rotate(8, resample=Image.BICUBIC, center=(canvas / 2, canvas / 2))
    image.alpha_composite(layer)

    return image.resize((size, size), Image.LANCZOS)


def main():
    os.makedirs(STATIC, exist_ok=True)

    # Multi-resolution .ico for legacy browsers.
    ico_sizes = [16, 32, 48, 64]
    frames = [draw_mark(size) for size in ico_sizes]
    frames[-1].save(
        os.path.join(STATIC, "favicon.ico"),
        format="ICO",
        sizes=[(s, s) for s in ico_sizes],
    )

    # PNG fallbacks and the iOS home-screen icon. Apple ignores
    # transparency and squares off corners, so that one is drawn flat.
    draw_mark(32).save(os.path.join(STATIC, "favicon-32.png"))
    draw_mark(192).save(os.path.join(STATIC, "icon-192.png"))
    draw_mark(512).save(os.path.join(STATIC, "icon-512.png"))
    draw_mark(180, rounded=False).save(os.path.join(STATIC, "apple-touch-icon.png"))

    for name in ("favicon.ico", "favicon-32.png", "icon-192.png",
                 "icon-512.png", "apple-touch-icon.png"):
        path = os.path.join(STATIC, name)
        print(f"  {name:24s} {os.path.getsize(path):>7,} bytes")


if __name__ == "__main__":
    main()
