ENTRY(_start)
SECTIONS {
    . = 0;
    .text : { *(.text.start) *(.text .text.*) }
    .data : { *(.rodata .rodata.* .data .data.* .sdata .sdata.* .bss .bss.* .sbss .sbss.* COMMON) }
    ASSERT(SIZEOF(.data) == 0, "firmware uses unsupported static data")
    ASSERT(SIZEOF(.text) <= 2048, "program exceeds the instruction ROM")
}
