# Data Model

As-of date: 2026-08-31

## Core Tables

The file-backed v1 implementation of these logical tables is documented in
[`docs/normalization_contract.md`](./docs/normalization_contract.md). Multi-value materials, source links, and watch
triggers are stored as child tables rather than semicolon-delimited values. The original seed CSV remains preserved as
source evidence.

### `projects`

One row per tracked mine, refinery, processing facility, recycling facility, or enabling infrastructure project.

| Field | Type | Notes |
|---|---:|---|
| `project_id` | text | Stable slug, never reused. |
| `project_name` | text | Public project name. |
| `operator` | text | Current lead sponsor or operator. |
| `asset_type` | enum | `mine`, `processing`, `integrated_mine_processing`, `recycling`, `infrastructure`. |
| `country` | enum | `US`, `Canada`, `Mexico`. |
| `region` | text | State, province, or territory. |
| `primary_materials` | array | Normalized critical materials. |
| `current_stage` | enum | `exploration`, `feasibility`, `permitting`, `financing`, `construction`, `production`, `restart`, `paused`. |
| `stage_confidence` | enum | `high`, `medium`, `low`. |
| `strategic_importance` | integer | 1-5 score. |
| `project_maturity` | integer | 1-5 score. |
| `momentum` | integer | 1-5 score. |
| `capital_strength` | integer | 1-5 score. |
| `bottleneck_impact` | integer | 1-5 score. |
| `overall_priority` | integer | 1-100 derived score. |
| `source_url_primary` | text | Highest-authority source used for baseline. |
| `source_url_secondary` | text | Company or corroborating source. |
| `last_checked_at` | date | Date the row was reviewed. |

### `project_events`

Append-only material changes.

| Field | Type | Notes |
|---|---:|---|
| `event_id` | text | Stable event slug. |
| `project_id` | text | Foreign key to `projects`. |
| `event_date` | date | Date of announcement or filing. |
| `detected_at` | timestamp | Time the system detected it. |
| `event_type` | enum | From the taxonomy. |
| `direction` | enum | `positive`, `negative`, `mixed`, `neutral`. |
| `severity` | integer | 1-5 materiality score. |
| `stage_before` | enum | Nullable when unknown. |
| `stage_after` | enum | Nullable when unchanged. |
| `summary` | text | Analyst-readable event summary. |
| `why_it_matters` | text | Commercial or strategic implication. |
| `source_url` | text | Direct source. |
| `source_tier` | enum | `government`, `company`, `filing`, `technical_report`, `trade_press`, `local_press`. |
| `confidence` | enum | `high`, `medium`, `low`. |

### `project_snapshots`

Immutable longitudinal record. Every row is a time-stamped copy of the project state as known on that date.

| Field | Type | Notes |
|---|---:|---|
| `snapshot_id` | text | File imports use `YYYY-MM-DD:project_id`; analyst batches include the triggering event identity. |
| `snapshot_date` | date | Snapshot date. |
| `project_id` | text | Foreign key to `projects`. |
| `batch_id` | text | Nullable for preserved file imports; identifies an analyst acceptance batch. |
| `origin` | enum | `file_import` or `analyst_review`. |
| `stage` | enum | Stage at snapshot date. |
| `scores_json` | json | Five scoring dimensions plus total. |
| `known_bottlenecks_json` | json | Current constraints. |
| `latest_event_id` | text | Most recent material event. |
| `row_hash` | text | Hash of canonical state for diffing. |

### `sources`

Source registry and monitoring metadata.

| Field | Type | Notes |
|---|---:|---|
| `source_id` | text | Stable slug. |
| `source_type` | enum | `federal_dashboard`, `agency_page`, `company_project_page`, `company_newsroom`, `filing_feed`, `technical_report`, `permit_page`, `local_news`. |
| `owner` | text | Agency, company, exchange, or publisher. |
| `url` | text | Canonical URL. |
| `refresh_cadence` | enum | `daily`, `weekly`, `monthly`, `event_driven`. |
| `parser_strategy` | enum | `html`, `rss`, `pdf`, `sec`, `sedar`, `manual_review`. |
| `reliability` | integer | 1-5. |
| `active` | boolean | Whether the source is currently scheduled for monitoring. |

### `source_fetches`

Append-only observations of exact source responses.

| Field | Type | Notes |
|---|---:|---|
| `fetch_id` | text | Stable identity from source, fetch time, and exact hash. |
| `source_id` | text | Foreign key to the monitored source registry. |
| `fetched_at` | timestamp | UTC observation time. |
| `content_sha256` | text | SHA-256 of exact response bytes. |
| `semantic_sha256` | text | SHA-256 of normalized visible content. |
| `archive_path` | text | Content-addressed evidence path. |
| `previous_fetch_id` | text | Prior successful observation for comparison. |
| `change_kind` | enum | `baseline`, `unchanged`, or `changed`. |

### `candidate_events`

Immutable machine-created transitions awaiting analyst review. Candidate identity binds the source and the prior/current
semantic hashes. Analyst decisions are stored separately so candidate evidence is never mutated.

### `candidate_decisions`

One immutable `accepted` or `rejected` decision per candidate, attributed to a reviewer and bound to verified evidence.
Accepted decisions link to exactly one append-only `project_event`.

### `snapshot_batches`

One immutable full-universe capture per accepted Django review. A batch is bound to its triggering event, snapshot date,
project count, schema version, and canonical manifest SHA-256. Multiple accepted events on the same date create distinct
batches, preserving the state after each decision.

## Stage Model

Stages are intentionally coarse so that changes are explainable:

`exploration -> feasibility -> permitting -> financing -> construction -> production`

Additional states:

- `restart`: prior-producing or substantially built asset seeking recommissioning.
- `paused`: material halt caused by financing, legal, permitting, operational, or ownership distress.

## Issue Generation Flow

1. Ingest or manually review authoritative sources.
2. Detect candidate changes against the latest snapshot.
3. Promote material changes into `project_events`.
4. Re-score affected projects.
5. Create a fresh `project_snapshots` batch.
6. Rank events by severity, bottleneck impact, and strategic importance.
7. Generate the weekly issue with analyst review.

The implemented file-backed monitoring and event contracts are described in
[`docs/source_monitoring.md`](./docs/source_monitoring.md).

## Django Projection

The relational implementation lives in `apps/projects`, `apps/ingestion`, and `apps/events`. Stable file identifiers
are primary keys in Django, ordered multi-value fields remain child rows, and evidence-ledger records reject conflicting
reimports. The preserved 2026-08-31 snapshot is imported into `ProjectSnapshot` with its manifest checksum and source
path, so every relational row retains its file-level provenance.

The analyst review workflow adds database-native `SnapshotBatch` records. Their snapshots use a separate origin and
retain the triggering event plus canonical manifest hash, leaving the preserved file snapshot unchanged.

See [`docs/django_infrastructure.md`](./docs/django_infrastructure.md) for application boundaries, bootstrap order, and
runtime operations.
