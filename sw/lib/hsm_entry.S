/* SPDX-License-Identifier: CERN-OHL-S-2.0 */
/* SPDX-FileCopyrightText: 2026 Denys Kachanov */
/* The assembly parts of hsm.c (plan 6, ADR 029):
   hsm_entry        start address for hart_start: a0 = hartid, a1 = the C function to run (opaque); the stack
                    as crt0 gives it (32 KiB per hart below _stack_top); hart_stop when the function returns
   hsm_suspend_ctx  non-retentive suspend that returns 0 like setjmp: saves the context of the caller in
                    hsm_ctx[hartid] and suspends with resume_addr = hsm_restore, opaque = the context
   hsm_restore      the warm boot lands here (crt0 -DPM: a0 = hartid, a1 = opaque): restores the context and
                    returns 0 from hsm_suspend_ctx */

	.section .text
	.globl hsm_entry
hsm_entry:
	la   sp, _stack_top
	slli t0, a0, 15
	sub  sp, sp, t0
	jalr a1
	call hart_stop
1:	wfi
	j    1b

	/* the context: ra, sp, gp, tp, s0..s11, mtvec, mie, mstatus, mscratch (20 words, 256 bytes a hart) */
	.globl hsm_suspend_ctx
hsm_suspend_ctx:
	csrr t0, mhartid
	la   t1, hsm_ctx
	slli t0, t0, 8
	add  t1, t1, t0
	sd   ra, 0(t1)
	sd   sp, 8(t1)
	sd   gp, 16(t1)
	sd   tp, 24(t1)
	sd   s0, 32(t1)
	sd   s1, 40(t1)
	sd   s2, 48(t1)
	sd   s3, 56(t1)
	sd   s4, 64(t1)
	sd   s5, 72(t1)
	sd   s6, 80(t1)
	sd   s7, 88(t1)
	sd   s8, 96(t1)
	sd   s9, 104(t1)
	sd   s10, 112(t1)
	sd   s11, 120(t1)
	csrr t0, mtvec
	sd   t0, 128(t1)
	csrr t0, mie
	sd   t0, 136(t1)
	csrr t0, mstatus
	sd   t0, 144(t1)
	csrr t0, mscratch
	sd   t0, 152(t1)
	lui  a0, 0x80000                /* HSM_SUSPEND_NON_RETENTIVE: an unsigned int, passed sign-extended (the ABI) */
	la   a1, hsm_restore
	mv   a2, t1
	tail hart_suspend               /* returns here (to our caller) only with an error */

	.globl hsm_restore
hsm_restore:
	ld   t0, 128(a1)
	csrw mtvec, t0
	ld   t0, 136(a1)
	csrw mie, t0
	ld   t0, 144(a1)
	csrw mstatus, t0
	ld   t0, 152(a1)
	csrw mscratch, t0
	ld   ra, 0(a1)
	ld   sp, 8(a1)
	ld   gp, 16(a1)
	ld   tp, 24(a1)
	ld   s0, 32(a1)
	ld   s1, 40(a1)
	ld   s2, 48(a1)
	ld   s3, 56(a1)
	ld   s4, 64(a1)
	ld   s5, 72(a1)
	ld   s6, 80(a1)
	ld   s7, 88(a1)
	ld   s8, 96(a1)
	ld   s9, 104(a1)
	ld   s10, 112(a1)
	ld   s11, 120(a1)
	li   a0, 0
	ret

	.section .bss
	.align 3
	.globl hsm_ctx
hsm_ctx:
	.space 256 * 8                  /* up to 8 harts */
