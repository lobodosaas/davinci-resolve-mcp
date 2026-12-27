# Subtitle tracks: captions and animated presets

## Live effects: keep Resolve open

For routine video changes, use the live server's
`timeline_ai(action="set_subtitle_preset", params={...})`. Do not route subtitle
effect changes to `project_db` or ask the user to quit/relaunch Resolve.

```json
{
  "action":"set_subtitle_preset",
  "params":{
    "track":1, "preset":"Word Highlight",
    "inputs":{
      "font":"Segoe UI", "fontStyle":"Black", "size":0.065,
      "position":[0.5,0.4], "textRed":1, "textGreen":1, "textBlue":1,
      "highlightRed":1, "highlightGreen":1, "highlightBlue":0,
      "outlineEnabled":1, "outlineRed":0, "outlineGreen":0,
      "outlineBlue":0, "thickness":0.1
    }
  }
}
```

This exports the current native DRT, edits only its subtitle Fusion holder,
then imports and selects a new timeline revision. The original timeline remains
recoverable. Successful operations, including dry runs, delete their staging
exports. Failures keep the staging folder for diagnosis and return
`staging_retained:true` and `staging_directory`; remove that folder when diagnosis
is complete because it contains full timeline exports. Cleanup failures also
report the retained folder with a warning. It never edits the open database, changes source
media or requires an application restart. `dry_run:true` prepares the exported
revision without importing it. Omit `preset` to incrementally adjust the
current Word Highlight instead of replacing it. `preset_reference` can name
another native DRT, with `reference_track` selecting its subtitle track.
`revision_name` is optional and must be unique in the current project.

`preset:"Word Highlight"` applies a bundled native holder exported from the
synthetic Studio 21.1.0.17 acceptance project. Its reference settings are Segoe
UI Black, size 0.055, centred position, white text, yellow highlight, black
outline and thickness 0.1; these are reference settings, not claims about UI
defaults. Explicit `inputs` override them. No reference footage is bundled.
`preset:"Lollipop"` applies the bundled native Lollipop. Other installed subtitle
presets are discovered from the local `Templates.drfx`, captured by the running
Resolve as a native title in an isolated temporary timeline, then applied to the
subtitle track through native interchange. The temporary capture is removed
after restoring the original timeline; the original edit remains recoverable.
No additional vendor template files are redistributed. Use
`timeline_ai(action="list_title_presets")` to discover names, full template IDs
and categories. Supply `templates_archive` for a nonstandard installation.
Full IDs disambiguate names such as the ordinary and animated `Statement`.

All subtitle templates with the inspected `Template = TextPlus` layout accept
the common literal `font`, `fontStyle`, `size`, `position`, `textRed`, `textGreen`,
`textBlue`, and `textAlpha` controls. Highlight and outline mappings remain
specific to Word Highlight. Word Highlight also accepts its shading element 8
as a drop shadow (`shadowEnabled`, `shadowRed`, `shadowGreen`, `shadowBlue`,
`shadowOffset`, `shadowSoftness`, `shadowSoftnessX`, `shadowSoftnessY`) and
`horizontalAlign` / `verticalAlign`, which write the template's justification
integers. The centred bundled reference stores `3`. That shadow is not a stroke
on the unhighlighted words; `outlineEnabled` and `thickness` remain the
spoken-word outline. Per-word scale and cue in/out transitions are not literal
inputs on this macro and are refused. A dry run's `editableInputs` lists the
controls the holder actually accepts. Connected/animated controls, different
layouts and unmapped effect controls are refused. Do not guess their meanings. The live
matrix is documented in [title library automation](title-library-automation.md).
An alternate `preset_reference` can copy another decodable native holder.
For an unbundled installed preset, a mutation-free dry run needs an existing
`preset_reference`: discovering its native definition otherwise needs a temporary
live title. `dry_run` never creates that temporary timeline.

For gradient/image text fills (observed in Grey with Shadow), solid RGB inputs
are dormant. The writer refuses a colour edit that would only change those
invisible values. Pass `inputs.textFillMode:"solid"` explicitly to replace the
fill mode, then supply the desired text RGBA. The stored gradient is retained,
and the original timeline/reference remains recoverable. Font, size and position
edits can preserve the gradient by omitting text colour inputs. Readback reports
the effective `textFillMode`; absent Type1 uses the observed TextPlus solid default.

The handler checks live track counts, item names/bounds and Media Pool media IDs
against the original, then re-exports the imported timeline through Resolve and
verifies that it retained the preset controls before selecting the revision.
`verified_components` lists these checks. Markers, grades, other items' Fusion
compositions and audio content are **not** compared; they are listed in
`unverified_components`. This is not verification of a complete timeline copy.
A failed import/check
restores the previous active timeline and reports the retained failed revision.
Resolve re-export readback plus edit inventory is not render verification: inspect rendered
frames at word boundaries and across caption gaps. Native DRT import was tested
on Studio 21.1.0.17/Windows without quitting Resolve. Changing sequence IDs in
only the sequence XML loses subtitle tracks; cross-entry references must remain
intact. Resolve remaps timeline IDs itself on import.

### Captions in one call

`caption_live` does the whole job: transcription when the timeline has no
subtitle track, the look, the one-or-two-word pacing and the emphasis.

```json
{
  "action":"caption_live",
  "params":{"style":"bold-yellow",
            "settings":{"language":"portuguese", "line_break":"single", "chars_per_line":18, "gap":0},
            "fixes":{"Jundi":"Jund", "Uyuk":"Run"},
            "emphasis":["confirmou", "30 de maio", "Floripa 2027", "Jund Run Club"],
            "revision_name":"reel-captions"}
}
```

- No subtitle track: it starts `create_subtitles` with `settings`, then waits
  until the caption count stops changing (`wait_seconds`, default 180).
- The style edit and the caption edit are chained on one export, so Resolve
  imports ONE revision. Its re-export must keep the caption text, bounds, word
  frames and the preset controls, or the original stays selected.
- `style` is a name from `list_caption_styles`. `inputs`, `position` and
  `preset` override it key by key. Without a style, inputs or preset, only the
  pacing runs. Bundled presets only (Word Highlight, Lollipop); apply an
  installed preset with `set_subtitle_preset` first.
- `fixes`, `emphasis`, `max_words` and `min_seconds` work as in
  `pace_captions_live` below; `pacing` in the result is the same report.
- Emphasis needs the transcript. Either the words are known beforehand, or call
  once without `emphasis`, read the captions, then call again on the same
  original timeline with `emphasis` (the track exists, so nothing is
  transcribed twice).
- `dry_run:true` needs an existing track: a preview never starts a
  transcription.

Measured on Studio 21.1.1.10 on Linux, a 10.6 s 59.94 fps clip with no
captions: one call, 15.8 s, 8 auto captions became 17. The burn-in render had
the text colour on every plain word and the highlight colour on every
emphasised word, on the first, middle and last frame of all 17 captions.

### Named styles

A style is a preset plus its inputs under one name. `list_caption_styles`
returns the built-in ones and the ones saved on this machine.

- `bold-yellow` (built in): Word Highlight, Open Sans Bold, size 0.13, white
  text, yellow highlight, thin black outline and shadow, centre at 54% from the
  bottom, set against 1080x1920 short-form references.
- `set_subtitle_preset` and `caption_live` take `style:"name"`.
- `save_style:"name"` on either call keeps the preset and inputs that call
  applied, once Resolve retained them, in
  `~/.config/davinci-resolve-mcp/caption-styles.json`. Names are lowercase
  letters, digits, `-` and `_`; a built-in name is not replaced. Saving the same
  name again replaces the saved style.

### One or two words at a time

Short-form captions show one or two words per caption. Resolve's auto captions
come in longer lines, so run `pace_captions_live` after `create_subtitles`
(`caption_live` above does both):

```json
{
  "action":"pace_captions_live",
  "params":{"track":1, "max_words":2, "min_seconds":0.17,
            "fixes":{"Jundi":"Jund", "Uyuk":"Run"},
            "emphasis":["confirmou", "30 de maio", "Floripa 2027", "Jund Run Club"]}
}
```

It reads the track, splits every caption and writes the result through
`write_captions_live`, so the revision, archive and verification are the same.

- Each word becomes its own caption. A caption that would last under
  `min_seconds` joins a neighbour instead, up to `max_words` words.
- A weak caption joins the caption it touches, the one after it first, even
  across the original caption boundary: one still under `min_seconds`, or a
  lone emphasised connective of one or two letters ("de" on its own in the
  highlight colour reads as a mistake). `max_words` still holds, and so does
  the rule that no plain word follows an emphasised one. One that cannot join
  stays and is reported in `short_captions`.
- The original caption's start and end are kept; the pieces fill that span.
- A caption is split where Resolve heard each word start. When its word times
  cannot be used (missing, not advancing, or a fix changed the word count), its
  frames are shared by letter count instead.
- `fixes` replaces text inside each caption before splitting, for names the
  transcription gets wrong.
- `pacing` in the result reports `captions_before`, `captions_after`,
  `short_captions` (below `min_seconds` after grouping) and `skipped` (no words,
  or fewer frames than words). `dry_run:true` returns the plan and writes nothing.
- A track with nothing to split (every caption skipped) returns `changed:false`
  and creates no revision.

### Emphasis: chosen words in the highlight colour

Current short-form captions keep the text in one colour and put a few words in
a second colour. `emphasis` does that: a list of words or phrases, picked by
the caller after reading the transcript (`list_captions_live`). Pick the few
that carry the message: names, numbers, dates, the verb that is the news.

- Matching ignores case and punctuation. A phrase may run across captions.
  Every occurrence is emphasised. Entries that match nothing come back in
  `pacing.unmatched_emphasis`.
- Every word that is not emphasised stays in the text colour.
- Neighbouring emphasised words in one caption light up together.
- A plain word may come before an emphasised one in a caption ("dia **30**"),
  never after it: the caption is split there instead.
- Without `emphasis` the usual spoken-word highlight is kept. `emphasis:[]`
  leaves every word in the text colour.
- The colours are the track's Word Highlight preset: `textRed/Green/Blue` and
  `highlightRed/Green/Blue` in `set_subtitle_preset`. They have to differ.

How it is stored. Measured on Word Highlight, Studio 21.1.1.10 on Linux, by
burning in two probe timelines and counting highlight-colour pixels on every
frame: Resolve highlights the **last listed word that has started**, while it
has not ended. Before any word starts, the first word counts as started. So:

| Word times, caption `[S, E)` | Rendered |
| --- | --- |
| `[S, E)` | highlight colour for the whole caption |
| ended before the caption, `[S-0.5, S)` | text colour for the whole caption |
| the only word, starts at or after `E` | highlight colour for the whole caption |
| starts at or after `E`, listed before a word `[S, E)` | text colour; the other word is highlighted |
| starts at or after `E`, listed after another word | the word is not drawn |
| two words both `[S, E)` | only the second is highlighted |
| `[S, E)` then a word that ended before `S` | neither is highlighted |
| several words written as one entry, `"dia 30"` `[S, E)` | all highlighted |

`pace_captions_live` writes a word that ended before the caption for every
plain word, and one entry covering the caption for the emphasised words. The
caption QC accepts those ended ("muted") words without asking them to tile the
caption, and refuses one listed after a spoken word
(`muted_word_after_spoken_word`), which is the last-but-one row above. The
remaining words must still tile. A paced caption re-read by
`list_captions_live` shows these word times, not speech times.

Verified on a 10.6 s 59.94 fps clip: 19 captions, 9 with emphasis. On every
frame of every caption, highlight-colour pixels were present exactly on the
emphasised ones.

Style is separate: `set_subtitle_preset` stays on the track across caption
writes. Settings measured against a current MrBeast Short on a 1080x1920 frame
(lowercase-letter height 2.2% of frame height, centre 46% from the top): Word
Highlight, `fontStyle:"Bold"`, `size:0.13`, `position:[0.5,0.54]`,
`thickness:0.05`. Colours are free.

The advanced server's `project_db` tool edits saved local SQLite projects.
The live server can generate subtitles with `timeline_ai.create_subtitles`,
enumerate their items, read names/bounds and delete items. It cannot edit caption
text, word timings or animation controls through `TimelineItem.SetProperty`.
Such subtitle property writes are now refused before auto-archiving.

There are two independent kinds of subtitle styling:

- `list_subtitle_styles` / `set_subtitle_style` read/edit the basic track
  `EffectFiltersBA` font and position. `styled:false` does **not** mean the
  track has no animation preset.
- `list_subtitle_presets` / `copy_subtitle_preset` operate on the linked Fusion
  holder and composition. `set_subtitle_preset` edits named Word Highlight
  controls inside its nested compressed tool section.

## Offline database workflow (explicit maintenance only)

The following full-quit requirement belongs to direct database writes, not
live effect automation. Keep the guard: bypassing it can lose edits. Caption
text/word-timing DB writes still use this offline workflow; for restart-free
caption corrections use the live Resolve UI. A generic `SetProperty` refusal
does not establish that all subtitle workflows require a restart.

1. Generate captions in Resolve and save the project. Inspect it with
   `list_captions`, `list_subtitle_presets` and `check_captions`.
2. Preview edits with `dryRun:true`. This reads the saved database; unsaved
   Resolve changes are not visible. Preview IDs for proposed new captions are
   provisional.
3. Save and **fully quit Resolve before writing**. New subtitle write actions
   require `iConfirmProjectClosed:true` and independently inspect running
   processes. Closing only the project is insufficient. Failure to inspect
   processes also refuses the write. Loading a *different* project is not
   enough either: measured on Studio 19.1.3.7, a project loaded earlier in the
   session is served from memory when it is loaded again, so a disk write to
   it is not shown, and saving after editing the same rows overwrites it.
4. Apply the edits, then relaunch Resolve and inspect/render the result.

Each new subtitle write creates a unique `Project.db.subtitle-<time>-<uuid>.bak`
SQLite snapshot, including committed WAL pages. Edits and readback verification
run in one transaction: a failure rolls everything back. Preserve the returned
backup. To recover, quit Resolve and restore that snapshot using your normal
project-library recovery procedure; do not replace a live database.

`verified:true` means **database readback**, not that Resolve rendered the
change. Writes never touch source media. Shared/unsupported item dependencies,
ambiguous timelines, missing tracks and mismatched schemas are refused.

## Selectors and discovery

Use `projectName` or an explicit `projectDb` path. Discovery searches the
standard Windows `%APPDATA%/Blackmagic Design/DaVinci Resolve/Support`, macOS
Application Support (including the App Store sandbox), and Linux
`~/.local/share/DaVinciResolve` libraries. Both `Resolve Project Library` and
`Resolve Disk Database` layouts are considered. Relocated libraries need an
explicit path; these subtitle actions do not operate on Postgres libraries.

`timeline` is the saved timeline name; `track` is the 1-based subtitle-track
index (default 1). Vector associations determine track order. Duplicate timeline
names require disambiguation in Resolve before editing.

SQLite uses `better-sqlite3` when its native binding loads, otherwise
[`node:sqlite`](https://nodejs.org/docs/latest-v24.x/api/sqlite.html) on a suitable
Node runtime (22.16+ or 23.8+, which provide `node:sqlite` `backup()`; tested on
24.14.1 and 22.22.3). Zstd reads use native
`node:zlib` when available and otherwise `fzstd`. Caption writes emit the raw
`0x80` envelope, avoiding a native compression dependency.

## Captions

```json
{"action":"list_captions","args":{"projectName":"My Project","timeline":"Reel"}}
```

Results contain `fps`, `timeUnit:"timeline_frames"` and `captions` with
`id`, `text`, `start`, `end`, `words:[{text,start,end}]`, `originalWords`,
`anchor` and any `decodeIssues`. Bounds are absolute timeline frames, with
exclusive ends. Word frames may be fractional because storage uses two ticks
per timeline frame, at every frame rate. Caption starts/ends must be
nonnegative integer frames.

Current words come from protobuf fields 14/15/16; original AI words from
18/19/20. Field 21 is a frame anchor. The decoder accounts for a caption moved
after that anchor was written. `Name` is only a fallback: UI text edits can
leave it stale, and can produce inconsistent word intervals. No assumption is
made that saving in Resolve will repair those intervals.

```json
{
  "action":"write_captions",
  "args":{
    "projectName":"My Project", "timeline":"Reel", "dryRun":true,
    "replace":[{
      "id":"<caption-id>", "text":"Hello world", "start":108000, "end":108060,
      "words":[{"text":"Hello","start":108000,"end":108030},
               {"text":"world","start":108030,"end":108060}]
    }],
    "add":[{
      "text":"Welcome", "start":108090, "end":108120,
      "words":[{"text":"Welcome","start":108090,"end":108120}]
    }],
    "delete":["<another-caption-id>"]
  }
}
```

For a write, replace `dryRun:true` with `iConfirmProjectClosed:true` after
quitting Resolve. `replace` supplies complete caption content/timing, not a
partial patch. Text must equal trimmed words joined with spaces. New captions
clone a caption already on that track (optionally `templateCaptionId`) to
preserve the unknown schema fields; adding to a completely empty track is
currently refused. Replacements preserve original AI words and unknown fields;
additions clear inherited AI history and markers. `Items` associations are
re-indexed by time without modifying `FusionCompHolderItems`.

Invalid word intervals, gaps, overlaps, conflicting IDs, or captions that
overlap are rejected. Boundaries are quantised to half frames before verification;
a word that becomes zero length after rounding is also rejected. Existing
untouched captions are reported by QC rather than silently retimed.

`check_captions` takes the same selectors and optional `maxCharacters` (24 by
default). It reports gaps, invalid/missing timings, overlaps, out-of-bounds
words, decode count mismatches and long lines. The character limit is a
heuristic for vertical captions, **not** a pixel-width calculation: font,
size and position determine actual clipping. It never rewrites timing.

## Animated preset copying and controls

```json
{
  "action":"copy_subtitle_preset",
  "args":{
    "sourceProject":"Reference", "sourceTimeline":"Reel", "sourceTrack":1,
    "projectName":"My Project", "timeline":"Reel", "track":1,
    "replace":false, "dryRun":true,
    "inputs":{
      "font":"Open Sans", "fontStyle":"Semibold", "size":0.08,
      "position":[0.5,0.3],
      "textRed":1, "textGreen":1, "textBlue":1, "textAlpha":1,
      "highlightRed":1, "highlightGreen":0.8, "highlightBlue":0,
      "outlineEnabled":1, "outlineRed":0, "outlineGreen":0, "outlineBlue":0,
      "thickness":0.03
    }
  }
}
```

`sourceProjectDb` can replace `sourceProject`. For compatibility with the
workflow brief, `source_project`, `source_timeline`, `target_project` and
`target_timeline` alias those project/timeline selectors; `project` aliases
`projectName`. Do not pass an alias and its canonical selector together.

Copying clones the holder, its track association and its composition with new
UUIDs. An occupied destination requires `replace:true`; the source is unchanged.
Omit `inputs` to copy the preset bytes unchanged. To adjust an existing preset,
use `set_subtitle_preset` with target selectors and `inputs`.

Colour channels are 0–1, `outlineEnabled` and `shadowEnabled` are 0 or 1,
`size` is Fusion's normalised text size (not points), `position` is Fusion
Center `[x,y]`, `shadowOffset` is an `[x,y]` pair in that same space,
`thickness` is the template's HOutlineThickness value, and `horizontalAlign`
/ `verticalAlign` are the template's justification integers (the centred
reference stores 3). Parameter editing is based on common literal Template
TextPlus inputs for subtitle templates; highlight, outline, shadow and
alignment controls are specific to Word Highlight.
Connected/animated inputs and unsupported layouts are refused.
Missing input values in the listing mean Resolve/template defaults, not zero.
Other supported composition envelopes can be cloned unchanged, but cannot have
their parameter meanings guessed. Preset holder Duration is preserved from the
reference (observed 150); it is not extended to caption-track length.

## Evidence and outstanding live acceptance

On 2026-10-02 a read-only probe on Studio 21.1.0.17/Windows confirmed the API
boundary on an 11-caption timeline. Saved local project inspection confirmed
the caption encoding and Word Highlight's nested zlib inputs. Synthetic tests
exercise both codecs, cloning, transactional rollback, frame-rate arithmetic,
guard refusal, backup readback and preservation of unrelated tracks.

On 2026-10-06, a synthetic-only caption edit → full quit → database write →
relaunch → BurnIn render acceptance passed on Studio 21.1.0.17 / Windows.
Seven generated captions were edited through the actual `project_db` handler:
six replacements, one deletion and one addition, with explicit word boundaries.
A fresh native Word Highlight preset was created in the disposable project;
no personal project or media was used as a preset reference.

The 21-second 1080x1920 / 30 fps render contained 630 frames. All 420 caption
frames contained text, all seven word transitions matched the written timings,
and no caption pixels touched the frame edges or appeared in the gaps. The
rendered text was visually inspected for all seven captions in both highlight
states. Resolve's live text/bounds and saved word timing readback also matched.
The original frame check did not assert base text colour. The maintainer's
[acceptance review](https://github.com/samuelgursky/davinci-resolve-mcp/pull/273#issuecomment-6048433383)
found that the non-highlighted word remained pale yellow. The codec now targets
TextPlus shading inputs (`Red1`, `Green1`, `Blue1`, `Alpha1`) rather than the
macro's `Clone` controls. On 2026-10-08, the original track's Inspector confirmed
`#ffeb85` text. A fresh native Word Highlight, configured through Resolve's UI
with `#ffffff` text and `#ffff00` highlight, rendered white. After a full quit,
the corrected MCP write and relaunch also rendered white with Segoe UI Black,
centred position and black outline at thickness 0.1.

Both new 1080x1920 renders passed checks on all 630 decoded frames: all 420
caption frames had white base text and yellow highlighting, with exact word
transitions and no text in the gaps or at the frame edges. Bright fill pixels
were measured independently per word, and the original render failed the new
white-text assertion on all 420 caption frames. All seven captions were also
visually reviewed in both highlight states; the pixel check is not OCR. Selected
frame PNGs retain the full render resolution. Generated frames and reports are
kept outside the repository. The earlier green-pixel live harness was removed
because its pass flag did not establish word timing or text colour.

The earlier failed synthetic render prompted a codec regression fix: inserting
absent controls after a final input without a trailing comma produced invalid
Lua. The writer now prepends comma-terminated inputs, and a regression fixture
covers the missing separator. The new acceptance run exercises this path.

That live run also exposed Resolve's association constraints: DbIndex must be
nonnegative and its composite primary key uses ON CONFLICT REPLACE. The writer
now rebuilds only the selected track's Items vector within the transaction,
avoiding both rejected temporary indices and lost neighbours during reordering.
The regression fixture includes those constraints.

To repeat acceptance, use a disposable project and synthetic speech/media:
generate subtitles, apply Word Highlight with explicit colours, correct two
captions, add one and delete one, reopen Resolve, then render with
`ExportSubtitle:true, SubtitleFormat:"BurnIn"`. Inspect rendered frames across
every word boundary and at the frame edges. Readback alone cannot establish
visible highlighting, absence of blank frames, or safe margins. Assert the
non-highlighted text colour separately from the highlighted word, check every
decoded frame against the written word intervals, and check the caption gaps.
Review the rendered words visually too: pixel colour checks are not OCR.

Also still unverified: holder Duration semantics, per-caption preset rows,
whether/when UI edits are retimed on save, and SRT import preserving word
timings on 21.1. A previously reported ImportMedia(SRT)+AppendToTimeline route
on 21.0.4.5 is not evidence that SRT carries word timings on another build.
Repeat the probe and render test after Resolve updates.

## Restart-free acceptance (2026-10-08)

`tests/live_subtitle_preset_validation.py` exercised the actual Python
`timeline_ai.set_subtitle_preset` dispatcher on Studio 21.1.0.17/Windows in the
disposable synthetic QA project, without launching, quitting or reopening
Resolve. It removed the animation holder from an exported synthetic timeline,
imported that bare-caption timeline, then applied the bundled Word Highlight.
The live action verified seven captions and the video/audio bounds/media IDs,
and native re-export retained the requested white text and magenta highlight.

Three full-resolution 1080x1920 Resolve-rendered frames were visually inspected:
at 108200 the first word was magenta and the second white; at 108220 those
colours swapped; frame 108180 in the caption gap was black. This proves those
sampled frames, not every frame or other templates/builds. The harness restores
the previous timeline, playhead and page. Earlier live runs also demonstrated
incremental colour, size and position edits, followed by a random-colour change
requested as a demonstration. Random colours are not the bundled defaults.

A subsequent Lollipop test on the same running Studio session applied the
effect through the native UI, then through the updated MCP action using the
bundled reference. Resolve's re-export confirmed
`Templates/Edit/Titles/Subtitles/Animated/Lollipop`; a rendered frame showed its
native yellow text and orange outline. No application restart was needed.
This Windows acceptance does not establish Mac compatibility; repeat it there.
