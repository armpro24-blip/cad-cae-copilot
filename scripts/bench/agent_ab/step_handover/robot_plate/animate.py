"""Compose the three registered renders into a looping README figure."""
from pathlib import Path
import json
import sys

from PIL import Image, ImageDraw, ImageFont, ImageOps

BG = "#0c1729"
WHITE = "#f4f8ff"
CYAN = "#5bf1d5"
MUTED = "#bfd2e9"
SIZE = (1200, 620)


def frame(folder, image, title, value, caption, note, fonts):
    canvas = Image.new("RGB", SIZE, BG)
    draw = ImageDraw.Draw(canvas)

    def label(x, y, text, size, color=WHITE, bold=False):
        font = ImageFont.truetype(fonts[int(bold)], size)
        assert draw.textlength(text, font) < SIZE[0] - x
        draw.text((x, y), text, color, font, anchor="lm")

    label(44, 58, title, 36, CYAN, True)
    draw.line((44, 104, 1156, 104), "#344762", 2)
    part = ImageOps.contain(Image.open(folder / image).convert("RGBA"),
                            (780, 396), Image.Resampling.LANCZOS)
    canvas.paste(part, (792 - part.width // 2, 312 - part.height // 2), part)
    label(40, 260, value, 82, WHITE, True)
    label(44, 345, caption, 39, MUTED)
    draw.line((44, 520, 1156, 520), "#344762", 2)
    label(44, 566, note, 35, WHITE)
    return canvas


def compose(folder, geometry, fine, output, fonts):
    g = json.loads(geometry.read_text())
    peak = json.loads(fine.read_text())["peak_mm"]
    panels = [
        frame(folder, "design.png", "01    Robot gripper", f"{g['removed_fraction']:.1%}",
              "less mass", "Four load arms meet at the central mount.", fonts),
        frame(folder, "stock.png", "02    Drilled blank", f"{g['before']['mass_g']:.0f} g",
              "starting mass", "Keep all five mounting rings at full thickness.", fonts),
        frame(folder, "design.png", "03    Cut the profile", f"{g['after']['mass_g']:.0f} g",
              "finished mass", "6 mm cutter   /   3,044 points checked for access.", fonts),
        frame(folder, "displacement.png", "04    Displacement", f"{peak:.4f}",
              "mm at peak", "600 N across four bores    /    0.10 mm limit", fonts),
    ]
    field = panels[-1]
    field.paste(Image.open(folder / "scale.png").convert("RGB").resize((300, 24)), (630, 48))
    d = ImageDraw.Draw(field)
    for x, anchor, text in [(614, "rm", "0"), (948, "lm", f"{peak:.4f} mm")]:
        d.text((x, 59), text, WHITE, ImageFont.truetype(fonts[0], 33), anchor=anchor)

    # A shared palette keeps the fixed camera and the legend stable during wipes.
    strip = Image.new("RGB", (1200, 620 * len(panels)))
    for i, panel in enumerate(panels):
        strip.paste(panel, (0, i * 620))
    palette = strip.quantize(176)
    ramp = Image.open(folder / "scale.png").convert("RGB").resize((80, 1))
    palette.putpalette(palette.getpalette()[:176 * 3] + list(ramp.tobytes()))
    frames, delays = [], []
    for i, panel in enumerate(panels):
        frames.append(panel)
        delays.append([2300, 2400, 2800, 4000][i])
        following = panels[(i + 1) % len(panels)]
        for j in range(1, 13):
            x = 400 + round(780 * j / 13)
            wipe = (panel if j < 7 else following).copy()
            for src, left, right in [(following, 400, x), (panel, x, 1200)]:
                wipe.paste(src.crop((left, 106, right, 518)), (left, 106))
            ImageDraw.Draw(wipe).line((x, 114, x, 510), CYAN, 3)
            frames.append(wipe)
            delays.append(60)
    indexed = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
    indexed[0].save(output, save_all=True, append_images=indexed[1:], loop=0,
                    duration=delays, optimize=False)


if __name__ == "__main__":
    compose(*map(Path, sys.argv[1:5]), sys.argv[5:7])
