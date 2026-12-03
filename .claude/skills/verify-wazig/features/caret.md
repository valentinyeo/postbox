# Caret

## Sub-features

- The message box shows a text caret that blinks while it has focus, with typed text in it.
- Checked on the Graphite theme (internal name `amoled`) and again after `Theme: Graphite` is chosen a second time. Graphite is the only theme.
- A synthetic frame series control accepts a blinking series and rejects a steady one.

## How to get to it (user POV)

Open a chat and focus the bottom message entry box with Ctrl+K → Compose message, then type. The caret sits after the typed text and blinks at the Windows caret rate.

## Driving it with PowerShell UI Automation

Dispatch `feature=caret`; matching pull requests also run it. `Invoke-CaretJourney` opens the composer with the palette, types `abc` through SendKeys, waits for UI Automation to read the text back and settles for 900 ms. It then reads the system caret from outside the process with `GetGUIThreadInfo` (owner window, rectangle, focus) and `GetCaretBlinkTime`, and captures 24 screenshots of the composer text area about 130 ms apart with `CopyFromScreen`. Per frame it counts pixels clearly brighter than the field fill. Constant text pixels cancel out; the caret adds a fixed block of pixels on its on phases. The series is split at half the spread into on and off phases and the runs are counted. The same runs happen after `Theme: Graphite` is chosen again, stored as `reapplied`.

`caret.json` keeps both runs (`amoled` and `reapplied`) with the caret owner, rectangle, blink time, focus flag, per frame ink counts, timestamps and phase counts; `caret-<theme>-first.png`, `caret-<theme>-brightest.png` and a full screenshot are kept next to it. Each theme must show at least two on phases and two off phases. Failure contains `caret`.

`Invoke-CaretAlignment` runs after the two theme series. It samples the composer, the Ctrl+F search box and the Ctrl+K palette box with short, long, kerning, spaced, URL and emoji text, and requires the caret to land between two pixels left and five pixels right of the last glyph's ink edge; the single-emoji and emoji-ZWJ cases are held to one pixel left and two right. It keeps `alignment.json` with the per-case gap and `alignment-*-on.png` / `alignment-*-off.png` frames.

## Gotchas

- The oracle needs a spread of at least eight pixels between the darkest and brightest frame, so a missing caret reads as zero phases rather than noise.
- The reading and the frames answer different questions: the reading says where the process thinks the caret is, and only the frames show what a person would see, because the app paints this caret itself and the reading can say `none` on a passing run. Look at both when the journey fails.
- Typing resets the blink phase, so sampling starts only after the settle delay.
