#!/bin/sh
# usage: guest_script.sh <set> <rounds> > attrib.sh
#
# Prints the script one attribution boot runs inside the guest (inittab's ::once: line).
# Sets: a (no module) | b (a trivial module loaded and unloaded) | c (the library alone)
#       | d (library, demo and demo2: one full cycle) | s (stress: <rounds> rounds of d with a
#       background dump and reset) | k (a kernel-gcov twin's stress: the demo built for the
#       kernel's own gcov, with a background read and reset of its gcov files).
# Every set runs the same heartbeat and the same closing checks; they differ only in module
# activity. Nothing here is run on the dev VM: it runs only inside the guest.
set -eu
set_name=${1:?usage: guest_script.sh <set> <rounds>}
rounds=${2:?usage: guest_script.sh <set> <rounds>}
case $set_name in a | b | c | d | s | k) ;; *)
	echo "guest_script.sh: unknown set $set_name" >&2
	exit 2
	;;
esac
case $rounds in '' | *[!0-9]*)
	echo "guest_script.sh: rounds must be a number" >&2
	exit 2
	;;
esac

cat <<'EOH'
#!/bin/sh
# Progress and results go to /dev/ttyS0 (channel 1); the heartbeat goes to /dev/kmsg (channel 2,
# printed by the kernel's polled console). Both land in the same serial log, told apart by prefix.
p() { echo "$1" > /tmp/step; echo "AT $1" > /dev/ttyS0; }
hb() { n=0; while :; do n=$((n+1)); echo "AK_HB $n step=$(cat /tmp/step) $(grep '^0:' /proc/tty/driver/serial)" > /dev/kmsg; sleep 5; done; }
echo boot > /tmp/step
hb &
HB=$!
mkdir -p /dbg; mount -t debugfs debugfs /dbg 2>/dev/null
mkdir -p /lib/modules/$(uname -r)
EOH
echo "p \"START kernel=\$(uname -r) arch=\$(uname -m) set=$set_name\""
cat <<'EOH'
rc() { echo "AT RC $1=$2" > /dev/ttyS0; }
# The guest's own configuration, where the kernel carries it: the debug checks it runs with.
if [ -r /proc/config.gz ]; then
  zcat /proc/config.gz | grep -E '^CONFIG_(DEBUG_[A-Z0-9_]*|PROVE_LOCKING|LOCKDEP|MAGIC_SYSRQ|SLUB_DEBUG[A-Z_]*|KASAN|PAGE_POISONING|GCOV_KERNEL)=' | sed 's/^/AT CONFIG /' > /dev/ttyS0
fi
# The library's registration line is printed once a consumer's gcov data passed its
# layout checks; copied from the kernel log in case the console level hides it.
layout() { dmesg | grep 'instrumented object(s)' | sed 's/^\(<[0-9]*>\)\{0,1\}\(\[[ 0-9.]*\] \)\{0,1\}/AT LAYOUT /' > /dev/ttyS0; }
# Modules matching $1 still present, and the summed use count of those still loaded.
left() { echo "sysmodule=$(ls /sys/module | grep -c "$1") procmodules=$(grep -c "$1" /proc/modules)"; }
hexdump_files() { # <phase> <dir>
  for f in $(ls $2 2>/dev/null); do
    sz=$(wc -c < $2/$f); echo "AT GCDA_SIZE $1 $f $sz" > /dev/ttyS0
    { echo "GCDA_MD5 $1 $(md5sum $2/$f)"; echo "GCDA_BEGIN $1 $2/$f"; od -An -v -tx1 $2/$f; echo "GCDA_END"; } > /dev/ttyS0
  done
}
EOH

case $set_name in
a) ;;
b) cat <<'EOB'
p load_hello; insmod /lib/modules/hello.ko; rc insmod_hello $?
r=$(grep '^hello ' /proc/modules | awk '{print $3}')
p unload_hello; rmmod hello; rc rmmod_hello $?
p "POSTUNLOAD $(left '^hello') refcnt_nonzero=$([ "$r" = 0 ] && echo 0 || echo 1)"
EOB
;;
c) cat <<'EOC'
p load_lib; insmod /lib/modules/otto_kmodcov.ko; rc insmod_lib $?
grep otto /proc/modules > /dev/ttyS0
r=$(grep '^otto_kmodcov ' /proc/modules | awk '{print $3}')
p unload_lib; rmmod otto_kmodcov; rc rmmod_lib $?
p "POSTUNLOAD $(left otto) refcnt_nonzero=$([ "$r" = 0 ] && echo 0 || echo 1)"
EOC
;;
d) cat <<'EOD'
mkdir -p /tmp/cov /tmp/cov2 /tmp/A /tmp/B
p load_lib; insmod /lib/modules/otto_kmodcov.ko; rc insmod_lib $?
p load_demo; insmod /lib/modules/otto_kmod_demo.ko cov_dir=/tmp/cov; rc insmod_demo $?
p load_demo2; insmod /lib/modules/otto_kmod_demo2.ko cov_dir=/tmp/cov2; rc insmod_demo2 $?
layout
C=/dbg/otto_kmod_demo/ctl; [ -e $C ] || C=/sys/module/otto_kmod_demo/parameters/cmd
p "exercise via $C"
for c in "enqueue 5" "enqueue 7" "enqueue 9" "policy lifo" "drain" "bogus"; do echo "$c" > $C; done
echo "tick 3" > /sys/module/otto_kmod_demo2/parameters/cmd; rc tick $?
p dump; echo 1 > /sys/module/otto_kmod_demo/kmodcov/dump; rc dump $?
cp /tmp/cov/* /tmp/A/ 2>/dev/null; find /tmp/cov -type f -name '*.gcda' -exec cp {} /tmp/A/ \;
p reset; echo 1 > /sys/module/otto_kmod_demo/kmodcov/reset; rc reset $?
echo "enqueue 1" > $C
p unload_demo2; rmmod otto_kmod_demo2; rc rmmod_demo2 $?
p unload_demo; rmmod otto_kmod_demo; rc rmmod_demo $?
r=$(grep '^otto_kmodcov ' /proc/modules | awk '{print $3}')
p unload_lib; rmmod otto_kmodcov; rc rmmod_lib $?
p "POSTUNLOAD $(left otto) refcnt_nonzero=$([ "$r" = 0 ] && echo 0 || echo 1)"
find /tmp/cov -type f -name '*.gcda' -exec cp {} /tmp/B/ \;
find /tmp/cov2 -type f -name '*.gcda' -exec cp {} /tmp/B/ \;
p hexdump; hexdump_files A /tmp/A; hexdump_files B /tmp/B
EOD
;;
s) echo "R=$rounds"; cat <<'EOS'
# The background loop counts every dump and reset it issues and their errors, per round;
# the foreground checks every step's exit status and the dump's file sizes each round.
bad=0; bgbad=0; bgops=0; zero=0; steps=0; i=0; refbad=0
D=/sys/module/otto_kmod_demo/kmodcov; D2=/sys/module/otto_kmod_demo2/kmodcov
t0=$(date +%s)
st() { if [ "$1" = 0 ]; then steps=$((steps+1)); else bad=$((bad+1)); rc "r${i}_$2" "$1"; fi; }
while [ $i -lt $R ]; do i=$((i+1)); p "round $i"
  insmod /lib/modules/otto_kmodcov.ko; st $? insmod_lib
  insmod /lib/modules/otto_kmod_demo.ko cov_dir=/tmp/s; st $? insmod_demo
  insmod /lib/modules/otto_kmod_demo2.ko cov_dir=/tmp/s2; st $? insmod_demo2
  [ $i = 1 ] && layout
  C=/dbg/otto_kmod_demo/ctl; [ -e $C ] || C=/sys/module/otto_kmod_demo/parameters/cmd
  touch /tmp/go
  ( n=0 e=0; while [ -e /tmp/go ]; do
      echo 1 > $D/dump || e=$((e+1)); echo 1 > $D/reset || e=$((e+1))
      echo 1 > $D2/dump || e=$((e+1)); echo 1 > $D2/reset || e=$((e+1)); n=$((n+4)); done
    echo "$n $e" > /tmp/bgres ) &
  bg=$!
  for c in "enqueue 5" "enqueue 7" "enqueue 9" "policy lifo" "drain" "limit 4" "enqueue 2" "drain"; do
    echo "$c" > $C; st $? "cmd_${c% *}"
    if [ -r $C ]; then cat $C | grep -q ' err=0'; st $? "cmderr_${c% *}"; fi
    echo "tick 1" > /sys/module/otto_kmod_demo2/parameters/cmd; st $? tick
  done
  rm -f /tmp/go; wait $bg; read n e < /tmp/bgres
  bgops=$((bgops+n)); bgbad=$((bgbad+e)); [ "$n" = 0 ] && zero=$((zero+1))
  echo "AT BG round=$i ops=$n errors=$e" > /dev/ttyS0
  echo 1 > $D/dump; st $? dump
  for f in $(find /tmp/s -name '*.gcda'); do z=$(wc -c < $f); [ "$z" -gt 0 ] && [ $((z % 4)) = 0 ]; st $? "size_$(basename $f)"; done
  echo 1 > $D/reset; st $? reset
  for c in "enqueue 3" "drain"; do echo "$c" > $C; st $? cmd2; done
  rmmod otto_kmod_demo2; st $? rmmod_demo2
  rmmod otto_kmod_demo; st $? rmmod_demo
  r=$(grep '^otto_kmodcov ' /proc/modules | awk '{print $3}'); [ "$r" = 0 ] || refbad=$((refbad+1))
  rmmod otto_kmodcov; st $? rmmod_lib
done
t1=$(date +%s)
p "STRESS rounds=$i requested=$R bad=$bad bgbad=$bgbad sysmodule_otto=$(ls /sys/module | grep -c otto) procmodules_otto=$(grep -c otto /proc/modules)"
p "STRESSCOUNT steps_ok=$steps bg_ops=$bgops bg_errors=$bgbad rounds_without_bg_ops=$zero guest_seconds=$((t1-t0))"
p "POSTUNLOAD $(left otto) refcnt_nonzero=$refbad"
for f in $(find /tmp/s /tmp/s2 -type f); do echo "AT GCDA_SIZE S $f $(wc -c < $f)" > /dev/ttyS0; done
EOS
;;
k) echo "R=$rounds"; cat <<'EOK'
# The kernel's own gcov: the background loop reads the demo's .gcda files under debugfs
# and resets every counter while the foreground exercises the demo.
bad=0; bgbad=0; bgops=0; zero=0; steps=0; i=0; refbad=0
G=/dbg/gcov
t0=$(date +%s)
st() { if [ "$1" = 0 ]; then steps=$((steps+1)); else bad=$((bad+1)); rc "r${i}_$2" "$1"; fi; }
while [ $i -lt $R ]; do i=$((i+1)); p "round $i"
  insmod /lib/modules/otto_kmod_demo.ko; st $? insmod_demo
  C=/dbg/otto_kmod_demo/ctl; [ -e $C ] || C=/sys/module/otto_kmod_demo/parameters/cmd
  touch /tmp/go
  ( n=0 e=0; while [ -e /tmp/go ]; do
      # A reset counts as overlapping work only when the demo's counters are there to read.
      fs=$(find $G -name 'demo_*.gcda')
      if [ -n "$fs" ]; then
        for f in $fs; do cat $f > /dev/null || e=$((e+1)); n=$((n+1)); done
        echo 1 > /dbg/gcov/reset || e=$((e+1)); n=$((n+1))
      fi; done
    echo "$n $e" > /tmp/bgres ) &
  bg=$!
  for c in "enqueue 5" "enqueue 7" "enqueue 9" "policy lifo" "drain" "limit 4" "enqueue 2" "drain"; do
    echo "$c" > $C; st $? "cmd_${c% *}"
  done
  rm -f /tmp/go; wait $bg; read n e < /tmp/bgres
  bgops=$((bgops+n)); bgbad=$((bgbad+e)); [ "$n" = 0 ] && zero=$((zero+1))
  echo "AT BG round=$i ops=$n errors=$e" > /dev/ttyS0
  r=$(grep '^otto_kmod_demo ' /proc/modules | awk '{print $3}'); [ "$r" = 0 ] || refbad=$((refbad+1))
  rmmod otto_kmod_demo; st $? rmmod_demo
done
t1=$(date +%s)
p "STRESS rounds=$i requested=$R bad=$bad bgbad=$bgbad sysmodule_otto=$(ls /sys/module | grep -c otto) procmodules_otto=$(grep -c otto /proc/modules)"
p "STRESSCOUNT steps_ok=$steps bg_ops=$bgops bg_errors=$bgbad rounds_without_bg_ops=$zero guest_seconds=$((t1-t0))"
p "POSTUNLOAD $(left otto) refcnt_nonzero=$refbad"
EOK
;;
esac

cat <<'EOT'
# A forced double scan, 6 s apart, after the last unload, where the kernel has kmemleak.
if [ -e /dbg/kmemleak ]; then
  # Every scan and read is checked: a failure is reported as such, never as an empty
  # (leak-free) report.
  p kmemleak_scan1
  if echo scan > /dbg/kmemleak && cat /dbg/kmemleak > /tmp/kml1; then
    sleep 6
    p kmemleak_scan2
    if echo scan > /dbg/kmemleak && cat /dbg/kmemleak > /tmp/kml2; then
      p "KMEMLEAK bytes=$(wc -c < /tmp/kml2)"
      sed 's/^/KML2 /' /tmp/kml2 > /dev/ttyS0
    else
      p "KMEMLEAK read_failed"
    fi
  else
    p "KMEMLEAK read_failed"
  fi
else
  p "KMEMLEAK unavailable"
fi
p END
# Reap the heartbeat before the end marker: a child exiting while the shell opens
# /dev/ttyS0 interrupts that open (EINTR) and loses the marker.
kill $HB
wait $HB
echo "AT_END_MARK" > /dev/ttyS0
sleep 1
poweroff -f
EOT
