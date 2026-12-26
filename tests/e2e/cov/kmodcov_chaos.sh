#!/bin/sh
# Put otto_kmodcov and two consumers through one fault, <epochs> times, inside the guest.
#
#   kmodcov_chaos.sh <scenario> <epochs> <out> [<loads>]
#
# <loads> is how many module loads the boot may make, where the kernel's lock prover turns
# itself off after too many; each epoch may use its share. Without it there is no limit.
# <out> holds `files` (each counter file's path, one a line: three of the first consumer,
# then the second's) and `commands` (one exercise, `<module> <command>` a line). It gains
# `kernel.log`, `kept/<epoch>/<place>/<n>` (the counter files of each quiet place) and
# `events`, one line per thing that happened, in the order in which it ended:
#
#   begin <epoch> <actor> <operation>         right before it starts, where the order matters
#   op <epoch> <actor> <operation> <start> <end> <result>
#   unit <epoch> <n> <digest before> <digest after> <size after> <errno>   after a watched dump
#   witness <epoch> <what> <start> <end>                         the fault, seen from outside
#   kept <epoch> <consumer> <place>                              its files were moved away
#   copied <epoch> <consumer> <place>                   the same, but its own were left there
#   done <epochs> <checkpoints> | stopped <epoch> <why>
#
# Times are milliseconds since the boot. A result is `ok` or the error's name. The test
# judges all of it afterwards; the script stops only where it cannot go on.

SCENARIO=$1
EPOCHS=$2
OUT=$3
BUDGET=${4:-}
. "${0%/*}/kmodcov_lib.sh"

COV=$ROOT/var/cov
EVENTS=$OUT/events
STOP=$OUT/stop
E=0
# The operations that say when they begin. All actors append to one file, so the order of
# their lines settles what a clock with steps of 10 ms cannot.
ANNOUNCED=

# now: NOW is the time since the boot. No process is started for it.
now() {
    read_uptime
    NOW=${UP%.*}${UP#*.}0
}

# errno_name <file>: RESULT is the name of the error the message in the file ends with.
errno_name() {
    RESULT=ok
    [ -s "$1" ] || return 0
    read -r text < "$1"
    case $text in
        *"No such file or directory" | *"nonexistent directory" | *"unknown symbol in module"*) RESULT=ENOENT ;;
        *"No such device") RESULT=ENODEV ;;
        *"No space left on device") RESULT=ENOSPC ;;
        *"Read-only file system") RESULT=EROFS ;;
        *"File exists") RESULT=EEXIST ;;
        *"Directory not empty") RESULT=ENOTEMPTY ;;
        *"Resource temporarily unavailable") RESULT=EAGAIN ;;
        *"Device or resource busy" | *"Resource busy") RESULT=EBUSY ;;
        *"Cannot allocate memory" | *"Out of memory") RESULT=ENOMEM ;;
        *"Too many open files in system" | *"File table overflow") RESULT=ENFILE ;;
        *"Invalid argument") RESULT=EINVAL ;;
        *"Permission denied") RESULT=EACCES ;;
        *) RESULT=$(echo "unknown:$text" | tr ' ' '_') ;;
    esac
}

# op <actor> <operation> <command...>: run it, and say when and how it ended. What it says
# on its error output decides, since the old rmmod exits 0 when the kernel refused.
op() {
    actor=$1
    operation=$2
    shift 2
    now
    began=$NOW
    case " $ANNOUNCED " in
        *" $operation "*) echo "begin $E $actor $operation" >> "$EVENTS" ;;
    esac
    "$@" 2> "$OUT/err.$actor"
    status=$?
    now
    errno_name "$OUT/err.$actor"
    [ $status = 0 ] || [ "$RESULT" != ok ] || RESULT=status-$status
    echo "op $E $actor $operation $began $NOW $RESULT" >> "$EVENTS"
    [ "$RESULT" = ok ]
}

present() { grep -q "^$1 " "$ROOT/proc/modules"; }
write_control() { echo 1 > "$ROOT/sys/module/$1/kmodcov/$2"; }
load_lib() { insmod "$KOS/$LIB.ko"; }
load_consumer() { insmod "$KOS/$1.ko" "cov_dir=$COV/$1"; }

exercise_one() {
    while read -r module command; do
        [ "$module" = "$1" ] || continue
        echo "$command" > "$ROOT/sys/module/$module/parameters/cmd" || return 1
    done < "$OUT/commands"
}

die() {
    : > "$STOP"
    wait
    last_drain
    echo "stopped $E $*" >> "$EVENTS"
    exit 1
}

# may_load: MAY_LOAD is how many more loads this epoch may make. One that failed counts twice,
# since the newer insmod then asks the kernel again. One refused because the module is there or
# going does not count: the kernel never sets that module up. Ask it only when no other
# process loads.
may_load() {
    MAY_LOAD=1000000
    [ -n "$BUDGET" ] || return 0
    used=$(awk -v epoch="$E" '
        $1 != "op" || $2 != epoch || $4 !~ /^load-/ { next }
        $7 == "EEXIST" || $7 == "EBUSY" { next }
        { n += ($7 == "ok" ? 1 : 2) }
        END { print n + 0 }
    ' "$EVENTS")
    MAY_LOAD=$((BUDGET / EPOCHS - used))
}

# afford <loads> <for what>: go on only where the epoch may still make so many.
afford() {
    may_load
    [ $MAY_LOAD -ge "$1" ] || die "the loads of this epoch are used up: $2"
}

# must <actor> <operation> <command...>: an op without which the epoch means nothing.
must() {
    case $2 in load-*) afford 2 "$2" ;; esac
    op "$@" || die "$2 $RESULT"
}

load_everything() {
    must main load-lib load_lib
    must main load-demo load_consumer $DEMO
    must main load-demo2 load_consumer $DEMO2
}

unload_everything() {
    must main unload-demo2 rmmod $DEMO2
    must main unload-demo rmmod $DEMO
    must main unload-lib rmmod $LIB
    [ "$(loaded)" = 0 ] || die "modules are still loaded"
}

# keep <place> <demo|demo2|both>: move the consumer's counter files away, by number.
# copy <place> <demo|demo2|both>: the same, and leave the consumer's own where they are.
keep() { set_aside kept "$@"; }
copy() { set_aside copied "$@"; }

set_aside() {
    mkdir -p "$OUT/kept/$E/$2"
    i=0
    while read -r file; do
        i=$((i + 1))
        case $3:$i in demo:4 | demo2:[123]) continue ;; esac
        [ -s "$file" ] || die "no counter file $i at $2"
        if [ "$1" = kept ]; then
            mv "$file" "$OUT/kept/$E/$2/$i"
        else
            cat "$file" > "$OUT/kept/$E/$2/$i"
        fi || die "setting counter file $i aside at $2"
    done < "$OUT/files"
    case $3 in demo | both) echo "$1 $E demo $2" >> "$EVENTS" ;; esac
    case $3 in demo2 | both) echo "$1 $E demo2 $2" >> "$EVENTS" ;; esac
}

dump_both() {
    must main dump-demo write_control $DEMO dump
    must main dump-demo2 write_control $DEMO2 dump
}

exercise_both() {
    must main exercise-demo exercise_one $DEMO
    must main exercise-demo2 exercise_one $DEMO2
}

# digest <file>, size <file>: `-` for a file not there, or gone while it was read.
digest() {
    sum=$(md5sum "$1" 2> /dev/null | cut -d ' ' -f 1)
    echo "${sum:--}"
}

size() {
    bytes=$(cat "$1" 2> /dev/null | wc -c | tr -d ' ')
    if [ -e "$1" ]; then echo "$bytes"; else echo -; fi
}

# watched_dump: dump the first consumer, and say what became of each of its files.
watched_dump() {
    b1=$(digest "$F1") b2=$(digest "$F2") b3=$(digest "$F3")
    checkpoint || die "reading the kernel log"
    op main dump-demo write_control $DEMO dump
    dumped=$RESULT
    dmesg -c > "$OUT/chunk"
    cat "$OUT/chunk" >> "$OUT/kernel.log"
    unit 1 "$F1" "$b1"
    unit 2 "$F2" "$b2"
    unit 3 "$F3" "$b3"
}

# recovered <keep|copy> <place>: the first dump after a fault. Its files are set aside before
# anything is exercised or dumped again, which would hide a count that this one got wrong.
recovered() {
    watched_dump
    [ "$dumped" = ok ] || die "the dump after the fault ended with $dumped"
    "$1" "$2" demo
}

unit() {
    error=$(grep -F "writing $2 failed: -" "$OUT/chunk" | sed 's/.*failed: -//')
    echo "unit $E $1 $3 $(digest "$2") $(size "$2") ${error:--}" >> "$EVENTS"
}

# contend <function> <actor...>: one background process per actor, each calling the
# function until the stop file is there.
contend() {
    rm -f "$STOP"
    work=$1
    shift
    for name; do
        (
            turn=0
            while [ ! -e "$STOP" ]; do
                turn=$((turn + 1))
                "$work" "$name" "$turn"
            done
        ) &
    done
}

quiet() {
    : > "$STOP"
    wait
}

# a_dump_met <operation...>: whether another process was at one of these, by the clock, while
# a dump of the first consumer was under way. A removal counts only when it ended well. Ask
# it only when the others have stopped: it reads the epoch's whole report, which they would
# lengthen faster than it is read.
a_dump_met() {
    awk -v epoch="$E" -v named=" $* " '
        $1 != "op" || $2 != epoch { next }
        $3 == "main" && $4 == "dump-demo" { from[++dumps] = $5; to[dumps] = $6; next }
        $4 == "remove-dir" && $7 != "ok" { next }
        $3 != "main" && index(named, " " $4 " ") { start[++others] = $5; end[others] = $6 }
        END {
            for (d = 1; d <= dumps; d++)
                for (o = 1; o <= others; o++)
                    if (start[o] + 0 < to[d] + 0 && end[o] + 0 > from[d] + 0) exit 0
            exit 1
        }
    ' "$EVENTS"
}

# race <function> <contender> <actors> <operation...>: run the function in turns while the
# actors contend, in bursts of a second and at least five turns, until a dump was seen beside
# one of the others' operations. A dump on an old kernel is shorter than a step of the clock,
# so a burst can pass with none seen. The kernel log is read during a burst, since the oldest
# kernels keep so little of it that one burst can fill it.
race() {
    each=$1 contender=$2 actors=$3
    shift 3
    bursts=0
    turn=0
    until [ $bursts -gt 0 ] && { [ $bursts -ge 20 ] || a_dump_met "$@"; }; do
        bursts=$((bursts + 1))
        now
        enough=$((NOW + 1000))
        fewest=$((turn + 5))
        [ "$contender" != reload_turn ] || afford 1 "no reload met a dump"
        contend "$contender" $actors
        while [ $turn -lt $fewest ] || [ "$NOW" -lt $enough ]; do
            turn=$((turn + 1))
            "$each"
            [ $((turn % 10)) != 0 ] || checkpoint || die "reading the kernel log"
            now
        done
        quiet
    done
}

# The end of every epoch: known work, a dump, the files; then the unload and its files.
settle() {
    exercise_both
    dump_both
    keep settled both
    unload_everything
    keep unloaded both
}

small_disk() {
    mount -t tmpfs -o "size=$1" kmodcov-cov "$COV" || die "mounting a tmpfs"
}

# ---- the scenarios, one epoch each -------------------------------------------

both_turn() {
    exercise_both
    dump_both
}

writer_turn() {
    case $(($2 % 4)) in
        0) op "$1" dump-demo write_control $DEMO dump ;;
        1) op "$1" reset-demo write_control $DEMO reset ;;
        2) op "$1" dump-demo2 write_control $DEMO2 dump ;;
        3) op "$1" reset-demo2 write_control $DEMO2 reset ;;
    esac
}

epoch_writers() {
    load_everything
    race both_turn writer_turn "w1 w2 w3 w4" dump-demo reset-demo dump-demo2 reset-demo2
    # What the writers' resets left is not known; from this one on it is.
    must main reset-demo write_control $DEMO reset
    must main reset-demo2 write_control $DEMO2 reset
    settle
}

# It stops when the loads are used up; the burst then ends without it.
reload_turn() {
    [ "$2" -le "$MAY_LOAD" ] || return
    op "$1" exercise-demo2 exercise_one $DEMO2
    op "$1" unload-demo2 rmmod $DEMO2
    op "$1" load-demo2 load_consumer $DEMO2
}

beside_turn() {
    must main exercise-demo exercise_one $DEMO
    must main dump-demo write_control $DEMO dump
    [ $turn -gt 5 ] || keep "beside-$turn" demo
}

# Whether two loads that succeeded, one of each consumer, were under way at the same moment:
# each said that it began before the other said that it had ended, and the clock does not deny
# it. This shows that the two load commands overlapped. It does not show that both were
# inside the library at once: nothing outside the kernel can see that.
the_loads_met() {
    awk -v epoch="$E" '
        $2 != epoch { next }
        $1 == "begin" { first[$3 " " $4] = NR; next }
        $1 != "op" { next }
        {
            begun = first[$3 " " $4]
            delete first[$3 " " $4]
            if (!begun || $7 != "ok") next
        }
        $3 == "main" && $4 == "load-demo" { a++; a1[a] = begun; a2[a] = NR; a_from[a] = $5; a_to[a] = $6 }
        $3 == "pair" && $4 == "load-demo2" { b++; b1[b] = begun; b2[b] = NR; b_from[b] = $5; b_to[b] = $6 }
        END {
            for (i = 1; i <= a; i++)
                for (j = 1; j <= b; j++) {
                    apart = a_from[i] + 0 > b_to[j] + 0 || b_from[j] + 0 > a_to[i] + 0
                    if (!apart && a1[i] < b2[j] && b1[j] < a2[i]) exit 0
                }
            exit 1
        }
    ' "$EVENTS"
}

epoch_two_consumers() {
    must main load-lib load_lib
    # One can be over before the other starts, so they are loaded until they met, eight times
    # at most.
    ANNOUNCED="load-demo load-demo2"
    tries=0
    until [ $tries -gt 0 ] && { [ $tries -ge 8 ] || the_loads_met; }; do
        [ $tries = 0 ] || {
            must main unload-demo2 rmmod $DEMO2
            must main unload-demo rmmod $DEMO
        }
        tries=$((tries + 1))
        afford 4 "the two first loads never met"
        op pair load-demo2 load_consumer $DEMO2 &
        op main load-demo load_consumer $DEMO
        wait
        [ "$(loaded)" = 3 ] || die "both loads at once"
    done
    ANNOUNCED=
    race beside_turn reload_turn other load-demo2 unload-demo2
    settle
}

dump_turn() { op "$1" dump-demo write_control $DEMO dump; }
load_turn() { op "$1" load-demo2 load_consumer $DEMO2; }

# Whether opening a control file that is going away says EINVAL here: before 2.6.23 only.
open_can_be_invalid() {
    read -r _ _ release _ < "$ROOT/proc/version"
    case $release in
        2.6.[0-9] | 2.6.[0-9][!0-9]* | 2.6.1[0-9]* | 2.6.2[0-2]*) return 0 ;;
    esac
    return 1
}

# Whether a dump was under way during the last unload: by the clock, or because the library
# answered that its consumer was going, or the kernel did.
a_dump_raced() {
    set -- $(grep "^op $E main unload-demo " "$EVENTS" | tail -n 1)
    from=$5 to=$6
    grep "^op $E d[12] dump-demo " "$EVENTS" > "$OUT/dumps"
    ! grep -q " ENODEV$" "$OUT/dumps" || return 0
    ! open_can_be_invalid || ! grep -q " EINVAL$" "$OUT/dumps" || return 0
    while read -r _ _ _ _ start end said; do
        # One that found no file to open never reached the library.
        case $said in ENOENT | EACCES) continue ;; esac
        if [ "$start" -lt "$to" ] && [ "$end" -gt "$from" ]; then return 0; fi
    done < "$OUT/dumps"
    return 1
}

# Whether a load was under way during an unload of this epoch. One that was refused (EEXIST)
# counts only when it began after the unload did and before the unload was over, and when it
# found the module that was going and not the next one: by the clock, or because it was over
# before the load that brought the module back began. The order of the lines says so. One that
# began before the unload and succeeded after its start was waiting beside it: the module was
# there until the unload took it away. The clock of an old kernel moves in steps of 10 ms and
# shows few of these.
a_load_raced() {
    awk -v epoch="$E" '
        $2 != epoch || ($4 != "load-demo2" && $4 != "unload-demo2") { next }
        $1 == "begin" { begun[$3 " " $4] = NR; next }
        $1 != "op" { next }
        {
            first = begun[$3 " " $4]
            delete begun[$3 " " $4]
            if (!first) next
        }
        $4 == "unload-demo2" { u++; u1[u] = first; u2[u] = NR; u_from[u] = $5; u_to[u] = $6; next }
        { l++; l1[l] = first; l2[l] = NR; from[l] = $5; to[l] = $6; said[l] = $7 }
        END {
            for (i = 1; i <= u; i++) {
                back = 0
                for (j = l; j >= 1; j--) if (said[j] == "ok" && l2[j] > u1[i]) back = l1[j]
                for (j = 1; j <= l; j++) {
                    beside = from[j] + 0 < u_to[i] + 0 && u_from[i] + 0 < to[j] + 0
                    denied = from[j] + 0 > u_to[i] + 0 || u_from[i] + 0 > to[j] + 0
                    if (said[j] != "EEXIST") {
                        if (beside) exit 0
                        if (said[j] == "ok" && !denied && l1[j] < u1[i] && l2[j] > u1[i]) exit 0
                        continue
                    }
                    if (denied || l1[j] < u1[i] || l1[j] > u2[i]) continue
                    if (beside || l2[j] < back) exit 0
                }
            }
            exit 1
        }
    ' "$EVENTS"
}

epoch_unload_races() {
    ANNOUNCED="load-demo2 unload-demo2"
    load_everything
    exercise_both
    # A race can be missed, so each is run until it was seen, eight times at most. Each has
    # files of its own: a dump beside the unload adds the live counters and then clears them,
    # so it can lose the line the exit runs in between, and one unload can lose one.
    # The second before each unload is not a wait for the contenders. It lets the unload fall at
    # another point of their turns each time; right after an operation ended it would keep
    # missing in the same way. Whether it met one is asked afterwards.
    races=0
    until [ $races -gt 0 ] && { [ $races -ge 8 ] || a_dump_raced; }; do
        [ $races = 0 ] || must main load-demo load_consumer $DEMO
        races=$((races + 1))
        contend dump_turn d1 d2
        sleep 1
        must main unload-demo rmmod $DEMO
        quiet
        keep "raced-dump-$races" demo
    done
    races=0
    # On a fast guest half of these cannot be told from a miss, so it takes more of them.
    until [ $races -gt 0 ] && { [ $races -ge 30 ] || a_load_raced; }; do
        races=$((races + 1))
        afford 2 "no load met an unload"
        contend load_turn l1 l2
        sleep 1
        must main unload-demo2 rmmod $DEMO2
        since=
        until present $DEMO2; do
            now
            since=${since:-$NOW}
            [ $((NOW - since)) -lt 60000 ] || die "the second load never succeeded"
        done
        quiet
    done
    must main unload-demo2 rmmod $DEMO2
    must main unload-lib rmmod $LIB
    keep raced-load demo2
}

churn_fill() { dd if=/dev/zero of="$1" bs=4096 count=4 conv=notrunc 2> /dev/null; }

churn_turn() {
    file=$COV/churn/$1.$(($2 % 5))
    op "$1" churn-create touch "$file"
    op "$1" churn-fill churn_fill "$file"
    op "$1" churn-delete rm "$file"
}

epoch_churn() {
    small_disk 4m
    mkdir "$COV/churn"
    load_everything
    race both_turn churn_turn "c1 c2 c3 c4 c5 c6 c7 c8" churn-create churn-fill churn-delete
    settle
    umount "$COV" || die "unmounting the tmpfs"
}

free_blocks() {
    df -k "$COV" | while read -r fs blocks used available rest; do
        [ "$fs" != kmodcov-cov ] || echo "$available"
    done
}

fill() { cat /dev/zero > "$COV/filler" 2> /dev/null; }

full_dump() {
    now
    seen=$NOW
    before=$(free_blocks)
    watched_dump
    after=$(free_blocks)
    now
    [ "$before:$after" != 0:0 ] || echo "witness $E full $seen $NOW" >> "$EVENTS"
}

more_turn() { cat /dev/zero >> "$COV/filler" 2> /dev/null; }

# a_file_was_lost: whether a dump of this epoch lost a valid file to the full disk. One dump
# must show all of it: the disk was seen full around it, and a unit that had a whole file
# failed for want of space and left a smaller one. A file is whole at the size it had when the
# first recovery was set aside, whose counts the test decodes.
a_file_was_lost() {
    awk -v epoch="$E" '
        $1 == "op" && $3 == "main" { lost = 0; from = $5; to = $6 }
        $1 == "unit" {
            now[$3] = $6
            if ($7 == "-") size[$3 " " $5] = $6
            else if ($7 == 28 && known && $6 != "-" && (($3 " " $4) in size)) {
                if (size[$3 " " $4] == whole[$3] && $6 + 0 < whole[$3] + 0) lost = 1
            }
        }
        $4 == "recovered" && ($1 == "copied" || $1 == "kept") && !known {
            for (n in now) whole[n] = now[n]
            known = 1
        }
        $1 == "witness" && $2 == epoch && $3 == "full" && lost {
            if ($4 + 0 <= from + 0 && to + 0 <= $5 + 0) found = 1
        }
        END { exit !found }
    ' "$EVENTS"
}

# In how many epochs a file was lost so far.
LOST=0

epoch_full() {
    small_disk 256k
    load_everything
    exercise_both
    # No file yet: nothing a dump could free, so every write fails.
    mkdir -p "${F1%/*}" "${F2%/*}" "${F3%/*}"
    fill
    full_dump
    rm "$COV/filler"
    recovered copy recovered
    # Valid files, and somebody who takes each block a dump gives back. That is a race, so
    # it is run again and again until it has been lost twice.
    [ "$LOST" -lt 2 ] || {
        end_full
        return
    }
    contend more_turn f1 f2
    turn=0
    while [ $turn -lt 20 ]; do
        turn=$((turn + 1))
        must main exercise-demo exercise_one $DEMO
        full_dump
        [ "$dumped" = ok ] || ! a_file_was_lost || {
            LOST=$((LOST + 1))
            break
        }
    done
    quiet
    rm "$COV/filler"
    recovered keep recovered-again
    end_full
}

end_full() {
    settle
    umount "$COV" || die "unmounting the tmpfs"
}

epoch_read_only() {
    small_disk 1m
    load_everything
    exercise_both
    watched_dump
    must main remount-ro mount -o remount,ro "$COV"
    now
    seen=$NOW
    must main exercise-demo exercise_one $DEMO
    watched_dump
    now
    echo "witness $E read-only $seen $NOW" >> "$EVENTS"
    must main remount-rw mount -o remount,rw "$COV"
    recovered keep recovered
    settle
    umount "$COV" || die "unmounting the tmpfs"
}

# One process removes, and only what is there. Two would be in each other's way, and this rm
# says nothing when a directory it is about to open has gone.
remove_turn() { [ ! -d "$COV/$DEMO" ] || op "$1" remove-dir rm -rf "$COV/$DEMO"; }

removed_turn() {
    must main exercise-demo exercise_one $DEMO
    watched_dump
}

epoch_removed() {
    load_everything
    race removed_turn remove_turn r1 remove-dir
    recovered keep recovered
    settle
}

# ---- run ----------------------------------------------------------------------

{ read -r F1 && read -r F2 && read -r F3; } < "$OUT/files"
mkdir -p "$COV"
case $SCENARIO in
    writers) epoch=epoch_writers ;;
    two-consumers) epoch=epoch_two_consumers ;;
    unload-races) epoch=epoch_unload_races ;;
    churn) epoch=epoch_churn ;;
    full) epoch=epoch_full ;;
    read-only) epoch=epoch_read_only ;;
    removed) epoch=epoch_removed ;;
    allocation-failure)
        . "${0%/*}/kmodcov_alloc.sh"
        epoch=epoch_allocation_failure
        ;;
    *) die "no scenario $SCENARIO" ;;
esac
checkpoint || die "reading the kernel log"
while [ $E -lt "$EPOCHS" ]; do
    E=$((E + 1))
    $epoch
    checkpoint || die "reading the kernel log"
done
last_drain
echo "done $EPOCHS $CHECKPOINTS" >> "$EVENTS"
