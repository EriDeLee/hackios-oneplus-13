/* PJZ110 / #17 diskless FD. Insert immediately after the verified 64-byte
 * Linux Image header. No firmware services or stacks on either CPU.
 *
 * Run a single timer on the core the loader later uses for bootcpu=5.
 * It requests the same PSCI reset as a normal USB return. Watchdog expiry
 * on this board can expose Qualcomm 900E instead of returning to Android.
 *
 * The EFI map reserves [0xf0000000,0xf4000000). Only the initial loader
 * container (<2 MiB) exists until the helper has shut down. The loader
 * has to verify the acknowledgement AND AFFINITY_INFO=OFF before USB.
 */
.text
.p2align 4
.equ WORK_PA_HI, 0xf020
.equ TARGET, 0x500
.equ DEADLINE_S, 20
.equ READY,  0x5244
.equ CANCEL, 0x4341
.equ ACK,    0x4f46

.Lentry:
    mov     x19, x0
    mrs     x4, CurrentEL
    cmp     x4, #4
    b.ne    .Lreset
    mrs     x4, sctlr_el1
    tbnz    x4, #0, .Lreset
    tbnz    x4, #2, .Lreset
    mrs     x4, mpidr_el1
    tst     x4, #0xffffff
    b.ne    .Lreset
    mrs     x21, cntfrq_el0
    cbz     w21, .Lreset
    movz    x20, #WORK_PA_HI, lsl #16
    // Neither the decompressed image nor a DTB may alias the workspace.
    adr     x4, .Lentry - 64
    sub     x4, x4, x20
    mov     x5, #0x600000
    add     x4, x4, x5
    add     x5, x5, #0x2000
    cmp     x4, x5
    b.lo    .Lreset
    sub     x4, x19, x20
    add     x4, x4, #0x200000
    mov     x5, #0x200000
    add     x5, x5, #0x2000
    cmp     x4, x5
    b.lo    .Lreset
    movz    w0, #4
    movk    w0, #0xc400, lsl #16    // AFFINITY_INFO
    mov     x1, #TARGET
    mov     x2, xzr
    mov     x3, xzr
    smc     #0
    cmp     x0, #1
    b.ne    .Lreset

    adr     x4, .Lworker
    adr     x5, .Lworker_end
    mov     x6, x20
.Linstall:
    ldp     x7, x8, [x4], #16
    stp     x7, x8, [x6], #16
    cmp     x4, x5
    b.lo    .Linstall
    // Separate cache lines for the helper's status and the loader's command.
    add     x22, x20, #0x1000
    str     xzr, [x22]
    str     xzr, [x22, #256]
    dsb     sy
    ic      ialluis
    dsb     sy
    isb
    movz    w0, #3
    movk    w0, #0xc400, lsl #16    // CPU_ON
    mov     x1, #TARGET
    mov     x2, x20
    mov     x3, x22
    smc     #0
    cbnz    x0, .Lreset
    isb
    mrs     x4, cntvct_el0
    mov     w8, #READY
.Lstarted:
    ldr     w6, [x22]
    cmp     w6, w8
    b.eq    .Larmed
    isb
    mrs     x7, cntvct_el0
    sub     x7, x7, x4
    cmp     x7, x21
    b.lo    .Lstarted
    b       .Lreset
.Larmed:
    dsb     sy
#ifdef DODGE_DEADLINE_PROOF
    // Intentionally withhold the handoff. Core 0 independently requests
    // reset after 35 s if core 5 does not get there first.
    mov     x8, #35
    mul     x8, x8, x21
.Lproof:
    isb
    mrs     x7, cntvct_el0
    sub     x7, x7, x4
    cmp     x7, x8
    b.lo    .Lproof
    b       .Lreset
#else
    mov     x0, x19
    adr     x1, .Lcopy + 112       // 176-byte BootShim minus Image header
    mov     x2, xzr
    mov     x3, xzr
    b       .Lcopy
#endif

.p2align 4
.Lworker:
    msr     daifset, #0xf
    mov     x9, x0
    movz    x4, #WORK_PA_HI, lsl #16
    add     x4, x4, #0x1000
    cmp     x9, x4
    b.ne    .Lreset
    mrs     x4, mpidr_el1
    and     x4, x4, #0xffffff
    cmp     x4, #TARGET
    b.ne    .Lreset
    mrs     x4, cntfrq_el0
    cbz     w4, .Lreset
    mov     w5, #DEADLINE_S
    umull   x5, w4, w5
    isb
    mrs     x6, cntvct_el0
    mov     w7, #READY
    str     w7, [x9]
    dsb     sy
    mov     w8, #CANCEL
.Lcheck:
    isb
    mrs     x7, cntvct_el0
    sub     x7, x7, x6
    cmp     x7, x5
    b.hs    .Lreset
    ldr     w7, [x9, #256]
    cbz     w7, .Lcheck
    cmp     w7, w8
    b.ne    .Lreset
    mov     w7, #ACK
    str     w7, [x9]
    dsb     sy
    movz    w0, #2
    movk    w0, #0x8400, lsl #16    // CPU_OFF must not return
    mov     x1, xzr
    mov     x2, xzr
    mov     x3, xzr
    smc     #0
.Lreset:
    movz    w0, #9
    movk    w0, #0x8400, lsl #16    // SYSTEM_RESET
    mov     x1, xzr
    mov     x2, xzr
    mov     x3, xzr
    smc     #0
.Lheld:
    wfi
    b       .Lheld
.p2align 4
.Lworker_end:
.Lcopy:
