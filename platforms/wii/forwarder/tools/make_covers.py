#!/usr/bin/env python3
"""
Draws the forwarder channel's cover art, in the formats GameTDB publishes and
USB Loader GX shows, for the channel's title ID (00010001-SMDP, so "SMDP"):

    <out>/SMDP.png        3D cover, 176x248 (a case in perspective, transparent around it)
    <out>/2D/SMDP.png     2D cover, 160x224 (the front)
    <out>/full/SMDP.png   full cover, 1024x680 (back, spine and front, flat)
    <out>/disc/SMDP.png   disc, 160x160 (transparent around it)
    <out>/HQ/SMDP.png     full cover at 2048x1360 (for a GameTDB submission)

That is USB Loader GX's own layout (its images folder: sd:/images/, with 2D,
full and disc folders), so the output can be copied to the SD card as is.

    python3 tools/make_covers.py --out art/covers

Everything is drawn from art/logo.png and art/plus-icon.png (the Sonic Mania
Decompilation Plus logo and icon) with fonts from the system (Comfortaa and
Open Sans; on Debian/Ubuntu: apt install fonts-comfortaa fonts-open-sans).
The style follows GameTDB's covers for homebrew (a white band with a curve
at the top of the front and the spine) without any Nintendo logo, rating
mark or game screenshot. Needs Pillow and NumPy.
"""

from __future__ import annotations

import argparse
import math
from contextlib import contextmanager
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

#: The channel's ID in USB Loader GX and GameTDB (the title ID's last half).
TITLE_ID = "SMDP"

ART = Path(__file__).resolve().parent.parent / "art"

# Full cover layout (GameTDB's 1024x680 Wii cases): back, spine, front.
FULL_SIZE = (1024, 680)
BACK_WIDTH = 488
SPINE_WIDTH = 52
FRONT_WIDTH = FULL_SIZE[0] - BACK_WIDTH - SPINE_WIDTH  # 484

#: Everything is drawn this many times larger, then scaled down (see drawing_scale()).
SCALE = 2

# Colours.
BACKGROUND_TOP = (24, 27, 34)
BACKGROUND_BOTTOM = (6, 7, 10)
BAND = (255, 255, 255)
BAND_SHADOW = (205, 210, 216)
HOMEBREW_BLUE = (41, 171, 226)
TEXT = (236, 238, 242)
TEXT_DIM = (150, 156, 166)
PLUS_GREEN = (106, 190, 69)
ACCENTS = [(230, 37, 42), (106, 190, 69), (47, 84, 166)]  # The logo's red, green and blue tiles.

REPOSITORY = "github.com/pustal/Sonic-Mania-Decompilation-Plus"


# --- Fonts ---------------------------------------------------------------------

FONT_CANDIDATES = {
    "title": ["Comfortaa-Bold.ttf", "Comfortaa[wght].ttf", "DejaVuSans-Bold.ttf"],
    "bold": ["OpenSans-Bold.ttf", "OpenSans[wdth,wght].ttf", "DejaVuSans-Bold.ttf"],
    "regular": ["OpenSans-Regular.ttf", "OpenSans[wdth,wght].ttf", "DejaVuSans.ttf"],
}
FONT_FOLDERS = [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path.home() / ".fonts",
                Path("/Library/Fonts"), Path.home() / "Library/Fonts"]
_font_paths: dict[str, Path] = {}


def font(kind: str, size: float) -> ImageFont.FreeTypeFont:
    """A font of @p kind ("title", "bold", "regular") at @p size pixels (before SCALE)."""
    if kind not in _font_paths:
        for name in FONT_CANDIDATES[kind]:
            found = next((path for folder in FONT_FOLDERS if folder.exists() for path in folder.rglob(name)), None)
            if found:
                _font_paths[kind] = found
                break
        else:
            raise SystemExit(f"No font found for {kind}: install one of {FONT_CANDIDATES[kind]}")
    loaded = ImageFont.truetype(str(_font_paths[kind]), round(size * SCALE))
    if "[" in _font_paths[kind].name:  # A variable font: pick the weight.
        try:
            loaded.set_variation_by_axes([700 if kind != "regular" else 400] + ([100] if "wdth" in _font_paths[kind].name else []))
        except (OSError, ValueError):
            pass
    return loaded


# --- Drawing helpers --------------------------------------------------------------


def s(value: float) -> int:
    """@p value in output pixels, in drawing pixels."""
    return round(value * SCALE)


@contextmanager
def drawing_scale(scale: int):
    """Draws at @p scale times the output size inside the block (the disc and 3D cover supersample more)."""
    global SCALE
    previous, SCALE = SCALE, scale
    try:
        yield
    finally:
        SCALE = previous


def gradient(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    """A vertical gradient."""
    width, height = size
    t = np.linspace(0.0, 1.0, height)[:, None, None]
    colours = np.array(top)[None, None, :] * (1 - t) + np.array(bottom)[None, None, :] * t
    return Image.fromarray(np.repeat(colours, width, axis=1).astype(np.uint8), "RGB").convert("RGBA")


def tile_pattern(image: Image.Image, spacing: float, alpha: int) -> None:
    """Faint rounded tiles all over @p image, like the logo's letters."""
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    step, size = s(spacing), s(spacing * 0.78)
    for y in range(-step, image.height + step, step):
        for x in range(-step, image.width + step, step):
            draw.rounded_rectangle((x, y, x + size, y + size), radius=s(spacing * 0.16), fill=(255, 255, 255, alpha))
    image.alpha_composite(layer)


def paste_scaled(image: Image.Image, art: Image.Image, width: float, centre: tuple[float, float]) -> tuple[int, int, int, int]:
    """Pastes @p art, @p width wide (output pixels), centred on @p centre; returns where it went (drawing pixels)."""
    w = s(width)
    h = round(art.height * w / art.width)
    scaled = art.resize((w, h), Image.LANCZOS)
    x, y = s(centre[0]) - w // 2, s(centre[1]) - h // 2
    image.alpha_composite(scaled, (x, y))
    return x, y, x + w, y + h


def text(draw: ImageDraw.ImageDraw, position: tuple[float, float], value: str, kind: str, size: float,
         fill: tuple[int, ...], anchor: str = "la") -> None:
    draw.text((s(position[0]), s(position[1])), value, font=font(kind, size), fill=fill, anchor=anchor)


def wrapped(draw: ImageDraw.ImageDraw, position: tuple[float, float], value: str, kind: str, size: float,
            fill: tuple[int, ...], width: float, spacing: float = 1.35) -> float:
    """Draws @p value wrapped to @p width (output pixels); returns the y below it."""
    face = font(kind, size)
    x, y = position
    line = ""
    for word in value.split():
        candidate = f"{line} {word}".strip()
        if draw.textlength(candidate, font=face) > s(width) and line:
            draw.text((s(x), s(y)), line, font=face, fill=fill)
            y += size * spacing
            line = word
        else:
            line = candidate
    if line:
        draw.text((s(x), s(y)), line, font=face, fill=fill)
        y += size * spacing
    return y


def white_band(image: Image.Image, left_y: float, right_y: float) -> None:
    """The white band at the top: its lower edge curves from @p left_y down at the left to @p right_y at the right."""
    width = image.width
    points = [(0, 0), (width, 0)]
    for i in range(65):
        t = i / 64
        # A smooth "S": flat at both ends, as GameTDB's homebrew covers have.
        y = left_y + (right_y - left_y) * (0.5 - 0.5 * math.cos(math.pi * t))
        points.append((width * (1 - t), s(y)))
    shadow = Image.new("RGBA", image.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).polygon([(x, y + s(5)) for x, y in points], fill=BAND_SHADOW + (255,))
    image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(s(3))))
    band = Image.new("RGBA", image.size, (0, 0, 0, 0))
    ImageDraw.Draw(band).polygon(points, fill=BAND + (255,))
    image.alpha_composite(band)


def accent_bar(image: Image.Image, y: float, height: float) -> None:
    """The logo's red, green and blue as a thin bar across @p image."""
    draw = ImageDraw.Draw(image)
    third = image.width / 3
    for i, colour in enumerate(ACCENTS):
        draw.rectangle((round(i * third), s(y), round((i + 1) * third), s(y + height)), fill=colour + (255,))


# --- The cover -----------------------------------------------------------------------


def draw_front(logo: Image.Image, icon: Image.Image) -> Image.Image:
    width, height = s(FRONT_WIDTH), s(FULL_SIZE[1])
    image = gradient((width, height), BACKGROUND_TOP, BACKGROUND_BOTTOM)
    tile_pattern(image, 34, 7)
    white_band(image, 92, 52)
    draw = ImageDraw.Draw(image)
    text(draw, (FRONT_WIDTH - 22, 44), "Homebrew", "title", 28, HOMEBREW_BLUE, "rs")
    paste_scaled(image, logo, 430, (FRONT_WIDTH / 2, 262))
    paste_scaled(image, icon, 128, (FRONT_WIDTH / 2, 440))
    accent_bar(image, 600, 5)
    text(draw, (FRONT_WIDTH / 2, 628), "Wii Menu channel", "bold", 17, TEXT, "mm")
    text(draw, (FRONT_WIDTH / 2, 652), "Unofficial fan project · needs your own Sonic Mania data", "regular", 11.5, TEXT_DIM, "mm")
    return image


def draw_spine() -> Image.Image:
    width, height = s(SPINE_WIDTH), s(FULL_SIZE[1])
    image = gradient((width, height), BACKGROUND_TOP, BACKGROUND_BOTTOM)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, width, s(110)), fill=BAND + (255,))
    # "Homebrew" in the white part, reading from top to bottom like the title.
    tab = Image.new("RGBA", (s(110), s(SPINE_WIDTH)), (0, 0, 0, 0))
    ImageDraw.Draw(tab).text((tab.width / 2, tab.height / 2), "Homebrew", font=font("title", 17), fill=HOMEBREW_BLUE, anchor="mm")
    tab = tab.rotate(-90, expand=True)
    image.alpha_composite(tab, ((width - tab.width) // 2, 0))
    # The title, reading from top to bottom.
    label = Image.new("RGBA", (s(520), s(SPINE_WIDTH)), (0, 0, 0, 0))
    label_draw = ImageDraw.Draw(label)
    title_font, plus_font = font("bold", 21), font("bold", 21)
    main = "SONIC MANIA DECOMPILATION "
    main_width = label_draw.textlength(main, font=title_font)
    total = main_width + label_draw.textlength("PLUS", font=plus_font)
    x0 = (label.width - total) / 2
    label_draw.text((x0, label.height / 2), main, font=title_font, fill=TEXT, anchor="lm")
    label_draw.text((x0 + main_width, label.height / 2), "PLUS", font=plus_font, fill=PLUS_GREEN, anchor="lm")
    rotated = label.rotate(-90, expand=True)
    image.alpha_composite(rotated, ((width - rotated.width) // 2, s(124)))
    accent_bar(image, 600, 5)
    text(draw, (SPINE_WIDTH / 2, 640), TITLE_ID, "bold", 11, TEXT_DIM, "mm")
    return image


def draw_back(logo: Image.Image) -> Image.Image:
    width, height = s(BACK_WIDTH), s(FULL_SIZE[1])
    image = gradient((width, height), BACKGROUND_TOP, BACKGROUND_BOTTOM)
    tile_pattern(image, 34, 5)
    draw = ImageDraw.Draw(image)
    margin, column = 34, BACK_WIDTH - 68
    paste_scaled(image, logo, 300, (BACK_WIDTH / 2, 62))
    y = 118.0
    y = wrapped(draw, (margin, y), "Sonic Mania, decompiled and extended, straight from the Wii Menu. "
                "This channel starts the Homebrew Channel copy of the game from your SD card or USB drive, "
                "so updating the game never needs a new channel.", "regular", 14, TEXT, column)
    y += 12
    text(draw, (margin, y), "Plus", "title", 20, PLUS_GREEN)
    y += 32
    features = [
        "Sonic the Hedgehog, Sonic 2 and Sonic CD next to Sonic Mania, from your own data packs",
        "Sonic Nexus, Christian Whitehead's 2008 fan game",
        "The Plus menu: switch games, achievements, settings",
        "Save slots, Sonic Origins' modes, Mania's music and remixes for the retro games",
        "Wii Remotes and GameCube controllers: the first one used plays as player 1",
    ]
    for feature in features:
        draw.ellipse((s(margin + 2), s(y + 6), s(margin + 9), s(y + 13)), fill=HOMEBREW_BLUE + (255,))
        y = wrapped(draw, (margin + 18, y), feature, "regular", 13, TEXT, column - 18, 1.3) + 6
    y += 8
    text(draw, (margin, y), "Getting started", "title", 20, HOMEBREW_BLUE)
    y += 32
    steps = [
        "Copy the release's apps folder to an SD card or USB drive.",
        "Put Data.rsdk from your own copy of Sonic Mania in RSDKv5 on the same device.",
        "Install this channel's WAD, then start it from the Wii Menu.",
    ]
    for number, step in enumerate(steps, 1):
        text(draw, (margin + 4, y), str(number), "bold", 14, HOMEBREW_BLUE)
        y = wrapped(draw, (margin + 22, y), step, "regular", 13, TEXT, column - 22, 1.3) + 6
    accent_bar(image, 600, 5)
    text(draw, (BACK_WIDTH / 2, 626), REPOSITORY, "bold", 12.5, TEXT, "mm")
    text(draw, (BACK_WIDTH / 2, 648), "No game data included. Not affiliated with or endorsed by SEGA or Nintendo.",
         "regular", 10, TEXT_DIM, "mm")
    return image


def draw_full(logo: Image.Image, icon: Image.Image) -> tuple[Image.Image, Image.Image, Image.Image]:
    """The full cover (drawing size) and its front and spine."""
    back, spine, front = draw_back(logo), draw_spine(), draw_front(logo, icon)
    full = Image.new("RGBA", (s(FULL_SIZE[0]), s(FULL_SIZE[1])))
    full.paste(back, (0, 0))
    full.paste(spine, (s(BACK_WIDTH), 0))
    full.paste(front, (s(BACK_WIDTH + SPINE_WIDTH), 0))
    return full, front, spine


# --- 3D cover ------------------------------------------------------------------------------


def perspective_coefficients(target: list[tuple[float, float]], source: list[tuple[float, float]]) -> list[float]:
    """Image.transform() PERSPECTIVE coefficients mapping the @p target quad (output) to the @p source quad (input)."""
    rows, values = [], []
    for (x, y), (u, v) in zip(target, source):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y])
        values += [u, v]
    return list(np.linalg.solve(np.array(rows, dtype=float), np.array(values, dtype=float)))


def warp(image: Image.Image, quad: list[tuple[float, float]], size: tuple[int, int]) -> Image.Image:
    """@p image mapped onto @p quad (top-left, top-right, bottom-right, bottom-left) in a transparent @p size canvas."""
    w, h = image.size
    coefficients = perspective_coefficients(quad, [(0, 0), (w, 0), (w, h), (0, h)])
    warped = image.transform(size, Image.PERSPECTIVE, coefficients, Image.BICUBIC)
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).polygon(quad, fill=255)
    warped.putalpha(Image.fromarray(np.minimum(np.asarray(warped.split()[3]), np.asarray(mask))))
    return warped


def draw_3d(front: Image.Image, spine: Image.Image) -> Image.Image:
    """A case standing slightly turned, as GameTDB's 3D covers show it (176x248)."""
    k = 4  # Supersampling.
    size = (176 * k, 248 * k)

    def q(points):
        return [(x * k, y * k) for x, y in points]

    front_quad = q([(19, 4), (166, 13), (166, 222), (19, 234)])
    spine_quad = q([(9, 9), (19, 4), (19, 234), (9, 229)])
    case = Image.new("RGBA", size, (0, 0, 0, 0))
    # The case's white plastic, a little larger than the cover, then the cover in it.
    plastic = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(plastic).polygon(q([(8, 8), (19, 3), (167, 12), (167, 223), (19, 235), (8, 230)]), fill=(242, 243, 245, 255))
    shadow = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).polygon(q([(11, 13), (22, 8), (170, 17), (170, 228), (22, 240), (11, 235)]), fill=(0, 0, 0, 110))
    case.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(3 * k)))
    case.alpha_composite(plastic)
    inset_front = q([(20.5, 5.5), (165, 14.2), (165, 220.8), (20.5, 232.5)])
    case.alpha_composite(warp(front, inset_front, size))
    darker_spine = Image.blend(spine, Image.new("RGBA", spine.size, (0, 0, 0, 255)), 0.18)
    case.alpha_composite(warp(darker_spine, q([(9.8, 10), (19, 5.5), (19, 232.5), (9.8, 228)]), size))
    # A soft gloss across the front.
    gloss = Image.new("RGBA", size, (0, 0, 0, 0))
    gloss_draw = ImageDraw.Draw(gloss)
    gloss_draw.polygon(q([(20.5, 5.5), (165, 14.2), (165, 60), (20.5, 120)]), fill=(255, 255, 255, 22))
    case.alpha_composite(gloss.filter(ImageFilter.GaussianBlur(6 * k)))
    return case.resize((176, 248), Image.LANCZOS)


# --- Disc --------------------------------------------------------------------------------------


def draw_disc(logo: Image.Image, icon: Image.Image) -> Image.Image:
    """The disc (160x160): the cover's colours, the logo across, the hub in the middle."""
    k = 4
    size = 160 * k
    centre = size / 2
    disc = gradient((size, size), BACKGROUND_TOP, BACKGROUND_BOTTOM)
    with drawing_scale(k):
        tile_pattern(disc, 12, 9)
        paste_scaled(disc, logo, 112, (80, 38))
        accent_bar(disc, 112, 1.5)
        paste_scaled(disc, icon, 24, (80, 132))
    draw = ImageDraw.Draw(disc)
    # The hub: a clear ring and the hole.
    for radius, fill in ((24 * k, (170, 176, 184, 255)), (19 * k, (215, 220, 226, 255)), (9 * k, (0, 0, 0, 0))):
        draw.ellipse((centre - radius, centre - radius, centre + radius, centre + radius), fill=fill)
    mask = Image.new("L", (size, size), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.ellipse((2 * k, 2 * k, size - 2 * k, size - 2 * k), fill=255)
    mask_draw.ellipse((centre - 9 * k, centre - 9 * k, centre + 9 * k, centre + 9 * k), fill=0)
    disc.putalpha(mask)
    # A thin rim.
    rim = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(rim).ellipse((2 * k, 2 * k, size - 2 * k, size - 2 * k), outline=(120, 126, 136, 255), width=2 * k)
    disc.alpha_composite(rim)
    return disc.resize((160, 160), Image.LANCZOS)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=ART / "covers", help="folder to write (USB Loader GX's images layout)")
    args = parser.parse_args()

    logo = Image.open(ART / "logo.png").convert("RGBA")
    icon = Image.open(ART / "plus-icon.png").convert("RGBA")
    full, front, spine = draw_full(logo, icon)

    outputs = {
        f"{TITLE_ID}.png": draw_3d(front, spine),
        f"2D/{TITLE_ID}.png": front.resize((160, 224), Image.LANCZOS).convert("RGB"),
        f"full/{TITLE_ID}.png": full.resize(FULL_SIZE, Image.LANCZOS).convert("RGB"),
        f"disc/{TITLE_ID}.png": draw_disc(logo, icon),
        f"HQ/{TITLE_ID}.png": full.resize((FULL_SIZE[0] * 2, FULL_SIZE[1] * 2), Image.LANCZOS).convert("RGB"),
    }
    for relative, image in outputs.items():
        path = args.out / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        image.save(path, optimize=True)
        print(f"{path}: {image.width}x{image.height}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
