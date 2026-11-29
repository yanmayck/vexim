ENTRY(_start)
SECTIONS {
    . = 0x80000000;
    .text : { *(.boot) *(.text .text.*) }
    .rodata : { *(.rodata .rodata.* .srodata .srodata.*) }
    .data : { *(.data .data.* .sdata .sdata.*) }
    .bss : { *(.bss .bss.* .sbss .sbss.*) *(COMMON) }
    /DISCARD/ : { *(.note .note.* .eh_frame .comment) }
}
