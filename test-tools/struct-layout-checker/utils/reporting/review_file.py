"""Read strict JSON evidence without silently dropping duplicate entries."""

import json
from pathlib import Path


def _unique_keys(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate key in review JSON")
    return value


def _invalid_constant(value):
    raise ValueError(f"invalid JSON constant {value}")


def read_review_file(path):
    return json.loads(
        Path(path).read_text(), object_pairs_hook=_unique_keys, parse_constant=_invalid_constant
    )
