/* SPDX-License-Identifier: GPL-2.0 */
/*
 * otto_kmodcov's kernel compatibility ladder, and the whole override surface.
 *
 * Every kernel-facing name the library uses is a KMODCOV_ macro, defined here
 * only when nothing defined it first. Kbuild force-includes a kmodcov_local.h
 * beside the sources, if there is one, before every source and after the kernel's
 * configuration, so a build defines a name there to replace it, one at a time — and an
 * overridden name compiles NONE of its default below, which is what lets a
 * distribution kernel with backported APIs (a version number that lies)
 * build against the arm its headers actually have. Each default is chosen
 * by LINUX_VERSION_CODE, one arm per kernel API generation; every arm is
 * either proven by a kernel on each side of its boundary in `make kmodcov`'s
 * kernel set or, for the one window no kernel there covers (2.6.39 to 3.5),
 * marked UNTESTED beside its code, so a user there builds and reads the
 * caveat where it applies, and a kmodcov_local.h override replaces an arm
 * that misbehaves. The arms and shims below 2.6.32 (down to the 2.6.16
 * floor) carry, beside each, the kernel tag its boundary was read from. The supported range, the arm table and the column that
 * proves each arm are on the kmodcov reference docs page ("Kernel versions");
 * this header does not restate them.
 *
 * Three requirements the library relies on and never checks, so an override
 * that breaks one shows it only on a rare error path, on the target kernel.
 * KMODCOV_ALLOC and KMODCOV_ALLOC_ARRAY must return ZEROED memory: the client
 * struct's error and object fields are read before anything writes them,
 * and the unwind that frees a half-built object array tests its entries for
 * NULL. KMODCOV_FREE and KMODCOV_BIG_FREE must accept NULL, because those
 * failure paths free structures whose members were never allocated. And
 * whatever KMODCOV_ALLOC, KMODCOV_ALLOC_ARRAY, KMODCOV_STRDUP, KMODCOV_MEMDUP and
 * KMODCOV_ASPRINTF return must be releasable by KMODCOV_FREE, since that is the
 * only thing that frees them — replacing an allocator without its matching
 * free is a wrong-pool free, which corrupts rather than fails.
 */
#ifndef OTTO_KMODCOV_COMPAT_H
#define OTTO_KMODCOV_COMPAT_H

#include <linux/version.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/err.h>
#include <linux/fs.h>
#include <linux/namei.h>
#include <linux/mount.h>
#include <linux/dcache.h>
/* linux/uaccess.h: 2.6.18, read from v2.6.18 include/linux/uaccess.h (absent at v2.6.17) */
#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 18)
#include <asm/uaccess.h>
#else
#include <linux/uaccess.h>
#endif
#include <linux/slab.h>
#include <linux/vmalloc.h>
/*
 * kvmalloc()/kvfree() live here up to the kernel that moved them into
 * slab.h (already included above); mm.h keeps declaring both either way.
 */
#include <linux/mm.h>
/* Only the default locks need it; a build that overrides all three does not include it. */
#if !defined(KMODCOV_DEFINE_LOCK) || !defined(KMODCOV_LOCK) || !defined(KMODCOV_UNLOCK)
#include <linux/mutex.h>
#endif
#include <linux/kobject.h>
#include <linux/sysfs.h>
#include <linux/list.h>
#include <linux/string.h>

/*
 * ---- what kernels before 2.6.25 lack -----------------------------------
 *
 * Each shim below is switched by a KMODCOV_HAVE_ name: 1 when the kernel has
 * the facility, 0 to compile the shim. The default follows the version; a
 * kmodcov_local.h that defines the switch decides it instead, for a kernel
 * whose version number does not match what its headers carry.
 */

/* bool: 2.6.19, read from v2.6.19 include/linux/types.h */
#ifndef KMODCOV_HAVE_BOOL
#define KMODCOV_HAVE_BOOL (LINUX_VERSION_CODE >= KERNEL_VERSION(2, 6, 19))
#endif
#if !KMODCOV_HAVE_BOOL
typedef _Bool bool;
enum { false = 0, true = 1 };
#endif

/* pr_fmt: 2.6.28, read from v2.6.28 include/linux/kernel.h */
#ifndef pr_fmt
#define pr_fmt(fmt) fmt
#endif
/* pr_err: 2.6.24, read from v2.6.24 include/linux/kernel.h */
#ifndef pr_err
#define pr_err(fmt, arg...) printk(KERN_ERR pr_fmt(fmt), ##arg)
#endif
/* pr_warning: 2.6.24, read from v2.6.24 include/linux/kernel.h */
#ifndef pr_warning
#define pr_warning(fmt, arg...) printk(KERN_WARNING pr_fmt(fmt), ##arg)
#endif

/* kmemdup: 2.6.19, read from v2.6.19 include/linux/string.h */
#ifndef KMODCOV_HAVE_KMEMDUP
#define KMODCOV_HAVE_KMEMDUP (LINUX_VERSION_CODE >= KERNEL_VERSION(2, 6, 19))
#endif
#if !KMODCOV_HAVE_KMEMDUP && !defined(KMODCOV_MEMDUP)
static inline void *kmodcov_compat_memdup(const void *p, size_t size)
{
	void *q = kmalloc(size, GFP_KERNEL);

	if (q)
		memcpy(q, p, size);
	return q;
}
#define KMODCOV_MEMDUP(p, size) kmodcov_compat_memdup((p), (size))
#endif

/* kasprintf: 2.6.18, read from v2.6.18 include/linux/kernel.h */
#ifndef KMODCOV_HAVE_KASPRINTF
#define KMODCOV_HAVE_KASPRINTF (LINUX_VERSION_CODE >= KERNEL_VERSION(2, 6, 18))
#endif
#if !KMODCOV_HAVE_KASPRINTF && !defined(KMODCOV_ASPRINTF)
/*
 * A plain static function, never inline: these kernels define inline as
 * always_inline, and gcc cannot inline a variadic function.
 */
static char *kmodcov_compat_asprintf(const char *fmt, ...)
	__attribute__((format(printf, 1, 2), unused));
static char *kmodcov_compat_asprintf(const char *fmt, ...)
{
	va_list ap;
	char *p;
	char one;
	int len;

	/* Measured into a one-byte buffer, not NULL: 2.6.16's vsnprintf() writes through NULL. */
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
#define KMODCOV_ASPRINTF(...) kmodcov_compat_asprintf(__VA_ARGS__)
#endif

/*
 * struct kobj_attribute and kobject_create_and_add(): 2.6.25, read from
 * v2.6.25 include/linux/kobject.h. Below it the shim declares the structure,
 * a sysfs_ops that dispatches to its show/store, and a kobj_type whose
 * release frees the hand-made directory object; KMODCOV_SYSFS_DIR and
 * KMODCOV_SYSFS_DIR_PUT below build and tear that object down.
 */
#ifndef KMODCOV_HAVE_KOBJ_ATTRIBUTE
#define KMODCOV_HAVE_KOBJ_ATTRIBUTE (LINUX_VERSION_CODE >= KERNEL_VERSION(2, 6, 25))
#endif
#if !KMODCOV_HAVE_KOBJ_ATTRIBUTE
struct kobj_attribute {
	struct attribute attr;
	ssize_t (*show)(struct kobject *kobj, struct kobj_attribute *attr, char *buf);
	ssize_t (*store)(struct kobject *kobj, struct kobj_attribute *attr, const char *buf,
			 size_t count);
};
/* The directory object and its sysfs_ops, compiled only when the build has not replaced both names. */
#if !defined(KMODCOV_SYSFS_DIR) || !defined(KMODCOV_SYSFS_DIR_PUT)
static ssize_t kmodcov_compat_attr_show(struct kobject *kobj, struct attribute *attr, char *buf)
{
	struct kobj_attribute *ka = container_of(attr, struct kobj_attribute, attr);

	return ka->show ? ka->show(kobj, ka, buf) : -EIO;
}
static ssize_t kmodcov_compat_attr_store(struct kobject *kobj, struct attribute *attr,
					 const char *buf, size_t count)
{
	struct kobj_attribute *ka = container_of(attr, struct kobj_attribute, attr);

	return ka->store ? ka->store(kobj, ka, buf, count) : -EIO;
}
static struct sysfs_ops kmodcov_compat_sysfs_ops = {
	.show = kmodcov_compat_attr_show,
	.store = kmodcov_compat_attr_store,
};
static void kmodcov_compat_kobj_release(struct kobject *kobj)
{
	kfree(kobj);
}
static struct kobj_type kmodcov_compat_ktype = {
	.release = kmodcov_compat_kobj_release,
	.sysfs_ops = &kmodcov_compat_sysfs_ops,
};
/*
 * Invariant: every path leaves PARENT's reference count where it started.
 * It rests on lib/kobject.c as it is from 2.6.16 to 2.6.24 (read in
 * 2.6.16.62 and v2.6.24): kobject_add() takes kobject_get(kobj->parent)
 * and, when create_dir() fails, drops it again with kobject_put(parent)
 * while leaving kobj->parent set; kobject_cleanup(), run by the last
 * kobject_put(), ends with kobject_put(kobj->parent); kobject_del() only
 * removes the directory and drops the reference kobject_add() took on kobj
 * itself. So kobj->parent is set only immediately before kobject_add() (a
 * kobject_set_name() failure finds no parent to drop), and cleared after a
 * failed kobject_add() (which already dropped it) before the final put.
 * On success the parent reference kobject_add() took is dropped once, by
 * kmodcov_compat_sysfs_dir_put() below.
 */
static inline struct kobject *kmodcov_compat_sysfs_dir(const char *name, struct kobject *parent)
{
	struct kobject *kobj = kzalloc(sizeof(*kobj), GFP_KERNEL);

	if (!kobj)
		return NULL;
	kobject_init(kobj);
	kobj->ktype = &kmodcov_compat_ktype;
	/* kobject_put() after kobject_init() runs the release above, which frees kobj. */
	if (kobject_set_name(kobj, "%s", name)) {
		kobject_put(kobj);
		return NULL;
	}
	kobj->parent = parent;
	if (kobject_add(kobj)) {
		kobj->parent = NULL;
		kobject_put(kobj);
		return NULL;
	}
	return kobj;
}
/*
 * Teardown invariant: once this returns, the directory object holds no
 * pointer into the consumer module. On 2.6.16 to 2.6.22 an open control
 * file keeps its own reference on this object (sysfs check_perm() takes
 * sysfs_get_kobject(), sysfs_release() drops it), so the last
 * kobject_put() can come after the consumer's struct module, which embeds
 * the parent mkobj, is freed. kobject_cleanup() would then put the parent
 * in freed memory. kobject_del() leaves the parent reference
 * kobject_add() took (2.6.16.62 and v2.6.24 kobject_del() are
 * sysfs_remove_dir() and unlink() only, and unlink() puts kobj, not its
 * parent), and kobject_cleanup() puts kobj->parent only when it is set, so
 * dropping it here and clearing the pointer is the single put of that
 * reference. The late put then frees only the library's own allocation,
 * with the release in this library's text, pinned while the file is open
 * by try_module_get(attr->owner) in check_perm().
 */
static inline void kmodcov_compat_sysfs_dir_put(struct kobject *kobj)
{
	struct kobject *parent;

	kobject_del(kobj);
	parent = kobj->parent;
	kobj->parent = NULL;
	kobject_put(parent);
	kobject_put(kobj);
}
#ifndef KMODCOV_SYSFS_DIR
#define KMODCOV_SYSFS_DIR(name, parent) kmodcov_compat_sysfs_dir((name), (parent))
#endif
#ifndef KMODCOV_SYSFS_DIR_PUT
#define KMODCOV_SYSFS_DIR_PUT(kobj) kmodcov_compat_sysfs_dir_put(kobj)
#endif
#endif /* the directory object */
#endif

/* ---- allocation, locks, sysfs: one arm each, except the big pair ------- */

#ifndef KMODCOV_ALLOC
#define KMODCOV_ALLOC(size) kzalloc((size), GFP_KERNEL)
#endif
#ifndef KMODCOV_ALLOC_ARRAY
#define KMODCOV_ALLOC_ARRAY(n, size) kcalloc((n), (size), GFP_KERNEL)
#endif
#ifndef KMODCOV_STRDUP
#define KMODCOV_STRDUP(s) kstrdup((s), GFP_KERNEL)
#endif
#ifndef KMODCOV_MEMDUP
#define KMODCOV_MEMDUP(p, size) kmemdup((p), (size), GFP_KERNEL)
#endif
#ifndef KMODCOV_ASPRINTF
#define KMODCOV_ASPRINTF(...) kasprintf(GFP_KERNEL, __VA_ARGS__)
#endif
#ifndef KMODCOV_FREE
#define KMODCOV_FREE(p) kfree(p)
#endif
/* kvmalloc arrived in 4.12 (kvfree alone in 3.15, and a pair must match). */
#ifndef KMODCOV_BIG_ALLOC
#if LINUX_VERSION_CODE < KERNEL_VERSION(4, 12, 0)
#define KMODCOV_BIG_ALLOC(size) vmalloc(size)
#else
#define KMODCOV_BIG_ALLOC(size) kvmalloc((size), GFP_KERNEL)
#endif
#endif
#ifndef KMODCOV_BIG_FREE
#if LINUX_VERSION_CODE < KERNEL_VERSION(4, 12, 0)
#define KMODCOV_BIG_FREE(p) vfree(p)
#else
#define KMODCOV_BIG_FREE(p) kvfree(p)
#endif
#endif
#ifndef KMODCOV_DEFINE_LOCK
#define KMODCOV_DEFINE_LOCK(name) static DEFINE_MUTEX(name)
#endif
#ifndef KMODCOV_LOCK
#define KMODCOV_LOCK(l) mutex_lock(l)
#endif
#ifndef KMODCOV_UNLOCK
#define KMODCOV_UNLOCK(l) mutex_unlock(l)
#endif
/*
 * The control files: /sys/module/<module>/kmodcov/{dump,reset}, a child of
 * the consumer's own module kobject. From 2.6.25 through 6.17 these four are
 * the kernel's own calls; below 2.6.25 the directory pair is the shim above.
 * KMODCOV_SYSFS_DIR returns NULL on failure and is called with kmodcov_lock
 * held. The other three are called without it, since the kernel waits in
 * them for a store that may want it. KMODCOV_SYSFS_GROUP returns 0
 * or a negative errno; KMODCOV_SYSFS_GROUP_REMOVE must wait for a store in
 * flight before it returns, as the default does. Below about 2.6.23 sysfs
 * does not drain stores, and the default does not wait; what makes it safe
 * there is that an open control file holds a reference on the directory
 * object (sysfs's check_perm() takes it, sysfs_release() drops it), the
 * attribute's owner (THIS_MODULE in __ATTR) pins this library while the
 * file is open, and a late store finds no client under the lock and
 * returns -ENODEV. KMODCOV_ATTR_TYPE is the
 * control files' attribute type and KMODCOV_ATTR(name, mode, show, store)
 * its initializer; its store is called as
 * store(struct kobject *, KMODCOV_ATTR_TYPE *, const char *, size_t).
 */
#ifndef KMODCOV_ATTR_TYPE
#define KMODCOV_ATTR_TYPE struct kobj_attribute
#endif
/* __ATTR rather than __ATTR_WO: 2.6.32 has only the former. */
#ifndef KMODCOV_ATTR
#define KMODCOV_ATTR(name, mode, show, store) __ATTR(name, mode, show, store)
#endif
#ifndef KMODCOV_SYSFS_DIR
#define KMODCOV_SYSFS_DIR(name, parent) kobject_create_and_add((name), (parent))
#endif
#ifndef KMODCOV_SYSFS_DIR_PUT
#define KMODCOV_SYSFS_DIR_PUT(kobj) kobject_put(kobj)
#endif
#ifndef KMODCOV_SYSFS_GROUP
#define KMODCOV_SYSFS_GROUP(kobj, group) sysfs_create_group((kobj), (group))
#endif
#ifndef KMODCOV_SYSFS_GROUP_REMOVE
#define KMODCOV_SYSFS_GROUP_REMOVE(kobj, group) sysfs_remove_group((kobj), (group))
#endif

/* ---- the version ladder ------------------------------------------------ */

/*
 * KMODCOV_INODE_UNLOCK(inode): release the directory lock lookup_create() or
 * kern_path_create() took on the parent. i_mutex on every kernel the ladder
 * reaches (2.6.16 to 4.4 for the arms that use it).
 */
#ifndef KMODCOV_INODE_UNLOCK
#define KMODCOV_INODE_UNLOCK(inode) mutex_unlock(&(inode)->i_mutex)
#endif

/*
 * KMODCOV_MKDIR(path): create the last component of the absolute PATH, whose
 * parents exist. 0 on success, -EEXIST when it already exists (the caller
 * treats that as success), another negative errno otherwise.
 */
#ifndef KMODCOV_MKDIR
#define KMODCOV_MKDIR(path) kmodcov_compat_mkdir(path)
#if LINUX_VERSION_CODE < KERNEL_VERSION(3, 1, 0)
/* Exported GPL by fs/namei.c; declared by dcache.h (included above) on this era too. */
static inline int kmodcov_compat_mkdir(const char *path)
{
	struct nameidata nd;
	struct dentry *d;
	int err;

#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 39)
	err = path_lookup(path, LOOKUP_PARENT, &nd);
#else
	/*
	 * UNTESTED: no kernel in make kmodcov's set lies in 2.6.39 to 3.0. This
	 * is the line above under its 2.6.39 name — path_lookup() with
	 * LOOKUP_PARENT became kern_path_parent() — and every other line of
	 * this arm is proven on 2.6.32. A 3.0 headers column would prove it;
	 * until then, a kmodcov_local.h that defines KMODCOV_MKDIR replaces this
	 * arm outright.
	 */
	err = kern_path_parent(path, &nd);
#endif
	if (err)
		return err;
	/* Takes the parent's i_mutex and holds it even on an error pointer, as mkdirat does. */
	d = lookup_create(&nd, 1);
	if (IS_ERR(d)) {
		err = PTR_ERR(d);
	} else {
#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 25)
		/* nd.path: 2.6.25, read from v2.6.25 include/linux/namei.h */
		err = vfs_mkdir(nd.dentry->d_inode, d, 0755);
#elif LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 26)
		/* mnt_want_write: 2.6.26, read from v2.6.26 include/linux/mount.h */
		err = vfs_mkdir(nd.path.dentry->d_inode, d, 0755);
#else
		err = mnt_want_write(nd.path.mnt);
		if (!err) {
			err = vfs_mkdir(nd.path.dentry->d_inode, d, 0755);
			mnt_drop_write(nd.path.mnt);
		}
#endif
		dput(d);
	}
#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 25)
	KMODCOV_INODE_UNLOCK(nd.dentry->d_inode);
	path_release(&nd);
#else
	KMODCOV_INODE_UNLOCK(nd.path.dentry->d_inode);
	path_put(&nd.path);
#endif
	return err;
}
#else
static inline int kmodcov_compat_mkdir(const char *path)
{
	struct path parent;
	struct dentry *d;
	int err;

	d = kern_path_create(AT_FDCWD, path, &parent, LOOKUP_DIRECTORY);
	if (IS_ERR(d))
		return PTR_ERR(d);
#if LINUX_VERSION_CODE < KERNEL_VERSION(3, 6, 0)
	/*
	 * UNTESTED: no kernel in make kmodcov's set lies in 3.1 to 3.5. On these
	 * kernels kern_path_create() takes no write reference and there is no
	 * done_path_create() (both arrive in 3.6), so this block takes the
	 * reference itself and releases what done_path_create() would, exactly
	 * as sys_mkdirat() did then; the vfs_mkdir() call is the 3.6 to 4.0 line,
	 * proven on 3.13. A 3.2 headers column would prove it; until then, a
	 * kmodcov_local.h that defines KMODCOV_MKDIR replaces this arm outright.
	 */
	err = mnt_want_write(parent.mnt);
	if (!err) {
		err = vfs_mkdir(parent.dentry->d_inode, d, 0755);
		mnt_drop_write(parent.mnt);
	}
	dput(d);
	KMODCOV_INODE_UNLOCK(parent.dentry->d_inode);
	path_put(&parent);
#else
#if LINUX_VERSION_CODE < KERNEL_VERSION(4, 1, 0)
	err = vfs_mkdir(parent.dentry->d_inode, d, 0755);
#elif LINUX_VERSION_CODE < KERNEL_VERSION(5, 12, 0)
	err = vfs_mkdir(d_inode(parent.dentry), d, 0755);
#elif LINUX_VERSION_CODE < KERNEL_VERSION(6, 3, 0)
	err = vfs_mkdir(mnt_user_ns(parent.mnt), d_inode(parent.dentry), d, 0755);
#elif LINUX_VERSION_CODE < KERNEL_VERSION(6, 15, 0)
	err = vfs_mkdir(mnt_idmap(parent.mnt), d_inode(parent.dentry), d, 0755);
#else
	/*
	 * vfs_mkdir() returns the dentry now and has already dropped the one
	 * passed in on error; done_path_create() takes the error pointer, the
	 * kernel's own do_mkdirat() pattern.
	 */
	d = vfs_mkdir(mnt_idmap(parent.mnt), d_inode(parent.dentry), d, 0755);
	err = IS_ERR(d) ? PTR_ERR(d) : 0;
#endif
	done_path_create(&parent, d);
#endif
	return err;
}
#endif
#endif

/*
 * KMODCOV_FILE_WRITE(file, buf, len, ppos): write LEN bytes of a kernel buffer
 * at *PPOS, advancing it; the bytes written or a negative errno — the
 * contract kernel_write() has had since 4.14.
 */
#ifndef KMODCOV_FILE_WRITE
#define KMODCOV_FILE_WRITE(file, buf, len, ppos) \
	kmodcov_compat_file_write((file), (buf), (len), (ppos))
#if LINUX_VERSION_CODE < KERNEL_VERSION(3, 9, 0)
static inline ssize_t kmodcov_compat_file_write(struct file *file, const char *buf, size_t len,
					      loff_t *ppos)
{
	mm_segment_t old_fs = get_fs();
	ssize_t w;

	set_fs(KERNEL_DS);
	w = vfs_write(file, (const char __user __force *)buf, len, ppos);
	set_fs(old_fs);
	return w;
}
#elif LINUX_VERSION_CODE < KERNEL_VERSION(4, 14, 0)
static inline ssize_t kmodcov_compat_file_write(struct file *file, const char *buf, size_t len,
					      loff_t *ppos)
{
	ssize_t w = kernel_write(file, buf, len, *ppos); /* the offset by value */

	if (w > 0)
		*ppos += w;
	return w;
}
#else
static inline ssize_t kmodcov_compat_file_write(struct file *file, const char *buf, size_t len,
					      loff_t *ppos)
{
	return kernel_write(file, buf, len, ppos);
}
#endif
#endif

/*
 * KMODCOV_FILE_READ(file, buf, len, ppos): read up to LEN bytes into a kernel
 * buffer from *PPOS, advancing it; the bytes read (0 at end of file) or a
 * negative errno — the contract kernel_read() has had since 4.14.
 */
#ifndef KMODCOV_FILE_READ
#define KMODCOV_FILE_READ(file, buf, len, ppos) \
	kmodcov_compat_file_read((file), (buf), (len), (ppos))
#if LINUX_VERSION_CODE < KERNEL_VERSION(4, 14, 0)
static inline ssize_t kmodcov_compat_file_read(struct file *file, char *buf, size_t len,
					     loff_t *ppos)
{
	int r = kernel_read(file, *ppos, buf, len); /* the offset by value */

	if (r > 0)
		*ppos += r;
	return r;
}
#else
static inline ssize_t kmodcov_compat_file_read(struct file *file, char *buf, size_t len,
					     loff_t *ppos)
{
	return kernel_read(file, buf, len, ppos);
}
#endif
#endif

/* KMODCOV_WITHIN_MODULE(addr, mod): true when ADDR lies in MOD's core or init range. */
/* within_module_core: 2.6.29, read from v2.6.29 include/linux/module.h */
#ifndef KMODCOV_WITHIN_MODULE
#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 29)
#define KMODCOV_WITHIN_MODULE(addr, mod)                                         \
	(((addr) >= (unsigned long)(mod)->module_core &&                         \
	  (addr) < (unsigned long)(mod)->module_core + (mod)->core_size) ||      \
	 ((mod)->module_init && (addr) >= (unsigned long)(mod)->module_init &&   \
	  (addr) < (unsigned long)(mod)->module_init + (mod)->init_size))
#elif LINUX_VERSION_CODE < KERNEL_VERSION(3, 17, 0)
#define KMODCOV_WITHIN_MODULE(addr, mod)                                         \
	(within_module_core((addr), (mod)) || within_module_init((addr), (mod)))
#else
#define KMODCOV_WITHIN_MODULE(addr, mod) within_module((addr), (mod))
#endif
#endif

/* ---- printk and list helpers older kernels lack ------------------------ */

#ifndef pr_warn /* 2.6.37; pr_warning, its older name, is gone since 5.5 */
#define pr_warn pr_warning
#endif

/* The list helpers the vendored clang backend uses. */

/* list_first_entry: 2.6.22, read from v2.6.22 include/linux/list.h */
#ifndef list_first_entry
#define list_first_entry(ptr, type, member) list_entry((ptr)->next, type, member)
#endif
/* list_is_last: 2.6.18, read from v2.6.18 include/linux/list.h */
#ifndef KMODCOV_HAVE_LIST_IS_LAST
#define KMODCOV_HAVE_LIST_IS_LAST (LINUX_VERSION_CODE >= KERNEL_VERSION(2, 6, 18))
#endif
#if !KMODCOV_HAVE_LIST_IS_LAST
static inline int list_is_last(const struct list_head *list, const struct list_head *head)
{
	return list->next == head;
}
#endif

#ifndef list_first_entry_or_null /* 3.10 */
#define list_first_entry_or_null(ptr, type, member)                            \
	(!list_empty(ptr) ? list_first_entry(ptr, type, member) : NULL)
#endif
#ifndef list_last_entry /* 3.13 */
#define list_last_entry(ptr, type, member) list_entry((ptr)->prev, type, member)
#endif
#ifndef list_next_entry /* 3.13 */
#define list_next_entry(pos, member) list_entry((pos)->member.next, typeof(*(pos)), member)
#endif
#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 38)
static inline void __list_del_entry(struct list_head *entry)
{
	__list_del(entry->prev, entry->next);
}
#endif

/* ---- compile-time assertions ------------------------------------------- */

/*
 * KMODCOV_STATIC_ASSERT(cond, name): fails the build when COND is false, with
 * NAME in the compiler's message ("size of array 'NAME' is negative"). A
 * negative-array typedef rather than _Static_assert or BUILD_BUG_ON_MSG: gcc
 * 4.7 under a 2.6 kbuild's -std=gnu89 has neither, and the typedef works at
 * file scope on every gcc and clang the library builds with. NAME must be
 * unique in its file.
 */
#ifndef KMODCOV_STATIC_ASSERT
#define KMODCOV_STATIC_ASSERT(cond, name) \
	typedef char name[(cond) ? 1 : -1] __attribute__((unused))
#endif

#endif /* OTTO_KMODCOV_COMPAT_H */
