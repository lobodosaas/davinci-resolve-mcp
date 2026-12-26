"""Cut intermediate representation (Cut-IR) and the mechanical (Pass-1) detector.

The Cut-IR is the typed contract between a timestamped transcript and concrete,
governed timeline operations. Producers emit Cuts; an executor (a later phase)
consumes them as governed, versioned edits; a review UI shows them. This module
provides the schema plus the deterministic Pass-1 detector — filler words, long
pauses, and repeated lines — with no LLM. The semantic Pass-2 and the timeline
executor are separate, later phases of the Cut-IR program.

A Cut:
    {
      "kind": "filler" | "long_pause" | "stammer" | "false_start" | "semantic",
      "span": {"start": <frame>, "end": <frame>},
      "action": "lift" | "ripple_delete" | "keep" | "reorder" | "swap",
      "confidence": 0.0..1.0,
      "rationale": str,
      "evidence": {...},
    }
"""
from typing import Any, Dict, List, Optional, Tuple

# Common English fillers (single tokens and short phrases).
FILLER_WORDS = {
    "um", "uh", "er", "ah", "eh", "hmm", "mm", "uhh", "umm",
    "like", "so", "well", "right", "okay", "ok",
}
FILLER_PHRASES = {"you know", "i mean", "sort of", "kind of", "you see"}

# Portuguese hesitation sounds only. "um" is the article and the number, "é" is
# the verb: both are words there, so neither is listed.
PT_FILLER_WORDS = {
    "ah", "ahn", "ahm", "ã", "ãh", "hã", "hãã", "hum", "humm", "hm", "hmm", "mm",
    "eh", "éé", "ééé", "uh", "uhm",
}

#: language -> (filler words, filler phrases)
FILLERS = {"en": (FILLER_WORDS, FILLER_PHRASES), "pt": (PT_FILLER_WORDS, frozenset())}


def _fillers(language: str):
    if language not in FILLERS:
        raise ValueError(f"Unknown language {language!r}. Known: {', '.join(sorted(FILLERS))}")
    return FILLERS[language]


def make_cut(
    kind: str,
    start: Optional[int],
    end: Optional[int],
    action: str,
    confidence: float,
    rationale: str,
    evidence: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    return {
        "kind": kind,
        "span": {"start": start, "end": end},
        "action": action,
        "confidence": round(float(confidence), 2),
        "rationale": rationale,
        "evidence": evidence or {},
    }


def _norm(text: str) -> str:
    return (text or "").strip().lower().strip(".,!?;:")


def _is_filler_only(text: str, language: str = "en") -> bool:
    words, phrases = _fillers(language)
    low = _norm(text)
    if not low:
        return False
    if low in phrases:
        return True
    tokens = [t.strip(".,!?;:…") for t in low.split()]
    tokens = [t for t in tokens if t]
    return bool(tokens) and all(t in words for t in tokens)


def detect_cuts_pass1(
    cues: List[Dict[str, Any]],
    *,
    long_pause_frames: int = 48,
    language: str = "en",
    span: Optional[Tuple[int, int]] = None,
    pad_frames: int = 0,
) -> List[Dict[str, Any]]:
    """Mechanical Pass-1 detection over timestamped cues.

    cues: list of {"text", "start", "end"} in frames. Returns a list of Cuts.
    language picks the filler words. span is the timeline's (start, end) frames:
    with it, silence before the first line and after the last one is proposed
    like any other long pause. pad_frames keeps that many frames of a pause on
    each side that touches speech; a pause the padding uses up is not proposed.
    """
    _fillers(language)
    cuts: List[Dict[str, Any]] = []

    def pause(begin, finish, rationale, *, after_speech=True, before_speech=True):
        frames = finish - begin
        cut_from = begin + (pad_frames if after_speech else 0)
        cut_to = finish - (pad_frames if before_speech else 0)
        if frames <= long_pause_frames or cut_to <= cut_from:
            return
        evidence = {"frames": frames}
        if pad_frames:
            evidence["kept_frames"] = frames - (cut_to - cut_from)
        cuts.append(make_cut("long_pause", cut_from, cut_to, "lift", 0.5, rationale.format(frames=frames), evidence))

    timed = [c for c in cues if c.get("start") is not None and c.get("end") is not None]
    if span and timed:
        pause(span[0], timed[0]["start"], "Silence of {frames} frames before the first line", after_speech=False)
    for i, cue in enumerate(cues):
        text = (cue.get("text") or "").strip()
        start, end = cue.get("start"), cue.get("end")

        if _is_filler_only(text, language):
            cuts.append(make_cut(
                "filler", start, end, "lift", 0.8,
                f"Filler-only cue: {text!r}", {"text": text},
            ))

        if i > 0:
            prev_text = (cues[i - 1].get("text") or "").strip()
            if _norm(prev_text) and _norm(text) == _norm(prev_text):
                cuts.append(make_cut(
                    "stammer", start, end, "lift", 0.6,
                    f"Repeated line: {text!r}", {"text": text},
                ))
            prev_end = cues[i - 1].get("end")
            if prev_end is not None and start is not None:
                pause(prev_end, start, "Pause of {frames} frames before " + repr(text).replace("{", "{{").replace("}", "}}"))
    if span and timed:
        pause(timed[-1]["end"], span[1], "Silence of {frames} frames after the last line", before_speech=False)
    return cuts


def build_cut_list(
    cues: List[Dict[str, Any]],
    *,
    long_pause_frames: int = 48,
    language: str = "en",
    span: Optional[Tuple[int, int]] = None,
    ripple: bool = False,
    pad_frames: int = 0,
) -> Dict[str, Any]:
    """Run Pass-1 and wrap the result as a (dry-run) CutList.

    ripple marks every cut ripple_delete, so applying it closes the gap.
    """
    cuts = detect_cuts_pass1(cues, long_pause_frames=long_pause_frames, language=language, span=span,
                             pad_frames=pad_frames)
    if ripple:
        for cut in cuts:
            cut["action"] = "ripple_delete"
    return {
        "cuts": cuts,
        "cut_count": len(cuts),
        "basis_cue_count": len(cues),
        "long_pause_frames": long_pause_frames,
        "pad_frames": pad_frames,
        "pass": "mechanical",
        "note": "Dry-run proposal. Review before applying; no edits were made.",
    }
