#!/usr/bin/env bash
# Phase 0: OFF then ON replay, with the L4 guard (RAM >= 12 GiB, checkpoint mtime < 45 min).
set -u
cd "$(dirname "$0")/../.."
export TMPDIR="$LOCALAPPDATA/Temp"
PY=/c/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe
RES=experiments/rust_poc/results
CK=../cache-rebuild/results/rebuild_ba68cf0
DATA=C:/Users/Administrator/Desktop/RTB-Flow-v1.0/data

guard_ok() {
  local free_kib now m age
  free_kib=$(powershell -NoProfile -Command '(Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory' | tr -d '\r')
  if [ "${free_kib:-0}" -lt $((12*1024*1024)) ]; then echo "GUARD: free RAM ${free_kib} KiB < 12 GiB"; return 1; fi
  now=$(date +%s)
  for f in $CK/p1/cache/_checkpoints/*.ckpt $CK/p2/cache/_checkpoints/*.ckpt; do
    [ -e "$f" ] || continue
    m=$(stat -c %Y "$f"); age=$(( (now - m) / 60 ))
    if [ $age -gt 45 ]; then echo "GUARD: $f age ${age} min > 45"; return 1; fi
  done
  return 0
}

run_one() {
  local mode=$1 dir=$RES/phase0_$1
  rm -rf "$dir"; mkdir -p "$dir"
  guard_ok || return 2
  "$PY" -B experiments/rust_poc/phase0_bootstrap.py --timers "$mode" --out "$dir" -- \
    --strategy 05152026_diagnostic_vwap_tap_fidelity --from 2026-03-09 --to 2026-03-11 \
    --data-dir "$DATA" --output "$dir/replay" > "$dir/run.log" 2>&1 &
  local pid=$!
  while kill -0 $pid 2>/dev/null; do
    sleep 300 &
    wait $!
    kill -0 $pid 2>/dev/null || break
    if ! guard_ok; then echo "ABORT $mode (guard)"; kill $pid; taskkill //PID $pid //T //F >/dev/null 2>&1; return 3; fi
  done
  wait $pid; local rc=$?
  echo "RUN $mode rc=$rc"; tail -n 3 "$dir/run.log"
  return $rc
}

run_one off || exit $?
run_one on || exit $?
for f in trades.json equity.json; do
  sha256sum $RES/phase0_off/replay/$f $RES/phase0_on/replay/$f
done
