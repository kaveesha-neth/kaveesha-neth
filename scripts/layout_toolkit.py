"""Normalize toolkit themes and generate narrow variants using Python 3.

The original build_assets.py is unavailable. Preserve authored styling and motion
while deriving pill, text and highlight geometry from shared layout constants.
"""
from pathlib import Path
import re
import xml.etree.ElementTree as ET

ASSETS = Path(__file__).resolve().parents[1] / "assets"
PILL_X, GAP, PILL_Y, PILL_HEIGHT = 150, 7, 8, 30
# canvas width, row height, pill right boundary (narrow rows wrap here)
LAYOUTS = {"desktop": (760, 46, 730), "narrow": (480, 88, 470)}
NS = {"s": "http://www.w3.org/2000/svg"}


def number(value):
    return f"{value:.2f}".rstrip("0").rstrip(".")


def attributes(value):
    return dict(re.findall(r'([\w-]+)="([^"]*)"', value))


def layout(source, mode):
    root = ET.fromstring(source)
    old_row = float(root.get("height")) / 5
    width, row_height, right = LAYOUTS[mode]
    positions = {}
    for row in range(5):
        x, line = PILL_X, 0
        for group in root.findall("s:g", NS):
            rect = group.find("s:rect", NS)
            if group.get("class") != "in" or rect is None or int(float(rect.get("y")) / old_row) != row:
                continue
            pill_width = float(rect.get("width"))
            if mode == "narrow" and x + pill_width > right:
                x, line = PILL_X, line + 1
            assert line < 2 and x + pill_width <= right, "Pills exceed their column"
            positions[(rect.get("x"), rect.get("y"), rect.get("width"))] = (x, row * row_height + PILL_Y + line * (PILL_HEIGHT + 6))
            x += pill_width + GAP

    # Preserve source formatting and CSS rather than reserializing the SVG.
    def tag(match):
        value = match.group()
        attrs = attributes(value)
        updates = {}
        if value.startswith("<svg "):
            updates = {"width": str(width), "height": str(row_height * 5), "viewBox": f"0 0 {width} {row_height * 5}"}
        elif value.startswith("<rect ") and attrs.get("height") == str(PILL_HEIGHT):
            x, y = positions[(attrs["x"], attrs["y"], attrs["width"])]
            updates = {"x": number(x), "y": number(y)}
        elif value.startswith("<text ") and attrs.get("font-size") == "14":
            rect = re.findall(r'<rect [^>]+height="30"[^>]*/>', source[:match.start()])[-1]
            a = attributes(rect)
            x, y = positions[(a["x"], a["y"], a["width"])]
            updates = {"x": number(x + float(a["width"]) / 2), "y": number(y + 20)}
        elif value.startswith("<text "):
            row = int(float(attrs["y"]) / old_row)
            updates = {"y": str(row * row_height + 27)}
            if attrs.get("text-anchor") == "end":
                updates["x"] = str(width - 5)
        elif value.startswith("<circle "):
            row = int(float(attrs["cy"]) / old_row)
            updates = {"cy": str(row * row_height + 23)}
        elif value.startswith("<path "):
            row = round(float(re.search(r'M0 (\d+)', attrs["d"])[1]) / old_row)
            updates = {"d": f"M0 {row * row_height}H{width}"}
        elif value.startswith("<rect ") and attrs.get("height") == root.get("height"):
            updates = {"height": str(row_height * 5)}
        for key, new in updates.items():
            value = re.sub(fr'\b{key}="[^"]*"', f'{key}="{new}"', value)
        return value

    return re.sub(r"<(?:svg|rect|text|circle|path)\b[^>]*>", tag, source)


if __name__ == "__main__":
    for theme in ("dark", "light"):
        path = ASSETS / f"toolkit-{theme}.svg"
        source = layout(path.read_text(encoding="utf-8"), "desktop")
        path.write_text(source, encoding="utf-8", newline="\n")
        (ASSETS / f"toolkit-narrow-{theme}.svg").write_text(layout(source, "narrow"), encoding="utf-8", newline="\n")
