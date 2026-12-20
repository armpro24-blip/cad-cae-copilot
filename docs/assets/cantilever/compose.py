"""Compose the 64 s silent walkthrough from the native viewer and report crops."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent
W, H = 960, 600
BG, INK, SOFT, ACCENT = '#0b111b', '#f4f8fc', '#c5d4e5', '#69e6d2'
COLD = '#111111'
scenes = [
    ('CAD / CAE COPILOT', 'How far will 50 N bend this beam?', 'motion', 'Fixed on the left. Loaded on the right.'),
    ('EDITABLE CAD', 'Build a 100 × 20 × 10 mm beam', 'cad', 'Al 6061-T6   /   One solid'),
    ('LOAD CASE', 'Clamp one end. Load the other.', 'bound', '50 N total across the free end'),
    ('APPROVAL', 'The solver waits for approval', 'approval', 'Review the request before running it'),
    ('CALCULIX   /   DISPLACEMENT', 'The free end moves 0.144 mm', 'motion', 'Displacement magnitude   /   1,995 nodes'),
    ('CALCULIX   /   VON MISES', 'Stress peaks near the clamp', 'stress', '14.49 MPa   /   Peak nodal stress'),
    ('ENGINEERING REPORT', 'Where would you refine?', 'report', 'Inspect the mesh near the clamp'),
    ('DECISION', 'Would you make it thinner?', 'decision', 'Check mesh convergence first'),
]


def label(draw, point, text, size, color, bold=False, anchor="lm"):
    font = ImageFont.truetype("seguisb.ttf" if bold else "segoeui.ttf", size)
    x0, _, x1, _ = draw.textbbox(point, text, font, anchor=anchor)
    assert x0 >= 18 and x1 <= W-18, text
    draw.text(point, text, color, font, anchor=anchor)


def frame(index):
    phase, headline, key, footer = scenes[index]
    page = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(page)
    label(draw, (35, 38), phase, 28, ACCENT, True)
    label(draw, (W-35, 38), f"0{index+1}   /   08", 27, SOFT, True, "rm")
    label(draw, (35, 103), headline, 51, INK, True)
    label(draw, (35, 546), footer, 37, INK, True)
    canvas = (0, 153, W, 494)
    bg = {"report": "white", "approval": "#101419"}.get(key, COLD)
    draw.rectangle(canvas, fill=bg)
    def place(name, cx=480, cy=324, width=930, height=331):
        original = Image.open(ROOT / (name + ".png")).convert("RGB")
        image = ImageOps.contain(original, (width, height), Image.Resampling.LANCZOS)
        page.paste(image, (cx-image.width//2, cy-image.height//2))
    if key == 'decision':
        place('motion',240,304,465,249)
        place('stress',720,304,465,249)
        label(draw,(240,455),'Displacement',31,INK,True,'mm')
        label(draw,(720,455),'von Mises stress',31,INK,True,'mm')
        draw.line((480,182,480,465), '#485365', 2)
    elif key == 'bound':
        place('load',480,323,500,330)
        label(draw,(30,211),'FIXED',31,ACCENT,True)
        label(draw,(30,257),'face_001',31,INK)
        label(draw,(930,359),'LOAD',32,ACCENT,True,'rm')
        label(draw,(930,405),'face_002',31,INK,False,'rm')
    elif key == 'approval':
        place(key,width=868,height=292)
    else:
        place(key)
        if key in ('motion', 'stress'):
            label(draw, (35, 205), 'FIXED', 31, SOFT, True)
            label(draw, (925, 442), 'FREE', 31, SOFT, True, 'rm')
    return page


if __name__ == "__main__":
    frames = []
    for i in range(len(scenes)):
        slide = frame(i)
        for tick in range(8):
            part = slide.copy()
            ImageDraw.Draw(part).rectangle((0, H-8, (8*i+tick+1)*W//64-1, H-1), fill=ACCENT)
            frames.append(part.quantize(256, method=Image.Quantize.MEDIANCUT))
    frames[0].save(ROOT / "walkthrough.gif", save_all=True, append_images=frames[1:],
                   loop=0, duration=1000, optimize=False, disposal=1)
