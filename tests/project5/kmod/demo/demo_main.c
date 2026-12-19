// SPDX-License-Identifier: GPL-2.0
/*
 * otto_kmod_demo: a bounded queue instrumented with otto_kmodcov. Write a
 * command to /sys/module/otto_kmod_demo/parameters/cmd (every kernel) or,
 * where debugfs is built in, to /sys/kernel/debug/otto_kmod_demo/ctl, and
 * read the counters back from ctl; a rejected command is reported in `err=`,
 * not as a failed write.
 */
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/debugfs.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/version.h>
#if LINUX_VERSION_CODE >= KERNEL_VERSION(2, 6, 18)
#include <linux/uaccess.h>
#endif

#include "demo.h"
#include "demo_compat.h"
#ifndef OTTO_KMOD_KERNEL_GCOV
#include "kmodcov.h"
KMODCOV_DECLARE();
#endif
static struct demo_queue queue;
static DEFINE_MUTEX(demo_lock);
#ifdef CONFIG_DEBUG_FS
static struct dentry *demo_dir;
#endif
static int last_error;
/*
 * Set under demo_lock at the end of init, cleared under it at the start of
 * exit: a command that arrives outside that window (a `cmd=` on the insmod
 * line runs before init; a parameter or ctl write can race the unload) is
 * refused with -EBUSY instead of reaching a queue that is not there.
 */
static int demo_ready;
static long last_sum;

/* One command, whichever file it came through: the parameter or debugfs ctl. */
static int demo_apply(char *line, size_t n)
{
	struct demo_request req = {};
	int err;

	mutex_lock(&demo_lock);
	if (!demo_ready) {
		mutex_unlock(&demo_lock);
		return -EBUSY;
	}
	err = demo_parse(line, n, &req);
	if (!err) {
		switch (req.cmd) {
		case DEMO_CMD_ENQUEUE:
			err = demo_enqueue(&queue, (int)req.arg);
			break;
		case DEMO_CMD_DRAIN:
			demo_drain(&queue, &last_sum);
			break;
		case DEMO_CMD_POLICY:
			queue.policy = req.policy;
			break;
		case DEMO_CMD_LIMIT:
			err = demo_set_limit(&queue, (size_t)req.arg);
			break;
		}
	}
	last_error = err;
	mutex_unlock(&demo_lock);
	return 0;
}

/* The parameter: the same commands as ctl, with no debugfs needed. */
#if LINUX_VERSION_CODE < KERNEL_VERSION(2, 6, 36)
static int demo_cmd_set(const char *val, struct kernel_param *kp)
#else
static int demo_cmd_set(const char *val, const struct kernel_param *kp)
#endif
{
	char line[32];
	size_t n;

	if (!val) /* a bare `cmd` on the insmod line */
		return -EINVAL;
	n = strlen(val);
	if (n >= sizeof(line))
		return -E2BIG;
	memcpy(line, val, n);
	return demo_apply(line, n);
}
module_param_call(cmd, demo_cmd_set, NULL, NULL, 0200);

#ifdef CONFIG_DEBUG_FS
static ssize_t ctl_write(struct file *f, const char __user *ubuf, size_t n, loff_t *off)
{
	char line[32];
	int err;

	if (n >= sizeof(line))
		return -E2BIG;
	if (copy_from_user(line, ubuf, n))
		return -EFAULT;
	err = demo_apply(line, n);
	return err ? err : n;
}

static ssize_t ctl_read(struct file *f, char __user *ubuf, size_t n, loff_t *off)
{
	char out[160];
	int len;

	mutex_lock(&demo_lock);
	len = scnprintf(out, sizeof(out),
			"len=%zu cap=%zu policy=%d enqueued=%lu dropped=%lu drained=%lu sum=%ld err=%d\n",
			queue.len, queue.cap, queue.policy, queue.enqueued, queue.dropped,
			queue.drained, last_sum, last_error);
	mutex_unlock(&demo_lock);
	return simple_read_from_buffer(ubuf, n, off, out, len);
}

static const struct file_operations ctl_fops = {
	.owner = THIS_MODULE,
	.open = simple_open,
	.read = ctl_read,
	.write = ctl_write,
	.llseek = default_llseek,
};
#endif /* CONFIG_DEBUG_FS */

static int __init demo_init(void)
{
	int err = KMODCOV_INIT();

	if (err)
		return err;
	err = demo_queue_init(&queue, 8);
	if (err) {
		KMODCOV_EXIT();
		return err;
	}
#ifdef CONFIG_DEBUG_FS
	demo_dir = debugfs_create_dir("otto_kmod_demo", NULL);
	debugfs_create_file("ctl", 0600, demo_dir, NULL, &ctl_fops);
#endif
	mutex_lock(&demo_lock);
	demo_ready = 1;
	mutex_unlock(&demo_lock);
	pr_info("loaded, queue capacity %zu\n", queue.cap);
	return 0;
}

static void __exit demo_exit(void)
{
	long sum;

	mutex_lock(&demo_lock);
	demo_ready = 0;
	mutex_unlock(&demo_lock);
#ifdef CONFIG_DEBUG_FS
	debugfs_remove_recursive(demo_dir);
#endif
	if (queue.len)
		pr_info("draining %zu item(s) left at exit\n", demo_drain(&queue, &sum));
	demo_queue_free(&queue);
	pr_info("unloaded after %lu enqueue(s), %lu dropped\n", queue.enqueued, queue.dropped);
	KMODCOV_EXIT();
}

module_init(demo_init);
module_exit(demo_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("otto coverage demo: a bounded queue with three eviction policies");
MODULE_AUTHOR("otto");
