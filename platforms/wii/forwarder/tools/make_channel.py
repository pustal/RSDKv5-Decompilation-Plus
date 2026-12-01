#!/usr/bin/env python3
"""
Builds the Sonic Mania Decompilation Plus forwarder channel (a WAD) from the
forwarder DOL and two pictures.

    python3 tools/make_channel.py --dol build/forwarder.dol \
        --banner art/banner.png --icon art/icon.png \
        --out build/SonicManiaPlus-Forwarder.wad

What goes in the WAD:
  - content 0, opening.bnr: the Wii Menu banner and icon. A deliberately
    simple one: each layout is a single full-size picture (one texture, one
    material, no TEV stages, so the default "show the texture" setup is used),
    an animation that just holds the picture's alpha, and half a second of
    silent sound.
  - content 1, the forwarder DOL, the boot content. IOS loads it as any
    channel's boot program but starts it at 0x80003400 with address
    translation off, so a branch to the DOL's entry point is added there
    (add_nand_entry()).

Needs Python 3.10+, Pillow and libWiiPy (pip install pillow libWiiPy), and an
Internet connection: the certificate chain every WAD carries is downloaded
from Nintendo's update servers at build time, and the common key is the one
libWiiPy ships with, so neither Nintendo key nor certificate is kept in this
repository. The WAD is fakesigned, as homebrew WADs are, so installing it
needs a WAD manager that accepts fakesigned titles (see ../README.md).

The file formats follow the open-source Wii Banner Player
(jordan-woyak/wii-banner-player) and WiiBrew's notes. Everything is
big-endian.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import struct
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

import libWiiPy
from libWiiPy.archive.lz77 import compress_lz77
from libWiiPy.archive.u8 import IMETHeader, U8Archive, pack_u8
from libWiiPy.title.crypto import encrypt_content, encrypt_title_key
from libWiiPy.title.nus import download_cert_chain

# --- Channel identity --------------------------------------------------------

#: 00010001 (a downloaded channel) + "SMDP" (Sonic Mania Decompilation Plus).
TITLE_ID = "00010001534D4450"
#: The channel's name on the Wii Menu (all languages).
CHANNEL_NAME = "Sonic Mania Plus"
#: IOS58: the IOS the Homebrew Channel uses, with USB 2.0 support.
IOS_TITLE_ID = 0x000000010000003A
#: Region free.
REGION_FREE = 3
#: Normal (shared = 0x8000) content.
CONTENT_TYPE_NORMAL = 0x0001

# Layout sizes the Wii Menu uses for banners and icons.
BANNER_SIZE = (608, 456)
ICON_SIZE = (128, 96)

# --- Small helpers -------------------------------------------------------------


def be16(value: int) -> bytes:
    return struct.pack(">H", value)


def be32(value: int) -> bytes:
    return struct.pack(">I", value)


def f32(value: float) -> bytes:
    return struct.pack(">f", value)


def fixed_name(name: str, length: int) -> bytes:
    """@p name as ASCII, NUL-padded to @p length bytes."""
    data = name.encode("ascii")
    if len(data) > length:
        raise ValueError(f"{name!r} is longer than {length} bytes")
    return data.ljust(length, b"\0")


def pad_to(data: bytes, alignment: int) -> bytes:
    return data + b"\0" * (-len(data) % alignment)


def section(magic: bytes, body: bytes) -> bytes:
    """A layout/animation section: its magic, its size (header included), its body."""
    return magic + be32(8 + len(body)) + body


# --- Texture (TPL, RGB565) -------------------------------------------------------

TPL_MAGIC = 0x0020AF30
GX_TF_RGB565 = 4
GX_CLAMP = 0
GX_LINEAR = 1


def encode_rgb565(image: Image.Image) -> bytes:
    """The picture as GX RGB565: 4x4 pixel tiles, left to right, top to bottom."""
    width, height = image.size
    if width % 4 or height % 4:
        raise ValueError("Texture sizes must be multiples of 4")
    pixels = image.convert("RGB").load()
    out = bytearray()
    for tile_y in range(0, height, 4):
        for tile_x in range(0, width, 4):
            for y in range(tile_y, tile_y + 4):
                for x in range(tile_x, tile_x + 4):
                    r, g, b = pixels[x, y]
                    out += be16(((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3))
    return bytes(out)


def make_tpl(image: Image.Image) -> bytes:
    """A TPL file holding one RGB565 texture, no mipmaps, clamped."""
    width, height = image.size
    image_header_offset = 0x14  # After the file header (0x0C) and the one-entry image table (8).
    data_offset = 0x40          # The image header is 0x24 bytes; the data is 32-byte aligned.
    header = be32(TPL_MAGIC) + be32(1) + be32(0x0C)
    header += be32(image_header_offset) + be32(0)  # Image header, no palette.
    header += be16(height) + be16(width) + be32(GX_TF_RGB565) + be32(data_offset)
    header += be32(GX_CLAMP) + be32(GX_CLAMP) + be32(GX_LINEAR) + be32(GX_LINEAR)
    header += f32(0.0) + bytes([0, 0, 0, 0])  # LOD bias; edge LOD, min LOD, max LOD, unpacked.
    header = header.ljust(data_offset, b"\0")
    return header + encode_rgb565(image)


# --- Layout (BRLYT) ----------------------------------------------------------------

LAYOUT_VERSION = 0x0008
PANE_VISIBLE = 0x01
ORIGIN_CENTER = 4


def pane_fields(name: str, width: float, height: float) -> bytes:
    """The fields shared by pan1 and pic1 (after the section header): a visible pane, centred, opaque, unscaled."""
    data = bytes([PANE_VISIBLE, ORIGIN_CENTER, 0xFF, 0])
    data += fixed_name(name, 0x10) + b"\0" * 8          # Name, user data.
    data += f32(0) + f32(0) + f32(0)                    # Translation.
    data += f32(0) + f32(0) + f32(0)                    # Rotation.
    data += f32(1) + f32(1)                             # Scale.
    data += f32(width) + f32(height)
    return data


def material(name: str, texture_index: int) -> bytes:
    """
    A material showing one texture as is: one texture map, one texture SRT
    (identity), one texture coordinate generator, and nothing else, so the
    layout library's default TEV setup applies: lerp(black, white, texture)
    times the vertex colour, with black = 0 and white = 1.
    """
    data = fixed_name(name, 20)
    data += struct.pack(">4h", 0, 0, 0, 0)              # Colour register 0 ("black").
    data += struct.pack(">4h", 255, 255, 255, 255)      # Colour register 1 ("white").
    data += struct.pack(">4h", 255, 255, 255, 255)      # Colour register 2.
    data += b"\xFF" * 16                                # The four TEV constant colours.
    texture_maps, texture_srts, coordinate_gens = 1, 1, 1
    data += be32(texture_maps | (texture_srts << 4) | (coordinate_gens << 8))
    data += be16(texture_index) + bytes([GX_CLAMP, GX_CLAMP])           # Texture map.
    data += f32(0) + f32(0) + f32(0) + f32(1) + f32(1)                  # SRT: translate, rotate, scale.
    data += bytes([1, 4, 30, 0])  # Coordinate gen: GX_TG_MTX2x4 from GX_TG_TEX0 with GX_TEXMTX0.
    return data


def make_brlyt(width: int, height: int, texture_name: str, picture_name: str, material_name: str) -> bytes:
    """A centred layout with a root pane and one picture filling it."""
    sections = []
    # lyt1: centred, its size.
    sections.append(section(b"lyt1", bytes([1, 0, 0, 0]) + f32(width) + f32(height)))
    # txl1: one texture; name offsets count from just after the count.
    names = texture_name.encode("ascii") + b"\0"
    txl = be16(1) + be16(0) + be32(8) + be32(0) + names
    sections.append(section(b"txl1", pad_to(txl, 4)))
    # mat1: one material; offsets count from the section start (header 8 + count 4 + one offset 4).
    mat = be16(1) + be16(0) + be32(0x10) + material(material_name, 0)
    sections.append(section(b"mat1", pad_to(mat, 4)))
    # The root pane, then its child picture.
    sections.append(section(b"pan1", pane_fields("RootPane", width, height)))
    sections.append(section(b"pas1", b""))
    picture = pane_fields(picture_name, width, height)
    picture += b"\xFF\xFF\xFF\xFF" * 4                  # Vertex colours: white, opaque.
    picture += be16(0) + bytes([1, 0])                  # Material 0, one set of texture coordinates.
    # Corners: top-left, top-right, bottom-left, bottom-right.
    picture += f32(0) + f32(0) + f32(1) + f32(0) + f32(0) + f32(1) + f32(1) + f32(1)
    sections.append(section(b"pic1", picture))
    sections.append(section(b"pae1", b""))
    # grp1: the root group, empty.
    sections.append(section(b"grp1", fixed_name("RootGroup", 0x10) + be16(0) + be16(0)))

    body = b"".join(sections)
    header = b"RLYT" + be16(0xFEFF) + be16(LAYOUT_VERSION) + be32(0x10 + len(body)) + be16(0x10) + be16(len(sections))
    return header + body


# --- Animation (BRLAN) -----------------------------------------------------------------

#: Length of the (looping) animation, in frames.
ANIMATION_FRAMES = 60
#: Pane alpha, as a vertex colour animation target.
TARGET_PANE_ALPHA = 0x10
KEY_HERMITE = 2


def make_brlan(pane_name: str) -> bytes:
    """
    A looping animation that holds @p pane_name fully opaque: one RLVC
    (vertex colour) track on the pane's alpha with two keys at 255. It does
    nothing visible, but gives the Wii Menu a well-formed animation to run.
    """
    keys = b"".join(f32(frame) + f32(255.0) + f32(0.0) for frame in (0.0, float(ANIMATION_FRAMES)))
    entry = bytes([0, TARGET_PANE_ALPHA, KEY_HERMITE, 0]) + be16(2) + be16(0) + be32(0x0C) + keys
    tag = b"RLVC" + bytes([1, 0, 0, 0]) + be32(0x0C) + entry
    animator = fixed_name(pane_name, 20) + bytes([1, 0]) + be16(0) + be32(0x1C) + tag
    # pai1: frames, loop, 0 texture names, 1 animator, its offset table at 0x14 (from the section start).
    pai = be16(ANIMATION_FRAMES) + bytes([1, 0]) + be16(0) + be16(1) + be32(0x14) + be32(0x18) + animator
    body = section(b"pai1", pai)
    return b"RLAN" + be16(0xFEFF) + be16(LAYOUT_VERSION) + be32(0x10 + len(body)) + be16(0x10) + be16(1) + body


# --- Sound (BNS, silent) ----------------------------------------------------------------

BNS_SAMPLE_RATE = 32000
#: Bytes of DSP-ADPCM per channel: 1144 frames of 8 bytes (14 samples each), about half a second.
BNS_CHANNEL_BYTES = 1144 * 8


def make_bns_silence() -> bytes:
    """Half a second of stereo silence as a BNS file (DSP-ADPCM; all-zero frames and coefficients decode to 0)."""
    samples = BNS_CHANNEL_BYTES // 8 * 14
    info = bytes([0, 0, 2, 0])                          # ADPCM, no loop, 2 channels.
    info += be16(BNS_SAMPLE_RATE) + be16(0)
    info += be32(0) + be32(samples)                     # Loop start, sample count.
    info += be32(0x18) + be32(0)                        # Offset of the channel table (from the body start).
    info += be32(0x20) + be32(0x2C)                     # The channel table: where each channel's entry is.
    info += be32(0) + be32(0x38) + be32(0)              # Left: data start, its ADPCM info.
    info += be32(BNS_CHANNEL_BYTES) + be32(0x68) + be32(0)  # Right.
    adpcm_info = b"\0" * 32 + b"\0" * 16                # Coefficients, gain, predictor/scale, history.
    info += adpcm_info * 2
    info_chunk = b"INFO" + be32(8 + len(info)) + info
    data_chunk = b"DATA" + be32(8 + 2 * BNS_CHANNEL_BYTES) + b"\0" * (2 * BNS_CHANNEL_BYTES)
    if len(info_chunk) != 0xA0:
        raise AssertionError("BNS INFO chunk must be 0xA0 bytes")
    info_offset = 0x20
    data_offset = info_offset + len(info_chunk)
    total = data_offset + len(data_chunk)
    header = b"BNS " + be32(0xFEFF0100) + be32(total) + be16(0x20) + be16(2)
    header += be32(info_offset) + be32(len(info_chunk)) + be32(data_offset) + be32(len(data_chunk))
    return header + info_chunk + data_chunk


# --- Banner archives -----------------------------------------------------------------


def imd5(data: bytes) -> bytes:
    """The 32-byte IMD5 header (magic, size, padding, MD5 of the data) followed by the data."""
    return b"IMD5" + be32(len(data)) + b"\0" * 8 + hashlib.md5(data).digest() + data


def write_files(root: Path, files: dict[str, bytes]) -> None:
    for relative, data in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def pack_folder(files: dict[str, bytes]) -> bytes:
    """A U8 archive of @p files (paths relative to its root)."""
    with tempfile.TemporaryDirectory() as folder:
        write_files(Path(folder), files)
        return pack_u8(folder)


def fit_picture(path: Path, size: tuple[int, int]) -> Image.Image:
    """The picture at @p path, scaled to fill @p size exactly (the art is drawn at these sizes already)."""
    image = Image.open(path).convert("RGB")
    if image.size != size:
        image = image.resize(size, Image.LANCZOS)
    return image


def make_layout_bin(name: str, picture: Image.Image) -> bytes:
    """banner.bin / icon.bin: IMD5 + LZ77 + U8 of arc/{blyt,anim,timg}."""
    width, height = picture.size
    texture = f"{name}.tpl"
    pane = f"Pic_{name.capitalize()}"
    files = {
        f"arc/blyt/{name}.brlyt": make_brlyt(width, height, texture, pane, f"Mat_{name.capitalize()}"),
        f"arc/anim/{name}.brlan": make_brlan(pane),
        f"arc/timg/{texture}": make_tpl(picture),
    }
    return imd5(compress_lz77(pack_folder(files)))


def make_opening_bnr(banner: Image.Image, icon: Image.Image) -> bytes:
    """The channel's opening.bnr: the IMET header, then a U8 archive of meta/{banner,icon,sound}.bin."""
    banner_bin = make_layout_bin("banner", banner)
    icon_bin = make_layout_bin("icon", icon)
    sound_bin = imd5(make_bns_silence())
    archive = pack_folder({"meta/banner.bin": banner_bin, "meta/icon.bin": icon_bin, "meta/sound.bin": sound_bin})
    imet = IMETHeader()
    imet.create([len(icon_bin), len(banner_bin), len(sound_bin)],
                [(language, CHANNEL_NAME) for language in range(10)])
    return imet.dump() + archive


# --- Checks -------------------------------------------------------------------------------


def u8_files(archive: bytes) -> dict[str, bytes]:
    """The files of a U8 archive, by path (parsed with libWiiPy)."""
    parsed = U8Archive()
    parsed.load(archive)
    files: dict[str, bytes] = {}
    stack: list[tuple[int, str]] = []  # (end node, path) of the open folders.
    for index, node in enumerate(parsed.u8_node_list):
        while stack and index >= stack[-1][0]:
            stack.pop()
        name = parsed.file_name_list[index]
        prefix = stack[-1][1] if stack else ""
        if node.type == 1:
            stack.append((node.size, f"{prefix}{name}/" if index else ""))
        else:
            files[prefix + name] = parsed.file_data_list[index]
    return files


def check_sections(data: bytes, magic: bytes, expected: list[bytes]) -> None:
    """Walks a BRLYT/BRLAN's sections and checks their order and sizes add up."""
    if data[:4] != magic or struct.unpack(">HHIHH", data[4:16]) != (0xFEFF, LAYOUT_VERSION, len(data), 0x10, len(expected)):
        raise AssertionError(f"bad {magic!r} header")
    offset = 0x10
    for want in expected:
        got, size = data[offset:offset + 4], struct.unpack(">I", data[offset + 4:offset + 8])[0]
        if got != want or size < 8 or size % 4:
            raise AssertionError(f"bad section {got!r} (wanted {want!r}, size {size})")
        offset += size
    if offset != len(data):
        raise AssertionError("sections don't fill the file")


def check_opening_bnr(bnr: bytes) -> None:
    """Re-reads the banner the way the Wii Menu would, to catch mistakes before they reach a console."""
    if bnr[0x40:0x44] != b"IMET" or hashlib.md5(bnr[:0x5F0] + b"\0" * 16).digest() != bnr[0x5F0:0x600]:
        raise AssertionError("bad IMET header")
    meta = u8_files(bnr[0x600:])
    if sorted(meta) != ["meta/banner.bin", "meta/icon.bin", "meta/sound.bin"]:
        raise AssertionError(f"unexpected opening.bnr files: {sorted(meta)}")
    sizes = struct.unpack(">3I", bnr[0x4C:0x58])
    if sizes != (len(meta["meta/icon.bin"]), len(meta["meta/banner.bin"]), len(meta["meta/sound.bin"])):
        raise AssertionError("IMET sizes don't match")
    for name, data in meta.items():
        if data[:4] != b"IMD5" or struct.unpack(">I", data[4:8])[0] != len(data) - 32 or hashlib.md5(data[32:]).digest() != data[16:32]:
            raise AssertionError(f"bad IMD5 header in {name}")
    for name, size in (("banner", BANNER_SIZE), ("icon", ICON_SIZE)):
        packed = meta[f"meta/{name}.bin"][32:]
        if packed[:5] != b"LZ77\x10":
            raise AssertionError(f"{name}.bin is not LZ77")
        files = u8_files(libWiiPy.archive.lz77.decompress_lz77(packed))
        expected = {f"arc/blyt/{name}.brlyt", f"arc/anim/{name}.brlan", f"arc/timg/{name}.tpl"}
        if set(files) != expected:
            raise AssertionError(f"unexpected {name}.bin files: {sorted(files)}")
        check_sections(files[f"arc/blyt/{name}.brlyt"], b"RLYT",
                       [b"lyt1", b"txl1", b"mat1", b"pan1", b"pas1", b"pic1", b"pae1", b"grp1"])
        check_sections(files[f"arc/anim/{name}.brlan"], b"RLAN", [b"pai1"])
        tpl = files[f"arc/timg/{name}.tpl"]
        height, width = struct.unpack(">HH", tpl[0x14:0x18])
        if (width, height) != size or len(tpl) != 0x40 + width * height * 2:
            raise AssertionError(f"bad {name}.tpl")
    sound = meta["meta/sound.bin"][32:]
    if sound[:4] != b"BNS " or struct.unpack(">I", sound[8:12])[0] != len(sound):
        raise AssertionError("bad sound.bin")


# --- WAD -----------------------------------------------------------------------------------


def make_tmd() -> bytes:
    """A TMD with no contents yet (they are added with add_enc_content()); signed later (fakesign)."""
    tmd = be32(0x00010001) + b"\0" * 256 + b"\0" * 60
    tmd += fixed_name("Root-CA00000001-CP00000004", 0x40)
    tmd += bytes([0, 0, 0, 0])                          # TMD version, CRL versions, not vWii.
    tmd += struct.pack(">Q", IOS_TITLE_ID) + bytes.fromhex(TITLE_ID)
    tmd += be32(1) + be16(0) + be16(0) + be16(REGION_FREE)  # Title type, group, pad, region.
    tmd += b"\0" * 16 + b"\0" * 12 + b"\0" * 12 + b"\0" * 18  # Ratings, reserved, IPC mask, reserved.
    tmd += be32(0)                                      # Access rights: none needed.
    tmd += be16(0) + be16(0) + be16(1) + be16(0)        # Version, contents, boot index (the DOL), minor.
    return tmd


def make_ticket(title_key_encrypted: bytes) -> bytes:
    """A version 0 ticket for the title, with every content allowed; signed later (fakesign)."""
    ticket = be32(0x00010001) + b"\0" * 256 + b"\0" * 60
    ticket += fixed_name("Root-CA00000001-XS00000003", 0x40)
    ticket += b"\0" * 60 + bytes([0, 0, 0])             # ECDH data, version 0, reserved.
    ticket += title_key_encrypted + b"\0"               # Title key, unknown.
    ticket += b"\0" * 8 + be32(0)                       # Ticket ID, console ID (any console).
    ticket += bytes.fromhex(TITLE_ID) + b"\xFF\xFF" + be16(0)  # Title ID, unknown, version.
    ticket += be32(0) + be32(0) + bytes([1, 0])         # Permitted titles, mask, export allowed, common key 0.
    ticket += b"\0" * 48 + b"\xFF" * 64 + b"\0" * 2     # Unknown, content access (all), padding.
    ticket += b"\0" * 64                                # Time limits: none.
    if len(ticket) != 0x2A4:
        raise AssertionError("tickets are 0x2A4 bytes")
    return ticket


# --- Boot content ----------------------------------------------------------------------

#: Where a channel's boot program starts: IOS releases the CPU at 0x3400 (0x80003400) with address
#: translation off, whatever the DOL's entry point says (Nintendo's boot program is linked there).
NAND_BOOT_ADDRESS = 0x80003400
#: Bytes of the section added there (one branch; 32 keeps the section cache-line sized).
NAND_BOOT_BYTES = 0x20


def add_nand_entry(dol: bytes) -> bytes:
    """
    @p dol with a tiny text section at 0x80003400 holding one branch to its
    entry point, so that it can be a channel's boot content. libogc's start
    code (crt0) copes with being entered in real mode: it sets the BATs up
    itself, switching translation on (__InitBATS / __realmode), exactly as it
    does when the Homebrew Channel starts a program. The branch is relative,
    so it works with translation off (0x3400 to 0x3F00, physical) too.
    """
    header = bytearray(dol[:0x100])
    offsets = list(struct.unpack(">18I", header[0x00:0x48]))
    addresses = list(struct.unpack(">18I", header[0x48:0x90]))
    sizes = list(struct.unpack(">18I", header[0x90:0xD8]))
    entry = struct.unpack(">I", header[0xE0:0xE4])[0]
    for i in range(18):
        if sizes[i] and addresses[i] < NAND_BOOT_ADDRESS + NAND_BOOT_BYTES and NAND_BOOT_ADDRESS < addresses[i] + sizes[i]:
            raise ValueError("the DOL already uses 0x80003400")
    slot = next((i for i in range(7) if not sizes[i]), None)
    if slot is None:
        raise ValueError("the DOL has no free text section")
    distance = entry - NAND_BOOT_ADDRESS
    if not 0 < distance < 0x2000000:
        raise ValueError("the entry point is out of branch range of 0x80003400")
    code = be32(0x48000000 | (distance & 0x03FFFFFC)).ljust(NAND_BOOT_BYTES, b"\0")  # b entry
    body = pad_to(bytes(dol), 32)
    offsets[slot], addresses[slot], sizes[slot] = len(body), NAND_BOOT_ADDRESS, NAND_BOOT_BYTES
    header[0x00:0x48] = struct.pack(">18I", *offsets)
    header[0x48:0x90] = struct.pack(">18I", *addresses)
    header[0x90:0xD8] = struct.pack(">18I", *sizes)
    return bytes(header) + body[0x100:] + code


def make_wad(contents: list[bytes]) -> bytes:
    title_key = secrets.token_bytes(16)
    title = libWiiPy.title.Title()
    title.load_tmd(make_tmd())
    title.load_ticket(make_ticket(encrypt_title_key(title_key, 0, TITLE_ID)))
    title.load_cert_chain(download_cert_chain())
    for index, content in enumerate(contents):
        digest = str.encode(hashlib.sha1(content).hexdigest())
        title.content.add_enc_content(encrypt_content(content, title_key, index), index, index,
                                      CONTENT_TYPE_NORMAL, len(content), digest)
    title.tmd.content_records = title.content.content_records
    title.fakesign()
    return title.dump_wad()


def check_wad(wad: bytes, contents: list[bytes]) -> None:
    """Loads the WAD back and decrypts each content, comparing it with what went in."""
    title = libWiiPy.title.Title()
    title.load_wad(wad)
    if title.tmd.title_id.upper() != TITLE_ID or title.tmd.boot_index != 1 or not title.get_is_fakesigned():
        raise AssertionError("WAD doesn't load back as built")
    for index, content in enumerate(contents):
        if title.get_content_by_index(index) != content:
            raise AssertionError(f"content {index} doesn't decrypt back")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dol", type=Path, required=True, help="the forwarder DOL")
    parser.add_argument("--banner", type=Path, required=True, help="banner picture (608x456)")
    parser.add_argument("--icon", type=Path, required=True, help="icon picture (128x96)")
    parser.add_argument("--out", type=Path, required=True, help="the WAD to write")
    parser.add_argument("--bnr", type=Path, help="also write opening.bnr here (for inspection)")
    args = parser.parse_args()

    bnr = make_opening_bnr(fit_picture(args.banner, BANNER_SIZE), fit_picture(args.icon, ICON_SIZE))
    check_opening_bnr(bnr)
    if args.bnr:
        args.bnr.write_bytes(bnr)
    contents = [bnr, add_nand_entry(args.dol.read_bytes())]
    wad = make_wad(contents)
    check_wad(wad, contents)
    os.makedirs(args.out.parent, exist_ok=True)
    args.out.write_bytes(wad)
    print(f"{args.out}: {len(wad)} bytes (title {TITLE_ID[:8]}-{bytes.fromhex(TITLE_ID[8:]).decode()}, IOS58)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
