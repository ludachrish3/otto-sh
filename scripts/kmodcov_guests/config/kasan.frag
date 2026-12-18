# Generic KASAN on x86_64 guests from 4.4. Only the switch is here, since every
# entry that lists this fragment can select it: 4.4's prerequisites (sparse
# memory with a virtual memmap) are in debug-4.4.frag, and its KASAN also
# needs SLUB_DEBUG (set by every debug fragment). From 5.4 the arch offers
# KASAN unconditionally and KASAN_GENERIC is the default of the mode choice,
# so it needs no line here.
CONFIG_KASAN=y
