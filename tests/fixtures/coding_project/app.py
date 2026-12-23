"""Minimal synthetic Python module for AXIOM Phase 6 sandbox acceptance tests."""

from __future__ import annotations


def add_score(current: int, lines: int, level: int = 1) -> int:
    table = {1: 100, 2: 300, 3: 500, 4: 800}
    if lines not in table:
        raise ValueError("lines must be 1..4")
    return current + table[lines] * max(1, level)
