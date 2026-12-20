# Every guest from 3.13 on: base.frag's machine (initramfs only, serial
# console, modules that unload, more than one CPU, preemption) without the
# symbols these kernels dropped or renamed: EXPERIMENTAL and HOTPLUG are gone,
# and EMBEDDED became EXPERT, which the debug fragments set (it selects
# DEBUG_KERNEL, so a plain image goes without). MULTIUSER (4.4 on) brings back
# users and groups, which allnoconfig leaves off. SLUB is the allocator, never
# SLAB. ACPI with the PM timer and HPET gives the clock a calibration
# reference, as on 2.6.32. Module signing stays off so a module built against
# the published tree loads; module versions are each image's own choice (off
# in the debug fragments, on in plain.frag). A symbol the tree does not have
# is reported and otherwise ignored.
CONFIG_MULTIUSER=y
# The 4.4 and later guests take their interrupt routing from the firmware's MP
# table (pci=noacpi).
CONFIG_X86_MPPARSE=y
CONFIG_MODULES=y
CONFIG_MODULE_UNLOAD=y
CONFIG_PRINTK=y
CONFIG_SERIAL_8250=y
CONFIG_SERIAL_8250_CONSOLE=y
CONFIG_SERIAL_8250_NR_UARTS=4
CONFIG_SERIAL_8250_RUNTIME_UARTS=4
CONFIG_BLK_DEV_INITRD=y
CONFIG_BINFMT_ELF=y
CONFIG_BINFMT_SCRIPT=y
CONFIG_PROC_FS=y
CONFIG_SYSFS=y
CONFIG_TMPFS=y
CONFIG_TTY=y
CONFIG_UNIX98_PTYS=y
CONFIG_BLOCK=y
CONFIG_BLK_DEV=y
CONFIG_BLK_DEV_RAM=y
CONFIG_PCI=y
CONFIG_FUTEX=y
CONFIG_SHMEM=y
CONFIG_EPOLL=y
CONFIG_KALLSYMS=y
CONFIG_KALLSYMS_ALL=y
CONFIG_SMP=y
# CONFIG_PREEMPT_NONE is not set
# CONFIG_PREEMPT_VOLUNTARY is not set
CONFIG_PREEMPT=y
CONFIG_SLUB=y
# CONFIG_SLAB is not set
CONFIG_RD_GZIP=y
CONFIG_LOCALVERSION=""
# CONFIG_LOCALVERSION_AUTO is not set
CONFIG_PM=y
CONFIG_ACPI=y
CONFIG_X86_PM_TIMER=y
CONFIG_HPET_TIMER=y
# CONFIG_MODULE_SIG is not set
