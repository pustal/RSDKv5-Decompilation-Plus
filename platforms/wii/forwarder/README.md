# Wii Menu channel (forwarder)

This channel puts **Sonic Mania Decompilation Plus** on the Wii Menu. It doesn't contain the game. It is a small loader that starts the Homebrew Channel copy, `apps/SonicManiaPlus/boot.dol`. It looks on the SD card first, then on a USB drive (it waits up to 10 seconds for a slow drive). Updating the game is still just a matter of replacing `boot.dol`, with no new channel needed.

The game is started with its own path as `argv[0]`, for example `usb:/apps/SonicManiaPlus/boot.dol`, the same as when the Homebrew Channel launches it. Its data is therefore found the same way: `RSDKv5/` on the device the game started from, plus the other device's `retro/` and `fan/` folders.

If `boot.dol` is missing or damaged, the channel says so. Press any button to go back to the Wii Menu.

| | |
|---|---|
| Title ID | `00010001-SMDP` |
| IOS | 58 (the Homebrew Channel's IOS, with USB 2.0) |
| Region | free |
| Contents | `00000000` opening.bnr (banner, icon, silent sound), `00000001` the forwarder (boot content) |

## ⚠️ Before installing

A channel's banner and icon are loaded by the Wii Menu itself. A broken one can make the Wii Menu crash at startup. This banner is kept as simple as the format allows: one picture per layout, the default material setup and an animation that only holds the alpha. `make_channel.py` re-reads everything it writes before saving the WAD. Even so:

- **Install [Priiloader](https://wiibrew.org/wiki/Priiloader) first**, and have a **BootMii NAND backup**. Priiloader can start the Homebrew Channel, or uninstall titles, even when the Wii Menu won't start.
- If you can, try the WAD first in **Dolphin**, using a NAND dump from your own console (Tools → Install WAD, then Tools → Load Wii System Menu).
- The WAD is **fakesigned**, like every homebrew WAD. Install it with a WAD manager that accepts fakesigned titles, such as YAWM ModMii Edition.

To remove the channel, uninstall title `00010001-SMDP` with the same WAD manager, or delete it in Wii Settings → Data Management → Channels.

## Cover art (USB Loader GX, GameTDB)

`art/covers/` holds cover art for the channel, ID `SMDP`, in the formats GameTDB publishes. The folders follow USB Loader GX's layout, so they can be copied into `sd:/images/` (or wherever its covers folder is set):

| File | Size | What |
|---|---|---|
| `SMDP.png` | 176×248 | 3D cover (a case in perspective, transparent around it) |
| `2D/SMDP.png` | 160×224 | 2D cover (the front) |
| `full/SMDP.png` | 1024×680 | full cover: back, spine and front |
| `disc/SMDP.png` | 160×160 | disc |
| `HQ/SMDP.png` | 2048×1360 | full cover at twice the size, for a GameTDB submission |

`tools/make_covers.py` draws them from `art/logo.png` and `art/plus-icon.png` (`python3 tools/make_covers.py`). It needs Pillow, NumPy, and the Comfortaa and Open Sans fonts. The style follows GameTDB's homebrew covers (a white band at the top), without any Nintendo logo, rating mark or game screenshot.

## Building

You need devkitPPC and libogc, Python 3.10+ with `pip install pillow libWiiPy`, and an Internet connection.

```sh
export DEVKITPRO=/opt/devkitpro DEVKITPPC=/opt/devkitpro/devkitPPC
make        # build/forwarder.dol
make wad    # build/SonicManiaPlus-Forwarder.wad
```

No Nintendo key or certificate is kept in this repository:

- The common key that encrypts the title key comes from libWiiPy.
- The certificate chain is downloaded from Nintendo's update servers by libWiiPy when the WAD is built.

The title key itself is random for each build.

## How it works

- `source/main.c` mounts the SD card or USB drive and reads `boot.dol` into a block reserved at the top of MEM2. All of the game's sections go to MEM1, so nothing it loads can land on that block. It then checks the DOL header: every section must sit inside the file and inside RAM, and the entry point must be in code. Finally it shuts libogc down, turns interrupts off, copies the relocation stub to `0x80001A00` and jumps to it. It also clears the Homebrew Channel's "return to loader" marker at `0x80001804`, so that the game's Exit goes back to the Wii Menu.
- `stub/` is the relocation stub. It is linked on its own at `0x80001A00` and runs with its own stack below `0x80003000`. It copies the DOL's sections over the forwarder, zeroes the bss and syncs the caches. If the DOL was built with libogc, it fills in libogc's `argv` block (behind the `_arg` marker after the entry point), with the strings placed just past the DOL's end. Then it jumps to the game.
- `tools/make_channel.py` builds the banner (BRLYT/BRLAN layouts, RGB565 TPL textures, a silent BNS, IMD5 headers, LZ77, U8 archives and the IMET header). It then builds the TMD and ticket, encrypts the contents and fakesigns the WAD. The formats follow the open-source [Wii Banner Player](https://github.com/jordan-woyak/wii-banner-player) and WiiBrew.
- `art/banner.png` (608×456) and `art/icon.png` (128×96) are made from the Sonic Mania Decompilation Plus header and icon art. Replace them to change the banner.
