"""Deterministic full-factorial optimization plans, independent of the engine."""
import copy
import itertools

import yaml

from backend_nautilus.analysis.sensitivity_oat import OATError, _hash, _json, build_oat_plan


def build_grid_plan(yaml_bytes, parameters, max_points=100, *, load_strategy):
    """Build baseline first, followed by the declared-axis Cartesian order.

    Refuse any loaded duplicate, including duplicate non-baseline combinations.
    """
    if not isinstance(parameters, dict) or type(max_points) is not int or max_points < 1:
        raise OATError('invalid parameters or max_points')
    size = 1
    for spec in parameters.values():
        if not isinstance(spec, dict):
            raise OATError('invalid parameter specification')
        count = spec.get('n_steps', 2)
        if type(count) is not int or count < 1:
            raise OATError('invalid parameter value, step or n_steps')
        size *= 2 * count + 1
        if size > max_points:
            raise OATError('plan exceeds max_points')
    # OAT owns path resolution, exact decimal arithmetic, bounds and loader checks.
    oat, _ = build_oat_plan(yaml_bytes, parameters, 1 + sum(2 * s.get('n_steps', 2) for s in parameters.values()), load_strategy=load_strategy)
    source = yaml.safe_load(yaml_bytes)
    axes = []
    for name in parameters:
        variants = [p for p in oat['points'][1:] if p['parameter'] == name]
        variants.append({'offset': 0, 'value': None})
        axes.append(sorted(variants, key=lambda p: p['offset']))
    points = [{'point_id': 'p0000', 'offsets': [0] * len(axes), 'yaml_sha256': _hash(yaml_bytes)}]
    files = {'p0000': yaml_bytes}
    loaded = [load_strategy(copy.deepcopy(source))]
    for combination in itertools.product(*axes):
        offsets = [p['offset'] for p in combination]
        if not any(offsets):
            continue
        modified = copy.deepcopy(source)
        for name, point in zip(parameters, combination):
            if point['offset'] == 0:
                continue
            node = modified
            segments = name.split('.')
            for segment in segments[:-1]:
                node = node[int(segment) if isinstance(node, list) else segment]
            key = int(segments[-1]) if isinstance(node, list) else segments[-1]
            node[key] = point['value']
        data = yaml.safe_dump(modified, sort_keys=False, allow_unicode=True).encode('utf-8')
        result = load_strategy(yaml.safe_load(data))
        if any(result == previous for previous in loaded):
            raise OATError('grid points identical after loading')
        loaded.append(result)
        point_id = f'p{len(points):04d}'
        points.append({'point_id': point_id, 'offsets': offsets, 'yaml_sha256': _hash(data)})
        files[point_id] = data
    plan = {'version': 'grid-v1', 'baseline_sha256': _hash(yaml_bytes), 'parameters': parameters, 'points': points}
    plan['plan_sha256'] = _hash(_json(plan))
    return plan, files
