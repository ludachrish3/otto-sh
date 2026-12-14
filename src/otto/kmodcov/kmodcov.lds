/* kmodcov.lds — applied at the consumer's intermediate link (ld -r), before
 * the kernel's own module linker script sees the module. Gathers every
 * constructor convention into one .init_array so the two sentinels bracket
 * the gcov constructors on every kernel and toolchain: the begin sentinel
 * (.init_array.0) sorts first, then gcc's or clang's .init_array.NNNNN,
 * then a .ctors toolchain's .ctors.NNNNN and .ctors, then the end sentinel
 * in plain .init_array. A no-op where the module linker script already
 * orders .init_array (kernel 4.0 on) and the toolchain emits it.
 * At address 0, as every section of a relocatable object is: placed by the
 * location counter it would land past .data, and modpost of the 2.6.25 era
 * reads an i386 REL addend at sh_offset + r_offset - sh_addr. */
SECTIONS {
    .init_array 0 : { *(SORT(.init_array.*)) *(SORT(.ctors.*)) *(.ctors) *(.init_array) }
}
