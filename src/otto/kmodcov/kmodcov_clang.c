// SPDX-License-Identifier: GPL-2.0
/*
 * Vendored from Linux v6.8 kernel/gcov/clang.c for otto_kmodcov. Changed from
 * the original: the include name; llvm_gcov_init() serialises its writeout
 * window under a lock of its own and hands the finished gcov_info to
 * kmodcov_ctor_info() instead of the in-kernel gcov's list, lock and event
 * (otto_kmodcov keeps its own per-client list in kmodcov.c); local
 * prototypes for the llvm_* entry points; gcov_info_import(), the reader of
 * what convert_to_gcda() writes, after it; the two other backend hooks
 * kmodcov_gcov.h declares, at the end of the file; the size assertions and
 * kmodcov_clang_plausible() before gcov_info_filename(); every allocation, free,
 * lock and within-module check routed through the KMODCOV_ macros in
 * kmodcov_compat.h, so a build may replace them; the dropped
 * <linux/printk.h> include (2.6.37; <linux/kernel.h> above it already
 * provides printk and the pr_* macros on every kernel in the range); and
 * store_gcov_u32()/store_gcov_u64(), vendored verbatim from Linux v6.8
 * kernel/gcov/base.c — convert_to_gcda() below calls them, but upstream
 * they live in base.c, not clang.c, and this backend has no
 * base.c-equivalent translation unit of its own (kmodcov_gcc.c carries the
 * same pair for the same reason: Kbuild links exactly one backend, gcc or
 * clang, so the duplicate definition never collides).
 */
/*
 * Copyright (C) 2019 Google, Inc.
 * modified from kernel/gcov/gcc_4_7.c
 *
 * This software is licensed under the terms of the GNU General Public
 * License version 2, as published by the Free Software Foundation, and
 * may be copied, distributed, and modified under those terms.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 *
 * LLVM uses profiling data that's deliberately similar to GCC, but has a
 * very different way of exporting that data.  LLVM calls llvm_gcov_init() once
 * per module, and provides a couple of callbacks that we can use to ask for
 * more data.
 *
 * We care about the "writeout" callback, which in turn calls back into
 * compiler-rt/this module to dump all the gathered coverage data to disk:
 *
 *    llvm_gcda_start_file()
 *      llvm_gcda_emit_function()
 *      llvm_gcda_emit_arcs()
 *      llvm_gcda_emit_function()
 *      llvm_gcda_emit_arcs()
 *      [... repeats for each function ...]
 *    llvm_gcda_summary_info()
 *    llvm_gcda_end_file()
 *
 * This design is much more stateless and unstructured than gcc's, and is
 * intended to run at process exit.  This forces us to keep some local state
 * about which module we're dealing with at the moment.  On the other hand, it
 * also means we don't depend as much on how LLVM represents profiling data
 * internally.
 *
 * See LLVM's lib/Transforms/Instrumentation/GCOVProfiling.cpp for more
 * details on how this works, particularly GCOVProfiler::emitProfileArcs(),
 * GCOVProfiler::insertCounterWriteout(), and
 * GCOVProfiler::insertFlush().
 */

/*
 * Kbuild force-includes a kmodcov_local.h before this file when one exists, and
 * such a header pulls kernel headers of its own, so printk.h's own pr_fmt may
 * already be defined here. Undefine it first: without one, this redefinition
 * warns.
 */
#undef pr_fmt
#define pr_fmt(fmt)	"gcov: " fmt

#include <linux/kernel.h>
#include <linux/list.h>
#include <linux/slab.h>
#include <linux/mm.h>
#include "kmodcov_gcov.h"

typedef void (*llvm_gcov_callback)(void);

struct gcov_info {
	struct list_head head;

	const char *filename;
	unsigned int version;
	u32 checksum;

	struct list_head functions;
};

struct gcov_fn_info {
	struct list_head head;

	u32 ident;
	u32 checksum;
	u32 cfg_checksum;

	u32 num_counters;
	u64 *counters;
};

/*
 * The calls clang 21's gcov pass inserts into instrumented code pass every
 * argument on the stack, whatever -mregparm the unit is built with (other
 * clang versions were not checked). On an i386 kernel built with
 * -mregparm=3 these hooks would otherwise read their arguments from
 * registers, so each one is pinned to the stack convention.
 */
#ifdef __i386__
#define KMODCOV_LLVM_ABI __attribute__((regparm(0)))
#else
#define KMODCOV_LLVM_ABI
#endif

KMODCOV_LLVM_ABI void llvm_gcov_init(llvm_gcov_callback writeout, llvm_gcov_callback flush);
KMODCOV_LLVM_ABI void llvm_gcda_start_file(const char *orig_filename, u32 version, u32 checksum);
KMODCOV_LLVM_ABI void llvm_gcda_emit_function(u32 ident, u32 func_checksum, u32 cfg_checksum);
KMODCOV_LLVM_ABI void llvm_gcda_emit_arcs(u32 num_counters, u64 *counters);
KMODCOV_LLVM_ABI void llvm_gcda_summary_info(void);
KMODCOV_LLVM_ABI void llvm_gcda_end_file(void);

static struct gcov_info *current_info;

/* The function the callbacks are describing, or NULL if its record could not be allocated. */
static struct gcov_fn_info *current_fn;

/* Whether a function of current_info is missing because its record could not be allocated. */
static bool current_info_incomplete;

/*
 * current_info's window spans the writeout callback's five calls. The
 * registering thread runs constructors under otto_kmodcov's own lock, but a
 * CONFIG_CONSTRUCTORS kernel's loader runs a module's constructors during
 * load, on any CPU, while a walk may be in flight elsewhere — so the window
 * is serialised here. It is released before kmodcov_ctor_info(), so the
 * library's lock is never taken under this one; the other order is the
 * only one that occurs, the registering thread holding the library's lock
 * across the walk that reaches this writeout.
 */
KMODCOV_DEFINE_LOCK(llvm_gcov_writeout_lock);

static LIST_HEAD(clang_gcov_list);

KMODCOV_LLVM_ABI void llvm_gcov_init(llvm_gcov_callback writeout, llvm_gcov_callback flush)
{
	struct gcov_info *info = KMODCOV_ALLOC(sizeof(*info));
	bool incomplete;

	if (!info) {
		kmodcov_ctor_failed(-ENOMEM);
		return;
	}

	INIT_LIST_HEAD(&info->head);
	INIT_LIST_HEAD(&info->functions);

	KMODCOV_LOCK(&llvm_gcov_writeout_lock);
	current_info = info;
	current_fn = NULL;
	current_info_incomplete = false;
	writeout();
	incomplete = current_info_incomplete;
	current_fn = NULL;
	current_info = NULL;
	KMODCOV_UNLOCK(&llvm_gcov_writeout_lock);
	if (incomplete) {
		gcov_info_forget(info);
		kmodcov_ctor_failed(-ENOMEM);
		return;
	}
	kmodcov_ctor_info(info);
}
EXPORT_SYMBOL(llvm_gcov_init);

KMODCOV_LLVM_ABI void llvm_gcda_start_file(const char *orig_filename, u32 version, u32 checksum)
{
	current_info->filename = orig_filename;
	current_info->version = version;
	current_info->checksum = checksum;
}
EXPORT_SYMBOL(llvm_gcda_start_file);

KMODCOV_LLVM_ABI void llvm_gcda_emit_function(u32 ident, u32 func_checksum, u32 cfg_checksum)
{
	struct gcov_fn_info *info = KMODCOV_ALLOC(sizeof(*info));

	current_fn = info;
	if (!info) {
		current_info_incomplete = true;
		return;
	}

	INIT_LIST_HEAD(&info->head);
	info->ident = ident;
	info->checksum = func_checksum;
	info->cfg_checksum = cfg_checksum;
	list_add_tail(&info->head, &current_info->functions);
}
EXPORT_SYMBOL(llvm_gcda_emit_function);

KMODCOV_LLVM_ABI void llvm_gcda_emit_arcs(u32 num_counters, u64 *counters)
{
	/* Without a record of their own, these counters are not another function's. */
	if (!current_fn)
		return;
	current_fn->num_counters = num_counters;
	current_fn->counters = counters;
}
EXPORT_SYMBOL(llvm_gcda_emit_arcs);

KMODCOV_LLVM_ABI void llvm_gcda_summary_info(void)
{
}
EXPORT_SYMBOL(llvm_gcda_summary_info);

KMODCOV_LLVM_ABI void llvm_gcda_end_file(void)
{
}
EXPORT_SYMBOL(llvm_gcda_end_file);

/*
 * What the llvm_gcda_* callbacks store, sized as LLVM passes it (the
 * callback signatures above, the same for every clang major this backend
 * takes): u32 words and a u64 counter array, on 64-bit and 32-bit alike.
 */
KMODCOV_STATIC_ASSERT(sizeof(((struct gcov_info *)0)->version) == 4, kmodcov_layout_clang_version);
KMODCOV_STATIC_ASSERT(sizeof(((struct gcov_info *)0)->checksum) == 4, kmodcov_layout_clang_checksum);
KMODCOV_STATIC_ASSERT(sizeof(((struct gcov_info *)0)->filename) == sizeof(void *),
		      kmodcov_layout_clang_filename);
KMODCOV_STATIC_ASSERT(sizeof(((struct gcov_fn_info *)0)->ident) == 4, kmodcov_layout_clang_ident);
KMODCOV_STATIC_ASSERT(sizeof(((struct gcov_fn_info *)0)->checksum) == 4,
		      kmodcov_layout_clang_fn_checksum);
KMODCOV_STATIC_ASSERT(sizeof(((struct gcov_fn_info *)0)->cfg_checksum) == 4,
		      kmodcov_layout_clang_cfg_checksum);
KMODCOV_STATIC_ASSERT(sizeof(((struct gcov_fn_info *)0)->num_counters) == 4,
		      kmodcov_layout_clang_num_counters);
KMODCOV_STATIC_ASSERT(sizeof(((struct gcov_fn_info *)0)->counters) == sizeof(void *),
		      kmodcov_layout_clang_counters);
KMODCOV_STATIC_ASSERT(sizeof(*((struct gcov_fn_info *)0)->counters) == 8,
		      kmodcov_layout_clang_counter);

#ifdef __clang__
#define KMODCOV_CC_NAME "clang"
#define KMODCOV_CC_MAJOR __clang_major__
#define KMODCOV_CC_MINOR __clang_minor__
#else
#define KMODCOV_CC_NAME "gcc"
#define KMODCOV_CC_MAJOR __GNUC__
#define KMODCOV_CC_MINOR __GNUC_MINOR__
#endif

/*
 * The load-time check of a consumer's first unit. Unlike gcc's, the
 * gcov_info and gcov_fn_info here are not the consumer's data: this backend
 * builds them itself from the values LLVM's constructor passes to
 * llvm_gcda_start_file() and llvm_gcda_emit_function(), so their layout
 * cannot be wrong and is not what this checks. What it can catch is a
 * constructor ABI this build misreads — the filename pointer and each
 * function's counter array landing outside the consumer module, or a
 * runaway function list. It cannot catch a wrong counter count or checksum
 * that still points inside the module. A unit with no functions is
 * accepted: clang emits a constructor for a unit with only data, so zero is
 * a real count. pr_err under a bare pr_fmt for this one function (restored
 * after it), so the refusal does not carry this file's "gcov: " prefix and
 * goes through the same pr_err every other message here uses.
 */
#undef pr_fmt
#define pr_fmt(fmt) fmt
static int kmodcov_clang_plausible(const struct gcov_info *info, struct module *mod)
{
	struct gcov_fn_info *fn;
	unsigned long n = 0;

	if (!KMODCOV_WITHIN_MODULE((unsigned long)info->filename, mod))
		goto refuse;
	list_for_each_entry(fn, &info->functions, head) {
		if (++n > KMODCOV_MAX_UNIT_FUNCTIONS)
			goto refuse;
		if (fn->num_counters &&
		    !KMODCOV_WITHIN_MODULE((unsigned long)fn->counters, mod))
			goto refuse;
	}
	return 0;
refuse:
	pr_err("otto_kmodcov: %s: the first unit's coverage data is not laid out as this library expects (built by %s %d.%d?); refusing it\n",
	       mod->name, KMODCOV_CC_NAME, KMODCOV_CC_MAJOR, KMODCOV_CC_MINOR);
	return -EINVAL;
}
#undef pr_fmt
#define pr_fmt(fmt)	"gcov: " fmt

int gcov_info_plausible(struct gcov_info *info, struct module *mod)
{
	return kmodcov_clang_plausible(info, mod);
}

/**
 * gcov_info_filename - return info filename
 * @info: profiling data set
 */
const char *gcov_info_filename(struct gcov_info *info)
{
	return info->filename;
}

/**
 * gcov_info_version - return info version
 * @info: profiling data set
 */
unsigned int gcov_info_version(struct gcov_info *info)
{
	return info->version;
}

/**
 * gcov_info_next - return next profiling data set
 * @info: profiling data set
 *
 * Returns next gcov_info following @info or first gcov_info in the chain if
 * @info is %NULL.
 */
struct gcov_info *gcov_info_next(struct gcov_info *info)
{
	if (!info)
		return list_first_entry_or_null(&clang_gcov_list,
				struct gcov_info, head);
	if (list_is_last(&info->head, &clang_gcov_list))
		return NULL;
	return list_next_entry(info, head);
}

/**
 * gcov_info_link - link/add profiling data set to the list
 * @info: profiling data set
 */
void gcov_info_link(struct gcov_info *info)
{
	list_add_tail(&info->head, &clang_gcov_list);
}

/**
 * gcov_info_unlink - unlink/remove profiling data set from the list
 * @prev: previous profiling data set
 * @info: profiling data set
 */
void gcov_info_unlink(struct gcov_info *prev, struct gcov_info *info)
{
	/* Generic code unlinks while iterating. */
	__list_del_entry(&info->head);
}

/* Symbolic links to be created for each profiling data file. */
const struct gcov_link gcov_link[] = {
	{ OBJ_TREE, "gcno" },	/* Link to .gcno file in $(objtree). */
	{ 0, NULL},
};

/**
 * gcov_info_reset - reset profiling data to zero
 * @info: profiling data set
 */
void gcov_info_reset(struct gcov_info *info)
{
	struct gcov_fn_info *fn;

	list_for_each_entry(fn, &info->functions, head)
		memset(fn->counters, 0,
				sizeof(fn->counters[0]) * fn->num_counters);
}

/**
 * gcov_info_is_compatible - check if profiling data can be added
 * @info1: first profiling data set
 * @info2: second profiling data set
 *
 * Returns non-zero if profiling data can be added, zero otherwise.
 */
int gcov_info_is_compatible(struct gcov_info *info1, struct gcov_info *info2)
{
	struct gcov_fn_info *fn_ptr1 = list_first_entry_or_null(
			&info1->functions, struct gcov_fn_info, head);
	struct gcov_fn_info *fn_ptr2 = list_first_entry_or_null(
			&info2->functions, struct gcov_fn_info, head);

	if (info1->checksum != info2->checksum)
		return false;
	if (!fn_ptr1)
		return fn_ptr1 == fn_ptr2;
	while (!list_is_last(&fn_ptr1->head, &info1->functions) &&
		!list_is_last(&fn_ptr2->head, &info2->functions)) {
		if (fn_ptr1->checksum != fn_ptr2->checksum)
			return false;
		if (fn_ptr1->cfg_checksum != fn_ptr2->cfg_checksum)
			return false;
		fn_ptr1 = list_next_entry(fn_ptr1, head);
		fn_ptr2 = list_next_entry(fn_ptr2, head);
	}
	return list_is_last(&fn_ptr1->head, &info1->functions) &&
		list_is_last(&fn_ptr2->head, &info2->functions);
}

/**
 * gcov_info_add - add up profiling data
 * @dest: profiling data set to which data is added
 * @source: profiling data set which is added
 *
 * Adds profiling counts of @source to @dest.
 */
void gcov_info_add(struct gcov_info *dst, struct gcov_info *src)
{
	struct gcov_fn_info *dfn_ptr;
	struct gcov_fn_info *sfn_ptr = list_first_entry_or_null(&src->functions,
			struct gcov_fn_info, head);

	list_for_each_entry(dfn_ptr, &dst->functions, head) {
		u32 i;

		for (i = 0; i < sfn_ptr->num_counters; i++)
			dfn_ptr->counters[i] += sfn_ptr->counters[i];

		sfn_ptr = list_next_entry(sfn_ptr, head);
	}
}

static struct gcov_fn_info *gcov_fn_info_dup(struct gcov_fn_info *fn)
{
	size_t cv_size; /* counter values size */
	struct gcov_fn_info *fn_dup = KMODCOV_MEMDUP(fn, sizeof(*fn));
	if (!fn_dup)
		return NULL;
	INIT_LIST_HEAD(&fn_dup->head);

	cv_size = fn->num_counters * sizeof(fn->counters[0]);
	fn_dup->counters = KMODCOV_BIG_ALLOC(cv_size);
	if (!fn_dup->counters) {
		KMODCOV_FREE(fn_dup);
		return NULL;
	}

	memcpy(fn_dup->counters, fn->counters, cv_size);

	return fn_dup;
}

/**
 * gcov_info_dup - duplicate profiling data set
 * @info: profiling data set to duplicate
 *
 * Return newly allocated duplicate on success, %NULL on error.
 */
struct gcov_info *gcov_info_dup(struct gcov_info *info)
{
	struct gcov_info *dup;
	struct gcov_fn_info *fn;

	dup = KMODCOV_MEMDUP(info, sizeof(*dup));
	if (!dup)
		return NULL;
	INIT_LIST_HEAD(&dup->head);
	INIT_LIST_HEAD(&dup->functions);
	dup->filename = KMODCOV_STRDUP(info->filename);
	if (!dup->filename)
		goto err;

	list_for_each_entry(fn, &info->functions, head) {
		struct gcov_fn_info *fn_dup = gcov_fn_info_dup(fn);

		if (!fn_dup)
			goto err;
		list_add_tail(&fn_dup->head, &dup->functions);
	}

	return dup;

err:
	gcov_info_free(dup);
	return NULL;
}

/**
 * gcov_info_free - release memory for profiling data set duplicate
 * @info: profiling data set duplicate to free
 */
void gcov_info_free(struct gcov_info *info)
{
	struct gcov_fn_info *fn, *tmp;

	list_for_each_entry_safe(fn, tmp, &info->functions, head) {
		KMODCOV_BIG_FREE(fn->counters);
		list_del(&fn->head);
		KMODCOV_FREE(fn);
	}
	KMODCOV_FREE(info->filename);
	KMODCOV_FREE(info);
}

/**
 * convert_to_gcda - convert profiling data set to gcda file format
 * @buffer: the buffer to store file data or %NULL if no data should be stored
 * @info: profiling data set to be converted
 *
 * Returns the number of bytes that were/would have been stored into the buffer.
 */
size_t convert_to_gcda(char *buffer, struct gcov_info *info)
{
	struct gcov_fn_info *fi_ptr;
	size_t pos = 0;

	/* File header. */
	pos += store_gcov_u32(buffer, pos, GCOV_DATA_MAGIC);
	pos += store_gcov_u32(buffer, pos, info->version);
	pos += store_gcov_u32(buffer, pos, info->checksum);

	list_for_each_entry(fi_ptr, &info->functions, head) {
		u32 i;

		pos += store_gcov_u32(buffer, pos, GCOV_TAG_FUNCTION);
		pos += store_gcov_u32(buffer, pos, 3);
		pos += store_gcov_u32(buffer, pos, fi_ptr->ident);
		pos += store_gcov_u32(buffer, pos, fi_ptr->checksum);
		pos += store_gcov_u32(buffer, pos, fi_ptr->cfg_checksum);
		pos += store_gcov_u32(buffer, pos, GCOV_TAG_COUNTER_BASE);
		pos += store_gcov_u32(buffer, pos, fi_ptr->num_counters * 2);
		for (i = 0; i < fi_ptr->num_counters; i++)
			pos += store_gcov_u64(buffer, pos, fi_ptr->counters[i]);
	}

	return pos;
}

/*
 * One pass of gcov_info_import() over the image convert_to_gcda() above
 * writes: the three header words (magic, version, and the unit checksum
 * that is clang's stamp), then per function its record and its one counter
 * record, every length in words. With ADD false nothing is written; with
 * ADD true the counters are added into INFO, which only a pass that
 * returned 0 may be followed by.
 */
static int gcov_import_pass(struct gcov_info *info, struct kmodcov_gcda *g, bool add)
{
	struct gcov_fn_info *fn;
	unsigned int fn_idx = 0;
	size_t bytes;
	u32 magic, version, checksum, i;
	/* Read within a record already bounded by the file; zero for older gcc's flow analysis. */
	u32 ident = 0, func_checksum = 0, cfg_checksum = 0;
	int err;

	g->pos = 0;
	if (!kmodcov_gcda_u32(g, &magic) || magic != GCOV_DATA_MAGIC)
		return KMODCOV_GCDA_BAD(g, "not a .gcda file");
	if (!kmodcov_gcda_u32(g, &version) || !kmodcov_gcda_u32(g, &checksum))
		return KMODCOV_GCDA_BAD(g, "truncated in the header");
	if (version != info->version)
		return KMODCOV_GCDA_BAD(g, "gcov version %#x, not this object's %#x", version,
					info->version);
	if (checksum != info->checksum)
		return KMODCOV_GCDA_BAD(g, "stamp %#x, not this object's %#x", checksum,
					info->checksum);
	list_for_each_entry(fn, &info->functions, head) {
		err = kmodcov_gcda_record(g, GCOV_TAG_FUNCTION, 4, &bytes);
		if (err)
			return err;
		if (bytes != 3 * 4)
			return KMODCOV_GCDA_BAD(g, "function %u: a record of %zu bytes", fn_idx, bytes);
		kmodcov_gcda_u32(g, &ident);
		kmodcov_gcda_u32(g, &func_checksum);
		kmodcov_gcda_u32(g, &cfg_checksum);
		if (ident != fn->ident)
			return KMODCOV_GCDA_BAD(g, "function %u: ident %#x, not %#x", fn_idx, ident,
						fn->ident);
		if (func_checksum != fn->checksum || cfg_checksum != fn->cfg_checksum)
			return KMODCOV_GCDA_BAD(g, "function %u: checksums differ", fn_idx);
		err = kmodcov_gcda_record(g, GCOV_TAG_COUNTER_BASE, 4, &bytes);
		if (err)
			return err;
		if (bytes != (size_t)fn->num_counters * 8)
			return KMODCOV_GCDA_BAD(g, "function %u: %zu counter bytes, not %zu", fn_idx,
						bytes, (size_t)fn->num_counters * 8);
		for (i = 0; i < fn->num_counters; i++) {
			u64 v = kmodcov_gcda_u64(g);

			if (add)
				fn->counters[i] += v;
		}
		fn_idx++;
	}
	if (g->pos != g->len)
		return KMODCOV_GCDA_BAD(g, "%zu bytes past the last function", g->len - g->pos);
	return 0;
}

int gcov_info_import(struct gcov_info *acc, const char *buf, size_t len, char *why,
		     size_t why_len)
{
	struct kmodcov_gcda g = { .buf = buf, .len = len, .why = why, .why_len = why_len };
	int err = gcov_import_pass(acc, &g, false);

	return err ? err : gcov_import_pass(acc, &g, true);
}

/*
 * store_gcov_u32() and store_gcov_u64() are declared in kmodcov_gcov.h (the
 * vendored gcov.h) alongside the declarations above and are called by
 * convert_to_gcda(), but in the upstream tree they are DEFINED in
 * kernel/gcov/base.c, not kernel/gcov/clang.c. Vendored verbatim from Linux
 * v6.8 kernel/gcov/base.c (the same pair kmodcov_gcc.c carries, for the same
 * reason — see that file's comment).
 */
size_t store_gcov_u32(void *buffer, size_t off, u32 v)
{
	u32 *data;

	if (buffer) {
		data = buffer + off;
		*data = v;
	}

	return sizeof(*data);
}

size_t store_gcov_u64(void *buffer, size_t off, u64 v)
{
	u32 *data;

	if (buffer) {
		data = buffer + off;

		data[0] = (v & 0xffffffffUL);
		data[1] = (v >> 32);
	}

	return sizeof(*data) * 2;
}

/* ---- otto_kmodcov's backend hooks ---------------------------------------- */

/*
 * clang writes gcc 4.8's format from clang 11 to 19 ("408*") and gcc
 * 11.1's from clang 20 ("B11*"); otto reads both with llvm-cov by their stamp.
 * The llvm_gcda_* callback ABI above has been stable since clang 11, the
 * oldest kbuild accepts: any clang unit this build can link, it can parse.
 */
bool gcov_info_built_by_this_compiler(struct gcov_info *info, const char *mod,
				      int *have, int *want)
{
	*have = 0;
	*want = 0;
	return true;
}

/*
 * A live clang unit is what llvm_gcov_init() built above: this module's own
 * gcov_info and gcov_fn_info nodes around the consumer's counters and
 * filename. Free the nodes, never what they point at — gcov_info_free() is
 * for duplicates, whose counters and filename are copies.
 */
void gcov_info_forget(struct gcov_info *info)
{
	struct gcov_fn_info *fn, *tmp;

	list_for_each_entry_safe(fn, tmp, &info->functions, head) {
		list_del(&fn->head);
		KMODCOV_FREE(fn);
	}
	KMODCOV_FREE(info);
}
