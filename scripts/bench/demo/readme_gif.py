"""Compose the README animations from demo/*.webp: python scripts/bench/demo/readme_gif.py"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[3]
SIZE = (1200, 800)
PAPER, BUBBLE, INK, QUIET, GOOD, BAD = "#f6f7f9", "#dfe8f7", "#16202e", "#4d5a6b", "#1d6b3a", "#b3321f"
# picture, seconds, sentence, result, colour of the result
ENGLISH = [
    ("operation-1", 2.4, "Make an L-bracket, 120 × 80 × 80 mm,\n8 mm thick, with four 9 mm holes.", "New part", QUIET),
    ("operation-2", 1.9, "Make the base 12 mm thick.", "Base 8 → 12 mm", QUIET),
    ("operation-3", 1.9, "Open the holes up to 11 mm.", "Holes 9 → 11 mm", QUIET),
    ("operation-4", 1.9, "Add a rib in the corner.", "Rib added", QUIET),
    ("operation-5", 2.4, "Bolt it down and pull the top edge back\nwith 800 N.", "Ready to simulate", QUIET),
    ("check-first", 2.8, "The top may move 0.08 mm at most.\nCheck it, and fix it if it fails.", "Moves 0.101 mm: too much", BAD),
    ("fix", 2.2, "The top may move 0.08 mm at most.\nCheck it, and fix it if it fails.", "Wall 8 → 12 mm", QUIET),
    ("check-second", 3.8, "The top may move 0.08 mm at most.\nCheck it, and fix it if it fails.", "Moves 0.068 mm: within the limit", GOOD),
]
CHINESE = [
    ("做一个 L 形支架，120 × 80 × 80 mm，\n厚 8 mm，开四个 9 mm 的孔。", "新零件"),
    ("底板加厚到 12 mm。", "底板 8 → 12 mm"),
    ("孔扩到 11 mm。", "孔径 9 → 11 mm"),
    ("在拐角加一条筋。", "已加筋"),
    ("用螺栓固定，在顶边向后拉 800 N。", "可以仿真了"),
    ("顶部最多移动 0.08 mm。\n检查一下，不合格就改。", "移动 0.101 mm：超限"),
    ("顶部最多移动 0.08 mm。\n检查一下，不合格就改。", "立板 8 → 12 mm"),
    ("顶部最多移动 0.08 mm。\n检查一下，不合格就改。", "移动 0.068 mm：在限值内"),
]


def frame(picture: str, sentence: str, result: str, colour: str, regular: str, bold: str) -> Image.Image:
    page = Image.new("RGBA", SIZE, PAPER)
    draw = ImageDraw.Draw(page)
    said, got = ImageFont.truetype(regular, 38), ImageFont.truetype(bold, 38)
    box = draw.multiline_textbbox((0, 0), sentence, font=said, spacing=10)
    draw.rounded_rectangle((48, 40, 48 + box[2] + 56, 40 + box[3] + 48), 22, fill=BUBBLE)
    draw.multiline_text((76, 60), sentence, font=said, fill=INK, spacing=10)
    part = Image.open(ROOT / "demo" / f"{picture}.webp").convert("RGBA").resize((800, 600), Image.Resampling.LANCZOS)
    page.alpha_composite(part, (400, 185))
    draw.text((76, 716), result, font=got, fill=colour)
    return page.convert("RGB")


def write(name: str, steps: list[tuple], regular: str, bold: str) -> None:
    frames = [frame(p, said, got, colour, regular, bold) for p, _, said, got, colour in steps]
    frames = [f.quantize(255, dither=Image.Dither.NONE) for f in frames]  # each step gets its own colours
    frames[0].save(ROOT / "docs/assets/images" / name, save_all=True, append_images=frames[1:],
                   duration=[int(s[1] * 1000) for s in steps], loop=0, optimize=True)


if __name__ == "__main__":
    write("say-it.gif", ENGLISH, "segoeui.ttf", "seguisb.ttf")
    write("say-it.zh.gif", [(p, s, said, got, c) for (p, s, _, _, c), (said, got) in zip(ENGLISH, CHINESE, strict=True)],
          "msyh.ttc", "msyhbd.ttc")
