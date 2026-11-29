    .section .boot, "ax"
    .globl _start
_start:
    li sp, 0x800ff000
    lla t0, trap
    csrw mtvec, t0
    csrw mcountinhibit, zero
    li s0, 0x10000000
    li a0, 0x12345678
    sd zero, 0(s0)
    fence iorw, iorw
    csrr s1, minstret
    call workload
    csrr t0, minstret
    sub t0, t0, s1
    sd t0, 8(s0)
    fence iorw, iorw
    sd a0, 16(s0)
1:  j 1b

    .balign 4
trap:
    li t0, 0x10000000
    csrr t1, mcause
    sd t1, 24(t0)
2:  j 2b
