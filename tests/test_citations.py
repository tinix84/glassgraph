"""Check deterministic citation tracing on synthetic pages."""
import json
from pathlib import Path

import pytest

from glassgraph.cli import main
from glassgraph.config import ConfigError, load_config
from glassgraph.core import citations


def write(root, path, text):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def entity(body, sources=("拆解.md",)):
    return "---\n" + json.dumps({"type": "product", "sources": list(sources)}) + "\n---\n" + body


@pytest.fixture
def vault(tmp_path):
    write(tmp_path, "raw/拆解.md", "---\ntitle: t\n---\n峰值功率235千瓦，峰值扭矩360牛米\n\n转速1.6万转\n")
    write(tmp_path, "wiki/sources/拆解.md", "---\ntype: source\n---\n- Peak 235 kW\n- Weight 114 kg\n")
    return tmp_path


def statuses(root, body, **kwargs):
    write(root, "wiki/products/P.md", entity(body, **kwargs))
    return [(f.quantity, f.status) for f in citations.check(load_config(root))]


def values(text):
    return [(format(q.value, "f"), q.dimension) for q in citations.quantities(text)]


@pytest.mark.parametrize("text,expected", [
    ("97–98% and 130+ W/in³", [("97", "%"), ("98", "%"), ("130", "W/in3")]),
    ("8× 650V + 32× 100V", [("650", "V"), ("100", "V")]),
    ("591.3 × 612.2 × 360 mm", [("0.5913", "m"), ("0.6122", "m"), ("0.36", "m")]),
    ("48V-12V", [("48", "V"), ("12", "V")]),
    ("16,000 rpm", [("16000", "rpm")]),
    ("1.6万转", [("16000", "rpm")]),
    ("235千瓦", [("235000", "W")]),
    ("3000W equals 3 kW", [("3000", "W"), ("3000", "W")]),
    ("1200V/400A", [("1200", "V"), ("400", "A")]),
    ("100V/ns", [("100000000000", "V/s")]),
    ("380 kilowatts at 48 volts, 3AC380V", [("380000", "W"), ("48", "V"), ("380", "V")]),
    ("235纳法 25 mR 23.7NM", [("0.000000235", "F"), ("0.025", "ohm"), ("23.7", "Nm")]),
    ("R4850S1, 17 cm³, 10³ W, 10 V/K, 40 devices", []),
    ("[doc](https://example.com/650V) ![[650V.png]]", []),
])
def test_quantities(text, expected):
    assert values(text) == expected


def test_value_traces_across_languages_and_unit_scales(vault):
    write(vault, "wiki/products/P.md", entity("| Power | 235,000 W, 360 N·m, 16,000 rpm | [[拆解.md]] |\n"))
    findings = citations.check(load_config(vault))
    assert [(f.status, f.evidence_path, f.evidence_line, f.match) for f in findings] == [
        ("raw", "raw/拆解.md", 4, "value"), ("raw", "raw/拆解.md", 4, "value"), ("raw", "raw/拆解.md", 6, "value")]


def test_source_page_only_and_missing_are_separate(vault):
    assert statuses(vault, "- [[拆解]] weighs 114 kg at 99 kW\n") == [
        ("114 kg", "source_page_only"), ("99 kW", "missing")]


def test_uncited_quantities_use_listed_sources(vault):
    assert statuses(vault, "Peak 235 kW and 99 kW.\n") == [
        ("235 kW", "uncited_found"), ("99 kW", "uncited_missing")]


def test_entity_links_are_not_citations_and_titles_are_not_claims(vault):
    assert statuses(vault, "[[SiC-MOSFET]] at 235 kW, see [[拆解|report 99 kW]]\n") == [
        ("235 kW", "raw"), ("99 kW", "missing")]
    write(vault, "wiki/sources/9kW-psu.md", "---\ntype: source\n---\nText\n")
    assert statuses(vault, "- [[9kW-psu]] describes a supply\n") == []


def test_quote_style_does_not_break_a_citation(vault):
    write(vault, "wiki/sources/A “b”.md", "---\ntype: source\n---\n5 kW\n")
    assert statuses(vault, '- [[A "b"]] 5 kW\n') == [("5 kW", "source_page_only")]


def test_absent_cited_source_is_unresolved(vault):
    assert statuses(vault, "- [[Gone]] 5 kW\n", sources=("Gone.md",)) == [("5 kW", "unresolved")]


def test_absent_raw_file_does_not_hide_a_source_page_match(vault):
    write(vault, "wiki/sources/NoRaw.md", "---\ntype: source\n---\n5 kW\n")
    assert statuses(vault, "- [[NoRaw]] 5 kW, 6 kW\n") == [
        ("5 kW", "source_page_only"), ("6 kW", "unresolved")]


def test_nested_items_inherit_citations_until_the_next_parent(vault):
    body = "- [[拆解]]\n  - 235 kW\n- 235 kW\n"
    assert statuses(vault, body) == [("235 kW", "raw"), ("235 kW", "uncited_found")]


def test_open_questions_and_fences_are_skipped(vault):
    body = "```\n1 kW\n```\n## Open questions\n2 kW\n### Detail\n3 kW\n## Specs\n[[拆解]] 235 kW\n"
    assert statuses(vault, body) == [("235 kW", "raw")]


def test_number_without_unit_is_a_labelled_weaker_match(vault):
    write(vault, "raw/拆解.md", "| Power (kW) |\n| 87 |\n")
    write(vault, "wiki/products/P.md", entity("[[拆解]] 87 kW\n"))
    assert [(f.status, f.match) for f in citations.check(load_config(vault))] == [("raw", "number")]
    write(vault, "raw/拆解.md", "87 V, model TO-87, 87个\n")
    assert [f.status for f in citations.check(load_config(vault))] == ["missing"]


def test_sources_mode_checks_pages_against_raw_only(vault):
    findings = citations.check(load_config(vault), sources=True)
    assert [(f.quantity, f.status) for f in findings] == [("235 kW", "raw"), ("114 kg", "missing")]


def test_cli_is_read_only_and_reports_exit_codes(vault, capsys):
    write(vault, "wiki/products/P.md", entity("[[拆解]] 235 kW\n"))
    before = {path: path.read_bytes() for path in vault.rglob("*") if path.is_file()}
    assert main(["--root", str(vault), "check-citations"]) == 0
    assert "does not prove support" in capsys.readouterr().out
    assert main(["--root", str(vault), "check-citations", "--sources"]) == 1
    capsys.readouterr()
    assert main(["--root", str(vault), "check-citations", "--json", "wiki/products/P.md"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["counts"]["raw"] == 1 and data["findings"][0]["evidence_line"] == 4
    assert main(["--root", str(vault), "check-citations", "raw/拆解.md"]) == 2
    assert {path: path.read_bytes() for path in vault.rglob("*") if path.is_file()} == before


def test_invalid_frontmatter_names_the_page(vault):
    write(vault, "wiki/products/P.md", "---\na: [\n---\n")
    with pytest.raises(ConfigError, match="wiki/products/P.md"):
        citations.check(load_config(vault))
