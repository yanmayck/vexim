.section .text.start,"ax"
.globl _start
_start:
    # Set every register before the measurement window so inactive source
    # reads produce ordinary binary values and switching counts contain no X.
    .irp r,ra,sp,gp,tp,t0,t1,t2,s0,s1,a0,a1,a2,a3,a4,a5,a6,a7,s2,s3,s4,s5,s6,s7,s8,s9,s10,s11,t3,t4,t5,t6
      li \r, 0
    .endr
    li sp, 0x10000800
    li s0, 0x20000000
    li a0, 0x12345678
    sw zero, 0(s0)
    call workload
    sw a0, 4(s0)
1:  j 1b
