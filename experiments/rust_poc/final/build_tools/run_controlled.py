"""Foreground supervisor. Requires previously prepared local offline build/final-session."""
import ctypes
import os
import subprocess
import sys
from pathlib import Path

poc = Path(__file__).resolve().parents[2]
work = poc / 'build/final-session'
tool = Path.home()/'.rustup/toolchains/stable-x86_64-pc-windows-gnu/bin'
class Memory(ctypes.Structure):
    _fields_ = [('length',ctypes.c_uint32),('load',ctypes.c_uint32)]+[(f'n{i}',ctypes.c_uint64) for i in range(7)]
def guard():
    m=Memory(); m.length=ctypes.sizeof(m)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)) or m.n1 < 12*1024**3:
        raise RuntimeError('memory reserve below 12 GiB or unavailable')

guard()
env=dict(os.environ,CARGO_HOME=str(work/'cargo'),CARGO_TARGET_DIR=str(work/'target'),TEMP=str(work/'tmp'),TMP=str(work/'tmp'),PYO3_PYTHON=str(work/'venv/Scripts/python.exe'),PATH=str(tool)+os.pathsep+os.environ['PATH'])
proc=subprocess.Popen([str(tool/'cargo.exe'),'build','--release','--locked','--offline','-j','1'],cwd=poc/'final/native',env=env,creationflags=subprocess.IDLE_PRIORITY_CLASS)
try:
    while True:
        guard()
        try: code=proc.wait(timeout=.3); break
        except subprocess.TimeoutExpired: pass
finally:
    if proc.poll() is None:
        subprocess.run(['taskkill','/PID',str(proc.pid),'/T','/F'],check=True)
sys.exit(code)
