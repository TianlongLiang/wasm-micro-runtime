"""Shared inputs for the checker tests."""
from utils.extract import extract as read_facts


def extract(tmp_path, text, mode="native", flags=()):
    source = tmp_path / "fixture.c"
    source.write_text(text)
    return read_facts(mode, source, ["-std=c11", *flags])
