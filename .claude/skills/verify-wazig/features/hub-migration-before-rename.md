# Interrupted attachment protection

## Sub-features

- `retry-before-rename`: a queued image survives an upgrade that is stopped after the payload is protected and before the journal is renamed, then recovers as one held record and sends once on a real click.
- `old-offline-cleanup`: the run also deletes a 30-day-old cached image under a throwaway Windows user, so the old build's offline cleanup is proven beside the retry.

## How to get to it (user POV)

- Queue an image message, let Postbox upgrade and get interrupted, then open Postbox again. The message is still there, marked unconfirmed, and clicking it sends it once under a new id.
- A cached image older than the retention window is gone after the same run.

## Driving it with PowerShell UI Automation

- Run `feature=hub-migration-before-rename` on GitHub Actions. The workflow first builds the pinned historical executable for the rollback side.
- The fixture switch `WAZIG_VERIFY_MIGRATION_STOP` stops the new build at `after-protect-before-rename` with exit 85, after `unifiedImportRecord` copied the payload and before the journal rename. `verification-migration-stop.json` records the phase, and the legacy journal hash must still equal `crash-seed.jsonl`.
- The next start must recover the record through the marker's `pending_name` and `source` fields, and a real mouse click on the failed bubble sends one accepted `/v1/wazig/send` whose `client_id` is a fresh 32-character id. `crash-retry.requests.json` holds that request and `crash-retry.marker.json` the retry marker.
- `rollback-offline-cleanup.ps1` then drives the aged-cache deletion as its own gate. `hub-migration-before-rename old-offline-cache-cleanup PASS` in the proof log is required.

## Gotchas

- The old app must leave the journal unchanged.
- This is not complete rollback proof. `hub-rollback` covers the downgrade path.
- The crash point is fixed by the fixture switch. `hub-migration-crash` covers the later, already-quarantined stop.
