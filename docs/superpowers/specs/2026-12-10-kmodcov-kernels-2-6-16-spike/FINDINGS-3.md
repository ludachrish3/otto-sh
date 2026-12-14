# Third round, 2026-12-11: the 64-bit runs repeated with verified extraction

Why: the first round's counter files were truncated in transit (see FINDINGS-2.md). This round repeats the
64-bit runs with one hex line per write and an md5 taken in the guest and compared outside.
Working files: /home/vagrant/build/kmodcov-old-kernels-spike/m3/ (tools/mkinit64, cov64.sh, run64, eval64; runs/; logs/).

| configuration | boots passed | counts correct |
|---|---|---|
| 2.6.16.62 x86_64, gcc 4.7.3, kbuild | 5/5 | yes |
| same, progress lines written straight to ttyS0 | 10/10 | yes |
| 2.6.25.20 x86_64, gcc 4.7.3, kbuild | 5/5 | yes |
| 2.6.16.62 x86_64, clang 21.1.8, no kbuild | 5/5 | yes |
| 2.6.25.20 x86_64, clang 21.1.8, no kbuild | 5/5 | yes |

Counts, identical on every boot. First phase: demo_policy.c:51 (enqueue) 3, :75 (drain) 1, demo_main.c:54 (apply) 6,
:123 (init) 1, :135 (exit) 0. After reset: 1 / 1 / 1 / 0 / 1. Every .gcda matched its in-guest md5; sizes are all
multiples of 4 (2.6.16 gcc 336/372/436 B; 2.6.25 gcc 336/268/412; 2.6.16 clang 376/424/660; 2.6.25 clang 340/252/624).

No stop, oops, md5 mismatch or non-zero return code in 30 boots. The first round's mid-run stop on 2.6.16 did not
recur in the 10 boots that wrote to the serial console; the first round's exact setup was not rebuilt, so that stop
is still unexplained.

A clang build for 2.6.16 must be given the kernel's version string (`2.6.16.62 gcc-4.7`): clang reports itself as
gcc 4.2 and insmod refuses the result otherwise. 2.6.25 does not need it. The clang modules were passed through
plt32_to_pc32.py as in the first round; the kernel-side change is still untried.

Not explained: the kbuild 2.6.16 demo module is 17,163 B here and 20,577 B in the first round's build.
