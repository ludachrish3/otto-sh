# The chaos lane's allocation-failure scenario. Sourced by kmodcov_chaos.sh, never run.
#
# <out>/alloc sets LOAD_METHODS and DUMP_METHODS, how this kernel's allocations are made to
# fail, SLAB_ONLY, set where page allocations must not fail, SPARE, set where the leak
# detector's own caches must not fail, and how long to try: ATTEMPTS, LOAD_SWEEP_MAX and
# DUMP_SWEEP_MAX. <out>/sites has a line per call site of the override library, which are
# not the same for every compiler: `<load|dump> <number> <first>-<last>:<file>`.
#
# The methods: `sweep` fails the first, second, ... allocation of the registration, or of the
# process that writes `dump`, until none is left to fail; `filter` fails a share of a dump's
# allocations; `module` a share of the registration's; `override` every allocation at one
# call site of a library built for it. The demo marks a registration's itself: insmod and the
# module loader make hundreds before it.
#
# A dump is swept twice, each time from one state that is the same for every count: `fresh`, a
# consumer just loaded, with no files and no directory for them, whose units look for an old
# file first; and `seeded`, one that has looked, over valid files.
#
# Three more events: `log <epoch> <n>`, the kernel's messages about the next operation follow
# checkpoint <n>; `site <epoch> <number>`, the call site the next operation fails at; and
# `swept <epoch> <load|fresh|seeded> <n> <left>`, the sweep ended with its n-th operation,
# which left so much of its count over.

DEBUGFS=$ROOT/sys/kernel/debug
FAIL_AT=$ROOT/sys/module/$LIB/parameters/fail_at
PERCENT=10

set_all() {
    for injector in failslab fail_page_alloc; do
        [ ! -e "$DEBUGFS/$injector/$1" ] || echo "$2" > "$DEBUGFS/$injector/$1" || return 1
    done
}

# Everything but the failures themselves; page failures stay off where only slab ones may be.
injector_on() {
    mount -t debugfs none "$DEBUGFS" || die "mounting debugfs"
    [ -e "$DEBUGFS/failslab/probability" ] || die "the kernel has no fault injector"
    set_all probability 0 && set_all task-filter Y && set_all ignore-gfp-wait N &&
        set_all ignore-gfp-highmem N && set_all min-order 0 && set_all interval 1 &&
        set_all space 0 && set_all times 100000000 && set_all verbose 2 &&
        set_all verbose_ratelimit_interval_ms 0 || die "setting up the injector"
    [ "$(cat "$DEBUGFS/failslab/task-filter")" = Y ] || die "the task filter is off"
    # A page fault that loses its allocation can call the out-of-memory killer, which would
    # pick any process of the guest: it takes the one the failure was meant for.
    echo 1 > "$ROOT/proc/sys/vm/oom_kill_allocating_task" || die "the out-of-memory killer"
    [ -z "$SPARE" ] || spare_the_leak_detector
}

injector_off() {
    set_all probability 0 || die "switching the injector off"
    umount "$DEBUGFS" || die "unmounting debugfs"
}

spare_the_leak_detector() {
    for cache in kmemleak_object kmemleak_scan_area; do
        [ -e "$ROOT/sys/kernel/slab/$cache/failslab" ] || die "no cache $cache to spare"
    done
    for cache in "$ROOT"/sys/kernel/slab/*; do
        case ${cache##*/} in
            kmemleak_object | kmemleak_scan_area) echo 0 > "$cache/failslab" ;;
            *) echo 1 > "$cache/failslab" || die "${cache##*/} cannot be made to fail" ;;
        esac
    done
    for cache in kmemleak_object kmemleak_scan_area; do
        [ "$(cat "$ROOT/sys/kernel/slab/$cache/failslab")" = 0 ] || die "$cache is not spared"
    done
    echo Y > "$DEBUGFS/failslab/cache-filter" || die "the cache filter"
}

chance() {
    echo "$1" > "$DEBUGFS/failslab/probability" || die "the slab injector"
    [ -n "$SLAB_ONLY" ] || echo "$1" > "$DEBUGFS/fail_page_alloc/probability" ||
        die "the page injector"
}

# attempt <method> <operation> <command...>: an operation with its own piece of kernel log.
attempt() {
    case $2 in load-*) afford 2 "$2" ;; esac
    checkpoint || die "reading the kernel log"
    echo "log $E $CHECKPOINTS" >> "$EVENTS"
    op "$@"
    attempted=$RESULT
    dmesg -c > "$OUT/chunk"
    cat "$OUT/chunk" >> "$OUT/kernel.log"
}

# How far the kernel had still to count when the operation was over: 0 says that one of its
# allocations failed, anything else that it has fewer. The injector's report cannot say it,
# since from 6.0 an allocation that asks for no warning fails without one.
left_of_load() { sed -n 's/.*fail_nth left //p' "$OUT/chunk" | tail -n 1; }
left_of_dump() { cat "$OUT/left" 2> /dev/null; }

# Each runs in a process of its own, which is the one the injector looks at.
sweep_load() { insmod "$KOS/$DEMO.ko" "cov_dir=$COV/$DEMO" "fail_nth=$N"; }
module_load() { insmod "$KOS/$DEMO.ko" "cov_dir=$COV/$DEMO" fail_register=1; }
# spare_memory: in a shell that is about to fail its own allocations. An `echo` takes a little
# memory, and when the shell has none left it asks the kernel, which then fails that request and
# not one of the dump (seen on 5.15 and 6.17 with musl's BusyBox). So it takes some of every small
# size first and gives most of it back; one of each stays, or the C library would return the page.
spare_memory() {
    text=x
    for size in 1 2 3 4 5 6 7 8 9; do
        for one in a b c d e f; do eval "spare$size$one=\$text"; done
        text=$text$text
    done
    for size in 1 2 3 4 5 6 7 8 9; do
        for one in a b c d e; do unset "spare$size$one"; done
    done
}
# Its error output is closed once the dump is over: what fails after that is not the dump's,
# and must not read as if it were.
# All three files are open before anything can fail: no failure is lost on the shell's own open
# of `dump`, and what is left of the count can be read however little it is.
sweep_dump() {
    rm -f "$OUT/left"
    (
        exec 3> "$ROOT/sys/module/$DEMO/kmodcov/dump"
        exec 4> "$ROOT/proc/self/fail-nth" 5< "$ROOT/proc/self/fail-nth"
        spare_memory
        echo "$N" >&4 || exit 1
        ended=0
        echo 1 >&3 || ended=1
        exec 2>&-
        read -r left <&5 || left=
        echo 0 >&4
        echo "$left" > "$OUT/left"
        exit $ended
    )
}
filter_dump() {
    (
        exec 3> "$ROOT/sys/module/$DEMO/kmodcov/dump"
        spare_memory
        echo 1 > "$ROOT/proc/self/make-it-fail" && echo 1 >&3
    )
}
# $$ is the process of this sh, and exec keeps it.
override_load() { sh -c 'echo "$$:$1" > "$2" && exec insmod "$3" "$4"' sh "$LINES_" "$FAIL_AT" "$KOS/$DEMO.ko" "cov_dir=$COV/$DEMO"; }
override_dump() { sh -c 'echo "$$:$1" > "$2" && echo 1 > "$3"' sh "$LINES_" "$FAIL_AT" "$ROOT/sys/module/$DEMO/kmodcov/dump"; }

# exact_load <place>: the demo is loaded; use it, take its files, unload it, take them again.
exact_load() {
    must main exercise-demo exercise_one $DEMO
    must main dump-demo write_control $DEMO dump
    keep "$1" demo
    must main unload-demo rmmod $DEMO
    keep "$1-unloaded" demo
}

after_a_load() {
    if present $DEMO; then
        [ "$attempted" = ok ] || die "the demo is loaded though its load ended with $attempted"
        exact_load "$1"
    else
        [ "$attempted" != ok ] || die "the demo is not loaded though its load succeeded"
        # The next load would add what such a file holds to its own counts.
        for file in "$F1" "$F2" "$F3"; do
            [ ! -e "$file" ] || die "the refused load left a counter file: $file"
        done
    fi
}

clean_load() {
    must main load-demo load_consumer $DEMO
    exact_load "$1"
}

fail_loads() {
    must main load-lib load_lib
    N=0
    while :; do
        N=$((N + 1))
        if [ "$1" = sweep ]; then
            attempt sweep load-demo sweep_load
        else
            chance $PERCENT
            attempt "$1" load-demo "$1_load"
            chance 0
        fi
        after_a_load "$1-load-$N"
        if [ "$1" = sweep ]; then
            ! swept load "$(left_of_load)" "$LOAD_SWEEP_MAX" || break
        elif [ $N -ge "$ATTEMPTS" ]; then
            break
        fi
    done
    clean_load "$1-load-after"
    must main unload-lib rmmod $LIB
}

# swept <which> <left> <most>: whether the N-th operation was the sweep's last, and say so. An
# unreadable count is no count of 0: whether that allocation failed would never be known.
swept() {
    case $2 in '' | *[!0-9]*) die "the $1 sweep cannot read what was left of $N: '$2'" ;; esac
    if [ "$2" = 0 ]; then
        [ $N -lt "$3" ] || die "the $1 sweep does not end"
        return 1
    fi
    echo "swept $E $1 $N $2" >> "$EVENTS"
}

# fail_dump <method> <place> <keep|copy>: a dump that fails, and the one that makes it good,
# whose files are set aside at once. A copy leaves them for the next dump to fail over.
fail_dump() {
    before_a_dump
    if [ "$1" = sweep ]; then
        attempt sweep dump-demo sweep_dump
    else
        chance $PERCENT
        attempt "$1" dump-demo "$1_dump"
        chance 0
    fi
    after_a_dump
    must main dump-demo write_control $DEMO dump
    "$3" "$2" demo
}

sweep_fresh() {
    must main load-lib load_lib
    N=0
    while :; do
        N=$((N + 1))
        rm -rf "${COV:?}/$DEMO" || die "removing the directory of the files"
        must main load-demo load_consumer $DEMO
        must main exercise-demo exercise_one $DEMO
        fail_dump sweep "sweep-fresh-$N" keep
        must main unload-demo rmmod $DEMO
        keep "sweep-fresh-$N-unloaded" demo
        ! swept fresh "$(left_of_dump)" "$DUMP_SWEEP_MAX" || break
    done
    must main unload-lib rmmod $LIB
}

sweep_seeded() {
    must main load-lib load_lib
    must main load-demo load_consumer $DEMO
    must main dump-demo write_control $DEMO dump
    copy sweep-seeded-start demo
    N=0
    while :; do
        N=$((N + 1))
        must main exercise-demo exercise_one $DEMO
        fail_dump sweep "sweep-seeded-$N" copy
        ! swept seeded "$(left_of_dump)" "$DUMP_SWEEP_MAX" || break
    done
    must main unload-demo rmmod $DEMO
    keep sweep-seeded-unloaded demo
    must main unload-lib rmmod $LIB
}

fail_dumps() {
    must main load-lib load_lib
    must main load-demo load_consumer $DEMO
    N=0
    while [ $N -lt "$ATTEMPTS" ]; do
        N=$((N + 1))
        must main exercise-demo exercise_one $DEMO
        # Every other time the files stay, so that a dump also fails over valid ones.
        if [ $((N % 2)) = 0 ]; then aside=copy; else aside=keep; fi
        fail_dump "$1" "$1-dump-$N" $aside
    done
    must main unload-demo rmmod $DEMO
    keep "$1-dump-unloaded" demo
    must main unload-lib rmmod $LIB
}

before_a_dump() { b1=$(digest "$F1") b2=$(digest "$F2") b3=$(digest "$F3"); }

after_a_dump() {
    unit 1 "$F1" "$b1"
    unit 2 "$F2" "$b2"
    unit 3 "$F3" "$b3"
}

select_none() { echo 0 > "$FAIL_AT" || die "clearing the call site"; }

override_loads() {
    must main load-lib insmod "$KOS/override/$LIB.ko"
    while read -r operation number LINES_; do
        [ "$operation" = load ] || continue
        echo "site $E $number" >> "$EVENTS"
        attempt override load-demo override_load < /dev/null
        select_none
        after_a_load "site-$number"
        clean_load "site-$number-after"
    done < "$OUT/sites"
    must main unload-lib rmmod $LIB
}

override_dumps() {
    must main load-lib insmod "$KOS/override/$LIB.ko"
    while read -r operation number LINES_; do
        [ "$operation" = dump ] || continue
        # An earlier load's files, which this load's first dump adds to its own counts.
        must main load-demo load_consumer $DEMO
        must main exercise-demo exercise_one $DEMO
        must main unload-demo rmmod $DEMO
        must main load-demo load_consumer $DEMO
        must main exercise-demo exercise_one $DEMO
        before_a_dump
        echo "site $E $number" >> "$EVENTS"
        attempt override dump-demo override_dump < /dev/null
        select_none
        after_a_dump
        must main dump-demo write_control $DEMO dump
        for file in "$F1" "$F2" "$F3"; do
            case $(ls -l "$file") in -rw-r--r--*) ;; *) die "the mode of $file" ;; esac
        done
        keep "site-$number" demo
        must main unload-demo rmmod $DEMO
        keep "site-$number-unloaded" demo
    done < "$OUT/sites"
    must main unload-lib rmmod $LIB
}

epoch_allocation_failure() {
    . "$OUT/alloc"
    [ "$LOAD_METHODS $DUMP_METHODS" = "override override" ] || injector_on
    for method in $LOAD_METHODS; do
        if [ $method = override ]; then override_loads; else fail_loads $method; fi
    done
    for method in $DUMP_METHODS; do
        case $method in
            override) override_dumps ;;
            sweep) sweep_fresh && sweep_seeded ;;
            *) fail_dumps $method ;;
        esac
    done
    [ "$LOAD_METHODS $DUMP_METHODS" = "override override" ] || injector_off
    [ "$(loaded)" = 0 ] || die "modules are still loaded"
}
