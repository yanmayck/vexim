.section .text.start,"ax"
.globl _start
_start:
    li sp, 0x10000800
    li s0, 0x20000000
    li a0, 0x12345678
    sw zero, 0(s0)
    call workload
    sw a0, 4(s0)
1:  j 1b
