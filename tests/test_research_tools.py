"""Offline contracts for Phase 4C research providers and DeepAgents skills."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastmcp.exceptions import ToolError

from axiom.literature import _parse_arxiv, check_scite


def test_arxiv_records_are_bounded_and_identified():
    feed = b'''<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
    <entry><id>http://arxiv.org/abs/2501.12345v2</id><title> A test paper </title>
    <summary>A concise abstract.</summary><author><name>Author One</name></author>
    <published>2025-01-20T00:00:00Z</published><updated>2025-01-21T00:00:00Z</updated></entry>
    </feed>'''
    result = _parse_arxiv(feed, "test", 5)
    assert result["provider"] == "arxiv"
    assert result["results"] == [
        {
            "arxiv_id": "2501.12345v2",
            "title": "A test paper",
            "url": "https://arxiv.org/abs/2501.12345v2",
            "abstract": "A concise abstract.",
            "authors": ["Author One"],
            "submitted_at": "2025-01-20T00:00:00Z",
            "updated_at": "2025-01-21T00:00:00Z",
            "doi": None,
            "journal_reference": "",
            "kind": "preprint_record",
        }
    ]


def test_arxiv_rejects_entity_declarations():
    with pytest.raises(ToolError, match="invalid Atom"):
        _parse_arxiv(b'<!DOCTYPE feed [<!ENTITY x "x">]><feed/>', "test", 5)


async def test_scite_requires_a_doi_without_contacting_network():
    with pytest.raises(ToolError, match="one DOI"):
        await check_scite("not a DOI")


def test_research_skills_are_present_and_use_the_six_tool_inventory():
    root = Path(__file__).parents[1] / "skills"
    evidence = (root / "evidence-research" / "SKILL.md").read_text(encoding="utf-8")
    finance = (root / "financial-research" / "SKILL.md").read_text(encoding="utf-8")
    assert "web_search_tool" in evidence and "web_scraper_tool" in evidence
    assert "edgar_annual" in finance and "web_scraper_tool" in finance
