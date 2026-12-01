"""Renders briefs/demo-clip.mp4: a 16 second, 1080x1920 animated compound-interest explainer (original artwork).
Usage: python scripts/render_demo_clip.py LOGO.png OUT.mp4   (needs Pillow and ffmpeg)"""
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

W, H, FPS, DUR = 1080, 1920, 30, 16
FONT = "/System/Library/Fonts/Helvetica.ttc"
GOLD, WHITE, SOFT = (255, 201, 77), (245, 247, 250), (150, 170, 200)
BARS = [(10000, "Start", "$10,000"), (19672, "10 years", "about $19,700"),
        (38697, "20 years", "about $38,700"), (76123, "30 years", "about $76,100")]


def font(size, bold=True):
    return ImageFont.truetype(FONT, size, index=1 if bold else 0)


def ease(t):
    return 1 - (1 - max(0.0, min(1.0, t))) ** 3


def centred(d, y, text, fnt, fill, cx=W / 2):
    d.text((cx - d.textlength(text, font=fnt) / 2, y), text, font=fnt, fill=fill)


def make_logo(path):
    logo = Image.open(path).convert("RGBA").resize((200, 200))
    mask = Image.new("L", (200, 200), 0)
    ImageDraw.Draw(mask).ellipse([4, 4, 196, 196], fill=255)
    logo.putalpha(mask)
    return logo


def frame(i, logo):
    t = i / FPS
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):
        c = int(18 + 22 * y / H)
        d.line([(0, y), (W, y)], fill=(c // 2, c, c + 25))
    img.paste(logo, (440, 90), logo)
    d = ImageDraw.Draw(img)
    p = ease(t / 0.6)
    centred(d, int(380 - 40 * (1 - p)), "Why does money grow", font(76), WHITE)
    centred(d, int(470 - 40 * (1 - p)), "slowly... then fast?", font(76), GOLD)
    if t >= 2:
        centred(d, int(620 + 30 * (1 - ease((t - 2) / 0.6))), "$10,000  |  7% a year  |  30 years",
                font(46, False), SOFT)
    base, maxh, bw, gap = 1640, 600, 190, 40
    x0 = (W - (4 * bw + 3 * gap)) // 2
    d.line([(x0 - 20, base), (W - x0 + 20, base)], fill=SOFT, width=3)
    for k, (val, label, text) in enumerate(BARS):
        p = ease((t - (3.8 + k * 2.3)) / 1.6)
        if p <= 0:
            continue
        h, x = int(maxh * val / BARS[-1][0] * p), x0 + k * (bw + gap)
        d.rounded_rectangle([x, base - h, x + bw, base], radius=18, fill=GOLD if k == 3 else (70, 140, 220))
        centred(d, base + 20, label, font(34), SOFT, x + bw / 2)
        if p > 0.6:
            centred(d, base - h - 52, text, font(34), WHITE, x + bw / 2)
    if t >= 12.5:
        d.rounded_rectangle([90, 730, W - 90, 940], radius=30, fill=(10, 18, 35))
        centred(d, 765, "Interest earning interest", font(62), GOLD)
        centred(d, 855, "is why the curve bends upward.", font(48, False), WHITE)
    return img


def main(logo_path, out):
    logo = make_logo(logo_path)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
           "-r", str(FPS), "-i", "-", "-f", "lavfi", "-i", f"sine=frequency=220:duration={DUR}",
           "-f", "lavfi", "-i", f"sine=frequency=330:duration={DUR}", "-filter_complex",
           "[1][2]amix=inputs=2,volume=0.05,afade=t=in:d=1,afade=t=out:st=14.5:d=1.5[a]",
           "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20",
           "-c:a", "aac", "-b:a", "128k", "-t", str(DUR), "-movflags", "+faststart", out]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for i in range(DUR * FPS):
        proc.stdin.write(frame(i, logo).tobytes())
    proc.stdin.close()
    proc.wait()


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
