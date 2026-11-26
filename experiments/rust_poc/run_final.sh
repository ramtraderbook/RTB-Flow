#!/usr/bin/env bash
# T3: paired Replay baseline (git archive ba68cf0c) vs candidate (this worktree + sitecustomize Rust compute).
# 1) fidelity: --hash-registry --pairs 1 ; 2) timing: --pairs 3 (no hashing). L4 guard watcher.
set -u
cd "$(dirname "$0")/../.."
export TMPDIR="$LOCALAPPDATA/Temp"
PY=/c/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe
RES=experiments/rust_poc/results
CK=../cache-rebuild/results/rebuild_ba68cf0
DATA=C:/Users/Administrator/Desktop/RTB-Flow-v1.0/data
COMMON=(--baseline-ref ba68cf0c --strategy 05152026_diagnostic_vwap_tap_fidelity --from 2026-03-09 --to 2026-03-11)

# L8 guard: RAM >= 12 GiB; each builder PID alive with CPU time advancing since the
# previous check (or exited cleanly: its checkpoint deleted after chunk completion);
# checkpoint age <= 120 min (stat only, never opened).
BUILDERS="655604 342020"
declare -A LASTCPU
builder_cpu() {
  powershell -NoProfile -Command "\$p=Get-Process -Id $1 -ErrorAction SilentlyContinue; if(\$p){[int64]\$p.CPU}else{-1}" | tr -d '\r'
}
guard_ok() {
  local free_kib now m age cpu pid
  free_kib=$(powershell -NoProfile -Command '(Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory' | tr -d '\r')
  if [ "${free_kib:-0}" -lt $((12*1024*1024)) ]; then echo "GUARD: free RAM ${free_kib} KiB"; return 1; fi
  for pid in $BUILDERS; do
    cpu=$(builder_cpu $pid)
    if [ "$cpu" = "-1" ]; then
      if ls $CK/p*/cache/_checkpoints/*.ckpt >/dev/null 2>&1 && [ "$(ls $CK/p*/cache/_checkpoints/*.ckpt | wc -l)" -ge 2 ]; then
        echo "GUARD: builder $pid gone while both checkpoints remain"; return 1
      fi
      continue
    fi
    if [ -n "${LASTCPU[$pid]:-}" ] && [ "$cpu" -le "${LASTCPU[$pid]}" ]; then
      echo "GUARD: builder $pid CPU not advancing ($cpu s)"; return 1
    fi
    LASTCPU[$pid]=$cpu
  done
  now=$(date +%s)
  for f in $CK/p1/cache/_checkpoints/*.ckpt $CK/p2/cache/_checkpoints/*.ckpt; do
    [ -e "$f" ] || continue
    m=$(stat -c %Y "$f"); age=$(( (now - m) / 60 ))
    if [ $age -gt 120 ]; then echo "GUARD: $f age ${age} min"; return 1; fi
  done
}

BASEA=(--baseline-ref ba68cf0c)
BASEB=(--baseline-tree "$(cd experiments/rust_poc/build/final-session/btree && pwd)")
RANGE=(--strategy 05152026_diagnostic_vwap_tap_fidelity --from 2026-03-09 --to 2026-03-11)
run_bench() {  # name, baseline-args-array-name, extra...
  local name=$1 basevar=$2; shift 2
  local -n base=$basevar
  rm -rf "$RES/$name"
  guard_ok || return 2
  "$PY" -B scripts/benchmark_nautilus_replay.py "${base[@]}" "${RANGE[@]}" --output "$RES/$name" "$@" -- --data-dir "$DATA" > "$RES/$name.log" 2>&1 &
  local pid=$!
  while kill -0 $pid 2>/dev/null; do
    sleep 300 & wait $!
    kill -0 $pid 2>/dev/null || break
    if ! guard_ok; then
      echo "ABORT $name (guard)"
      powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { \$_.CommandLine -match 'run_backtest_nautilus' -and \$_.CommandLine -match 'replay-benchmark|rust-poc' } | ForEach-Object { Stop-Process -Id \$_.ProcessId -Force }; Stop-Process -Id $pid -Force -ErrorAction SilentlyContinue"
      return 3
    fi
  done
  wait $pid; local rc=$?
  echo "BENCH $name rc=$rc"; tail -n 3 "$RES/$name.log"
  return $rc
}
run_bench final_fid_AC BASEA --pairs 1 --hash-registry || exit $?
run_bench final_time_AC BASEA --pairs 3 || exit $?
run_bench final_time_BC BASEB --pairs 3 || exit $?
echo ALL_DONE
