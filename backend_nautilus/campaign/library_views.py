"""Read-only projections of the immutable strategy library.

The caller owns a read-only store snapshot spanning each call.
"""
from __future__ import annotations

import re

from backend_nautilus.campaign import library
from backend_nautilus.campaign.errors import CampaignError, ReportIntegrityError


_HASH = re.compile(r'^[0-9a-f]{64}$')


def _identifier(value, pattern=None):
    # Preserve strings accepted by the existing library/brief contracts.
    # This is typed projection, not a new identifier or timeframe grammar.
    if not isinstance(value, str) or (pattern is not None and not pattern.fullmatch(value)):
        raise ValueError('invalid library metadata')
    return value


def _version(store, strategy_id, version_id):
    _identifier(strategy_id)
    _identifier(version_id, _HASH)
    row = store.get_strategy_version(version_id)
    if row is None:
        return None
    if row['strategy_id'] != strategy_id or row['version_id'] != version_id:
        raise ValueError('strategy version identity mismatch')
    library.validate_strategy_version(strategy_id, row['yaml_bytes'], version_id)
    return row['yaml_bytes']


def list_library(store):
    """List identities, validated configuration metadata and evaluation links."""
    try:
        configs = library.list_strategy_configs(store)
        by_config = {}
        # Walk links themselves: enumerating only through existing configs hides
        # orphan associations before the existing validator can reject them.
        for link in library.list_strategy_links(store):
            by_config.setdefault(link['config_id'], []).append(link)
        by_version = {}
        for config in configs:
            config_id = _identifier(config['config_id'], _HASH)
            version_id = _identifier(config['version_id'], _HASH)
            brief = config['brief']
            links = []
            for link in by_config.get(config_id, []):
                if link['config_id'] != config_id or link['status'] not in (
                    'REQUESTED_UNVERIFIED', 'YAML_HASH_MATCH'
                ):
                    raise ValueError('invalid library link')
                links.append({'campaign_id': _identifier(link['campaign_id']),
                              'candidate_id': _identifier(link['candidate_id']),
                              'status': link['status']})
            by_version.setdefault(version_id, []).append({
                'config_id': config_id, 'symbol': _identifier(brief['symbol']),
                'primary_timeframe': _identifier(brief['timeframe']),
                'entry_cadence': '5m', 'links': links,
            })
        result = []
        seen = set()
        for identity in store.list_strategies():
            _identifier(identity)
            versions = []
            for row in store.list_strategy_versions(identity):
                version_id = _identifier(row['version_id'], _HASH)
                if row['strategy_id'] != identity or version_id in seen:
                    raise ValueError('invalid version enumeration')
                if _version(store, identity, version_id) is None:
                    raise ValueError('missing enumerated version')
                seen.add(version_id)
                versions.append({'yaml_sha256': version_id,
                                 'configurations': by_version.pop(version_id, [])})
            if not versions:
                raise ValueError('empty strategy root')
            result.append({'strategy_id': identity, 'versions': versions})
        if by_version:
            raise ValueError('orphan configuration')
        return result
    except (ValueError, TypeError, KeyError, CampaignError) as exc:
        raise ReportIntegrityError('invalid library integrity') from exc


def read_library_yaml(store, *, strategy_id, yaml_sha256):
    """Return immutable bytes for the requested identity, never a filesystem path."""
    try:
        # A wrong identity for an existing hash is a missing requested version.
        _identifier(strategy_id)
        _identifier(yaml_sha256, _HASH)
        row = store.get_strategy_version(yaml_sha256)
        if row is None or row['strategy_id'] != strategy_id:
            raise LookupError('strategy version not found')
        data = _version(store, strategy_id, yaml_sha256)
        if data is None:
            raise ValueError('version disappeared')
        return data
    except KeyError as exc:
        raise ReportIntegrityError('invalid library integrity') from exc
    except LookupError:
        raise
    except (ValueError, TypeError, CampaignError) as exc:
        raise ReportIntegrityError('invalid library integrity') from exc
