// =====================
// Plus: Sonic Nexus's engine (RSDKv2), hosted (see NexusCore.hpp)
// =====================
//
// Included by RetroEngine.cpp before any RSDKv5 header, so this is the same
// translation unit as the engine (no project file lists it, as with the
// Plus module and the legacy cores) while RSDKv2's macros, which share many
// names with RSDKv5's (SCREEN_YSIZE, SFX_COUNT, CHANNEL_COUNT...), are all
// #undef'd at the end (NexusUndef.hpp) before RSDKv5's are defined.
//
// RSDKv2's code is the decompilation's, in namespace RSDKv2. Its .cpp files
// include "RetroEngine.hpp" and a few system headers themselves; those are
// all included here first, outside the namespace, so their include guards
// make the later includes inside it do nothing.

#include <cctype>
#include <cmath>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <math.h>
#include <mutex>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

// stb_vorbis's declarations only: RSDKv5's Audio.cpp compiles it (with these
// options), and this core decodes its music with it too.
#define STB_VORBIS_HEADER_ONLY
#define STB_VORBIS_NO_PUSHDATA_API
#define STB_VORBIS_NO_STDIO
#define STB_VORBIS_NO_INTEGER_CONVERSION
#include "stb_vorbis/stb_vorbis.c"
#undef STB_VORBIS_HEADER_ONLY
#undef STB_VORBIS_NO_PUSHDATA_API
#undef STB_VORBIS_NO_STDIO
#undef STB_VORBIS_NO_INTEGER_CONVERSION

#include "NexusCore.hpp"

// ---------------------
// Memory
// ---------------------

namespace RSDKv2Host
{
namespace Memory
{
/**
 * A first-fit allocator over the blocks the host lends (Host::memory): the
 * core's heap allocations (macros below) are served from them, then from
 * malloc() when they are full or there are none. Free blocks are kept in one
 * list in address order, so neighbours merge when freed. Every allocation
 * starts 32 bytes (a cache line, the largest alignment the core needs) after
 * its header and is a multiple of 32 bytes long.
 */
const size_t kAlignment = 32;

/** At the start of every block, free or allocated: its size, header included. */
struct BlockHeader {
    size_t size;
    BlockHeader *next; ///< The next free block (free blocks only).
    uint32_t magic;    ///< kAllocatedMagic while allocated.
};
static_assert(sizeof(BlockHeader) <= kAlignment, "the header must fit before the first aligned byte");

const uint32_t kAllocatedMagic = 0x4E585553; // "NXUS"

/** The lent blocks, as set by Init(); @c active is false once Release() has given them back. */
MemoryRegion regions[kMaxMemoryRegions];
bool active = false;
BlockHeader *freeList = nullptr;
std::mutex lock;

size_t AlignUp(size_t value) { return (value + kAlignment - 1) & ~(kAlignment - 1); }

/** True when @p pointer lies in one of the lent blocks (given back or not). */
bool InRegions(const void *pointer)
{
    const uintptr_t address = (uintptr_t)pointer;
    for (const MemoryRegion &region : regions) {
        const uintptr_t start = (uintptr_t)region.start;
        if (region.start && address >= start && address < start + region.size)
            return true;
    }
    return false;
}

/** Inserts @p block into the free list in address order, merging it with the free blocks right before and after it. */
void InsertFree(BlockHeader *block)
{
    BlockHeader *previous = nullptr;
    BlockHeader *next     = freeList;
    while (next && next < block) {
        previous = next;
        next     = next->next;
    }
    block->magic = 0;
    block->next  = next;
    if (next && (char *)block + block->size == (char *)next) {
        block->size += next->size;
        block->next = next->next;
    }
    if (previous && (char *)previous + previous->size == (char *)block) {
        previous->size += block->size;
        previous->next = block->next;
    }
    else if (previous) {
        previous->next = block;
    }
    else {
        freeList = block;
    }
}

/** Takes the lent blocks of @p host, each as one free block (they never touch, so they never merge). */
void Start(const Host &host)
{
    std::lock_guard<std::mutex> guard(lock);
    freeList = nullptr;
    for (int i = 0; i < kMaxMemoryRegions; ++i) {
        regions[i] = host.memory[i];
        if (!regions[i].start)
            continue;
        const uintptr_t start = AlignUp((uintptr_t)regions[i].start);
        const uintptr_t end   = ((uintptr_t)regions[i].start + regions[i].size) & ~(uintptr_t)(kAlignment - 1);
        if (end <= start + 2 * kAlignment)
            continue;
        BlockHeader *block = (BlockHeader *)start;
        block->size        = end - start;
        InsertFree(block);
    }
    active = true;
}

/** Gives the lent blocks back: nothing is allocated from them any more, and freeing what still points into them does nothing. */
void Stop()
{
    std::lock_guard<std::mutex> guard(lock);
    freeList = nullptr;
    active   = false;
}

void *Allocate(size_t size)
{
    if (!size)
        size = 1;
    {
        std::lock_guard<std::mutex> guard(lock);
        const size_t needed = kAlignment + AlignUp(size);
        BlockHeader *previous = nullptr;
        for (BlockHeader *block = active ? freeList : nullptr; block; previous = block, block = block->next) {
            if (block->size < needed)
                continue;
            BlockHeader *next = block->next;
            if (block->size - needed >= 2 * kAlignment) {
                // Split: the rest stays free, where this block was in the list.
                BlockHeader *rest = (BlockHeader *)((char *)block + needed);
                rest->size        = block->size - needed;
                rest->next        = next;
                rest->magic       = 0;
                next              = rest;
                block->size       = needed;
            }
            if (previous)
                previous->next = next;
            else
                freeList = next;
            block->magic = kAllocatedMagic;
            block->next  = nullptr;
            return (char *)block + kAlignment;
        }
    }
    return malloc(size);
}

void Free(void *pointer)
{
    if (!pointer)
        return;
    if (!InRegions(pointer)) {
        free(pointer);
        return;
    }
    std::lock_guard<std::mutex> guard(lock);
    BlockHeader *block = (BlockHeader *)((char *)pointer - kAlignment);
    if (!active || block->magic != kAllocatedMagic)
        return; // Given back already, or not one of ours (never freed twice).
    InsertFree(block);
}

void *AllocateZeroed(size_t count, size_t size)
{
    if (size && count > (size_t)-1 / size)
        return nullptr;
    void *pointer = Allocate(count * size);
    if (pointer)
        memset(pointer, 0, count * size);
    return pointer;
}
} // namespace Memory
} // namespace RSDKv2Host

namespace RSDKv2
{
// (Plus) The core's heap allocations go to the host's lent memory first (Memory above).
inline void *CoreMalloc(size_t size) { return RSDKv2Host::Memory::Allocate(size); }
inline void *CoreCalloc(size_t count, size_t size) { return RSDKv2Host::Memory::AllocateZeroed(count, size); }
inline void CoreFree(void *pointer) { RSDKv2Host::Memory::Free(pointer); }
#define malloc(size)        CoreMalloc(size)
#define calloc(count, size) CoreCalloc(count, size)
#define free(pointer)       CoreFree(pointer)

#include "RSDKv2/RetroEngine.hpp"

#include "RSDKv2/Animation.cpp"
#include "RSDKv2/Audio.cpp"
#include "RSDKv2/Collision.cpp"
#include "RSDKv2/Debug.cpp"
#include "RSDKv2/Drawing.cpp"
#include "RSDKv2/Input.cpp"
#include "RSDKv2/Math.cpp"
#include "RSDKv2/Object.cpp"
#include "RSDKv2/Palette.cpp"
#include "RSDKv2/Player.cpp"
#include "RSDKv2/Reader.cpp"
#include "RSDKv2/RetroEngine.cpp"
#include "RSDKv2/Scene.cpp"
#include "RSDKv2/Script.cpp"
#include "RSDKv2/Sprite.cpp"
#include "RSDKv2/String.cpp"
#include "RSDKv2/Text.cpp"
#include "RSDKv2/Userdata.cpp"
#include "RSDKv2/Video.cpp"

#undef malloc
#undef calloc
#undef free

/** The host's functions (Init()). */
RSDKv2Host::Host host;

FileIO *HostOpenFile(const char *path, const char *mode) { return host.openFile ? host.openFile(path, mode) : nullptr; }

void HostLog(const char *text)
{
    if (host.log)
        host.log(text);
}

/**
 * RSDKv2's largest tables (7.5 MB: graphics, layouts, scripts, tiles, stage
 * lists), which the decompilation keeps as static arrays, are allocated
 * (from the host's lent memory first, see Memory) while the game runs instead: as static arrays they would take that memory
 * from every game the engine plays, and the Wii's executable must fit in its
 * 24 MB of MEM1. Zeroed, as static arrays start.
 *
 * @return False when there is not enough memory (nothing is kept then).
 */
bool AllocateLargeData()
{
    GraphicData  = static_cast<byte *>(CoreCalloc(GFXDATA_MAX, sizeof(byte)));
    stageList    = static_cast<SceneInfo(*)[0x100]>(CoreCalloc(STAGELIST_MAX, sizeof(*stageList)));
    StageLayouts = static_cast<TileLayer *>(CoreCalloc(LAYER_COUNT, sizeof(TileLayer)));
    StageTiles   = static_cast<Tiles128x128 *>(CoreCalloc(1, sizeof(Tiles128x128)));
    TileGfx      = static_cast<byte *>(CoreCalloc(TILESET_SIZE, sizeof(byte)));
    ScriptData   = static_cast<int *>(CoreCalloc(SCRIPTDATA_COUNT, sizeof(int)));
    return GraphicData && stageList && StageLayouts && StageTiles && TileGfx && ScriptData;
}

/** Frees what AllocateLargeData() allocated. */
void FreeLargeData()
{
    CoreFree(GraphicData);
    CoreFree(stageList);
    CoreFree(StageLayouts);
    CoreFree(StageTiles);
    CoreFree(TileGfx);
    CoreFree(ScriptData);
    GraphicData  = nullptr;
    stageList    = nullptr;
    StageLayouts = nullptr;
    StageTiles   = nullptr;
    TileGfx      = nullptr;
    ScriptData   = nullptr;
}

} // namespace RSDKv2

bool RSDKv2Host::Init(const Host &host, const char *dataFile, int32_t screenWidth)
{
    using namespace RSDKv2;
    Release();
    RSDKv2::host = host;
    Memory::Start(host);

    // A fresh engine each time: the game may have been played before in this session.
    Engine = RetroEngine();
    snprintf(Engine.dataFile, sizeof(Engine.dataFile), "%s", dataFile);
    SetScreenSize(screenWidth, screenWidth);
    if (!AllocateLargeData()) {
        HostLog("[Nexus] Not enough memory to start the game");
        Release();
        return false;
    }
    if (!Engine.Init() || !Engine.UseBinFile) {
        HostLog("[Nexus] Could not start the game from its data file");
        Release();
        return false;
    }
    return true;
}

bool RSDKv2Host::Running() { return RSDKv2::Engine.GameRunning; }

void RSDKv2Host::RunFrame(const Input &input)
{
    using namespace RSDKv2;
    if (!Engine.GameRunning)
        return;

    bool held[INPUT_ANY] = {};
    held[INPUT_UP]       = input.up;
    held[INPUT_DOWN]     = input.down;
    held[INPUT_LEFT]     = input.left;
    held[INPUT_RIGHT]    = input.right;
    held[INPUT_BUTTONA]  = input.a;
    held[INPUT_BUTTONB]  = input.b;
    held[INPUT_BUTTONC]  = input.c;
    held[INPUT_START]    = input.start;
    SetHostInput(held);

    Engine.RunFrame();
}

int32_t RSDKv2Host::ScreenWidth() { return RSDKv2::SCREEN_XSIZE; }

const uint16_t *RSDKv2Host::Frame() { return RSDKv2::OutputBuffer; }

void RSDKv2Host::MixAudio(int16_t *output, size_t samples)
{
    static_assert(sizeof(RSDKv2::Sint16) == sizeof(int16_t), "RSDKv2's samples are 16-bit");
    RSDKv2::MixAudio(output, samples);
}

void RSDKv2Host::SetVolumes(int32_t music, int32_t soundEffects)
{
    auto clamp       = [](int32_t value) { return value < 0 ? 0 : value > MAX_VOLUME ? MAX_VOLUME : value; };
    RSDKv2::bgmVolume = clamp(music);
    RSDKv2::sfxVolume = clamp(soundEffects);
}

const char *RSDKv2Host::Title() { return RSDKv2::Engine.initialised ? RSDKv2::Engine.GameWindowText : ""; }

void RSDKv2Host::Release()
{
    using namespace RSDKv2;
    if (Engine.initialised || Engine.FrameBuffer)
        Engine.Release();
    CloseFile();
    FreeLargeData();
    Memory::Stop(); // Last: everything above frees into the lent memory.
}

#include "NexusUndef.hpp"
