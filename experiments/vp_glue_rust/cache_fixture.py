"""Run the stock cache builder on committed data and a new scratch directory.

One serial chunk keeps the runtime substitution in-process. Use the normal
checkpoint path. This never targets installed Cribado or production inputs.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import runpy
import sys
import time

from replay_fixture import DATE, INPUT, ROOT


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('lane', choices=['python', 'rust'])
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    run_dir = args.output.resolve()
    run_dir.relative_to(ROOT / 'results/vp_glue')
    run_dir.mkdir(parents=True, exist_ok=False)
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    os.environ['RTB_FLOW_FORCE_CI_FIXTURE_DATA'] = '1'
    if args.lane == 'rust':
        from backend_nautilus.indicators.general import volume_profile_actor
        from vp_glue_native import NativeVolumeProfileCalculator
        volume_profile_actor.VolumeProfileCalculator = NativeVolumeProfileCalculator

    sys.argv = ['build_cache_nautilus.py', '--from', DATE, '--to', DATE,
                '--data-dir', str(INPUT), '--cache-dir', str(run_dir / 'cache'), '--workers', '1']
    wall_start, cpu_start = time.perf_counter(), time.process_time()
    try:
        runpy.run_module('scripts.build_cache_nautilus', run_name='__main__')
    finally:
        report = {'lane': args.lane, 'wall_s': time.perf_counter() - wall_start,
                  'cpu_s': time.process_time() - cpu_start}
        (run_dir / 'probe.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
