// SPDX-License-Identifier: GPL-2.0
/*
 * The gcc side of otto_kmodcov: the symbols a gcc-instrumented object
 * references, and the two backend hooks kmodcov_gcov.h declares.
 *
 * gcc's -fprofile-arcs emits one constructor per translation unit that
 * calls __gcov_init(&this_unit's_gcov_info). A kernel without
 * CONFIG_CONSTRUCTORS never runs it; kmodcov_register() does, and
 * __gcov_init() hands the unit to that registration. The merge functions
 * are the same empty bodies the in-kernel gcov (kernel/gcov/gcc_base.c)
 * exports — merging is otto_kmodcov's own work.
 */
#include <linux/module.h>
#include "kmodcov_gcov.h"

/*
 * No kernel header declares these — gcc's own libgcov ABI supplies them
 * out-of-band — so without local prototypes -Wmissing-prototypes fires on
 * every definition below.
 */
void __gcov_init(struct gcov_info *info);
void __gcov_flush(void);
void __gcov_exit(void);
void __gcov_merge_add(gcov_type *counters, unsigned int n_counters);
void __gcov_merge_single(gcov_type *counters, unsigned int n_counters);
void __gcov_merge_delta(gcov_type *counters, unsigned int n_counters);
void __gcov_merge_ior(gcov_type *counters, unsigned int n_counters);
void __gcov_merge_time_profile(gcov_type *counters, unsigned int n_counters);
void __gcov_merge_icall_topn(gcov_type *counters, unsigned int n_counters);
void __gcov_merge_topn(gcov_type *counters, unsigned int n_counters);

void __gcov_init(struct gcov_info *info)
{
	kmodcov_ctor_info(info);
}
EXPORT_SYMBOL(__gcov_init);
void __gcov_flush(void) { }
EXPORT_SYMBOL(__gcov_flush);
void __gcov_exit(void) { }
EXPORT_SYMBOL(__gcov_exit);
void __gcov_merge_add(gcov_type *counters, unsigned int n_counters) { }
EXPORT_SYMBOL(__gcov_merge_add);
void __gcov_merge_single(gcov_type *counters, unsigned int n_counters) { }
EXPORT_SYMBOL(__gcov_merge_single);
void __gcov_merge_delta(gcov_type *counters, unsigned int n_counters) { }
EXPORT_SYMBOL(__gcov_merge_delta);
void __gcov_merge_ior(gcov_type *counters, unsigned int n_counters) { }
EXPORT_SYMBOL(__gcov_merge_ior);
void __gcov_merge_time_profile(gcov_type *counters, unsigned int n_counters) { }
EXPORT_SYMBOL(__gcov_merge_time_profile);
void __gcov_merge_icall_topn(gcov_type *counters, unsigned int n_counters) { }
EXPORT_SYMBOL(__gcov_merge_icall_topn);
/* gcc has used both `topn` and `icall_topn` as the merge-function name across
 * versions; a consumer built by either toolchain must link, so both are
 * exported.
 */
void __gcov_merge_topn(gcov_type *counters, unsigned int n_counters) { }
EXPORT_SYMBOL(__gcov_merge_topn);

/*
 * gcc's version word: four bytes, most significant first, then '*'. gcc's
 * gcov-iov.c writes two schemes. gcc 4.x to 6 write the major as a digit
 * then the minor as two digits: "407*" for 4.7, "504*" for 5.4, "605*" for
 * 6.5. gcc 7 and later write a letter for the major's tens, then its units,
 * then the minor: 'A' <major> <minor> for 7 to 9, 'B' <major - 10> <minor>
 * for 10 to 19 ("A75*" for 7.5, "A95*" for 9.5, "B42*" for 14.2); each
 * later ten majors take the next letter. This decodes only these shapes:
 *   - lead '4': 4, whatever follows;
 *   - lead '5' or '6' with two digits after it: that major;
 *   - lead 'A' with '7', '8' or '9' after it, then a digit: 7, 8 or 9;
 *   - lead 'B' with two digits after it: 10 to 19.
 * Anything else returns -1: a shape no gcc this library knows writes
 * ("A54*", "A0x" to "A6x", "B4X*", a digit lead other than 4 to 6), or a
 * later letter ('C' and on) from a gcc newer than this decoder. The caller
 * takes such a unit as it comes rather than refuse it, so a gcc newer than
 * this decoder is not turned away by a check that cannot read its word.
 */
int gcov_version_major(unsigned int v)
{
	unsigned char lead = v >> 24, b1 = (v >> 16) & 0xff, b2 = (v >> 8) & 0xff;
	bool d1 = b1 >= '0' && b1 <= '9', d2 = b2 >= '0' && b2 <= '9';

	if (lead == '4')
		return 4;
	if ((lead == '5' || lead == '6') && d1 && d2)
		return lead - '0';
	if (lead == 'A' && b1 >= '7' && b1 <= '9' && d2)
		return b1 - '0';
	if (lead == 'B' && d1 && d2)
		return 10 + (b1 - '0');
	return -1;
}

/*
 * struct gcov_info is laid out by __GNUC__ at compile time, so a unit from
 * another major cannot be parsed; this decodes the major and compares. An
 * encoding the decoder does not know is a gcc it predates: the major check
 * is skipped with one pr_info, so a newer table arm is not undone by a
 * stale check here. Only the version word is read; a unit this function
 * rejects may have every other field at an offset this build does not know.
 */
bool gcov_info_built_by_this_compiler(struct gcov_info *info, const char *mod,
				      int *have, int *want)
{
	unsigned int v = gcov_info_version(info);

	*want = __GNUC__;
	*have = gcov_version_major(v);
	if (*have < 0) {
		pr_info("%s: gcov version word %#x is an encoding otto_kmodcov's gcc %d does not know; taking the unit as it comes\n",
			mod, v, __GNUC__);
		return true;
	}
	return *have == *want;
}

/* A gcc unit's gcov_info is the consumer's own static data: nothing to free. */
void gcov_info_forget(struct gcov_info *info)
{
}
