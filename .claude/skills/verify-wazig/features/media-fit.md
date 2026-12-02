# Media fit

## Sub-features

- Opening a synthetic WhatsApp group automatically downloads landscape and portrait PNG attachments through the hub media route.
- Every media hit rectangle stays inside its bubble content padding, never wider than the bubble or taller than the scaled 250 px design cap.
- Matching screenshot colours stay inside the corresponding media and bubble rectangles.
- Own single-line text reaching the time box has its timestamp in the header band above the bubble, clear of the last word: `media-fit.cs` fails when the time rect's bottom passes the bubble top, and `src/main.zig` ends both the sender and time rects at `bubble_top - px(a, 8)`.
- Wide and narrow windows repeat all assertions; narrow bubble content must be narrower than the landscape decoded at the wide window, so raw-size painting cannot pass. A captioned oversize MP4 is always included.
- Forwarded image, video and document captions, an uncaptioned image, a short forwarded message and a live forwarded photo keep their text and forwarded flag (`tools/verify-wazig/media-fit.ps1:40-61` and `:139-145`).

## How to get to it (user POV)

Open Ctrl+K, type Verification Media and press Enter. Inspect the group attachments and own long line, then restore and resize the window to a narrow canvas. Dispatch `feature=media-fit`.

## Driving it with PowerShell UI Automation

PowerShell UI Automation runs `Invoke-MediaFitJourney` with the registry fake-hub mode `media-fit`. The fixture generates 1600x1000 landscape and 700x1400 portrait PNG bytes with Python struct and zlib, without external dependencies. It also generates a 1512x1100 captioned MP4 with ffmpeg; the fixture raises `media-fit requires ffmpeg for captioned video` when ffmpeg is missing, and the workflow installs ffmpeg for this journey. The app downloads these attachments normally through `/v1/wazig/media/`.

The journey opens the group through the palette, waits for local media and captures the maximized window. Native ShowWindow restore and SetWindowPos size the owned window to a measured 320 px canvas without clicking the canvas. Each bounded correction resizes the window by a gain of one or two times the measured canvas shortfall (`gain * (320 - canvas_before)`), choosing gain 2 while the canvas is narrower than the scaled 300 px sidebar limit, so sidebar clamps and window borders do not depend on keyboard resize increments or cursor position (`tools/verify-wazig/media-fit.ps1:80-81`). The 300–340 px assertion remains mandatory. Real mouse-wheel input brings each attachment fully into view. Eight rendered M glyphs calibrate the native text advance; a fixture-only text update and palette Refresh produce one near-full own text line at each window width.

`media-fit-resize.json` retains the target, measured canvas width and each requested correction; the evidence validator checks the correction arithmetic and narrow screenshot widths. `media-fit-checks.json` retains each named bubble/media rectangle, DPI, canvas origin and pixel measurements; `<wide|narrow>-<message>.messages.json`, screenshots and UIA/state snapshots retain independent evidence. C# assertions check containment, the scaled cap, fixture-colour pixels and timestamp/text vertical separation. `check-media-fit-evidence.py` independently decodes the screenshots with the existing stdlib PNG reader and repeats the geometry and pixel assertions, checks the 200 GET records against `/v1/wazig/media/` paths and requires narrower bubbles. `failure.txt` starts `media-fit:` on a failed journey.

## Gotchas

Only GitHub-hosted Windows may launch this journey. The red journey commit must fail before the layout fix; both exact-commit runs and visual screenshot inspection remain required evidence. Video coverage is required and recorded in `media-fit-fixture.json`; the journey fails when the video fixture is missing. No real provider account, media content or speech service is used. The journey does not change the saved font scale or the viewer/player opened on click.
