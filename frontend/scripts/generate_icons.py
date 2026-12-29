#!/usr/bin/env python3
"""Regenerate the ISP CENTRIC app icons — a glossy 3D "network hub" mark.

Everything is drawn at 4x and downsampled with LANCZOS so edges stay smooth:

  public/icons/icon-512.png            rounded icon, transparent corners
  public/icons/icon-192.png            rounded icon, transparent corners
  public/icons/icon-maskable-512.png   full-bleed, art inside the safe zone
  public/icons/icon-maskable-192.png   full-bleed, art inside the safe zone
  public/icons/apple-touch-icon.png    180px full-bleed (iOS rounds it itself)

Run from the repo root:  python frontend/scripts/generate_icons.py
"""

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

OUT = Path(__file__).resolve().parent.parent / "public" / "icons"
SS = 4  # supersample factor

# --- palette ---------------------------------------------------------------
BG_STOPS = [
    (0.00, (42, 27, 94)),    # violet-navy, top-left
    (0.38, (37, 99, 235)),   # royal blue
    (0.72, (8, 145, 178)),   # teal
    (1.00, (34, 211, 238)),  # bright cyan, bottom-right
]
HUB_MID = (56, 189, 248)
HUB_RIM = (3, 105, 161)
SPOKE = (125, 211, 252)

# satellites: (x, y, radius) in 512-space + sphere base colour
SATELLITES = [
    (152, 160, 40, (167, 139, 250)),  # violet
    (370, 132, 32, (96, 165, 250)),   # blue
    (394, 292, 36, (244, 114, 182)),  # pink
    (172, 380, 28, (45, 212, 191)),   # teal
]
HUB = (256, 268, 66)
RING = (152, 56, -18)  # orbit ellipse rx, ry, tilt degrees


def lerp(a, b, t):
    return a + (b - a) * t


def lerp_color(a, b, t):
    return tuple(round(lerp(a[i], b[i], t)) for i in range(3))


def ramp(stops, t):
    t = max(0.0, min(1.0, t))
    for i in range(len(stops) - 1):
        t0, c0 = stops[i]
        t1, c1 = stops[i + 1]
        if t <= t1:
            return lerp_color(c0, c1, (t - t0) / (t1 - t0) if t1 > t0 else 0)
    return stops[-1][1]


def diagonal_gradient(size, stops):
    """Diagonal linear gradient, computed small then upscaled."""
    small = 384
    img = Image.new("RGB", (small, small))
    px = img.load()
    for y in range(small):
        for x in range(small):
            t = (x + y) / (2 * (small - 1))
            px[x, y] = ramp(stops, t)
    return img.resize((size, size), Image.BICUBIC)


def radial_glow(size, cx, cy, radius, color, peak):
    """Soft radial glow — alpha falls off with distance from (cx, cy)."""
    small = 256
    img = Image.new("L", (small, small), 0)
    px = img.load()
    gx, gy, gr = cx / size * small, cy / size * small, radius / size * small
    for y in range(small):
        for x in range(small):
            d = math.hypot(x - gx, y - gy) / gr
            if d < 1:
                px[x, y] = round(peak * (1 - d) ** 1.8)
    tint = Image.new("RGBA", (size, size), color + (255,))
    tint.putalpha(img.resize((size, size), Image.BICUBIC))
    return tint


def sphere(size, base, light=(0.36, 0.30)):
    """Glossy orb: radial shade toward a light point + specular + rim light."""
    small = 256
    shade = Image.new("RGBA", (small, small), (0, 0, 0, 0))
    px = shade.load()
    lx, ly = light
    lp = (lx * small, ly * small)
    center = small / 2
    radius = small / 2 - 2
    light_c = lerp_color(base, (255, 255, 255), 0.72)
    mid_c = lerp_color(base, (255, 255, 255), 0.18)
    rim_c = lerp_color(base, (0, 0, 0), 0.42)
    for y in range(small):
        for x in range(small):
            edge = math.hypot(x - center, y - center) / radius
            if edge > 1:
                continue
            d = min(1.0, math.hypot(x - lp[0], y - lp[1]) / (radius * 1.35))
            if d < 0.55:
                col = lerp_color(light_c, mid_c, d / 0.55)
            else:
                col = lerp_color(mid_c, rim_c, (d - 0.55) / 0.45)
            # ambient occlusion around the rim for depth
            col = lerp_color(col, rim_c, max(0.0, (edge - 0.72) / 0.28) * 0.35)
            px[x, y] = col + (255,)
    orb = shade.resize((size, size), Image.BICUBIC)

    spec = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(spec)
    sw, sh = size * 0.26, size * 0.15
    sx, sy = lx * size, ly * size
    draw.ellipse([sx - sw / 2, sy - sh / 2, sx + sw / 2, sy + sh / 2], fill=(255, 255, 255, 220))
    spec = spec.filter(ImageFilter.GaussianBlur(size * 0.02))
    return Image.alpha_composite(orb, spec)


def soft_shadow(canvas, cx, cy, rx, ry, blur, alpha):
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=(4, 10, 30, alpha))
    return Image.alpha_composite(canvas, layer.filter(ImageFilter.GaussianBlur(blur)))


def glow_beam(canvas, x0, y0, x1, y1, width, color):
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw.line([x0, y0, x1, y1], fill=color + (110,), width=round(width * 2.6))
    blurred = layer.filter(ImageFilter.GaussianBlur(width))
    ImageDraw.Draw(blurred).line([x0, y0, x1, y1], fill=color + (215,), width=round(width * 0.62))
    return Image.alpha_composite(canvas, blurred)


def rounded_mask(size, radius):
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return mask


def artwork(size, margin=1.0, bleed=False):
    """Draw the icon at `size` px. `margin` scales artwork toward the centre
    (maskable safe zone); `bleed` keeps square corners instead of rounding."""
    s = size / 512  # artwork is authored in a 512 space
    k = s * SS
    big = size * SS
    cx, cy = big / 2, big / 2
    canvas = Image.new("RGBA", (big, big), (0, 0, 0, 0))

    def at(x, y):
        return (cx + (x * s * SS - cx) * margin, cy + (y * s * SS - cy) * margin)

    # background — diagonal gradient + corner glows for depth
    bg = diagonal_gradient(big, BG_STOPS).convert("RGBA")
    bg = Image.alpha_composite(bg, radial_glow(big, big * 0.16, big * 0.12, big * 0.85, (196, 181, 253), 60))
    bg = Image.alpha_composite(bg, radial_glow(big, big * 0.5, big * 0.52, big * 0.52, (103, 232, 249), 72))
    bg = Image.alpha_composite(bg, radial_glow(big, big * 0.96, big * 1.0, big * 0.8, (2, 6, 23), 90))
    canvas = Image.alpha_composite(canvas, bg)

    # orbit ring, tilted — drawn behind the orbs
    ring_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    rx, ry, tilt = RING
    hx, hy = at(*HUB[:2])
    ImageDraw.Draw(ring_layer).ellipse(
        [hx - rx * k * margin, hy - ry * k * margin, hx + rx * k * margin, hy + ry * k * margin],
        outline=(255, 255, 255, 88),
        width=round(3 * k),
    )
    ring_layer = ring_layer.rotate(tilt, resample=Image.BICUBIC, center=(hx, hy))
    canvas = Image.alpha_composite(canvas, ring_layer.filter(ImageFilter.GaussianBlur(0.6 * SS)))

    # beams from the hub to each satellite
    for x, y, r, color in SATELLITES:
        sx, sy = at(x, y)
        canvas = glow_beam(canvas, hx, hy, sx, sy, 10 * k, lerp_color(SPOKE, color, 0.45))

    # satellites — shadow then orb
    for x, y, r, color in SATELLITES:
        sx, sy = at(x, y)
        rr = r * k * margin
        canvas = soft_shadow(canvas, sx + rr * 0.10, sy + rr * 0.34, rr * 0.92, rr * 0.42, rr * 0.32, 120)
        orb = sphere(round(rr * 2), color)
        canvas.alpha_composite(orb, (round(sx - rr), round(sy - rr)))

    # hub — bigger orb with its own glow + shadow
    hr = HUB[2] * k * margin
    canvas = soft_shadow(canvas, hx + hr * 0.10, hy + hr * 0.36, hr * 0.95, hr * 0.4, hr * 0.34, 140)
    halo = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(halo).ellipse([hx - hr * 1.5, hy - hr * 1.5, hx + hr * 1.5, hy + hr * 1.5], fill=(125, 211, 252, 60))
    canvas = Image.alpha_composite(canvas, halo.filter(ImageFilter.GaussianBlur(hr * 0.45)))
    hub = sphere(round(hr * 2), HUB_MID)
    # deepen the hub gradient with the pre-mixed shades
    rim = lerp_color(HUB_RIM, (255, 255, 255), 0.0)
    canvas.alpha_composite(hub, (round(hx - hr), round(hy - hr)))
    ring = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(ring).ellipse([hx - hr, hy - hr, hx + hr, hy + hr], outline=rim + (160,), width=round(2.4 * k))
    canvas = Image.alpha_composite(canvas, ring)

    # glassy sweep across the top for the 3D finish
    gloss = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(gloss).ellipse([-big * 0.25, -big * 0.45, big * 0.75, big * 0.28], fill=(255, 255, 255, 34))
    canvas = Image.alpha_composite(canvas, gloss.filter(ImageFilter.GaussianBlur(14 * SS)))

    # soft inner edge so the rounded face reads as a raised glass tile
    if not bleed:
        edge = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        inset = 1.5 * SS
        ImageDraw.Draw(edge).rounded_rectangle(
            [inset, inset, big - 1 - inset, big - 1 - inset],
            radius=big * 0.225 - inset,
            outline=(255, 255, 255, 60),
            width=round(2 * SS),
        )
        canvas = Image.alpha_composite(canvas, edge.filter(ImageFilter.GaussianBlur(0.9 * SS)))

    if not bleed:
        canvas.putalpha(Image.composite(canvas.split()[3], Image.new("L", canvas.size, 0), rounded_mask(big, round(big * 0.225))))
    return canvas.resize((size, size), Image.LANCZOS)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    targets = [
        ("icon-512.png", 512, 1.0, False),
        ("icon-192.png", 192, 1.0, False),
        ("icon-maskable-512.png", 512, 0.72, True),
        ("icon-maskable-192.png", 192, 0.72, True),
        ("apple-touch-icon.png", 180, 0.9, True),
    ]
    for name, size, margin, bleed in targets:
        path = OUT / name
        artwork(size, margin=margin, bleed=bleed).save(path)
        print(f"wrote {path} ({size}x{size})")


if __name__ == "__main__":
    main()
