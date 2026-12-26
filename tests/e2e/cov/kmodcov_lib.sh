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

# The caller ends when the telnet session that started it does, without this.
trap '' HUP INT

# checkpoint: read and clear the kernel log in one call, then number the place.
# The number is written after the read, so the next read finds it, and a missing number
# means the log wrapped in between.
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
        case $name in "$LIB" | "$DEMO" | "$DEMO2") n=$((n + 1)) ;; esac
    done < "$ROOT/proc/modules"
    echo "$n"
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
