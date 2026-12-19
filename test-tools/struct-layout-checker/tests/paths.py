"""Shared locations for test data and build fixtures."""

from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TOOL_DIR = FIXTURES.parents[1]
ROOT = TOOL_DIR.parents[1]
