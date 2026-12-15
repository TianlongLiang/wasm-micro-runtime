"""Profile errors must be rejected before compiler replay."""
import json

import pytest

from profile_io import load_profile


def test_duplicate_key(tmp_path):
    path = tmp_path / "profile.json"
    path.write_text('{"version": 1, "version": 1}')
    with pytest.raises(ValueError, match="duplicate JSON key"):
        load_profile(path)


@pytest.mark.parametrize("entry", [
    {"version": 99},
    {"providers": []},
    {"expected": []},
    {"features": {"reference_types": "no"}},
    {"features": {"reference_typo": True}},
    {"external": [{"module": "env", "field": "a", "provider": "x", "reason": " ", "param": 2}]},
    {"narrow": [{"module": "env", "field": "a", "param": 0, "size": 8, "reason": "test"}]},
    {"declarations": [{"module": "env", "field": "a", "function": "a", "source": "other.c"}]},
    {"contracts": [{"module": "env", "field": "a", "param": 0, "kind": "scalar", "typo": True}]},
])
def test_invalid_profile(entry, tmp_path):
    profile = {"version": 1, "id": "test", "roots": ["init"], "expected": ["env.a"],
               "native": {"database": "db.json", "target": "x86_64", "sources": ["host.c"]}}
    path = tmp_path / "profile.json"
    path.write_text(json.dumps({**profile, **entry}))
    with pytest.raises(ValueError):
        load_profile(path)
