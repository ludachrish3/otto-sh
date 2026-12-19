/* SPDX-License-Identifier: GPL-2.0 */
/*
 * What a module of 2.6.16's age carries itself: the kernel names the demo
 * uses that are younger than that kernel, each under its own version guard.
 * The shims are inline functions in a header and the instrumented units only
 * call them, so the units' own lines and every coverage expectation are the
 * same on every kernel.
 */
#ifndef OTTO_KMOD_DEMO_COMPAT_H
#define OTTO_KMOD_DEMO_COMPAT_H

#include <linux/version.h>
#include <linux/fs.h>
#include <linux/kernel.h>
#include <linux/string.h>

/* linux/uaccess.h: 2.6.18; before it, asm/uaccess.h is the header. */
#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 18)
#include <asm/uaccess.h>
#endif

/* inode->i_private: 2.6.19; before it, the same slot is u.generic_ip. */
#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 19)
#define i_private u.generic_ip
#endif

/* debugfs_remove_recursive: 2.6.26. The demo's directory holds one file, ctl. */
#if defined(CONFIG_DEBUG_FS) && LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 26)
#include <linux/debugfs.h>
#include <linux/err.h>
#include <linux/mutex.h>
#include <linux/namei.h>
static inline void demo_debugfs_remove_recursive(struct dentry *dir)
{
	struct dentry *f;

	if (!dir || IS_ERR(dir))
		return;
	mutex_lock(&dir->d_inode->i_mutex);
	f = lookup_one_len("ctl", dir, 3);
	mutex_unlock(&dir->d_inode->i_mutex);
	if (!IS_ERR(f)) {
		debugfs_remove(f);
		dput(f);
	}
	debugfs_remove(dir);
}
#define debugfs_remove_recursive demo_debugfs_remove_recursive
#endif

/* strict_strtol: 2.6.25. Accepts one trailing newline, as the original does. */
#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 25)
static inline int demo_strict_strtol(const char *s, unsigned int base, long *res)
{
	char *end;
	long v = simple_strtol(s, &end, base);

	if (end == s || (*end && !(*end == '\n' && !end[1])))
		return -EINVAL;
	*res = v;
	return 0;
}
#define strict_strtol demo_strict_strtol
#endif

/* strstrip: 2.6.18. */
#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 18)
#include <linux/ctype.h>
static inline char *demo_strstrip(char *s)
{
	size_t n = strlen(s);

	while (n && isspace(s[n - 1]))
		s[--n] = 0;
	while (*s && isspace(*s))
		s++;
	return s;
}
#define strstrip demo_strstrip
#endif

#if LINUX_VERSION_CODE < KERNEL_VERSION(3, 5, 0)
static inline int demo_simple_open(struct inode *inode, struct file *file)
{
	if (inode->i_private)
		file->private_data = inode->i_private;
	return 0;
}
#define simple_open demo_simple_open
#endif

#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 39)
#define kstrtol(s, base, res) strict_strtol((s), (base), (res))
#endif

#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 33)
#define strim(s) strstrip(s)
#endif

/* Built for the kernel's own gcov: no library to register with or leave. */
#ifdef OTTO_KMOD_KERNEL_GCOV
#define KMODCOV_INIT() 0
#define KMODCOV_EXIT()
#endif

#endif /* OTTO_KMOD_DEMO_COMPAT_H */
