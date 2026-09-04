# Source Monitoring And Event Workflow

As-of date: 2026-08-31

## Purpose

This slice turns the normalized seed universe into a source-to-event pipeline. It intentionally separates four facts:

1. the exact bytes returned by a source;
2. the stable visible content used for change detection;
3. a machine-created candidate requiring analyst review;
4. an accepted, append-only project event that may change stage or scores.

No content change is published or used to rescore a project without an explicit analyst decision.

## Live Pilot

The monitored registry contains one active source for each initial project:

| Project | Source | Tier | Cadence |
|---|---|---:|---:|
| Graphite Creek | Permitting Council project spotlight | Government | Weekly |
| Hermosa | South32 Hermosa project site | Company | Weekly |
| Matawinie | Government of Canada Major Projects Office | Government | Weekly |
| Stibnite | Perpetua Resources project page | Company | Weekly |
| Thacker Pass | U.S. Department of Energy announcement | Government | Daily |

The original Federal Permitting Dashboard detail pages remain preserved in the baseline dataset. They returned HTTP 403
to the local standards-compliant fetcher, so the active pilot uses current project-specific pages that can be archived
reliably. The registry validates established source IDs against the normalized source table and derives stable IDs for
newly added authoritative URLs.

## File Contracts

| Path | Grain | Mutability |
|---|---|---|
| `data/monitoring/source_registry.csv` | One active monitor per pilot source/project | Reviewed configuration |
| `data/monitoring/fetches/<source_id>/<fetch_id>.json` | One successful HTTP observation | Append-only |
| `data/monitoring/fetch_errors/<source_id>/<error_id>.json` | One failed observation | Append-only |
| `artifacts/source_archive/<source_id>/<sha256>.<ext>` | One exact response body | Content-addressed, immutable |
| `data/monitoring/candidates/<candidate_id>.json` | One semantic transition | Append-only |
| `data/monitoring/decisions/<candidate_id>.json` | One analyst decision | Append-only |
| `data/events/<event_id>.json` | One accepted material project event | Append-only |

Fetch IDs bind source, fetch time, and exact-content hash. Candidate IDs bind source, prior visible-content hash, and
current visible-content hash. Replaying the same state cannot create a second candidate.

## Exact And Semantic Hashes

Every successful fetch stores:

- `content_sha256`: checksum of the exact response bytes;
- `semantic_sha256`: checksum of normalized visible text;
- HTTP status, final URL, media type, ETag, and Last-Modified when supplied;
- the relative content-addressed archive path;
- the previous successful fetch and change classification.

HTML scripts, styles, templates, and decorative SVG content are excluded from the semantic hash. Exact variants remain
archived even when visible text is unchanged. In the initial live run, Canada.ca produced three exact HTML variants with
stable visible content; all bodies were retained and no false editorial candidate was created.

## Analyst Boundary

Two review surfaces share the same evidence boundary:

- `/review/` is the authenticated Django queue. It verifies the archived fetch chain and exact/semantic hashes before
  recording an immutable database decision. Accepting also updates current project state and atomically snapshots the
  full universe; rejecting records the rationale without changing project state.
- `accept-event` is the file-backed publication path. It verifies both evidence bodies before writing anything.

The accepted record captures the candidate,
project, event date/type, direction, severity, stage transition, score changes, reviewer, explanation, source tier, and
archive checksums. The event is written before the decision; safe retries return the same event, while conflicting
reclassification attempts fail.

Django review records are not silently written into `data/monitoring/decisions`, `data/events`, or `snapshots`. This
keeps the repository contracts append-only and makes a future review-to-publication/export operation explicit.

Example after a real candidate exists:

```bash
python3 -m critical_minerals_radar accept-event candidate-... \
  --reviewer analyst-name \
  --event-date 2026-09-01 \
  --event-type construction_start \
  --direction positive \
  --severity 5 \
  --stage-after construction \
  --project-maturity 5 \
  --summary "Early construction started." \
  --why-it-matters "The project moved into physical execution." \
  --confidence high
```

## Event-Adjusted Snapshots

After one or more events are accepted, create a snapshot dated after the immutable baseline:

```bash
python3 -m critical_minerals_radar create-event-snapshot --snapshot-date YYYY-MM-DD
```

The snapshot embeds accepted event JSON, a flat project-event table, adjusted project states, per-project hashes, the
source registry, and a manifest bound to the day-one manifest checksum. It verifies every event's archived evidence.
Existing snapshot dates are verified and never overwritten.

## Operations

```bash
python3 -m critical_minerals_radar monitor-sources
python3 -m critical_minerals_radar audit-monitoring
python3 -m unittest discover -s tests -v
```

The executed audit companion is
[`notebooks/source_monitor_quality.ipynb`](../notebooks/source_monitor_quality.ipynb). It performs bounded completeness,
uniqueness, referential-integrity, and checksum checks without fetching or modifying state.

## Current State

The first live run and replay contain 13 successful observations, seven archived bodies, five source baselines, eight
unchanged replays, and no live candidates. No production project event or post-baseline snapshot has been created. The
file-backed and Django acceptance/snapshot paths are proven with deterministic fixtures in the test suite.
