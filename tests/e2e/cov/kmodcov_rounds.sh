#!/bin/sh
# Load, exercise, dump, reset, exercise, dump and unload otto_kmodcov and two consumers,
# <rounds> times, inside the guest.
#
#   kmodcov_rounds.sh <rounds> <out> [keep-all] [sample=<round>] [keep-caches] [idle] [leak=<bytes>] [prove-locking=off]
#
# <out> holds `files` (each counter file's path, one a line) and `commands` (one round's
# exercise). It gains `progress`, one line a round and a last line `done <rounds>` or
# `stopped <round> <step>`; `kernel.log`, the drained log with its numbered checkpoints,
# one before the first round and three a round; and `kept/<round>/<dump|reset-dump|unload>/<n>`, the counter files of the
# first round, the last one and each round whose digests differ from the first's (with
# `keep-all`, of every round). The files of each checkpoint are moved away, so every round
# starts with none and no round's counts add to another's.
#
# sample=<n>: after round <n> and after the last one, say `sample-ready <round>` and wait
# for the file `go-<round>`, while the test takes away what lies in this guest's memory-backed
# files; then report, once it has settled, `mem <round> <free> <buffers> <cached> <kept by processors>`.
# keep-caches: the kernel has no switch to drop its caches; one that has it gives no sample.
# idle: a control boot. Modules with no coverage take the library's and the consumers' places, and this script
# writes the files a dump or an unload would.
# leak=<bytes>: every round also loads and unloads a module that loses that much.
# prove-locking=off: the kernel's lock prover is turned off before the first round, for a boot
# longer than its tables last. A kernel that keeps it on runs no round.

ROUNDS=$1
OUT=$2
. "${0%/*}/kmodcov_lib.sh"

KEEP_ALL=''
SAMPLE=''
IDLE=''
LEAK=''
PROVER_OFF=''
shift 2
for option; do
    case $option in
        keep-all) KEEP_ALL=1 ;;
        sample=*) SAMPLE=${option#*=} ;;
        keep-caches) KEEP_CACHES=1 ;;
        idle)
            IDLE=1
            DEMO=kmodcov_idle_a
            DEMO2=kmodcov_idle_b
            LIB=kmodcov_idle_lib
            ;;
        leak=*) LEAK=${option#*=} ;;
        prove-locking=off) PROVER_OFF=1 ;;
        *)
            echo "unknown option $option" >> "$OUT/progress"
            exit 2
            ;;
    esac
done

STEP=''
D1=''
D2=''
D3=''

# step <name> <command...>: remember the name of the step that failed.
step() {
    STEP=$1
    shift
    "$@"
}

lose_memory() {
    [ -n "$LEAK" ] || return 0
    insmod "$KOS/$LEAKER.ko" "leak=$LEAK" && rmmod $LEAKER
}

# write_files: a file in the place of each counter file, written by this script.
write_files() {
    while read -r file; do
        mkdir -p "${file%/*}" && echo "$file" > "$file" || return 1
    done < "$OUT/files"
}

# dump: have the consumers write their counter files. The modules of a control boot have none.
# Moving and reading the files costs the kernel memory too, whoever wrote them (measured on
# 6.17 and 5.4: two to three times the loss of a round without), so a control round has as many.
dump() {
    if [ -n "$IDLE" ]; then write_files; else control dump; fi
}

# settled_memory: `memory`, once it has stopped rising. The allocator of the older kernels
# gives its empty blocks back little by little, for the better part of a minute after the
# last round, and what is still to come would count as lost. From 2.6.28 on the kernel also
# keeps a record of every freed vmalloc area until 64 MB of addresses have gathered, which
# takes hundreds of rounds and megabytes: it is made to give them back first. A kernel with
# debug checks gives back over a megabyte in up to a dozen readings, with pauses, and one
# reading alone is off by 100 KiB or more: so it is the highest that counts, once six in a
# row have brought no clear rise. Memory still rising after thirty is no sample.
settled_memory() {
    insmod "$KOS/$LEAKER.ko" purge=1 && rmmod $LEAKER || return 1
    risen=0 most=0 still=0 reads=0
    while [ $still -lt 6 ] && [ $reads -lt 30 ]; do
        [ $reads = 0 ] || sleep 5
        reads=$((reads + 1))
        now=$(memory) || return 1
        sum=0
        for part in $now; do sum=$((sum + part)); done
        if [ $sum -gt $((risen + 64)) ]; then risen=$sum still=0; else still=$((still + 1)); fi
        if [ $sum -gt $most ]; then most=$sum highest=$now; fi
    done
    [ $still -ge 6 ] || return 1
    echo "$highest"
}

take_sample() {
    echo "sample-ready $1" >> "$OUT/progress"
    until [ -e "$OUT/go-$1" ]; do sleep 1; done
    settled=$(settled_memory) || return 1
    echo "mem $1 $settled" >> "$OUT/progress"
}

one_round() {
    D1=- D2=- D3=-
    step lose-memory lose_memory || return 1
    step load load_all || return 1
    step exercise exercise || return 1
    step dump dump || return 1
    STEP=dump-files
    D1=$(take "$OUT/now/dump") || return 1
    step dump-log checkpoint || return 1
    [ -n "$IDLE" ] || step reset control reset || return 1
    step exercise-again exercise || return 1
    step dump-again dump || return 1
    STEP=reset-dump-files
    D2=$(take "$OUT/now/reset-dump") || return 1
    step reset-dump-log checkpoint || return 1
    step unload unload_all || return 1
    STEP=unload-files
    [ -z "$IDLE" ] || write_files || return 1
    D3=$(take "$OUT/now/unload") || return 1
    step unload-log checkpoint || return 1
}

# The switch is read back: a write that was accepted is no proof. In one read, for the reason
# read_uptime gives.
stop_proving_locks() {
    echo 0 > "$ROOT/proc/sys/kernel/prove_locking" || return 1
    [ "$(cat "$ROOT/proc/sys/kernel/prove_locking")" = 0 ]
}

if [ -n "$PROVER_OFF" ]; then
    stop_proving_locks || {
        echo "stopped 0 prove-locking" >> "$OUT/progress"
        exit 1
    }
fi

# An empty digest is a failure too: the status of `take` is that of its last command.
FIRST=''
checkpoint || {
    echo "stopped 0 first-log" >> "$OUT/progress"
    exit 1
}
n=1
while [ "$n" -le "$ROUNDS" ]; do
    if one_round && [ -n "$D1" ] && [ -n "$D2" ] && [ -n "$D3" ]; then rc=0; else rc=1; fi
    [ "$n" -gt 1 ] || FIRST="$D1 $D2 $D3"
    if [ $rc != 0 ] || [ "$n" = 1 ] || [ "$n" = "$ROUNDS" ] || [ -n "$KEEP_ALL" ] ||
        [ "$D1 $D2 $D3" != "$FIRST" ]; then
        mkdir -p "$OUT/kept"
        if [ -d "$OUT/now" ]; then mv "$OUT/now" "$OUT/kept/$n"; fi
    fi
    # A sample must find none of them: they lie in memory, and the test takes only `kept`.
    rm -rf "$OUT/now" || { STEP=clean-up rc=1; }
    echo "round $n dump=$D1 reset-dump=$D2 unload=$D3 modules=$(loaded) rc=$rc at=$(uptime)" >> "$OUT/progress"
    if [ $rc != 0 ]; then
        last_drain
        echo "stopped $n $STEP" >> "$OUT/progress"
        exit 1
    fi
    if [ -n "$SAMPLE" ] && { [ "$n" = "$SAMPLE" ] || [ "$n" = "$ROUNDS" ]; }; then
        take_sample "$n" || {
            echo "stopped $n sample" >> "$OUT/progress"
            exit 1
        }
    fi
    n=$((n + 1))
done
last_drain
echo "done $ROUNDS" >> "$OUT/progress"
