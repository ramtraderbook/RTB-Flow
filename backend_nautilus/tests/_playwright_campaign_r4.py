"""Launch the adjacent offline r4 Node presentation harness."""
from pathlib import Path
import subprocess
import sys


if __name__ == '__main__':
    raise SystemExit(subprocess.call(['node', str(Path(__file__).with_suffix('.cjs')), *sys.argv[1:]]))
