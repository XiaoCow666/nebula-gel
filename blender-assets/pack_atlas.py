"""Pack 14 Blender 5.3 RGBA renders into one compact WebP sprite atlas for inline H5 embedding."""
import base64
import os
from PIL import Image

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
RENDERS_DIR = os.path.join(OUT_DIR, "renders")

SKIN_ORDER = [
    "moon_glass", "sakura_mist", "abyss_aqua", "amber_gold",
    "aurora_jade", "dusk_violet", "obsidian_lav", "prism_dust",
    "matcha_cream", "strawberry_milk", "cyber_neon", "porcelain_celadon",
    "cosmic_opal", "royal_velvet",
]

TILE = 192
atlas = Image.new("RGBA", (TILE * len(SKIN_ORDER), TILE), (0, 0, 0, 0))

for i, sid in enumerate(SKIN_ORDER):
    p = os.path.join(RENDERS_DIR, f"{sid}.png")
    im = Image.open(p).convert("RGBA")
    # Tight alpha-crop so the 3D orb fills 96% of its tile cleanly
    bbox = im.getbbox()
    if bbox:
        im = im.crop(bbox)
        side = max(im.width, im.height)
        sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        sq.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
        im = sq
    im = im.resize((TILE, TILE), Image.Resampling.LANCZOS)
    atlas.paste(im, (i * TILE, 0))

atlas_path = os.path.join(OUT_DIR, "skins_atlas.webp")
atlas.save(atlas_path, "WEBP", quality=82, method=6)

preview_path = os.path.join(OUT_DIR, "skins_preview_grid.png")
cols, rows = 7, 2
grid = Image.new("RGBA", (cols * 140, rows * 140), (12, 16, 26, 255))
for i in range(len(SKIN_ORDER)):
    tile = atlas.crop((i * TILE, 0, (i + 1) * TILE, TILE)).resize((128, 128), Image.Resampling.LANCZOS)
    r, c = divmod(i, cols)
    grid.paste(tile, (c * 140 + 6, r * 140 + 6), tile)
grid.save(preview_path, "PNG")

with open(atlas_path, "rb") as f:
    raw = f.read()
b64 = base64.b64encode(raw).decode("ascii")
b64_path = os.path.join(OUT_DIR, "atlas-b64.txt")
with open(b64_path, "w", encoding="ascii") as f:
    f.write(b64)

print(f"ATLAS_WEBP={atlas_path} bytes={len(raw)} b64_len={len(b64)}")
print(f"PREVIEW_GRID={preview_path}")
