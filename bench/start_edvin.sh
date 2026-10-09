#!/usr/bin/env bash
ulimit -n 65536
CFG="$1"
WORKERS="$2"
LOG="$3"
PIDFILE="$4"
./edvin -c "$CFG" -w "$WORKERS" > "$LOG" 2>&1 &
echo $! > "$PIDFILE"
