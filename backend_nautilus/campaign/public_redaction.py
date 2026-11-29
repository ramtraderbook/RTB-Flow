"""Final, fail-closed redaction of reserved OOS dates in public payloads."""
import math
import re


def redact_reserved(payload, oos_from, oos_to):
    dates = (oos_from, oos_to)
    if any(not isinstance(v, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', v) for v in dates):
        raise ValueError('invalid reserved window')
    tokens = tuple(token for date in dates for token in (date, date.replace('-', '')))

    def walk(value):
        if isinstance(value, str):
            for token in tokens:
                value = value.replace(token, '[reservado]')
            return value
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                new_key = walk(key)
                if new_key in result:
                    raise ValueError('redaction key collision')
                result[new_key] = walk(item)
            return result
        if isinstance(value, (list, tuple)):
            return [walk(item) for item in value]
        if type(value) is float and not math.isfinite(value):
            return None
        if value is None or type(value) in (bool, int, float):
            return value
        raise ValueError("unsupported public value")

    return walk(payload)
