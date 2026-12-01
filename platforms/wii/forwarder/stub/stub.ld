/*
 * Links the relocation stub as one flat block at 0x80001800, entry first.
 * The forwarder copies the resulting stub.bin there byte for byte, so every
 * section goes in the same output section, and the Makefile checks that the
 * block ends well below the stub's stack (0x80002FF0, set in stub.S).
 */
OUTPUT_ARCH(powerpc:common)
ENTRY(_stub_start)

SECTIONS
{
	. = 0x80001800;
	.stub : {
		KEEP(*(.stub.start))
		*(.text .text.*)
		*(.rodata .rodata.*)
		*(.data .data.*)
		*(.sdata .sdata.*)
		*(.sbss .sbss.*)
		*(.bss .bss.*)
		*(COMMON)
	}
	__stub_end = .;

	/DISCARD/ : {
		*(.comment)
		*(.eh_frame .eh_frame_hdr)
		*(.gnu.attributes)
	}
}
