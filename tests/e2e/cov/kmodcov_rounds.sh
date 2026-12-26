#!/bin/sh
# Load, exercise, dump, reset, exercise, dump and unload otto_kmodcov and two consumers,
# <rounds> times, inside the guest.
#
#   kmodcov_rounds.sh <rounds> <out> [keep-all]
#
# <out> holds `files` (each counter file's path, one a line) and `commands` (one round's
# exercise). It gains `progress`, one line a round and a last line `done <rounds>` or
# `stopped <round> <step>`; `kernel.log`, the drained log with its numbered checkpoints,
# three a round; and `kept/<round>/<dump|reset-dump|unload>/<n>`, the counter files of the
# first round, the last one and each round whose digests differ from the first's (with
# `keep-all`, of every round). The files of each checkpoint are moved away, so every round
# starts with none and no round's counts add to another's.

ROUNDS=$1
OUT=$2
KEEP_ALL=${3:-}
. "${0%/*}/kmodcov_lib.sh"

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

one_round() {
    D1=- D2=- D3=-
    step load load_all || return 1
    step exercise exercise || return 1
    step dump control dump || return 1
    STEP=dump-files
    D1=$(take "$OUT/now/dump") || return 1
    step dump-log checkpoint || return 1
    step reset control reset || return 1
    step exercise-again exercise || return 1
    step dump-again control dump || return 1
    STEP=reset-dump-files
    D2=$(take "$OUT/now/reset-dump") || return 1
    step reset-dump-log checkpoint || return 1
    step unload unload_all || return 1
    STEP=unload-files
    D3=$(take "$OUT/now/unload") || return 1
    step unload-log checkpoint || return 1
}

# An empty digest is a failure too: the status of `take` is that of its last command.
FIRST=''
n=1
while [ "$n" -le "$ROUNDS" ]; do
    rm -rf "$OUT/now"
    if one_round && [ -n "$D1" ] && [ -n "$D2" ] && [ -n "$D3" ]; then rc=0; else rc=1; fi
    [ "$n" -gt 1 ] || FIRST="$D1 $D2 $D3"
    if [ $rc != 0 ] || [ "$n" = 1 ] || [ "$n" = "$ROUNDS" ] || [ -n "$KEEP_ALL" ] ||
        [ "$D1 $D2 $D3" != "$FIRST" ]; then
        mkdir -p "$OUT/kept"
        if [ -d "$OUT/now" ]; then mv "$OUT/now" "$OUT/kept/$n"; fi
    fi
    echo "round $n dump=$D1 reset-dump=$D2 unload=$D3 modules=$(loaded) rc=$rc" >> "$OUT/progress"
    if [ $rc != 0 ]; then
        last_drain
        echo "stopped $n $STEP" >> "$OUT/progress"
        exit 1
    fi
    n=$((n + 1))
done
last_drain
echo "done $ROUNDS" >> "$OUT/progress"
