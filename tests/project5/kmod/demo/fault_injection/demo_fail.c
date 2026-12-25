// SPDX-License-Identifier: GPL-2.0
/*
 * Test-only, linked on a kernel with CONFIG_FAULT_INJECTION: demo_main.c's
 * registration call lands here (see Kbuild). `insmod ... fail_register=1`
 * marks the loading task for the kernel's fault injector around that one call,
 * so the module loader's own allocations are never the ones that fail.
 * `fail_nth=<n>` (4.14 and later) fails the n-th allocation of that call, and
 * says how far the kernel had still to count: 0 when one failed. The file is
 * not instrumented and adds nothing to the coverage counts.
 */
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/sched.h>
#include <linux/version.h>

#include "kmodcov.h"

static int fail_register;
module_param(fail_register, int, 0444);
MODULE_PARM_DESC(fail_register, "nonzero: allocations of the kmodcov registration may be made to fail");

#if LINUX_VERSION_CODE >= KERNEL_VERSION(4, 14, 0)
static uint fail_nth;
module_param(fail_nth, uint, 0444);
MODULE_PARM_DESC(fail_nth, "n: the n-th allocation of the kmodcov registration fails");

static int demo_sweep_register(struct module *mod, const kmodcov_ctor_fn *begin,
			       const kmodcov_ctor_fn *end, const char *dir)
{
	unsigned int left;
	int err;

	current->fail_nth = fail_nth;
	err = kmodcov_register(mod, begin, end, dir);
	left = current->fail_nth;
	current->fail_nth = 0;
	printk(KERN_INFO "otto_kmod_demo: fail_nth left %u\n", left);
	return err;
}
#endif

int demo_kmodcov_register(struct module *mod, const kmodcov_ctor_fn *begin,
			  const kmodcov_ctor_fn *end, const char *dir);

int demo_kmodcov_register(struct module *mod, const kmodcov_ctor_fn *begin,
			  const kmodcov_ctor_fn *end, const char *dir)
{
	int before, err;

#if LINUX_VERSION_CODE >= KERNEL_VERSION(4, 14, 0)
	if (fail_nth)
		return demo_sweep_register(mod, begin, end, dir);
#endif
	if (!fail_register)
		return kmodcov_register(mod, begin, end, dir);
	before = current->make_it_fail;
	current->make_it_fail = 1;
	err = kmodcov_register(mod, begin, end, dir);
	current->make_it_fail = before;
	return err;
}
