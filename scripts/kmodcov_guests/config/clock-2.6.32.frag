# A reference clock for TSC calibration. Without one, 2.6.32 under QEMU's
# emulation fails PIT calibration on some boots ("could not calculate TSC
# khz"), cpu_khz stays 0, and setup_local_APIC's bounded loop warns
# (apic.c:1261 WARN_ON(max_loops <= 0)). ACPI brings the PM timer and the
# HPET table that QEMU's i440fx machine provides.
CONFIG_PM=y
CONFIG_ACPI=y
CONFIG_X86_PM_TIMER=y
CONFIG_HPET_TIMER=y
