# Runbook: SQLite WAL growth

Status: DRAFT until the operator marks it reviewed.

**Alert fingerprints:** `LIVE|ops.wal|<db>`

## Symptoms and the exact probe

A write-ahead log is growing past 25 MB, which means checkpoints are not completing (a long reader, or a stuck writer).

Probe (read-only):

1. `/api/admin/status` shows `wal_sizes_mb` per database.
2. `ls -la data/journal/*.db-wal` in the prod tree (read-only).

## First five minutes (read-only or gated)

1. Check for a long-running reader (a stuck script or notebook holding the database).
2. A checkpoint usually clears once the reader exits. Never delete a `-wal` file by hand.

## Escalation

Escalate when a WAL keeps growing for 30 minutes or the disk forecast drops under 14 days.

## Rollback path

Backups are the safety net: see `docs/backup-restore.md`.

The CI agent observes and proposes. Restarting, rolling back and promoting are human actions.
