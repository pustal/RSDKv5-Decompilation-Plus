/*
 * Relocation stub: loads a DOL to its final place and starts it.
 *
 * Runs from 0x80001A00 (see stub.S) after the forwarder has shut libogc down,
 * so it uses nothing but the CPU: no library, no globals (stub.ld puts
 * everything in one section anyway), no calls the compiler could turn into
 * memcpy()/memset() (the Makefile builds it -ffreestanding with loop
 * distribution off).
 *
 * Steps:
 *   1. copy each text and data section of the DOL to its address, zero the
 *      bss, and push the bytes out of the data cache (the CPU fetches code
 *      from memory, not from the data cache) and drop stale instruction-cache
 *      lines;
 *   2. when the DOL was built with libogc (its crt0 has the "_arg" marker
 *      4 bytes after the entry point), fill the __argv block that follows the
 *      marker, with the command line copied just past the DOL's highest
 *      address (where libogc expects it: it moves its heap above it);
 *   3. jump to the entry point.
 */

#include <stdint.h>

/** A DOL's header: 7 text and 11 data sections, then the bss and the entry point. */
typedef struct {
	uint32_t offset[18];  /**< Of each section in the file (text 0..6, data 7..17). */
	uint32_t address[18]; /**< Where each section goes. */
	uint32_t size[18];    /**< 0 for an unused section. */
	uint32_t bssAddress;
	uint32_t bssSize;
	uint32_t entry;
} DolHeader;

/** libogc's argument block (struct __argv in gctypes.h), right after the "_arg" marker. */
typedef struct {
	uint32_t magic;       /**< kArgvMagic when valid. */
	uint32_t commandLine; /**< Address of the strings, each one NUL-terminated. */
	uint32_t length;      /**< Bytes of commandLine, NULs included. */
	uint32_t argc;        /**< Filled in by libogc. */
	uint32_t argv;        /**< Filled in by libogc. */
	uint32_t endArgv;     /**< Filled in by libogc. */
} ArgvBlock;

/** "_arg": marks libogc's argument block, and its magic once filled. */
#define kArgvMagic 0x5F617267u

/** Bytes per cache line on the Broadway CPU. */
#define kCacheLine 32u

/** Writes the data-cache lines covering [@p start, @p start + @p length) back to memory, and for code also drops their instruction-cache lines. */
static void SyncRange(uint32_t start, uint32_t length, int isCode)
{
	const uint32_t end = start + length;
	uint32_t line;
	for (line = start & ~(kCacheLine - 1); line < end; line += kCacheLine)
		__asm__ volatile("dcbst 0, %0" : : "r"(line) : "memory");
	__asm__ volatile("sync" : : : "memory");
	if (isCode) {
		for (line = start & ~(kCacheLine - 1); line < end; line += kCacheLine)
			__asm__ volatile("icbi 0, %0" : : "r"(line) : "memory");
		__asm__ volatile("sync; isync" : : : "memory");
	}
}

/** Copies @p length bytes, a word at a time when both ends allow it (DOL sections are 32-byte aligned). */
static void CopyBytes(uint32_t destination, uint32_t source, uint32_t length)
{
	if (((destination | source | length) & 3u) == 0) {
		volatile uint32_t *to   = (volatile uint32_t *)destination;
		const uint32_t *from    = (const uint32_t *)source;
		for (uint32_t i = 0; i < length / 4u; ++i)
			to[i] = from[i];
	}
	else {
		volatile uint8_t *to = (volatile uint8_t *)destination;
		const uint8_t *from  = (const uint8_t *)source;
		for (uint32_t i = 0; i < length; ++i)
			to[i] = from[i];
	}
}

/** Zeroes @p length bytes. */
static void ZeroBytes(uint32_t destination, uint32_t length)
{
	volatile uint8_t *to = (volatile uint8_t *)destination;
	uint32_t i           = 0;
	for (; i < length && ((destination + i) & 3u); ++i)
		to[i] = 0;
	for (; i + 4u <= length; i += 4u)
		*(volatile uint32_t *)(destination + i) = 0;
	for (; i < length; ++i)
		to[i] = 0;
}

void stub_main(const uint8_t *dol, const char *commandLine, uint32_t commandLength) __attribute__((noreturn, used));

void stub_main(const uint8_t *dol, const char *commandLine, uint32_t commandLength)
{
	const DolHeader *header = (const DolHeader *)dol;
	uint32_t highest        = 0; // The end of the highest section or bss.

	// 1. The sections, then the bss (the forwarder checked they fit in RAM).
	for (int i = 0; i < 18; ++i) {
		const uint32_t size = header->size[i];
		if (!size)
			continue;
		CopyBytes(header->address[i], (uint32_t)dol + header->offset[i], size);
		SyncRange(header->address[i], size, i < 7);
		if (header->address[i] + size > highest)
			highest = header->address[i] + size;
	}
	if (header->bssSize) {
		ZeroBytes(header->bssAddress, header->bssSize);
		SyncRange(header->bssAddress, header->bssSize, 0);
		if (header->bssAddress + header->bssSize > highest)
			highest = header->bssAddress + header->bssSize;
	}

	// 2. The arguments, for a libogc program.
	const uint32_t entry = header->entry;
	if (commandLength && *(const volatile uint32_t *)(entry + 4) == kArgvMagic) {
		const uint32_t strings = (highest + kCacheLine - 1) & ~(kCacheLine - 1);
		CopyBytes(strings, (uint32_t)commandLine, commandLength);
		SyncRange(strings, commandLength, 0);

		volatile ArgvBlock *block = (volatile ArgvBlock *)(entry + 8);
		block->magic              = kArgvMagic;
		block->commandLine        = strings;
		block->length             = commandLength;
		block->argc               = 0;
		block->argv               = 0;
		block->endArgv            = 0;
		// The block sits in the text section: sync it as code too.
		SyncRange(entry + 8, sizeof(ArgvBlock), 1);
	}

	// 3. Start the game.
	void (*const start)(void) = (void (*)(void))entry;
	start();
	for (;;) {
	}
}
