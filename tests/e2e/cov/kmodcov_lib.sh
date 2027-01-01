# What the kmodcov lanes' guest scripts share. Sourced, never run.
#
# It runs under the BusyBox 1.21.1 `sh` of a 2.6.16 guest: no bash, and `sleep` takes
# whole seconds. KMODCOV_ROOT is empty on a guest; the unit tests set it to a directory
# that stands in for / so that nothing touches the machine they run on.

ROOT=${KMODCOV_ROOT:-}
LIB=otto_kmodcov
DEMO=otto_kmod_demo
DEMO2=otto_kmod_demo2
KOS=$ROOT/tmp/kmodcov
CHECKPOINTS=0
KEEP_CACHES=
# Not one of the two consumers: loaded beside them when a round is to lose memory.
LEAKER=kmodcov_idle_c

# The caller ends when the telnet session that started it does, without this.
trap '' HUP INT

# checkpoint: read and clear the kernel log in one call, then number the place.
# The number is written after the read, so the next read finds it, and a missing number
# means the log wrapped in between. A script calls it once before anything else, so that a
# wrap during its first load shows too.
checkpoint() {
    dmesg -c >> "$OUT/kernel.log" || return 1
    CHECKPOINTS=$((CHECKPOINTS + 1))
    echo "OTTO_KMODCOV_CHECKPOINT $CHECKPOINTS" > "$ROOT/dev/kmsg"
}

last_drain() {
    dmesg -c >> "$OUT/kernel.log"
}

# loaded: how many of our modules the kernel lists. rmmod's own status is not proof: the
# old BusyBox exits 0 when the kernel refused.
loaded() {
    n=0
    while read -r name rest; do
        case $name in "$LIB" | "$DEMO" | "$DEMO2" | "$LEAKER") n=$((n + 1)) ;; esac
    done < "$ROOT/proc/modules"
    echo "$n"
}

# read_uptime: UP is the seconds since the boot, with two decimals. No process is started.
# `read` takes one byte at a time, and an old kernel writes the file anew for each, so a clock
# that goes on in between mixes two times: 9.99 and 10.00 were read as 9..00. The first digits
# are then those of the earlier time, which no later reading shows. So where the next reading
# agrees in all but the last digit, the first of the two is whole. Equal ones may never come: a
# reading can take as long as the clock's step.
read_uptime() {
    read -r up rest < "$ROOT/proc/uptime"
    while
        UP=$up
        read -r up rest < "$ROOT/proc/uptime"
        [ "${up%?}" != "${UP%?}" ]
    do :; done
}

uptime() {
    read_uptime
    echo "$UP"
}

# memory: what the kernel could give away, in KiB: free, buffers, page cache, and the free
# pages each processor keeps for itself, which MemFree leaves out. Those come and go by
# hundreds of KiB. Caches are dropped first, but for an image built without the switch
# (KEEP_CACHES), whose control boot keeps them as well, and the newer allocator is told to give
# back its empty blocks and those it holds for each processor. A kernel that refuses either has
# not been read in the state the samples are compared in.
memory() {
    sync
    if [ -z "$KEEP_CACHES" ]; then
        echo 3 > "$ROOT/proc/sys/vm/drop_caches" || return 1
    elif [ -e "$ROOT/proc/sys/vm/drop_caches" ]; then
        return 1
    fi
    if [ -d "$ROOT/sys/kernel/slab" ]; then
        for shrink in "$ROOT"/sys/kernel/slab/*/shrink; do
            # A cache can go while the others are told.
            echo 1 > "$shrink" || [ ! -e "$shrink" ] || return 1
        done
    fi
    # In one read, for the reason read_uptime gives; these numbers go down as well as up.
    meminfo=$(cat "$ROOT/proc/meminfo") || return 1
    free='' buffers='' cached=''
    while read -r key value rest; do
        case $key in
            MemFree:) free=$value ;;
            Buffers:) buffers=$value ;;
            Cached:) cached=$value ;;
        esac
    done <<EOF
$meminfo
EOF
    kept=0
    while read -r key value rest; do
        [ "$key" != count: ] || kept=$((kept + value * 4))
    done < "$ROOT/proc/zoneinfo"
    # The leak detector's own records, read beside the rest: one per live object, in pages it
    # gives back only when all of them are free.
    detector=0
    if [ -e "$ROOT/proc/slabinfo" ]; then
        detector=$(awk '$1 == "kmemleak_object" || $1 == "kmemleak_scan_area" { n += $6 * $15 * 4 } END { print n + 0 }' "$ROOT/proc/slabinfo") || return 1
    fi
    echo "PROBE reading $free $buffers $cached $kept detector $detector" > /dev/ttyS0
    kept=$((kept + detector))
    echo "$free $buffers $cached $kept"
}

load_all() {
    insmod "$KOS/$LIB.ko" || return 1
    insmod "$KOS/$DEMO.ko" "cov_dir=$ROOT/var/cov/$DEMO" || return 1
    insmod "$KOS/$DEMO2.ko" "cov_dir=$ROOT/var/cov/$DEMO2"
}

unload_all() {
    rmmod $DEMO2 || return 1
    rmmod $DEMO || return 1
    rmmod $LIB || return 1
    [ "$(loaded)" = 0 ]
}

# exercise: every line of $OUT/commands is `<module> <command>`.
exercise() {
    while read -r module command; do
        echo "$command" > "$ROOT/sys/module/$module/parameters/cmd" || return 1
    done < "$OUT/commands"
}

# control <dump|reset>: write it for both consumers.
control() {
    echo 1 > "$ROOT/sys/module/$DEMO/kmodcov/$1" || return 1
    echo 1 > "$ROOT/sys/module/$DEMO2/kmodcov/$1"
}

# take <directory>: move every counter file there, numbered in the order of $OUT/files,
# and say one digest over all of them. An absent or empty file fails.
take() {
    mkdir -p "$1" || return 1
    i=0
    while read -r file; do
        i=$((i + 1))
        [ -s "$file" ] || return 1
        mv "$file" "$1/$i" || return 1
    done < "$OUT/files"
    (cd "$1" && md5sum *) | md5sum | cut -d ' ' -f 1
}
