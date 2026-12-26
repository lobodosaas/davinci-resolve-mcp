"""Restart-free subtitle preset edits through native DRT export/import.

The source timeline and source media are retained. Never patch Project.db here.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from src.utils import caption_styles
from src.utils.caption_pacing import pace_captions
from src.utils.resolve_writes import set_current_timeline, describe_switch_failure
from src.utils.title_library import find_subtitle_preset

ROOT = Path(__file__).resolve().parents[2]
BRIDGE = ROOT / "scripts" / "edit_subtitle_timeline.mjs"
_ADVANCED = ROOT / "resolve-advanced"


def subtitle_codec_gap():
    """Why the live subtitle codec cannot run, or None when its Node deps are present.

    timeline_ai set_subtitle_preset imports jszip from resolve-advanced/. The
    advanced MCP entry falls back to npx when those packages are missing; this
    path does not, so a fresh installer/control-panel setup that never ran
    npm install fails with ERR_MODULE_NOT_FOUND (issue #297).
    """
    manifest_path = _ADVANCED / "package.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return f"The subtitle preset codec is not present at {_ADVANCED}"
    missing = []
    for dep in (manifest.get("dependencies") or {}):
        if not (_ADVANCED / "node_modules" / dep).is_dir() and not (ROOT / "node_modules" / dep).is_dir():
            missing.append(dep)
    if not missing:
        return None
    shown = ", ".join(missing[:8])
    extra = f" (+{len(missing) - 8} more)" if len(missing) > 8 else ""
    return (
        f"Subtitle preset editing needs Node packages that are not installed ({shown}{extra}). "
        f"From {_ADVANCED} run: npm install --omit=dev --omit=optional"
    )


def _capture_installed_preset(resolve, project, preset, output):
    """Ask running Resolve to serialize its installed template, in our own timeline."""
    original = project.GetCurrentTimeline()
    pool = project.GetMediaPool()
    capture = pool.CreateEmptyTimeline(f"MCP preset capture {uuid.uuid4().hex[:8]}")
    if not capture:
        raise RuntimeError("Failed to create isolated preset capture timeline")
    try:
        selected, detail = set_current_timeline(project, capture)
        if not selected:
            raise RuntimeError(describe_switch_failure(detail, "selecting preset capture"))
        item = capture.InsertFusionTitleIntoTimeline(preset["template_id"])
        if not item:
            raise RuntimeError("Resolve refused the installed subtitle template")
        comp = item.GetFusionCompByIndex(1)
        if not comp or comp.GetData("TEMPLATE_ID") != preset["template_id"]:
            raise RuntimeError("Resolve inserted a different template; refusing ambiguous preset")
        if not capture.Export(str(output), resolve.EXPORT_DRT):
            raise RuntimeError("Native preset capture export failed")
    finally:
        restored, detail = set_current_timeline(project, original)
        if not restored:
            raise RuntimeError(describe_switch_failure(detail, "restoring timeline after preset capture"))
        # Only delete the empty capture timeline created by this call, never a user timeline.
        if not pool.DeleteTimelines([capture]):
            raise RuntimeError(f"Preset capture cleanup refused; retained {capture.GetName()}")


def _inventory(timeline, edited_subtitle_track=None):
    """Compare track counts and item names, bounds and media IDs only.

    edited_subtitle_track is left out of the comparison when a call rewrites its
    captions; those are verified by decoding the re-export instead.
    """
    result = {}
    for kind in ("video", "audio", "subtitle"):
        tracks = []
        for index in range(1, int(timeline.GetTrackCount(kind) or 0) + 1):
            if kind == "subtitle" and index == edited_subtitle_track:
                tracks.append("edited")
                continue
            items = []
            for item in timeline.GetItemListInTrack(kind, index) or []:
                media = item.GetMediaPoolItem()
                items.append((item.GetName(), item.GetStart(), item.GetEnd(),
                              media.GetMediaId() if media else None))
            tracks.append(items)
        result[kind] = tracks
    return result


def _codec(node, request, default_error="Subtitle codec failed"):
    """Run one bridge operation and return its decoded JSON result."""
    completed = subprocess.run([node, str(BRIDGE)], input=json.dumps(request),
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=60, check=False)
    if completed.returncode:
        err = completed.stderr.strip() or default_error
        if "ERR_MODULE_NOT_FOUND" in err or "Cannot find package" in err:
            err = subtitle_codec_gap() or (
                f"{err} From {_ADVANCED} run: npm install --omit=dev --omit=optional"
            )
        raise RuntimeError(err)
    return json.loads(completed.stdout)


def _preflight(timeline, params):
    """Shared argument checks: (node, dry_run, track), or an error result."""
    node = shutil.which("node")
    if not node:
        return {"success": False, "error": "Node.js is required for the subtitle preset codec"}
    gap = subtitle_codec_gap()
    if gap:
        return {"success": False, "error": gap}
    # The dispatcher coerces strings before the safety-gated helper is entered.
    dry_run = params.get("dry_run", False)
    if not isinstance(dry_run, bool):
        return {"success": False, "error": "dry_run must be coerced to a boolean by the dispatcher"}
    track = params.get("track", 1)
    if isinstance(track, bool) or not isinstance(track, int) or not 1 <= track <= timeline.GetTrackCount("subtitle"):
        return {"success": False, "error": "Subtitle track index out of range"}
    return node, dry_run, track


def _revise(resolve, project, timeline, params, safe_dir, *, dry_run, build, check, report, edited_track=None):
    """Export, build(source, output, staging) a patched DRT, import it as a selected
    revision and check(readback, patch) Resolve's re-export of it. The original is
    never modified and stays active on any failure or preview."""
    name = params.get("revision_name") or f"{timeline.GetName()} - subtitles {uuid.uuid4().hex[:8]}"
    if any(project.GetTimelineByIndex(i).GetName() == name for i in range(1, project.GetTimelineCount() + 1)):
        return {"success": False, "error": "revision_name already exists"}
    staging = Path(safe_dir(str(ROOT / "logs" / "subtitle-live"))) / uuid.uuid4().hex
    staging.mkdir(parents=True, exist_ok=False)
    source, output = staging / "original.drt", staging / "revision.drt"
    original_active = project.GetCurrentTimeline()
    original_timecode = timeline.GetCurrentTimecode()
    before = _inventory(timeline, edited_track)
    imported = None
    succeeded = False
    result = None
    try:
        if not timeline.Export(str(source), resolve.EXPORT_DRT):
            raise RuntimeError("Native timeline export failed")
        patch = build(source, output, staging)
        # The codec's output file is private staging, removed after success.
        patch.pop("output", None)
        if dry_run:
            result = {"success": True, "dry_run": True, "executed": False, "patch": patch,
                      "restart_required": False}
            return result
        # Native imports remap IDs and carry the original media references.
        imported = project.GetMediaPool().ImportTimelineFromFile(str(output), {"importSourceClips": False})
        if not imported:
            raise RuntimeError("Resolve refused the patched native timeline")
        if _inventory(imported, edited_track) != before:
            raise RuntimeError("Imported edit differs in track counts, clip/caption names, bounds or media IDs")
        if not imported.SetName(name):
            raise RuntimeError("Failed to name subtitle revision")
        if imported.GetName() != name:
            raise RuntimeError("Subtitle revision name did not persist")
        # Re-export through Resolve to prove that it parsed and retained the
        # edit. The codec's own pre-import readback alone is insufficient.
        readback = staging / "resolve-readback.drt"
        if not imported.Export(str(readback), resolve.EXPORT_DRT):
            raise RuntimeError("Failed to re-export the imported subtitle revision")
        check(readback, patch)
        selected, detail = set_current_timeline(project, imported)
        if not selected:
            raise RuntimeError(describe_switch_failure(detail, "selecting subtitle revision"))
        warnings = []
        if original_timecode:
            if not imported.SetCurrentTimecode(original_timecode) or imported.GetCurrentTimecode() != original_timecode:
                warnings.append("Subtitle revision was selected, but its playhead could not be restored")
        succeeded = True
        result = {"success": True, "restart_required": False, "original_timeline": timeline.GetName(),
                  "timeline": imported.GetName(), "timeline_id": imported.GetUniqueId(),
                  "patch": patch, **report, "render_verified": False}
        if warnings:
            result["warnings"] = warnings
        return result
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        result = {"success": False, "error": str(exc), "restart_required": False,
                  "original_export": str(source),
                  "failed_revision": imported.GetName() if imported else None}
        return result
    finally:
        # A failed or preview operation must leave the user's working timeline active.
        if not succeeded:
            restored, detail = set_current_timeline(project, original_active)
            if not restored:
                # Do not silently claim that a failed call restored the session.
                # The original timeline is retained even if selection is refused.
                message = describe_switch_failure(detail, "restoring original timeline")
                logging.getLogger(__name__).error(message)
                if result is not None:
                    result.setdefault("warnings", []).append(message)
        if result is not None:
            if result.get("success"):
                try:
                    # This UUID directory belongs only to this operation.
                    shutil.rmtree(staging)
                    result["staging_retained"] = False
                except OSError as exc:
                    result.setdefault("warnings", []).append(f"Staging cleanup failed: {exc}")
                    result["staging_retained"] = True
                    result["staging_directory"] = str(staging)
            else:
                result["staging_retained"] = True
                result["staging_directory"] = str(staging)


def with_style(params):
    """Fill ``preset`` and ``inputs`` from the named ``style``. Explicit inputs win
    key by key, an explicit preset wins, and ``position`` is shorthand for inputs.position."""
    if params.get("save_style") is not None:
        caption_styles.check_name(params["save_style"])
    if params.get("style") is None and params.get("position") is None:
        return params
    style = caption_styles.find(params["style"]) if params.get("style") is not None else {"inputs": {}}
    inputs = params.get("inputs") or {}
    if not isinstance(inputs, dict):
        raise ValueError("inputs must be an object")
    merged = {**style["inputs"], **inputs}
    if params.get("position") is not None:
        merged["position"] = params["position"]
    filled = {**params, "inputs": merged}
    if style.get("preset") and not params.get("preset"):
        filled["preset"] = style["preset"]
    return filled


def _keep_style(params, result, preset, inputs):
    """Save the look a successful, non-preview call applied under params.save_style."""
    name = params.get("save_style")
    if name is None or not result.get("success") or result.get("dry_run"):
        return result
    try:
        caption_styles.save(name, {"preset": preset, "inputs": inputs})
    except (OSError, ValueError) as exc:
        return {**result, "warnings": [*result.get("warnings", []), f"Style {name!r} was not saved: {exc}"]}
    return {**result, "saved_style": name}


def set_subtitle_preset(resolve, project, timeline, params, safe_dir):
    """Create and select a verified revision; restore original on any failure."""
    checked = _preflight(timeline, params)
    if isinstance(checked, dict):
        return checked
    node, dry_run, track = checked
    try:
        params = with_style(params)
    except ValueError as exc:
        return {"success": False, "error": str(exc)}
    inputs = params.get("inputs", {})
    if not isinstance(inputs, dict):
        return {"success": False, "error": "inputs must be an object"}
    reference = params.get("preset_reference")
    if reference and not Path(reference).is_file():
        return {"success": False, "error": "preset_reference must be an existing native DRT export"}
    installed = None
    if params.get("preset") not in (None, "Word Highlight", "Lollipop") and not reference:
        try:
            installed = find_subtitle_preset(params["preset"], params.get("templates_archive"))
        except (OSError, ValueError) as exc:
            return {"success": False, "error": str(exc)}
        if dry_run:
            return {"success": False, "error": "Uncached installed preset capture needs a live temporary timeline; use preset_reference for a mutation-free dry run"}

    def build(source, output, staging):
        request = {"source": str(source), "output": str(output), "track": track, "inputs": inputs}
        if installed:
            captured = staging / "installed-title.drt"
            _capture_installed_preset(resolve, project, installed, captured)
            request.update(title_reference=str(captured), template_id=installed["template_id"])
        if reference:
            request.update(preset_reference=os.path.abspath(reference), reference_track=params.get("reference_track", 1))
        if params.get("preset") and not reference:
            request["preset"] = params["preset"]
        return _codec(node, request)

    def check(readback, patch):
        actual = _codec(node, {"operation": "inspect", "source": str(readback), "track": track},
                        "Imported preset readback failed")
        if actual.get("templateId") != patch.get("templateId") or actual.get("inputs") != patch.get("after"):
            raise RuntimeError("Resolve did not retain the requested subtitle controls")

    result = _revise(resolve, project, timeline, params, safe_dir, dry_run=dry_run, build=build, check=check, report={
        "verification": "resolve_reexport_preset_readback_and_live_edit_inventory",
        "verified_components": ["track_counts", "item_names", "item_bounds", "media_ids", "subtitle_preset_controls"],
        "unverified_components": ["markers", "grades", "other_fusion_compositions", "audio_content"]})
    return _keep_style(params, result, params.get("preset"), inputs)


def _caption_shape(captions):
    """What a caption write must preserve. Item IDs are remapped on import."""
    return [{"text": c["text"], "start": c["start"], "end": c["end"],
             "words": [(w["text"], w["start"], w["end"]) for w in c["words"]]} for c in captions]


def list_captions_live(resolve, timeline, params, safe_dir):
    """Decode one subtitle track's captions from a native export; mutates nothing."""
    checked = _preflight(timeline, {**params, "dry_run": False})
    if isinstance(checked, dict):
        return checked
    node, _, track = checked
    staging = Path(safe_dir(str(ROOT / "logs" / "subtitle-live"))) / uuid.uuid4().hex
    staging.mkdir(parents=True, exist_ok=False)
    try:
        source = staging / "original.drt"
        if not timeline.Export(str(source), resolve.EXPORT_DRT):
            return {"success": False, "error": "Native timeline export failed"}
        return {"success": True, "timeline": timeline.GetName(),
                **_codec(node, {"operation": "inspect_captions", "source": str(source), "track": track})}
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        return {"success": False, "error": str(exc)}
    finally:
        # This UUID directory belongs only to this read.
        shutil.rmtree(staging, ignore_errors=True)


def write_captions_live(resolve, project, timeline, params, safe_dir):
    """Replace/add/delete caption text and word timing as a verified revision, Resolve open.

    Same caption shape as advanced project_db write_captions (timeline frames, words
    tile each caption). A caption id is its start frame as a string, as list_captions_live
    reports it: Resolve issues fresh item IDs on every export.
    """
    checked = _preflight(timeline, params)
    if isinstance(checked, dict):
        return checked
    node, dry_run, track = checked
    edits = {key: params.get(key, []) for key in ("replace", "add", "delete")}
    if not all(isinstance(value, list) for value in edits.values()):
        return {"success": False, "error": "replace, add and delete must be lists"}
    template = params.get("template_caption_id", params.get("templateCaptionId"))

    def build(source, output, staging):
        request = {"operation": "write_captions", "source": str(source), "output": str(output),
                   "track": track, **edits}
        if template:
            request["templateCaptionId"] = template
        return _codec(node, request)

    def check(readback, patch):
        actual = _codec(node, {"operation": "inspect_captions", "source": str(readback), "track": track},
                        "Imported caption readback failed")
        if _caption_shape(actual.get("captions", [])) != _caption_shape(patch.get("captions", [])):
            raise RuntimeError("Resolve did not retain the requested caption text or word timing")

    return _revise(resolve, project, timeline, params, safe_dir, dry_run=dry_run, build=build, check=check,
                   edited_track=track, report={
                       "verification": "resolve_reexport_caption_readback_and_live_edit_inventory",
                       "verified_components": ["track_counts", "item_names", "item_bounds", "media_ids",
                                               "caption_text", "caption_bounds", "word_timing"],
                       "unverified_components": ["markers", "grades", "fusion_compositions", "audio_content"]})


def _paced(read, params):
    """(plan, summary) for the captions one ``inspect_captions`` read returned."""
    try:
        plan = pace_captions(read.get("captions", []), fps=read["fps"],
                             max_words=params.get("max_words", params.get("maxWords", 2)),
                             min_seconds=params.get("min_seconds", params.get("minSeconds", 0.17)),
                             fixes=params.get("fixes"), emphasis=params.get("emphasis"))
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(str(exc)) from exc
    before = len(read.get("captions", []))
    pacing = {"captions_before": before,
              "captions_after": before - len(plan["delete"]) + len(plan["captions"]),
              "max_words": plan["max_words"], "min_frames": plan["min_frames"],
              "short_captions": plan["short_captions"], "skipped": plan["skipped"]}
    if "unmatched_emphasis" in plan:
        pacing["unmatched_emphasis"] = plan["unmatched_emphasis"]
    return plan, pacing


def pace_captions_live(resolve, project, timeline, params, safe_dir):
    """Split a subtitle track into captions of one or two words, as one verified revision.

    Reads the track, plans with ``caption_pacing.pace_captions`` and hands the
    delete/add lists to ``write_captions_live``. Word times are estimated from
    letter count inside each original caption; caption bounds are kept.
    """
    read = list_captions_live(resolve, timeline, params, safe_dir)
    if not read.get("success"):
        return read
    try:
        plan, pacing = _paced(read, params)
    except ValueError as exc:
        return {"success": False, "error": str(exc)}
    if not plan["delete"]:
        return {"success": True, "changed": False, "timeline": read.get("timeline"), "pacing": pacing}
    written = write_captions_live(resolve, project, timeline,
                                  {**params, "delete": plan["delete"], "add": plan["captions"], "replace": []},
                                  safe_dir)
    return {**written, "pacing": pacing}


_ONE_REVISION_PRESETS = (None, "Word Highlight", "Lollipop")


def _wait_for_captions(timeline, wait_seconds, sleep, step=2):
    """Captions on subtitle track 1 once their count stops changing; 0 when none show in time.

    CreateSubtitlesFromAudio returns about a second after it starts; the track
    shows up later (about 30 s for a 10 s clip on Studio 21.1.1.10).
    """
    seen, waited = 0, 0
    while waited < wait_seconds:
        sleep(step)
        waited += step
        count = len(timeline.GetItemListInTrack("subtitle", 1) or []) if timeline.GetTrackCount("subtitle") else 0
        if count and count == seen:
            return count
        seen = count
    return 0


def caption_live(resolve, project, timeline, params, safe_dir, *, transcribe, sleep=time.sleep):
    """Captions in one call: transcribe when the timeline has none, then style and
    pace them as ONE verified revision.

    ``transcribe()`` starts Resolve's auto captions. The style edit and the caption
    edit are chained on the exported timeline, so Resolve imports a single revision
    and both are read back from its re-export.
    """
    transcribed = False
    if not timeline.GetTrackCount("subtitle"):
        if params.get("dry_run"):
            return {"success": False, "error": "dry_run needs a subtitle track: a preview does not start a transcription"}
        started = transcribe()
        wait = params.get("wait_seconds", params.get("waitSeconds", 180))
        if not _wait_for_captions(timeline, wait, sleep):
            return {"success": False, "transcription": started,
                    "error": f"No captions appeared within {wait} s of starting the transcription"}
        transcribed = True
    checked = _preflight(timeline, params)
    if isinstance(checked, dict):
        return checked
    node, dry_run, track = checked
    try:
        styled = with_style(params)
    except ValueError as exc:
        return {"success": False, "error": str(exc)}
    inputs, preset = styled.get("inputs") or {}, styled.get("preset")
    if preset not in _ONE_REVISION_PRESETS:
        return {"success": False, "error": f"caption_live styles with the bundled presets only. Apply {preset!r} with "
                                           "set_subtitle_preset first, then call caption_live without a preset"}
    restyle = bool(inputs or preset)
    pacing = {}

    def build(source, output, staging):
        current, patch = source, {}
        if restyle:
            current = staging / "styled.drt"
            request = {"source": str(source), "output": str(current), "track": track, "inputs": inputs}
            if preset:
                request["preset"] = preset
            done = _codec(node, request)
            patch["style"] = {"templateId": done.get("templateId"), "after": done.get("after")}
        read = _codec(node, {"operation": "inspect_captions", "source": str(current), "track": track})
        plan, summary = _paced(read, params)
        pacing.update(summary)
        if plan["delete"]:
            written = _codec(node, {"operation": "write_captions", "source": str(current), "output": str(output),
                                    "track": track, "delete": plan["delete"], "add": plan["captions"], "replace": []})
            patch["captions"] = written.get("captions", [])
        else:
            shutil.copyfile(str(current), output)
            patch["captions"] = read.get("captions", [])
        return patch

    def check(readback, patch):
        actual = _codec(node, {"operation": "inspect_captions", "source": str(readback), "track": track},
                        "Imported caption readback failed")
        if _caption_shape(actual.get("captions", [])) != _caption_shape(patch.get("captions", [])):
            raise RuntimeError("Resolve did not retain the requested caption text or word timing")
        if restyle:
            kept = _codec(node, {"operation": "inspect", "source": str(readback), "track": track},
                          "Imported preset readback failed")
            if kept.get("templateId") != patch["style"]["templateId"] or kept.get("inputs") != patch["style"]["after"]:
                raise RuntimeError("Resolve did not retain the requested subtitle controls")

    verified = ["track_counts", "item_names", "item_bounds", "media_ids", "caption_text", "caption_bounds", "word_timing"]
    result = _revise(resolve, project, timeline, params, safe_dir, dry_run=dry_run, build=build, check=check,
                     edited_track=track, report={
                         "verification": "resolve_reexport_caption_and_preset_readback_and_live_edit_inventory",
                         "verified_components": verified + (["subtitle_preset_controls"] if restyle else []),
                         "unverified_components": ["markers", "grades", "fusion_compositions", "audio_content"]})
    result = _keep_style(params, result, preset, inputs) if restyle else result
    return {**result, "pacing": pacing, "transcribed": transcribed, "style": params.get("style")}
