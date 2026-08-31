# Critical Minerals Radar

As-of date: 2026-08-31

Critical Minerals Radar is a change-detection intelligence product for strategically important North American mineral and processing projects. It is not a generic mine database and not a commodity-news feed. The product tracks a curated universe of projects, records material changes, scores their significance transparently, and explains why those changes matter commercially or strategically.

## V1 Promise

Critical Minerals Radar identifies which strategically important North American critical-mineral projects are becoming materially more or less likely to reach commercial production, and explains why the change matters.

## First Milestone

Generate `Critical Minerals Radar Issue #1` from a repeatable dataset of roughly 25-30 tracked projects.

The starter package contains:

- [Data Model](./schema.md): canonical entities, event tables, snapshots, and issue-generation flow.
- [Normalization Contract](./docs/normalization_contract.md): deterministic grains, validation, and snapshot rules.
- [Signal Taxonomy](./event_taxonomy.md): event categories, directionality, severity, and examples.
- [Source Architecture](./source_architecture.md): authoritative source hierarchy and collection cadence.
- [Scoring Model](./scoring_model.md): transparent v1 scoring dimensions.
- [Seed Projects CSV](./data/projects_seed.csv): initial 30-project universe.
- [Day-One Snapshot](./snapshots/2026-08-31/projects_seed_snapshot.csv): immutable baseline snapshot.
- [Issue #1 Draft](./issues/critical_minerals_radar_issue_001.md): generated editorial output from the seed universe.

## Normalize And Verify

The source seed remains unchanged in `data/projects_seed.csv`. Reproducible canonical tables live in
`data/normalized/`, and the day-one snapshot contains both the original source bytes and its normalized projection.

```bash
python3 -m critical_minerals_radar normalize --snapshot-date 2026-08-31
python3 -m critical_minerals_radar check --as-of 2026-08-31 --snapshot-dir snapshots/2026-08-31
python3 -m unittest discover -s tests -v
```

## Product Boundary

The useful question is not "what projects exist?" It is:

1. What materially changed?
2. Did that change increase or decrease probability of commercial production?
3. Which bottleneck did it affect: permitting, financing, offtake, processing, infrastructure, litigation, policy, or execution?
4. Why does it matter for buyers, investors, policymakers, industrial operators, or competitors?

## Near-Term Build Order

1. Add source monitors for federal permitting dashboards, DOE/LPO/DOD/EXIM funding pages, company newsrooms, technical reports, and securities filings.
2. Convert source updates into scored project events.
3. Generate weekly issue drafts from project deltas.
4. Add analyst review, corrections, and provenance before publishing.

