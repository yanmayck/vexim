.section .text.start,"ax"
.globl _start
_start:
    li sp, 0x10000800
    li a0, 0x12345678
    call workload
    li t0, 0x20000000
    sw a0, 4(t0)
1:  j 1b
