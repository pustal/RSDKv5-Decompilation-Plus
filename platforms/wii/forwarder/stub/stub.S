/*
 * Relocation stub: entry point.
 *
 * The forwarder copies this stub (stub.S + stub.c, linked at 0x80001A00 by
 * stub.ld) into the free low-memory area at 0x80001A00..0x80003000 and jumps
 * here with interrupts off and the game's DOL waiting in high MEM2:
 *   r3 = the DOL's bytes, r4 = the command line (argv strings), r5 = its length.
 *
 * The forwarder's own code and stack are about to be overwritten by the game,
 * so this sets up a stack of its own inside the stub area (below 0x80003000,
 * above the stub's code) and goes on in C (stub_main() in stub.c), which never
 * returns: it ends by jumping to the game's entry point.
 */

	.section .stub.start, "ax"
	.globl	_stub_start
_stub_start:
	lis	1, 0x8000
	ori	1, 1, 0x2FF0	/* r1 (stack) = 0x80002FF0 */
	li	0, 0
	stwu	0, -16(1)	/* a zeroed back chain, so the C frame has a parent */
	b	stub_main	/* r3, r4 and r5 are passed on untouched */
