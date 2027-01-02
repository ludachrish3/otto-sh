/*
 * Drives otto_kmodcov's own kmodcov.c and backend as a user-space program:
 * kshim.h's definitions, then two "modules" registered and unregistered the
 * way KMODCOV_INIT()/KMODCOV_EXIT() do, their sysfs dump/reset stores called
 * directly: unit.c, instrumented, and the pair, unit.c twice under other names
 * with another gcov format.
 *
 *   harness <cov_dir> <op>...
 *
 * ops, run in order: load, unload, run:<n> (unit.c's loop, n iterations),
 * dump, reset, each of them for the pair with "pair-" before it (pair-run:<n>
 * runs the first unit's loop n times and the second's 2n), pair-load-inside
 * (the pair registers while the next load creates its files),
 * fail-read:<errno> (every file read returns -errno from now on; 0 stops it),
 * fail-dir and fail-files (the next creation of the sysfs directory, or of the
 * files in it, fails), fail-alloc:<n> (the n-th allocation from now on fails,
 * once, a directory and its files being one each; 0 stops it), fired (whether
 * that one was reached), held (the allocations not freed yet),
 * version:<word> (gcc backends only: the major the gcc backend decodes from a
 * gcov version word), built-by:<word> (gcc backends only:
 * gcov_info_built_by_this_compiler() on a unit whose version word is <word>,
 * printed as "<op> <answer> <have> <want>"). Each other op prints one line to
 * stdout: "<op> <result>".
 * Library log lines go to stderr as "kmodcov[<level>]: <line>".
 */
#include <sys/stat.h>

#include "kmodcov.h"
#include "kmodcov_gcov.h"

/* ---- kshim.h's out-of-line half ----------------------------------------- */

struct task_struct kshim_task;
int kshim_read_error;
bool kshim_within_module_result = true;
long kshim_held;
static long kshim_fail_in; /* allocations until the one that fails; 0 for none */
static bool kshim_fired; /* the allocation asked for last was reached */

bool kshim_alloc_fails(void)
{
	if (!kshim_fail_in || --kshim_fail_in)
		return false;
	kshim_fired = true;
	return true;
}

void kshim_log(const char *level, const char *fmt, ...)
{
	va_list ap;

	fprintf(stderr, "kmodcov[%s]: ", level);
	va_start(ap, fmt);
	vfprintf(stderr, fmt, ap);
	va_end(ap);
}

char *kasprintf(int gfp, const char *fmt, ...)
{
	va_list ap;
	char *s = NULL;

	(void)gfp;
	if (kshim_alloc_fails())
		return NULL;
	va_start(ap, fmt);
	if (vasprintf(&s, fmt, ap) < 0)
		s = NULL;
	va_end(ap);
	return kshim_hold(s);
}

struct file *filp_open(const char *path, int flags, int mode)
{
	struct file *f;
	int fd = open(path, flags, mode);

	if (fd < 0)
		return ERR_PTR(-errno);
	f = malloc(sizeof(*f));
	f->fd = fd;
	return f;
}

int filp_close(struct file *f, void *id)
{
	(void)id;
	close(f->fd);
	free(f);
	return 0;
}

ssize_t kernel_write(struct file *f, const void *buf, size_t len, loff_t *pos)
{
	ssize_t w = pwrite(f->fd, buf, len, *pos);

	if (w < 0)
		return -errno;
	*pos += w;
	return w;
}

ssize_t kernel_read(struct file *f, void *buf, size_t len, loff_t *pos)
{
	ssize_t r;

	if (kshim_read_error)
		return kshim_read_error;
	r = pread(f->fd, buf, len, *pos);
	if (r < 0)
		return -errno;
	*pos += r;
	return r;
}

int kshim_mkdir(const char *path)
{
	return mkdir(path, 0755) ? -errno : 0;
}

/* One "module": its constructors, its instrumented loop, and its sysfs directory. */
struct consumer {
	struct module mod;
	const kmodcov_ctor_fn *begin, *end;
	int (*run)(int n);
	struct kobject dir;
	const struct attribute_group *files;
};

static bool kshim_fail_dir, kshim_fail_files;
static struct consumer *kshim_load_inside; /* registers while the next one's files are created */
static const char *cov_dir;

static long load(struct consumer *c)
{
	return kmodcov_register(&c->mod, c->begin + 1, c->end, cov_dir);
}

/* Whether the failure *ASKED for is due, once. */
static bool kshim_due(bool *asked)
{
	bool due = *asked;

	*asked = false;
	return due;
}

struct kobject *kshim_sysfs_dir(const char *name, struct kobject *parent)
{
	struct consumer *c = container_of(parent, struct consumer, mod.mkobj.kobj);

	if (kshim_alloc_fails() || kshim_due(&kshim_fail_dir))
		return NULL;
	c->dir.name = name;
	return kshim_hold(&c->dir);
}

void kshim_sysfs_dir_put(struct kobject *kobj)
{
	(void)kobj;
	kshim_held--;
}

int kshim_sysfs_group(struct kobject *kobj, const struct attribute_group *group)
{
	struct consumer *inside = kshim_load_inside;

	kshim_load_inside = NULL;
	if (inside) {
		printf("loaded-inside %ld\n", load(inside));
		fflush(stdout);
	}
	if (kshim_alloc_fails() || kshim_due(&kshim_fail_files))
		return -ENOMEM;
	container_of(kobj, struct consumer, dir)->files = group;
	kshim_held++;
	return 0;
}

void kshim_sysfs_group_remove(struct kobject *kobj)
{
	container_of(kobj, struct consumer, dir)->files = NULL;
	kshim_held--;
}

/* ---- the harness ---------------------------------------------------------- */

int kc_loop(int n); /* unit.c, and the pair's two copies of it */
int kc_one_loop(int n);
int kc_two_loop(int n);
extern const kmodcov_ctor_fn kc_pair_ctors_begin, kc_pair_ctors_end;

static int pair_run(int n)
{
	return kc_one_loop(n) + kc_two_loop(2 * n);
}

static struct consumer single = { { .name = "kshim_demo" }, &__kmodcov_ctors_begin,
				  &__kmodcov_ctors_end, kc_loop };
static struct consumer pair = { { .name = "kshim_pair" }, &kc_pair_ctors_begin,
				&kc_pair_ctors_end, pair_run };

static long store(struct consumer *c, const char *name)
{
	struct attribute **a;

	if (!c->files)
		return -ENODEV;
	for (a = c->files->attrs; *a; a++) {
		struct kobj_attribute *ka = container_of(*a, struct kobj_attribute, attr);

		if (!strcmp((*a)->name, name))
			return ka->store(&c->dir, ka, "1\n", 2);
	}
	return -ENOENT;
}

int main(int argc, char **argv)
{
	int i;

	if (argc < 2) {
		fprintf(stderr, "usage: harness <cov_dir> <op>...\n");
		return 2;
	}
	cov_dir = argv[1];
	for (i = 2; i < argc; i++) {
		const char *op = argv[i];
		bool for_pair = !strncmp(op, "pair-", 5);
		struct consumer *c = for_pair ? &pair : &single;
		const char *verb = for_pair ? op + 5 : op;
		long r;

		if (!strcmp(verb, "load")) {
			r = load(c);
		} else if (!strcmp(verb, "load-inside")) {
			kshim_load_inside = c;
			r = 0;
		} else if (!strcmp(verb, "unload")) {
			kmodcov_unregister(&c->mod);
			r = 0;
		} else if (!strncmp(verb, "run:", 4)) {
			r = c->run(atoi(verb + 4));
		} else if (!strcmp(verb, "dump") || !strcmp(verb, "reset")) {
			r = store(c, verb);
		} else if (!strcmp(op, "outside-module")) {
			kshim_within_module_result = false;
			r = 0;
		} else if (!strncmp(op, "fail-read:", 10)) {
			kshim_read_error = -atoi(op + 10);
			r = 0;
		} else if (!strncmp(op, "fail-alloc:", 11)) {
			kshim_fail_in = atol(op + 11);
			kshim_fired = false;
			r = 0;
		} else if (!strcmp(op, "fired")) {
			r = kshim_fired;
		} else if (!strcmp(op, "fail-dir")) {
			kshim_fail_dir = true;
			r = 0;
		} else if (!strcmp(op, "fail-files")) {
			kshim_fail_files = true;
			r = 0;
		} else if (!strcmp(op, "held")) {
			r = kshim_held;
#ifndef __clang__
		} else if (!strncmp(op, "version:", 8)) {
			r = gcov_version_major(strtoul(op + 8, NULL, 0));
		} else if (!strncmp(op, "built-by:", 9)) {
			/*
			 * A unit is read only through its version word, the first
			 * field of gcc's struct gcov_info (whose layout only the
			 * backend sees); the rest stays zero. The union gives the
			 * storage the alignment of every member type that struct
			 * holds (pointers, unsigned int, gcov_type), in
			 * plain C any compiler accepts.
			 */
			union {
				unsigned int version;
				void *pointer;
				gcov_type counter;
				long double widest;
				unsigned char bytes[512];
			} unit;
			int have = 0, want = 0;
			bool same;

			memset(&unit, 0, sizeof(unit));
			unit.version = strtoul(op + 9, NULL, 0);
			same = gcov_info_built_by_this_compiler((struct gcov_info *)&unit,
								single.mod.name, &have, &want);
			printf("%s %d %d %d\n", op, same, have, want);
			fflush(stdout);
			continue;
#endif
		} else {
			fprintf(stderr, "unknown op %s\n", op);
			return 2;
		}
		printf("%s %ld\n", op, r);
		fflush(stdout);
	}
	return 0;
}
