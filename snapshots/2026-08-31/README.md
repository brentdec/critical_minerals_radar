# Day-One Snapshot

This directory is the immutable `2026-08-31` baseline for the 30-project seed universe.

- `projects_seed_snapshot.csv` preserves the original source bytes.
- `normalized/` contains the deterministic canonical projection and per-project state hashes.
- `manifest.json` records schema versions, quality results, row counts, and SHA-256 checksums.
- `manifest.sha256` protects the manifest itself.

Run `python3 -m critical_minerals_radar verify-snapshot snapshots/2026-08-31` to verify the complete packet. Do not edit
snapshot files in place; create a later dated snapshot for corrected or changed project state.

