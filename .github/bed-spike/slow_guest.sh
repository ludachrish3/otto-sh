#!/bin/bash
# slow_guest.sh PORT [stall]: a slowed copy of zephyr37_nofs; "stall" also pauses it 40 ms at random moments
qemu-system-arm -machine mps2-an385 -display none -monitor none -serial telnet:127.0.0.1:$1,server,nowait -accel tcg,one-insn-per-tb=on -kernel /home/vagrant/firmware/no_fs_arm.elf &
Q=$!
if [ "$2" = stall ]; then
  sleep 5
  python3 - $Q <<'P'
import os, random, signal, sys, time
q = int(sys.argv[1])
while True:
    time.sleep(random.uniform(.05, .35))
    os.kill(q, signal.SIGSTOP); time.sleep(.04); os.kill(q, signal.SIGCONT)
P
fi
wait $Q
