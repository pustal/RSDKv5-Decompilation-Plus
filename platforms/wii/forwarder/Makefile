# Sonic Mania Decompilation Plus: Wii Menu channel forwarder.
#
#   make          builds build/forwarder.dol (needs devkitPPC and libogc)
#   make wad      also builds the channel, build/SonicManiaPlus-Forwarder.wad
#                 (needs Python 3 with libWiiPy and Pillow, and an Internet
#                 connection: see README.md)
#   make clean
#
# The relocation stub (stub/) is linked on its own at 0x80001800, turned into
# a flat binary, and embedded in the forwarder with bin2o.

ifeq ($(strip $(DEVKITPPC)),)
$(error "Please set DEVKITPPC in your environment. export DEVKITPPC=<path to>devkitPro/devkitPPC")
endif

include $(DEVKITPPC)/wii_rules

BUILD   := build
TARGET  := forwarder
PYTHON  ?= python3

# Leave the stub room for its stack (stub.S puts it at 0x80002FF0): the same limit as kStubAreaEnd in main.c.
STUB_MAX_BYTES := 0x1600

CFLAGS   := -O2 -Wall -Wextra $(MACHDEP) -I$(BUILD) -I$(LIBOGC_INC)
LDFLAGS  := $(MACHDEP) -Wl,-Map,$(BUILD)/$(TARGET).map
LIBS     := -L$(LIBOGC_LIB) -lfat -lwiiuse -lbte -logc -lm

# The stub runs with no library and no small-data registers set up.
STUB_CFLAGS := -Os -Wall -Wextra -mcpu=750 -meabi -mhard-float -msdata=none -G 0 \
               -ffreestanding -fno-builtin -fno-tree-loop-distribute-patterns -fno-stack-protector

.PHONY: all wad clean
all: $(BUILD)/$(TARGET).dol

$(BUILD):
	@mkdir -p $@

# --- The relocation stub -----------------------------------------------------

$(BUILD)/stub.elf: stub/stub.S stub/stub.c stub/stub.ld | $(BUILD)
	$(CC) $(STUB_CFLAGS) -nostdlib -nostartfiles -Wl,-T,stub/stub.ld -o $@ stub/stub.S stub/stub.c

$(BUILD)/stub.bin: $(BUILD)/stub.elf
	$(OBJCOPY) -O binary $< $@
	@size=$$(stat -c %s $@ 2>/dev/null || stat -f %z $@); \
	if [ $$size -gt $$(($(STUB_MAX_BYTES))) ]; then echo "stub.bin is $$size bytes, more than $(STUB_MAX_BYTES)"; exit 1; fi

# bin2o makes stub_bin.o and stub_bin.h (stub_bin, stub_bin_end, stub_bin_size).
$(BUILD)/stub_bin.h $(BUILD)/stub_bin.o: $(BUILD)/stub.bin
	cd $(BUILD) && bin2s -a 32 -H stub_bin.h stub.bin | $(AS) -o stub_bin.o

# --- The forwarder -------------------------------------------------------------

$(BUILD)/main.o: source/main.c $(BUILD)/stub_bin.h | $(BUILD)
	$(CC) $(CFLAGS) -c $< -o $@

$(BUILD)/$(TARGET).elf: $(BUILD)/main.o $(BUILD)/stub_bin.o
	$(CC) $^ $(LDFLAGS) $(LIBS) -o $@

$(BUILD)/$(TARGET).dol: $(BUILD)/$(TARGET).elf
	elf2dol $< $@

# --- The channel ---------------------------------------------------------------

wad: $(BUILD)/$(TARGET).dol
	$(PYTHON) tools/make_channel.py --dol $(BUILD)/$(TARGET).dol --banner art/banner.png --icon art/icon.png \
		--out $(BUILD)/SonicManiaPlus-Forwarder.wad

clean:
	rm -rf $(BUILD)
