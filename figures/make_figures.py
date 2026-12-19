#!/usr/bin/env python3
"""Generate cover + 3 writeup figures (PIL, no other deps)."""
import os
from PIL import Image, ImageDraw, ImageFont

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)))
BG, INK, ACC, MUT = (16, 24, 40), (240, 244, 248), (64, 196, 255), (150, 165, 185)


def font(size, bold=False):
    names = ["DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"]
    for base in ("/usr/share/fonts/truetype/dejavu/", "/usr/share/fonts/"):
        for name in names:
            path = base + name
            if os.path.exists(path):
                return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def canvas(w, h, title, subtitle=""):
    img = Image.new("RGB", (w, h), BG)
    d = ImageDraw.Draw(img)
    d.text((48, 36), title, font=font(44, True), fill=INK)
    if subtitle:
        d.text((48, 96), subtitle, font=font(26), fill=MUT)
    return img, d


def box(d, xy, title, body, fill=(28, 42, 66)):
    d.rounded_rectangle(xy, 18, fill=fill, outline=ACC, width=3)
    x0, y0, x1, _ = xy
    d.text((x0 + 22, y0 + 16), title, font=font(30, True), fill=ACC)
    d.multiline_text((x0 + 22, y0 + 62), body, font=font(23), fill=INK,
                     spacing=6)


def arrow(d, x0, y, x1):
    d.line([(x0, y), (x1, y)], fill=ACC, width=5)
    d.polygon([(x1, y), (x1 - 18, y - 10), (x1 - 18, y + 10)], fill=ACC)


# Cover
img, d = canvas(1600, 900, "CTT Lean Engineer",
                "A stdlib-only agent harness for Physical-Engineering's Last Exam")
box(d, (48, 220, 500, 520), "PLAN", "deliverable contract\nhard constraints\nevidence ledger")
box(d, (575, 220, 1027, 520), "BUILD", "skeleton first\nreproducible calcs\nunits everywhere")
box(d, (1102, 220, 1552, 520), "VERIFY+AUDIT", "fresh context\nstrict defect list\ndeterministic gate")
arrow(d, 500, 370, 570)
arrow(d, 1027, 370, 1097)
lines = sum(1 for _ in open(os.path.join(OUT, "..", "serve.py")))
d.text((48, 600), "%d lines of Python. Zero dependencies. Hard constraints before cost." % lines,
       font=font(32, True), fill=INK)
d.text((48, 670), "Claude Opus 5.5 (Google-sponsored)  ·  Apache-2.0  ·  SimoesCTT",
       font=font(26), fill=MUT)
img.save(os.path.join(OUT, "cover.png"))

# Fig 1 architecture
img, d = canvas(1600, 900, "Architecture: one file, four phases",
                "Copper trigger chain + shared boundary pool; stdlib only")
rows = [
    ("PLAN 12%", "read-only explore; contract, constraints, ledger"),
    ("BUILD 66%", "skeleton deliverable first, then engineering content"),
    ("VERIFY / FIX x2", "fresh context, read-only; defects feed fix rounds"),
    ("AUDIT GATE", "harness-side format/placeholder/contract-path check"),
]
for i, (t, b) in enumerate(rows):
    y = 200 + i * 160
    box(d, (48, y, 1552, y + 130), t, b)
img.save(os.path.join(OUT, "fig1-architecture.png"))

# Fig 2 budget
img, d = canvas(1600, 900, "Where the 6 hours go",
                "Phase deadlines are shares of the task limit; wrap-up is forced, never hoped for")
shares = [("Plan", 0.12), ("Build", 0.66), ("Verify+Fix reserve", 0.22)]
x = 48
for name, share in shares:
    w = int(1504 * share)
    d.rounded_rectangle((x, 300, x + w - 12, 520), 16,
                        fill=(28, 42, 66), outline=ACC, width=3)
    d.text((x + 20, 340), name, font=font(30, True), fill=ACC)
    d.text((x + 20, 400), "%d%%" % round(share * 100), font=font(44, True),
           fill=INK)
    x += w
d.multiline_text((48, 600),
                 "Tool output capped at 12k chars; repeats deduped; context compacted past ~700k.\n"
                 "Read-only calls run as one level; writes are sync barriers. Usage every call.",
                 font=font(27), fill=INK, spacing=10)
img.save(os.path.join(OUT, "fig2-budget.png"))

# Fig 3 organizer template baseline (public manifest, not our score)
rewards = [0.807692, 0.301961, 0, 0.857143, 0.543478, 0.532258, 0.207792, 0,
           0.8063, 0.635659, 0.536585, 0.353437, 0.382609, 0.34937, 0.692462,
           0.461348, 0.315873, 0.315966, 0.285714, 0.675926, 0.516393,
           0.621622, 0.230769, 0.909091, 1, 0.906575, 0, 0, 1]
img, d = canvas(1600, 900, "The failure mode we attack: zeros",
                "Organizer Pi+Opus template dev rewards (public manifest): mean 0.491, 4 of 29 at zero")
rewards.sort()
base, top = 760, 220
for i, r in enumerate(rewards):
    x = 70 + i * 51
    h = int((base - top) * r)
    color = (255, 92, 92) if r == 0 else ACC
    d.rectangle((x, base - h, x + 38, base), fill=color)
d.line([(60, base), (1560, base)], fill=INK, width=3)
mean_y = base - int((base - top) * 0.491)
d.line([(60, mean_y), (1560, mean_y)], fill=(255, 200, 80), width=3)
d.text((70, mean_y - 42), "mean 0.491", font=font(26, True),
       fill=(255, 200, 80))
d.text((70, 800), "Sorted dev-task rewards. Skeleton-first + missing-file check target the red bars.",
       font=font(26), fill=MUT)
img.save(os.path.join(OUT, "fig3-zeros.png"))
print("figures written to", OUT)
