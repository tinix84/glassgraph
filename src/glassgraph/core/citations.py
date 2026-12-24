"""Deterministic check that quantities in wiki claims occur in the cited text.

A quantity is a number with a recognized unit. Each one is traced to the raw
clipping, or only to the curated source page, or to neither. A match proves
that the value occurs in the cited text. It does not prove that the text
supports the claim. Pure measurement: no model, no network, no writes.
"""
from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path, PurePosixPath

from glassgraph.config import ConfigError, VaultConfig
from glassgraph.core import frontmatter
from glassgraph.core.source_metadata import string_entries, strip_wikilink

STATUSES = {
    "raw": "cited, value found in the raw clipping",
    "source_page_only": "cited, value found only in the curated source page",
    "missing": "cited, value not found in the cited text",
    "unresolved": "cited source page or raw clipping not available",
    "uncited_found": "no citation, value found in a source listed by the page",
    "uncited_missing": "no citation, value not found in the listed sources",
}
FAILING = ("missing", "unresolved")

# Unit spelling -> (dimension, power of ten to the base unit).
_UNITS: dict[str, tuple[str, int]] = {}


def _units(dimension: str, spellings: dict[int, str]) -> None:
    for exponent, names in spellings.items():
        for name in names.split():
            _UNITS[name] = (dimension, exponent)


_units("V", {0: "V Vdc VDC Vac VAC Vrms 伏 伏特", -3: "mV", 3: "kV KV 千伏"})
_units("A", {0: "A Arms Adc 安 安培", -3: "mA", -6: "μA uA", 3: "kA"})
_units("W", {0: "W 瓦", -3: "mW", 3: "kW KW kw 千瓦", 6: "MW 兆瓦", 9: "GW"})
_units("VA", {0: "VA", 3: "kVA KVA", 6: "MVA"})
_units("Wh", {0: "Wh", 3: "kWh KWh 度电", 6: "MWh", 9: "GWh"})
_units("Hz", {0: "Hz 赫兹", 3: "kHz KHz 千赫", 6: "MHz 兆赫", 9: "GHz"})
_units("ohm", {0: "Ω ohm", -3: "mΩ mohm 毫欧", -6: "μΩ uΩ", 3: "kΩ", 6: "MΩ"})
_units("F", {0: "F", -12: "pF", -9: "nF", -6: "μF uF", -3: "mF"})
_units("H", {-9: "nH", -6: "μH uH", -3: "mH"})
_units("C", {-9: "nC", -6: "μC uC"})
_units("J", {-6: "μJ uJ", -3: "mJ", 3: "kJ"})
_units("%", {0: "%"})
_units("degC", {0: "°C 摄氏度"})
_units("Nm", {0: "N·m Nm N.m N-m N⋅m N•m 牛米 牛·米"})
_units("rpm", {0: "rpm RPM r/min 转/分 转/分钟 转"})
_units("kg", {0: "kg Kg KG 千克 公斤", -3: "g 克"})
_units("m", {-9: "nm", -6: "μm um", -3: "mm 毫米", -2: "cm 厘米", 0: "m 米", 3: "km 公里"})
_units("s", {-9: "ns", -6: "μs us", -3: "ms"})
_units("W/in3", {0: "W/in3 W/in^3 W/inch3", 3: "kW/in3"})
_units("W/L", {0: "W/L", 3: "kW/L KW/L kW/l"})
_units("W/kg", {0: "W/kg", 3: "kW/kg KW/kg"})
_units("Wh/kg", {0: "Wh/kg"})
_units("V/s", {9: "V/ns kV/μs kV/us", 6: "V/μs V/us"})
_units("dB", {0: "dB"})

# Spoken units occur in video transcripts.
for _word, _symbol in {
        "volt": "V", "kilovolt": "kV", "millivolt": "mV", "amp": "A", "ampere": "A", "milliamp": "mA",
        "watt": "W", "kilowatt": "kW", "megawatt": "MW", "gigawatt": "GW", "kilowatt-hour": "kWh",
        "kilowatt hour": "kWh", "megawatt hour": "MWh", "hertz": "Hz", "kilohertz": "kHz", "megahertz": "MHz",
        "ohm": "Ω", "milliohm": "mΩ", "nanofarad": "nF", "microfarad": "μF", "nanohenry": "nH",
        "microhenry": "μH", "percent": "%", "millisecond": "ms", "microsecond": "μs", "nanosecond": "ns",
        "nanometer": "nm", "micrometer": "μm", "micron": "μm", "millimeter": "mm", "centimeter": "cm",
        "meter": "m", "kilometer": "km", "kilogram": "kg", "gram": "g"}.items():
    for _name in (_word, _word + "s"):
        _UNITS[_name] = _UNITS[_name.capitalize()] = _UNITS[_symbol]
for _name, _symbol in {
        "khz": "kHz", "mR": "mΩ", "NM": "N·m", "W/cubic inch": "W/in3", "watts per cubic inch": "W/in3",
        "千赫兹": "kHz", "兆赫兹": "MHz", "纳法": "nF", "微法": "μF", "微亨": "μH", "毫亨": "mH",
        "毫秒": "ms", "微秒": "μs", "纳秒": "ns", "毫安": "mA", "毫伏": "mV", "degrees Celsius": "°C"}.items():
    _UNITS[_name] = _UNITS[_symbol]

_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_UNIT = "|".join(re.escape(name) for name in sorted(_UNITS, key=lambda name: (-len(name), name)))
_JOIN = r"\s*%?\s*(?:[-–—~～/×x*]|to|至|到)\s*"
# The lookbehinds reject part numbers: "R4850" always, "TO-247" for bare numbers.
_START = r"(?:(?<![A-Za-z0-9_.,])|(?<=[AD]C))"
_QUANTITY_RE = re.compile(
    rf"{_START}(?P<numbers>{_NUMBER}(?:{_JOIN}{_NUMBER}){{0,3}})"
    rf"\s*\+?\s*(?P<scale>[万k](?=\s*(?:rpm|RPM|r/min|转|公里|瓦|伏)))?\s*-?"
    rf"(?P<unit>{_UNIT})(?![A-Za-z0-9])(?!/[A-Za-zμ])(?!\^)")
# A bare number has no unit, word or Chinese measure word after it.
_BARE_RE = re.compile(rf"{_START}(?<![A-Za-z]-){_NUMBER}(?![\d.,]*\d)(?!\s*[A-Za-zμΩ%°^\u4e00-\u9fff])")
_URL_RE = re.compile(r"!?\[\[[^\]]*\.(?:png|jpe?g|webp|gif|svg)[^\]]*\]\]|\]\([^)\s]*(?:\s+\"[^\"]*\")?\)|https?://[^\s)>\]]+",
                     re.IGNORECASE)
_LINK_RE = re.compile(r"\[\[([^\[\]|#]+)(?:#[^\[\]|]*)?(?:\|([^\[\]]*))?\]\]")
_LIST_RE = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_SKIPPED_SECTIONS = ("open questions", "wiki updates applied")
_SCALES = {"万": Decimal(10000), "k": Decimal(1000), None: Decimal(1)}


@dataclass(frozen=True)
class Quantity:
    """One value in base units, with the text it came from."""
    text: str
    number: Decimal
    dimension: str
    value: Decimal


@dataclass(frozen=True)
class Finding:
    """The trace result for one quantity in one claim."""
    page: str
    line: int
    quantity: str
    status: str
    cited: tuple[str, ...]
    evidence_path: str | None
    evidence_line: int | None
    match: str | None
    claim: str


def _normalize(text: str) -> str:
    """Fold width and unit symbols without turning exponents into digits."""
    text = re.sub(r"(in|inch)\s?³", r"\g<1>3", text)
    text = re.sub(r"\d*[⁰¹²³⁴-⁹]+", "^", text)
    return unicodedata.normalize("NFKC", text).replace("Ω", "Ω").replace("µ", "μ")


def quantities(text: str) -> list[Quantity]:
    """Read numbers with units. A range or a size shares its final unit."""
    text = _normalize(_URL_RE.sub(" ", text))
    found = []
    for match in _QUANTITY_RE.finditer(text):
        dimension, exponent = _UNITS[match["unit"]]
        numbers = match["numbers"]
        # "8 x 650 V" is a count. Only lengths use a size such as "17 x 22 mm".
        if dimension != "m" and re.search(r"[×x*]", numbers):
            numbers = re.split(r"[×x*]", numbers)[-1]
        for number in re.findall(_NUMBER, numbers):
            parsed = Decimal(number.replace(",", ""))
            value = parsed * _SCALES[match["scale"]] * Decimal(10) ** exponent
            shown = f"{number}{match['scale'] or ''} {match['unit']}"
            found.append(Quantity(shown, parsed, dimension, value.normalize()))
    return found


class _Text:
    """Quantities of one evidence file by line, with original line numbers."""

    def __init__(self, path: Path, relative: str, *, body_only: bool):
        self.relative = relative
        text = path.read_text(encoding="utf-8-sig")
        lines = text.splitlines()
        start = _body_start(lines) if body_only else 0
        self.lines: list[tuple[int, set[tuple[str, Decimal]], set[Decimal]]] = []
        for number, line in enumerate(lines[start:], start + 1):
            if not any(character.isdigit() for character in line):
                continue
            exact = {(item.dimension, item.value) for item in quantities(line)}
            cleaned = _normalize(_URL_RE.sub(" ", line))
            # A bare number covers values whose unit is in a table header.
            bare = {Decimal(match.group().replace(",", "")) for match in _BARE_RE.finditer(cleaned)}
            self.lines.append((number, exact, bare))

    def locate(self, wanted: Quantity, claim: list[Quantity]) -> tuple[int, str] | None:
        """Return the best line and whether the unit matched or only the number."""
        best = None
        for number, exact, bare in self.lines:
            if (wanted.dimension, wanted.value) in exact:
                rank = 2
            elif wanted.number in bare:
                rank = 1
            else:
                continue
            shared = sum((item.dimension, item.value) in exact or item.number in bare for item in claim)
            if best is None or (rank, shared) > best[0]:
                best = ((rank, shared), number)
        return (best[1], "value" if best[0][0] == 2 else "number") if best else None


def _body_start(lines: list[str]) -> int:
    if lines and lines[0].rstrip() == "---":
        for number, line in enumerate(lines[1:], 1):
            if line.rstrip() == "---":
                return number + 1
    return 0


def _stem(target: str) -> str:
    name = PurePosixPath(target.strip().replace("\\", "/")).name
    name = re.sub("[“”]", '"', re.sub("[‘’]", "'", name))
    return unicodedata.normalize("NFC", name[:-3] if name.lower().endswith(".md") else name)


class _Vault:
    """Lazy evidence lookup over the configured wiki sources and raw folder."""

    def __init__(self, config: VaultConfig):
        self.config = config
        self.sources = {_stem(page.name): page for page in config.markdown_files(config.wiki / "sources")}
        self.raw: dict[str, Path] = {}
        for page in sorted(config.raw.rglob("*.md")) if config.raw.is_dir() else []:
            if config.allows(page) and page.is_file():
                self.raw.setdefault(_stem(page.name), page)
        self._texts: dict[Path, _Text] = {}

    def text(self, path: Path, *, body_only: bool) -> _Text:
        if path not in self._texts:
            relative = path.relative_to(self.config.root).as_posix()
            self._texts[path] = _Text(path, relative, body_only=body_only)
        return self._texts[path]

    def trace(self, stems: tuple[str, ...], wanted: Quantity, claim: list[Quantity], *,
              raw_only: bool = False) -> tuple[str, _Text | None, int | None, str | None]:
        """Look in every raw clipping first, then in every curated source page."""
        layers = [("raw", self.raw, False)]
        if not raw_only:
            layers.append(("source_page_only", self.sources, True))
        readable = True
        for status, files, body_only in layers:
            for stem in stems:
                if stem not in files:
                    readable = False
                    continue
                text = self.text(files[stem], body_only=body_only)
                located = text.locate(wanted, claim)
                if located:
                    return status, text, *located
        return ("missing" if readable else "unresolved"), None, None, None


def _claims(lines: list[str]) -> Iterator[tuple[int, str, tuple[str, ...]]]:
    """Yield each list item, table row or text line with its link targets.

    A nested list item without links inherits the links of its parent item.
    """
    fence = None
    skipped_level = 0
    parents: list[tuple[int, tuple[str, ...]]] = []
    for number, line in enumerate(lines[_body_start(lines):], _body_start(lines) + 1):
        marker = _FENCE_RE.match(line)
        if marker:
            if fence is None:
                fence = marker[1]
            elif marker[1].startswith(fence):
                fence = None
            continue
        if fence is not None:
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            parents = []
            level = len(heading[1])
            if skipped_level and level > skipped_level:
                continue
            skipped_level = level if heading[2].casefold().startswith(_SKIPPED_SECTIONS) else 0
            continue
        if skipped_level or not line.strip():
            continue
        links = tuple(dict.fromkeys(_stem(match[1]) for match in _LINK_RE.finditer(line)))
        item = _LIST_RE.match(line)
        if item:
            indent = len(item[1].expandtabs(4))
            parents = [parent for parent in parents if parent[0] < indent]
            inherited = parents[-1][1] if parents else ()
            links = links + tuple(link for link in inherited if link not in links)
            parents.append((indent, links))
        yield number, line.strip(), links


def _claim_quantities(claim: str) -> list[Quantity]:
    """Ignore link targets, so a source title cannot supply the claimed value."""
    text = _LINK_RE.sub(lambda match: match[2] or " ", claim)
    return list({(item.dimension, item.value): item for item in quantities(text)}.values())


def _check_page(vault: _Vault, page: Path) -> Iterator[Finding]:
    config = vault.config
    relative = page.relative_to(config.root).as_posix()
    is_source = page.parent == config.wiki / "sources"
    parsed = frontmatter.parse_file(page)
    if parsed.error:
        raise ConfigError(f"Read valid frontmatter in {relative}")
    listed = () if is_source else tuple(dict.fromkeys(
        _stem(strip_wikilink(entry)) for entry in
        string_entries((parsed.metadata or {}).get("sources"), strict=True, field="sources")))
    own = (_stem(page.name),)
    for number, claim, links in _claims(page.read_text(encoding="utf-8-sig").splitlines()):
        found = _claim_quantities(claim)
        # A listed source counts as a citation even when its page is gone.
        cited = own if is_source else tuple(
            link for link in links if link in vault.sources or link in listed)
        for wanted in found:
            stems = cited or listed
            status, text, line, match = vault.trace(stems, wanted, found, raw_only=is_source)
            if not cited:
                status = "uncited_found" if text else "uncited_missing"
            yield Finding(relative, number, wanted.text, status, cited,
                          text.relative if text else None, line, match, claim)


def _pages(config: VaultConfig, selected: list[str], *, sources: bool) -> list[Path]:
    if not config.wiki.is_dir():
        raise ConfigError("Select an existing configured wiki directory")
    folders = [config.wiki / name for name in config.entity_dirs]
    if not selected:
        folders = [config.wiki / "sources"] if sources else folders
        return [page for folder in folders for page in config.markdown_files(folder)]
    pages = []
    for value in selected:
        path = config.root / value
        if (path.suffix.lower() != ".md" or not path.is_file() or not config.allows(path)
                or path.resolve().parent not in {f.resolve() for f in (*folders, config.wiki / "sources")}):
            raise ConfigError("Select Markdown pages in the configured wiki folders")
        pages.append(path.resolve())
    return pages


def check(config: VaultConfig, selected: list[str] | None = None, *, sources: bool = False) -> list[Finding]:
    """Trace each quantity in entity pages, or in source pages against their raw text."""
    pages = _pages(config, selected or [], sources=sources)
    vault = _Vault(config)
    return [finding for page in pages for finding in _check_page(vault, page)]


def exit_code(findings: list[Finding]) -> int:
    return int(any(finding.status in FAILING for finding in findings))


def render_json(findings: list[Finding]) -> str:
    counts = Counter(finding.status for finding in findings)
    return json.dumps({"schema_version": "glassgraph.citation-check.v1",
                       "counts": {status: counts[status] for status in STATUSES},
                       "findings": [asdict(finding) for finding in findings]},
                      indent=2, ensure_ascii=False) + "\n"


def render_report(findings: list[Finding], *, show_all: bool = False) -> str:
    """List quantities that need review, then count every status."""
    lines = []
    page = None
    for finding in findings:
        if not show_all and finding.status in ("raw", "uncited_found"):
            continue
        if finding.page != page:
            page = finding.page
            lines.append(f"{page}")
        where = f" -> {finding.evidence_path}:{finding.evidence_line}" if finding.evidence_path else ""
        lines.append(f"  {finding.line}: {finding.status} | {finding.quantity}{where}")
    counts = Counter(finding.status for finding in findings)
    lines.append(f"Quantities checked: {len(findings)}")
    lines.extend(f"  {counts[status]:6d}  {status}: {meaning}" for status, meaning in STATUSES.items())
    lines.append("A match shows that the value occurs in the text. It does not prove support.")
    return "\n".join(lines) + "\n"
