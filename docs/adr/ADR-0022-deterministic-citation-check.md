# ADR-0022: Check cited quantities deterministically

- Date: 2026-12-24
- Author: Claude
- Version: 1.0
- Audience: Glassgraph maintainers and wiki owners

## Decision

We trace quantities in wiki claims to the cited text with deterministic parsing. We report the result as value occurrence, never as claim support.

## Context

ADR-0019 states that an exact quote does not establish entailment.
Until now, no command compared a claim with its cited text.
Cloud inference is outside the assist boundary of ADR-0012, and its cost grows with every recompile.
In technical wikis, many checkable claims contain a number with a unit.

## Options

| Option | Pros | Cons | Cost / effort |
|---|---|---|---|
| Deterministic quantity tracing | Free to rerun, reproducible, auditable | Covers only claims with quantities and proves only occurrence | One module without new dependencies |
| Local entailment model | Can judge claims without numbers | Needs calibration, a runtime, and an admission gate | Blocked on the ADR-0020 gate |
| Cloud model as judge | No local runtime | Recurring cost and private text leaves the machine | Conflicts with ADR-0012 |

## Decision and rationale

`glassgraph check-citations` normalizes each quantity to a base unit and searches the raw clipping, then the curated source page.
A value found only in the source page has its own status, because the page is itself a compiled text.
Missing values and unresolved citations fail the command. Uncited quantities are reported but do not fail it.
A missing value can be a wrong citation, a derived value, a value in an image, or an unrecognized notation. A person decides.

A local entailment model can be added later as an advisory second stage.
It would need its own ADR-0020 admission gate and must not change these statuses.

## Consequences

- The check can run after every edit at no inference cost.
- Claims without a quantity remain unchecked, and the command cannot certify a page as supported.
- New unit spellings need explicit parser entries and tests.
