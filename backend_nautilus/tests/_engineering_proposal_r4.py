"""Build a nonpromotable r4 proposal without accessing campaign state."""
from __future__ import annotations

import copy
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import yaml
from backend_nautilus.analysis.optimization_grid import build_grid_plan
from backend_nautilus.analysis.sensitivity_oat import build_oat_plan
from backend_nautilus.campaign.authoring import StrategyBrief, compute_params_sha256
from backend_nautilus.campaign.library import _config_id
from backend_nautilus.signals.strategy_loader import parse_strategy_dict

NAME = 'engineering_fixture_b12_r4_nonpromotable'
LOGIC = ('[b12-engineering; NON-PROMOTABLE] Retrospective LONG engineering fixture: '
         'entries were selected with hindsight from historical price data solely to exercise '
         'the campaign pipeline. This is not a strategy with demonstrated edge, is never '
         'promotable, and must not be used for paper, live, or real trading.')


def construct(params, brief, manifest, yaml_bytes):
    """Produce detached proposal and verify both public plans and identities."""
    if brief.get('parameters') != {}:
        raise ValueError('brief.parameters must be empty')
    digest = hashlib.sha256(yaml_bytes).hexdigest()
    if manifest.get('yaml_sha256') != digest or manifest.get('fixture') != NAME or manifest.get('promotable') is not False:
        raise ValueError('fixture binding mismatch')
    new_params = copy.deepcopy(params)
    for key in ('optimization', 'oat'):
        new_params[key] = copy.deepcopy(manifest[key])
    new_brief = copy.deepcopy(brief)
    new_brief['logic'] = LOGIC
    snapshot = StrategyBrief(**new_brief)
    snapshot.validate()
    canonical_brief = snapshot.to_json()
    plans = []
    for build, declaration in ((build_grid_plan, new_params['optimization']), (build_oat_plan, new_params['oat'])):
        plan, variants = build(yaml_bytes, declaration['parameters'], declaration['max_points'], load_strategy=parse_strategy_dict)
        if list(variants) != ['p0000', 'p0001', 'p0002'] or [yaml.safe_load(variants[p])['take_profit']['value'] for p in variants] != [.55, .54, .56]:
            raise ValueError('unexpected plan geometry')
        plans.append((plan, variants))
    hashes = {'yaml_sha256': digest, 'params_sha256': compute_params_sha256(json.dumps(new_params)),
              'config_id': _config_id(digest, canonical_brief),
              'grid_sha256': plans[0][0]['plan_sha256'], 'oat_sha256': plans[1][0]['plan_sha256']}
    return {'params': new_params, 'brief': new_brief, 'variants': plans[0][1], 'hashes': hashes}


def write_proposal(out, result):
    """Create new files exclusively, refusing pre-existing or redirected paths."""
    out = Path(out).absolute()
    for path in (out, *out.parents):
        if path.is_symlink():
            raise ValueError('redirected output path')
    files = {out / 'params.json': (json.dumps(result['params'], indent=2, sort_keys=True) + '\n').encode(),
             out / 'brief.json': (json.dumps(result['brief'], indent=2, sort_keys=True) + '\n').encode()}
    for point in ('p0001', 'p0002'):
        files[out / point / (NAME + '.yaml')] = result['variants'][point]
    for path in files:
        if path.exists() or path.is_symlink() or path.parent.is_symlink():
            raise FileExistsError(str(path))
    for path, body in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as stream:
            stream.write(body)


def main():
    old = ROOT / 'results/b12-engineering/proposal'
    base = ROOT / 'results/b12-engineering/r4/balanced'
    inputs = base / 'inputs'
    result = construct(json.loads((old / 'params.json').read_bytes()),
                       json.loads((old / 'brief.json').read_bytes()),
                       json.loads((inputs / 'input_manifest.json').read_bytes()),
                       (inputs / (NAME + '.yaml')).read_bytes())
    write_proposal(base / 'proposal', result)
    print(json.dumps(result['hashes'], sort_keys=True))


if __name__ == '__main__':
    main()
