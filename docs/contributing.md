# Contributing

EvidenceGuard is maintained as an evidence-review tool. Changes should keep analysts in charge of conclusions and keep retrieval behavior identical for the HTTP API and MCP.

The implementation lives at [DIVYANK-BHARDWAJ/EvidenceGuard](https://github.com/DIVYANK-BHARDWAJ/EvidenceGuard). This repository is the written specification and guide set.

## Before you change code

1. Read [Architecture](architecture.md) so a search change goes into `core/search.py` and an indexing change goes into `workers/`.
2. Read the matching section of [EvidenceGuard_PRD.md](../EvidenceGuard_PRD.md) or [EvidenceGuard_Technical_Documentation.md](../EvidenceGuard_Technical_Documentation.md).
3. Add or adjust a test in the existing `tests/` module. See [Testing](testing.md).
4. Update the guide under `docs/` that describes the behavior you changed.

## Pull requests

- Describe the operator-visible effect and why it is needed.
- Note whether the change is v0.4 behavior, a v0.5 hardening item, or later roadmap.
- Keep new dependencies compatible with `transformers>=4.35.0,<5.0.0`.
- Do not commit secrets, real footage, or citizen records. Tests use fixtures and mocks.
- Run `pytest tests/ -v` before requesting review.

## Product boundaries

Do not add:

- facial recognition or identity matching
- a guilt, criminality, or recidivism score
- an automated enforcement action
- a second search implementation inside the MCP server or the UI

Planned KSP features (incidents, graphs, modus-operandi analysis, anomaly alerts) should link to video IDs and timestamps and should show the records and signals behind any alert. Track that work against [Roadmap](roadmap.md) rather than describing it as already shipped.

## Documentation

Write guides in the same tone as `docs/`: direct description of what the system does, with planned work labeled by release. Prefer updating an existing page over adding a new one that repeats it.

Security issues should be reported privately to the implementation maintainers. See [Security](security.md).
