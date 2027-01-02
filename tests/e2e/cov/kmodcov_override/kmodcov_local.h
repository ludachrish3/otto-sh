/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Test-only: an otto_kmodcov whose allocations fail on request. This file is
 * force-included before every source of the copy it lies beside, so it wins
 * the #ifndef defaults of kmodcov_compat.h.
 *
 * /sys/module/otto_kmodcov/parameters/fail_at holds
 * "<pid>:<first line>-<last line>:<file>". Every allocation that task makes at
 * that call site fails, and each is logged, until the parameter is written
 * again; "0" selects none. A range, because compilers differ on which line of
 * a call spread over several __LINE__ is.
 */
#ifndef KMODCOV_OVERRIDE_LOCAL_H
#define KMODCOV_OVERRIDE_LOCAL_H
#include <linux/kernel.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/moduleparam.h>
#include <linux/sched.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/version.h>
#include <linux/vmalloc.h>

#define KMODCOV_FAIL_AT_LEN 64

extern char kmodcov_fail_at[KMODCOV_FAIL_AT_LEN];

/* One object defines the selector: each way to build the copy sets this for kmodcov.o alone. */
#ifdef KMODCOV_OVERRIDE_HOME
char kmodcov_fail_at[KMODCOV_FAIL_AT_LEN];
module_param_string(fail_at, kmodcov_fail_at, sizeof(kmodcov_fail_at), 0600);
#endif

static inline int kmodcov_override_fails(const char *path, int line, const char *what)
{
	const char *slash = strrchr(path, '/');
	const char *file = slash ? slash + 1 : path;
	const char *wanted = strrchr(kmodcov_fail_at, ':');
	size_t len = strlen(file);
	int pid, first, last;

	if (!wanted || sscanf(kmodcov_fail_at, "%d:%d-%d", &pid, &first, &last) != 3)
		return 0;
	wanted++;
	if (pid != current->pid || line < first || line > last || strncmp(wanted, file, len) ||
	    (wanted[len] && wanted[len] != '\n'))
		return 0;
	printk(KERN_INFO "kmodcov-override: failed %s at %s:%d for %d\n", what, file, line, pid);
	return 1;
}

/*
 * The two below replace names whose stock definitions on kernels before 2.6.18
 * and 2.6.19 are compatibility code that goes away with the name.
 */
static inline void *kmodcov_override_memdup(const void *p, size_t size)
{
	void *q = kmalloc(size, GFP_KERNEL);

	if (q)
		memcpy(q, p, size);
	return q;
}

static char *kmodcov_override_asprintf(const char *fmt, ...)
	__attribute__((format(printf, 1, 2), unused));
static char *kmodcov_override_asprintf(const char *fmt, ...)
{
	va_list ap;
	char *p;
	char one;
	int len;

	/* A one-byte buffer, not NULL: 2.6.16's vsnprintf() writes through NULL. */
	va_start(ap, fmt);
	len = vsnprintf(&one, 1, fmt, ap);
	va_end(ap);
	p = kmalloc(len + 1, GFP_KERNEL);
	if (!p)
		return NULL;
	va_start(ap, fmt);
	vsnprintf(p, len + 1, fmt, ap);
	va_end(ap);
	return p;
}

/* The same split as kmodcov_compat.h's, whose KMODCOV_BIG_FREE stays in use. */
#if LINUX_VERSION_CODE < KERNEL_VERSION(4, 12, 0)
#define KMODCOV_OVERRIDE_BIG(size) vmalloc(size)
#else
#define KMODCOV_OVERRIDE_BIG(size) kvmalloc((size), GFP_KERNEL)
#endif

#define KMODCOV_OVERRIDE(what, call) \
	(kmodcov_override_fails(__FILE__, __LINE__, what) ? NULL : (call))

#define KMODCOV_ALLOC(size) KMODCOV_OVERRIDE("ALLOC", kzalloc((size), GFP_KERNEL))
#define KMODCOV_ALLOC_ARRAY(n, size) \
	KMODCOV_OVERRIDE("ALLOC_ARRAY", kcalloc((n), (size), GFP_KERNEL))
#define KMODCOV_STRDUP(s) KMODCOV_OVERRIDE("STRDUP", kstrdup((s), GFP_KERNEL))
#define KMODCOV_MEMDUP(p, size) KMODCOV_OVERRIDE("MEMDUP", kmodcov_override_memdup((p), (size)))
#define KMODCOV_ASPRINTF(...) \
	KMODCOV_OVERRIDE("ASPRINTF", kmodcov_override_asprintf(__VA_ARGS__))
#define KMODCOV_BIG_ALLOC(size) KMODCOV_OVERRIDE("BIG_ALLOC", KMODCOV_OVERRIDE_BIG(size))

/* The includes above set the kernel's default; each source defines its own. */
#undef pr_fmt
#endif
