// SPDX-License-Identifier: GPL-2.0
/*
 * otto_kmod_demo2: the second consumer of otto_kmodcov, loaded beside
 * otto_kmod_demo to show two modules keep their own counters under the one
 * library. Write `tick <n>` to /sys/module/otto_kmod_demo2/parameters/cmd
 * and demo2_tick() runs n times.
 */
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/moduleparam.h>
#include <linux/mutex.h>
#include <linux/string.h>
#include <linux/version.h>

#include "kmodcov.h"

KMODCOV_DECLARE();

/*
 * demo2_lock guards ticks and demo2_ready. demo2_ready is set at the end of
 * init and cleared at the start of exit, so a `cmd=` on the insmod line
 * (which runs before init) or a write racing the unload is refused with
 * -EBUSY.
 */
static DEFINE_MUTEX(demo2_lock);
static unsigned long ticks;
static int demo2_ready;

static noinline void demo2_tick(void)
{
	ticks++;
}

#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 36)
static int demo2_cmd_set(const char *val, struct kernel_param *kp)
#else
static int demo2_cmd_set(const char *val, const struct kernel_param *kp)
#endif
{
	unsigned long n, i;
	char *end;

	if (!val || strncmp(val, "tick ", 5)) /* !val: a bare `cmd` on the insmod line */
		return -EINVAL;
	n = simple_strtoul(val + 5, &end, 10);
	if (end == val + 5 || n > 1000)
		return -EINVAL;
	mutex_lock(&demo2_lock);
	if (!demo2_ready) {
		mutex_unlock(&demo2_lock);
		return -EBUSY;
	}
	for (i = 0; i < n; i++)
		demo2_tick();
	mutex_unlock(&demo2_lock);
	return 0;
}
module_param_call(cmd, demo2_cmd_set, NULL, NULL, 0200);

static int __init demo2_init(void)
{
	int err = KMODCOV_INIT();

	if (err)
		return err;
	mutex_lock(&demo2_lock);
	demo2_ready = 1;
	mutex_unlock(&demo2_lock);
	pr_info("loaded\n");
	return 0;
}

static void __exit demo2_exit(void)
{
	mutex_lock(&demo2_lock);
	demo2_ready = 0;
	mutex_unlock(&demo2_lock);
	pr_info("unloaded after %lu tick(s)\n", ticks);
	KMODCOV_EXIT();
}

module_init(demo2_init);
module_exit(demo2_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("otto coverage demo: a second consumer of otto_kmodcov");
MODULE_AUTHOR("otto");
