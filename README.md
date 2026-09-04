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
- [Source Monitoring](./docs/source_monitoring.md): live evidence archive, change detection, analyst decisions, and events.
- [Signal Taxonomy](./event_taxonomy.md): event categories, directionality, severity, and examples.
- [Source Architecture](./source_architecture.md): authoritative source hierarchy and collection cadence.
- [Scoring Model](./scoring_model.md): transparent v1 scoring dimensions.
- [Seed Projects CSV](./data/projects_seed.csv): initial 30-project universe.
- [Day-One Snapshot](./snapshots/2026-08-31/projects_seed_snapshot.csv): immutable baseline snapshot.
- [Issue #1 Draft](./issues/critical_minerals_radar_issue_001.md): generated editorial output from the seed universe.

## Django Foundation

The repository now includes a Django service that projects the preserved file contracts into queryable relational
models. The CSV/JSON archive remains the evidence layer; Django imports it transactionally and refuses conflicting
replays of fetches, candidate events, decisions, accepted events, or snapshots.

For a zero-setup local environment, use SQLite:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python manage.py bootstrap_dev
python manage.py runserver 8002
```

The operational landing page is available at `http://127.0.0.1:8002/`, the admin at `/admin/`, liveness at `/healthz/`,
and database readiness at `/readyz/`. Create an admin account with `python manage.py createsuperuser` when needed.

Authenticated analysts use `/review/` to work the pending source-change queue. The candidate view verifies both archived
responses, renders the semantic diff, and permits one immutable accept or reject decision. Acceptance atomically creates
the material event, updates project stage and scores, and captures a checksum-bound full-universe snapshot batch;
rejection preserves the candidate and rationale without changing project state. Superusers have access automatically;
staff users can be granted the `events | candidate decision | Can review candidate events` permission in admin.

For PostgreSQL-backed local development:

```bash
cp .env.example .env
docker compose up --build
```

Docker uses ports `8002` for Django and `5434` for PostgreSQL by default to avoid the local ports used by the Insider
and Coastal Capital templates. See [Django Infrastructure](./docs/django_infrastructure.md) for the model boundaries,
bootstrap contract, analyst workflow, configuration, and operating commands.

## Normalize And Verify

The source seed remains unchanged in `data/projects_seed.csv`. Reproducible canonical tables live in
`data/normalized/`, and the day-one snapshot contains both the original source bytes and its normalized projection.

```bash
python3 -m critical_minerals_radar normalize --snapshot-date 2026-08-31
python3 -m critical_minerals_radar check --as-of 2026-08-31 --snapshot-dir snapshots/2026-08-31
python3 -m critical_minerals_radar monitor-sources
python3 -m critical_minerals_radar audit-monitoring
python3 -m pytest -q
python3 manage.py bootstrap_data --dry-run
python3 manage.py doctor
```

## Product Boundary

The useful question is not "what projects exist?" It is:

1. What materially changed?
2. Did that change increase or decrease probability of commercial production?
3. Which bottleneck did it affect: permitting, financing, offtake, processing, infrastructure, litigation, policy, or execution?
4. Why does it matter for buyers, investors, policymakers, industrial operators, or competitors?

## Near-Term Build Order

1. Operate the five-project monitoring pilot and review the first real semantic change.
2. Extend authoritative monitors across the remaining high-priority projects.
3. Generate weekly issue drafts from accepted project events and snapshot deltas.
4. Add publication review, corrections, and delivery controls.
