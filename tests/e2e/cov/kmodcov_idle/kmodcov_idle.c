// SPDX-License-Identifier: GPL-2.0
/*
 * kmodcov_idle: a module with the demo's parameters and no coverage, for the
 * memory check of the stability lane. Loaded in the library's and the consumers'
 * places it shows what loads and unloads alone cost the kernel; loaded with `leak=<bytes>`
 * it loses that much at every load, which the check and the kernel's own leak
 * detector must both see. Loaded with `purge=1` it has the kernel give back the
 * vmalloc areas already freed, which it otherwise gathers for hundreds of loads.
 */
#include <linux/kernel.h>
#include <linux/limits.h>
#include <linux/module.h>
#include <linux/moduleparam.h>
#include <linux/slab.h>
#include <linux/version.h>
#include <linux/vmalloc.h>

/* As the library declares it: a kernel before 2.6.36 never frees a charp's value. */
static char cov_dir[PATH_MAX - 1];
module_param_string(cov_dir, cov_dir, sizeof(cov_dir), 0444);

static unsigned int leak;
module_param(leak, uint, 0400);

static unsigned int purge;
module_param(purge, uint, 0400);

/* Accepts what the demos accept, and does nothing. */
#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 36)
static int idle_cmd_set(const char *val, struct kernel_param *kp)
#else
static int idle_cmd_set(const char *val, const struct kernel_param *kp)
#endif
{
	return 0;
}
module_param_call(cmd, idle_cmd_set, NULL, NULL, 0200);

static int __init idle_init(void)
{
	void *lost;

#if LINUX_VERSION_CODE >= KERNEL_VERSION(2, 6, 28)
	/* Older kernels free an area at once. */
	if (purge)
		vm_unmap_aliases();
#endif
	if (!leak)
		return 0;
	lost = kmalloc(leak, GFP_KERNEL);
	if (!lost)
		return -ENOMEM;
	/*
	 * The leak detector shows a block's first bytes, and these tell this one from any other.
	 * The address is not kept, so without the barrier a compiler leaves the write out.
	 */
	snprintf(lost, leak, "otto_lost_block");
	asm volatile("" : : "r" (lost) : "memory");
	return 0;
}

static void __exit idle_exit(void)
{
}

module_init(idle_init);
module_exit(idle_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("a module with no coverage, and a leak on request");
MODULE_AUTHOR("otto");
