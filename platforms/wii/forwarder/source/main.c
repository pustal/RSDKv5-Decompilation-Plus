/*
 * Sonic Mania Decompilation Plus: Wii Menu channel forwarder.
 *
 * The channel (see ../README.md) holds only this small program. It finds the
 * Homebrew Channel copy of the game, apps/SonicManiaPlus/boot.dol, on the SD
 * card or else on a USB drive, and starts it, so updating the game never needs
 * a new channel.
 *
 * How it starts the game:
 *   1. read the whole DOL into a block reserved at the top of MEM2 (the game's
 *      sections all go to MEM1, so nothing it loads can land on it), check its
 *      header, and put the command line next to it: argv[0] is the DOL's own
 *      path ("usb:/apps/SonicManiaPlus/boot.dol"), which the game uses to pick
 *      the device its data is read from;
 *   2. close the SD/USB drivers and shut libogc down (SYS_SHUTDOWN), turn the
 *      interrupts off;
 *   3. copy the relocation stub (../stub, linked at 0x80001A00) to the free
 *      low-memory area and jump to it: it copies the DOL's sections over this
 *      program, fills in libogc's argv block, and jumps to the game.
 *
 * When the game is missing (or its file is damaged) a message says so, and
 * any button goes back to the Wii Menu.
 */

#include <fat.h>
#include <gccore.h>
#include <ogc/lwp_watchdog.h>
#include <ogc/machine/processor.h>
#include <ogc/usbstorage.h>
#include <sdcard/wiisd_io.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <wiiuse/wpad.h>

#include "stub_bin.h" // stub_bin, stub_bin_size: ../stub, built by the Makefile.

/** Where the game is, on each device (the Homebrew Channel layout). */
#define kDolPath "/apps/SonicManiaPlus/boot.dol"

/** Where the relocation stub runs (stub.ld), and the end of the area it may use. */
#define kStubAddress 0x80001A00u
/*
 * Left alone, and cleared: 0x80001800 is where the Homebrew Channel keeps its
 * "return to the loader" stub, which libogc's exit() jumps to when it finds
 * the "STUBHAXX" marker at 0x80001804. Launched from the Wii Menu there is no
 * such loader, so the marker is wiped (the game's exit then goes back to the
 * Wii Menu), and the relocation stub stays clear of that address (Dolphin
 * also stops emulation when a program jumps there).
 */
#define kLoaderStubAddress 0x80001800u
#define kLoaderStubBytes   0x20u
#define kStubAreaEnd 0x80002E00u // Leaves room for its stack, below 0x80002FF0 (stub.S).

/** RAM the DOL's sections may go to: MEM1 above the low-memory globals, and MEM2. */
#define kMem1Start 0x80003000u
#define kMem1End   0x81800000u
#define kMem2Start 0x90000000u
#define kMem2End   0x94000000u

/** Seconds to wait for a USB drive to answer (some hard drives take a while to spin up). */
#define kUsbWaitSeconds 10

/** Largest DOL accepted (the game's is about 5 MB). */
#define kMaxDolBytes (24u * 1024u * 1024u)

/** A DOL's header (the same as in stub.c). */
typedef struct {
	u32 offset[18];
	u32 address[18];
	u32 size[18];
	u32 bssAddress;
	u32 bssSize;
	u32 entry;
} DolHeader;

/** The relocation stub's entry: the DOL, the command line and its length (see stub.S). */
typedef void (*StubEntry)(const void *dol, const char *commandLine, u32 commandLength);

static void *frameBuffer  = NULL;
static bool consoleReady = false;
static bool sdStarted    = false; // The SD driver was started (MountSd()).
static bool usbStarted   = false; // The USB driver was started (MountUsb()).

/** Turns the screen black, with a text console on it. */
static void InitVideo(void)
{
	VIDEO_Init();
	GXRModeObj *mode = VIDEO_GetPreferredMode(NULL);
	frameBuffer      = MEM_K0_TO_K1(SYS_AllocateFramebuffer(mode));
	VIDEO_Configure(mode);
	VIDEO_SetNextFramebuffer(frameBuffer);
	VIDEO_ClearFrameBuffer(mode, frameBuffer, COLOR_BLACK);
	VIDEO_SetBlack(FALSE);
	VIDEO_Flush();
	VIDEO_WaitVSync();
	if (mode->viTVMode & VI_NON_INTERLACE)
		VIDEO_WaitVSync();
	CON_Init(frameBuffer, 40, 40, mode->fbWidth - 80, mode->xfbHeight - 80, mode->fbWidth * VI_DISPLAY_PIX_SZ);
	consoleReady = true;
}

/** Prints a line on the console. */
static void Say(const char *format, ...)
{
	if (!consoleReady)
		return;
	va_list args;
	va_start(args, format);
	vprintf(format, args);
	va_end(args);
	printf("\n");
}

/** Shows @p message, waits for any button (Wii Remote or GameCube controller), and goes back to the Wii Menu. */
static void FailAndReturn(const char *message)
{
	Say("");
	Say("%s", message);
	Say("");
	Say("Press any button to return to the Wii Menu.");
	WPAD_Init();
	PAD_Init();
	for (;;) {
		WPAD_ScanPads();
		PAD_ScanPads();
		if (WPAD_ButtonsDown(WPAD_CHAN_ALL) || PAD_ButtonsDown(0) || PAD_ButtonsDown(1) || PAD_ButtonsDown(2) || PAD_ButtonsDown(3))
			break;
		VIDEO_WaitVSync();
	}
	WPAD_Shutdown();
	SYS_ResetSystem(SYS_RETURNTOMENU, 0, 0);
	exit(0); // Not reached.
}

/** Mounts the SD card as "sd:". */
static bool MountSd(void)
{
	sdStarted = __io_wiisd.startup();
	return sdStarted && __io_wiisd.isInserted() && fatMountSimple("sd", &__io_wiisd);
}

/** Mounts a USB drive as "usb:", waiting up to kUsbWaitSeconds for it. */
static bool MountUsb(void)
{
	const u64 deadline = gettime() + secs_to_ticks(kUsbWaitSeconds);
	while (gettime() < deadline) {
		usbStarted = __io_usbstorage.startup() || usbStarted;
		if (usbStarted && __io_usbstorage.isInserted())
			return fatMountSimple("usb", &__io_usbstorage);
		usleep(250 * 1000);
	}
	return false;
}

/** True when [@p address, @p address + @p size) is inside RAM the game may use. */
static bool FitsInRam(u32 address, u32 size)
{
	const u32 end = address + size;
	if (end < address)
		return false; // Wraps around.
	return (address >= kMem1Start && end <= kMem1End) || (address >= kMem2Start && end <= kMem2End);
}

/**
 * True when @p dol (@p size bytes) looks like a DOL this can start: every
 * section inside the file and inside RAM, nothing on top of the stub, and the
 * entry point inside a text section.
 */
static bool IsValidDol(const u8 *dol, u32 size)
{
	if (size < sizeof(DolHeader))
		return false;
	const DolHeader *header = (const DolHeader *)dol;
	bool entryInText        = false;
	for (int i = 0; i < 18; ++i) {
		const u32 length = header->size[i];
		if (!length)
			continue;
		if (header->offset[i] < sizeof(DolHeader) || header->offset[i] > size || length > size - header->offset[i])
			return false;
		if (!FitsInRam(header->address[i], length))
			return false;
		if (i < 7 && header->entry >= header->address[i] && header->entry < header->address[i] + length)
			entryInText = true;
	}
	if (header->bssSize && !FitsInRam(header->bssAddress, header->bssSize))
		return false;
	return entryInText;
}

/** Reads @p path into a 32-byte aligned block taken from the top of MEM2; null (with @p size 0) when it can't. */
static u8 *ReadToMem2(const char *path, u32 *size)
{
	*size      = 0;
	FILE *file = fopen(path, "rb");
	if (!file)
		return NULL;
	fseek(file, 0, SEEK_END);
	const long length = ftell(file);
	fseek(file, 0, SEEK_SET);
	if (length <= 0 || (u32)length > kMaxDolBytes) {
		fclose(file);
		return NULL;
	}

	// Taken from the arena's top, so nothing libogc allocates later can use it.
	const u32 top   = (u32)SYS_GetArena2Hi();
	const u32 block = (top - (u32)length) & ~31u;
	if (block < (u32)SYS_GetArena2Lo()) {
		fclose(file);
		return NULL;
	}
	SYS_SetArena2Hi((void *)block);

	u8 *data = (u8 *)block;
	if (fread(data, 1, (size_t)length, file) != (size_t)length) {
		fclose(file);
		return NULL;
	}
	fclose(file);
	*size = (u32)length;
	return data;
}

/**
 * Builds the command line next to the DOL, in MEM2 below it: argv[0] = @p path,
 * NUL-terminated (libogc splits the block at each NUL).
 */
static char *MakeCommandLine(const char *path, u32 *length)
{
	*length         = (u32)strlen(path) + 1;
	const u32 block = ((u32)SYS_GetArena2Hi() - *length) & ~31u;
	SYS_SetArena2Hi((void *)block);
	char *commandLine = (char *)block;
	memcpy(commandLine, path, *length);
	return commandLine;
}

int main(void)
{
	InitVideo();
	Say("Sonic Mania Decompilation Plus");
	Say("");

	// The SD card first, as the Homebrew Channel does; then a USB drive.
	char path[64] = "";
	if (MountSd() && access("sd:" kDolPath, F_OK) == 0) {
		strcpy(path, "sd:" kDolPath);
	}
	else {
		Say("Looking for a USB drive...");
		if (MountUsb() && access("usb:" kDolPath, F_OK) == 0)
			strcpy(path, "usb:" kDolPath);
	}
	if (!path[0])
		FailAndReturn("The game was not found. Copy it from the Wii release (the apps folder)\n"
		              "to the SD card or a USB drive: apps/SonicManiaPlus/boot.dol.");

	Say("Loading %s...", path);
	u32 dolSize = 0;
	u8 *dol     = ReadToMem2(path, &dolSize);
	if (!dol || !IsValidDol(dol, dolSize))
		FailAndReturn("The game's boot.dol could not be read, or is damaged.\n"
		              "Copy it again from the Wii release.");

	u32 commandLength = 0;
	char *commandLine = MakeCommandLine(path, &commandLength);

	// The stub reads both from RAM, not from this CPU's cache.
	DCFlushRange(dol, dolSize);
	DCFlushRange(commandLine, commandLength);

	// The stub must fit below its stack (the Makefile checks this too).
	if (stub_bin_size > kStubAreaEnd - kStubAddress)
		FailAndReturn("Internal error: the loader stub is too large.");

	// Done with the drives and libogc.
	fatUnmount("sd:");
	fatUnmount("usb:");
	if (sdStarted)
		__io_wiisd.shutdown();
	if (usbStarted)
		__io_usbstorage.shutdown();
	VIDEO_SetBlack(TRUE);
	VIDEO_Flush();
	VIDEO_WaitVSync();
	SYS_ResetSystem(SYS_SHUTDOWN, 0, 0);

	u32 level;
	_CPU_ISR_Disable(level);
	(void)level; // Never restored: the game sets the interrupts up itself.

	memset((void *)kLoaderStubAddress, 0, kLoaderStubBytes);
	DCFlushRange((void *)kLoaderStubAddress, kLoaderStubBytes);
	memcpy((void *)kStubAddress, stub_bin, stub_bin_size);
	DCFlushRange((void *)kStubAddress, stub_bin_size);
	ICInvalidateRange((void *)kStubAddress, stub_bin_size);

	const StubEntry stub = (StubEntry)kStubAddress;
	stub(dol, commandLine, commandLength);
	return 0; // Not reached.
}
