# Seed Normalization Contract

As-of date: 2026-08-31

## Purpose

The seed CSV is source evidence, not the long-term analytical model. The normalizer projects it into deterministic,
one-row-per-fact tables while preserving every source value needed to reconstruct the Issue #1 baseline.

The design borrows two proven conventions from the local Insider and Coastal Capital projects:

- preserve source-time evidence even when canonical identity is unresolved;
- use deterministic identifiers, schema versions, checksums, idempotent processing, and append-only snapshots.

Operator strings remain on the project record for v1. Slash-delimited joint ventures and uncertain operator names are
not split into invented company identities. A later entity-resolution workflow can introduce canonical organizations
while retaining the source-reported operator string.

## Canonical Grains

| File | Grain | Key |
|---|---|---|
| `projects.csv` | One current project state | `project_id` |
| `project_materials.csv` | One ordered material per project | `project_id`, `ordinal` |
| `project_signals.csv` | One accepted baseline signal per project | `signal_id` |
| `sources.csv` | One canonical URL | `source_id` |
| `project_source_links.csv` | One source role attached to a signal | `project_id`, `signal_id`, `source_role` |
| `project_watch_triggers.csv` | One ordered trigger per project | `project_id`, `ordinal` |
| `project_snapshots.csv` | One immutable project state per snapshot date | `snapshot_id` |

`source_id` is derived from the SHA-256 hash of the canonical HTTPS URL. Baseline `signal_id` values combine the
stable project ID, signal date, and the `baseline` event kind.

## Deterministic Validation

Normalization fails closed when it encounters:

- missing or reordered contract columns;
- empty required fields;
- duplicate or malformed project IDs;
- unsupported enum values;
- malformed dates or non-HTTPS source URLs;
- scores outside their documented ranges;
- an `overall_priority` value that differs from the scoring formula;
- duplicate material or trigger values within one project.

Resolvable-but-not-blocking quality issues are recorded as structured warnings. The first baseline currently contains
one unresolved operator identity and one project whose primary and secondary URLs are identical.

## Snapshot Contract

Each dated snapshot contains:

1. the byte-preserved seed source;
2. the full normalized projection;
3. one project snapshot row with canonical JSON and a stable state hash per project;
4. a versioned manifest with row counts, file checksums, quality results, and source checksum;
5. a checksum for the manifest itself.

If a dated snapshot already has a manifest, the normalizer verifies it and returns without writing. If the proposed
content differs, it fails rather than overwriting history. Corrections therefore produce a new dated snapshot and a
separate correction record in future event storage.

## Commands

```bash
python3 -m critical_minerals_radar normalize --snapshot-date 2026-08-31
python3 -m critical_minerals_radar check --as-of 2026-08-31 --snapshot-dir snapshots/2026-08-31
python3 -m unittest discover -s tests -v
```

