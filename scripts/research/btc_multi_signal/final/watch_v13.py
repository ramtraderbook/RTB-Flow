import os
import subprocess
import time
import datetime as D

o = 'D:/RTB-Flow/results/multi_signal/final/v13/'
w = 'D:/RTB-Flow/.worktrees/ms-final'
py = 'D:/RTB-Flow/results/multi_signal/venv/Scripts/python.exe'
STALL_S = 900


def log(m):
    with open(o + 'watch.log', 'a') as fh:
        fh.write(D.datetime.now(D.timezone.utc).isoformat(timespec='seconds')
                 + ' ' + m + '\n')


def fin():
    try:
        lines = open(o + 'run.log', errors='replace').read().splitlines()
    except Exception:
        return False
    return any(' DONE' in ln or ln.startswith('DONE')
               or ' FAILED' in ln or ln.startswith('FAILED') for ln in lines)


def log_size():
    try:
        return os.path.getsize(o + 'run.log')
    except Exception:
        return -1


fast = 0
while not fin() and not os.path.exists(o + 'STOP') and fast < 4:
    s = time.time()
    with open(o + 'watch_out.log', 'a') as f:
        p = subprocess.Popen(
            [py, '-X', 'utf8', '-B',
             'scripts/research/btc_multi_signal/final/run_v13.py'],
            cwd=w, stdin=subprocess.DEVNULL, stdout=f, stderr=f,
            creationflags=0x4000 | 0x08000000)
        log(f'start {p.pid}')
        last_size = log_size()
        last_change = time.time()
        while p.poll() is None:
            time.sleep(15)
            sz = log_size()
            if sz != last_size:
                last_size = sz
                last_change = time.time()
            elif time.time() - last_change > STALL_S:
                log(f'stall {int(time.time()-last_change)}s; killing {p.pid}')
                subprocess.run(['taskkill', '/PID', str(p.pid), '/T', '/F'],
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
                break
        r = p.wait()
    log(f'exit {r} after {time.time()-s:.0f}s')
    fast = fast + 1 if time.time() - s < 120 else 0
    time.sleep(10)
log('watch end')
