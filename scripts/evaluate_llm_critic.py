"""Benchmark the optional LLM critic against the deterministic critic (plan M6.3).

Offline:  python scripts/evaluate_llm_critic.py --offline --output <dir>
Paid:     python scripts/evaluate_llm_critic.py --provider openai --model gpt-6.1-terra \
              --max-usd 1 --output <dir>

The paid mode loads the provider configuration the program already uses; it never
prints credentials. Only the openai provider is accepted: it calls the API with raw httpx
(no SDK retries) and retry_llm makes at most 3 attempts, so each call is reserved as 3
worst-case attempts and the run stops before any call that could take that upper bound
above --max-usd (hard limit 1). Models with zero or unknown catalog prices are refused.
Writes critic_benchmark.json and critic_benchmark.md (never over existing files);
refuses repository code/data dirs.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HARD_CAP_USD = 1.0
_PROTECTED = ('data', 'backend', 'backend_nautilus', 'frontend', 'scripts')


def _normalize(path: Path) -> Path:
    text = str(path)
    # Windows extended-length / device prefixes name the same file system location.
    for prefix in ('\\\\?\\UNC\\', '\\\\?\\', '\\\\.\\'):
        if text.startswith(prefix):
            text = ('\\\\' if prefix.endswith('UNC\\') else '') + text[len(prefix):]
    return Path(text).resolve()


def _protected(path: Path) -> bool:
    resolved = _normalize(path)
    roots = [(ROOT / name).resolve() for name in _PROTECTED]
    for candidate in (resolved, *resolved.parents):
        for root in roots:
            if candidate == root:
                return True
            try:  # same directory through another alias (UNC, junction, 8.3 name)
                if candidate.exists() and root.exists() and os.path.samefile(candidate, root):
                    return True
            except OSError:
                continue
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--offline', action='store_true', help='deterministic critic only, no provider calls')
    parser.add_argument('--provider')
    parser.add_argument('--model')
    parser.add_argument('--max-usd', type=float, default=HARD_CAP_USD)
    # Generous: reasoning models count reasoning tokens inside max_output_tokens.
    parser.add_argument('--max-tokens', type=int, default=1500)
    parser.add_argument('--output', required=True)
    args = parser.parse_args(argv)
    output = Path(args.output)
    if _protected(output):
        print('[ERROR] --output must not be inside the repository code or data directories', file=sys.stderr)
        return 2
    paths = [output / 'critic_benchmark.json', output / 'critic_benchmark.md']
    if any(_protected(path) or path.exists() or path.is_symlink() for path in paths):
        print('[ERROR] report path is protected or already exists', file=sys.stderr)
        return 2
    if not args.offline and (not args.provider or not args.model):
        print('[ERROR] paid mode requires --provider and --model (or use --offline)', file=sys.stderr)
        return 2
    if not args.offline and not 0 < args.max_usd <= HARD_CAP_USD:
        print(f'[ERROR] --max-usd must be within (0, {HARD_CAP_USD}]', file=sys.stderr)
        return 2

    if not args.offline and args.provider != 'openai':
        print('[ERROR] paid mode supports only --provider openai (retry count verified for it)', file=sys.stderr)
        return 2
    if not args.offline and args.max_tokens < 64:
        print('[ERROR] --max-tokens must be >= 64', file=sys.stderr)
        return 2
    endpoint = None
    if not args.offline:
        from backend.config import settings
        endpoint = (getattr(settings, 'openai_base_url', '') or '').rstrip('/')
        # The worst-case bound was audited for the direct OpenAI API only.
        if endpoint and not endpoint.startswith('https://api.openai.com'):
            print('[ERROR] paid mode requires the default OpenAI endpoint (custom base URL configured)', file=sys.stderr)
            return 2

    from backend.generator.evals.critic_benchmark import (
        labels_sha256, load_labels, render_markdown, run_benchmark,
    )
    critic = pricing = None
    if not args.offline:
        from backend.generator.llm_designer.llm_critic import LLMCritic
        from backend.llm.catalog import get_provider_info
        from backend.llm.factory import get_provider
        info = get_provider_info(args.provider).models.get(args.model)
        pricing = {'input_price_per_1m': getattr(info, 'input_price_per_1m', 0),
                   'output_price_per_1m': getattr(info, 'output_price_per_1m', 0)}
        if not all(isinstance(p, (int, float)) and p > 0 for p in pricing.values()):
            print('[ERROR] model has zero or unknown catalog price: the cap cannot be enforced', file=sys.stderr)
            return 2
        critic = LLMCritic(get_provider(args.provider, args.model), model=args.model, max_tokens=args.max_tokens)
    # The output directory must be writable before any money is spent.
    try:
        output.mkdir(parents=True, exist_ok=True)
        probe = output / '.write_probe'
        with probe.open('x', encoding='utf-8') as handle:
            handle.write('ok')
        probe.unlink()
    except OSError as exc:
        print(f'[ERROR] output directory is not writable: {type(exc).__name__}', file=sys.stderr)
        return 2
    report = asyncio.run(run_benchmark(load_labels(), critic, pricing, 0 if args.offline else args.max_usd))
    report['labels_sha256'] = labels_sha256()
    if not args.offline:
        report['provider'], report['model'] = args.provider, args.model
        report['endpoint'] = endpoint or 'default'
    output.mkdir(parents=True, exist_ok=True)
    try:
        with paths[0].open('x', encoding='utf-8') as f:
            f.write(json.dumps(report, ensure_ascii=False, indent=2))
        with paths[1].open('x', encoding='utf-8') as f:
            f.write(render_markdown(report))
    except OSError as exc:
        # Never lose a paid result: emit it on stdout before failing.
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print(f'[ERROR] could not write the report files: {type(exc).__name__}', file=sys.stderr)
        return 2
    print(render_markdown(report))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
