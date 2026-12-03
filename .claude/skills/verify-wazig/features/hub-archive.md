# WhatsApp owns its archive (IGSH-949)

## Sub-features

Run `feature=hub-archive` on GitHub Windows Actions. The journey drives the real desktop with a synthetic hub, never a user's device.

- Ctrl+E archives and unarchives through WhatsApp, including bulk selections.
- Phone unarchive changes the provider row; Postbox follows it.
- Incoming messages return when WhatsApp returns them. No Postbox return write.
- Ctrl+Shift+E remains local: kept chats stay hidden even when WhatsApp returns them. This journey seeds the kept marker instead of pressing the shortcut; `archive-return`, `send-once` and `reply-unarchive` drive the key.
- Existing ordinary local entries migrate through acknowledged archive writes. An acknowledged entry stays in the file with the provider mark. Successful migration does not repeat after restart. Failed writes retain durable entries, which `hub-migration-crash` proves.
- Telegram archives remain local through bulk selection and restart. Slack and Signal retain their existing local archive tests.
- Legacy keep migration retains the original file and hub-scoped marker.

## How to get to it (user POV)

Ctrl+E archives in WhatsApp. Ctrl+K, Show archived chats opens Archive. Ctrl+Shift+E keeps a chat archived locally.

## Driving it with PowerShell UI Automation

`check-hub-archive-evidence.py` checks requests, provider rows, desktop lists, screenshots, migration state and isolation. A newer message in an archived chat must make Windows accept a desktop notification, so the journey waits on the app's `notification: accepted` line for the exact chat and message, saves `notification-<phase>.png`, and requires the chat row back in the inbox with `archived` false in `notification-<phase>.chats.json`. `notifications.json` records both acceptances with their round-trip seconds, and CI keeps a red control that requires the original source to miss them. The banner itself belongs to the Windows shell, so no journey proves the drawn toast. CI first builds original main and requires the same journey to fail because WhatsApp never acknowledges an archive. Candidate evidence then proves all four requested behaviors, the notification acceptance and migration.

## Gotchas

This proves the client contract, not live WhatsApp delivery.
