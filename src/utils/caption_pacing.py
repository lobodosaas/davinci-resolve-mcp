"""Re-pace subtitle captions into short captions (one or two words at a time).

Pure planning: takes the captions ``list_captions_live`` returns and gives back
the delete/add lists ``write_captions_live`` takes. No Resolve access.

Word time inside a caption is an estimate: the caption's frames are shared by
letter count. Resolve's own auto-caption word times are not used, because they
often give a word one or two frames.
"""
from typing import Any, Dict, List, Optional, Sequence


def _letters(word: str) -> int:
    return max(1, sum(1 for ch in word if ch.isalnum()))


def _word_frames(words: Sequence[str], frames: int) -> List[int]:
    """Share ``frames`` between words by letter count, every word at least one frame."""
    total = sum(_letters(w) for w in words)
    bounds, seen = [], 0
    for word in words:
        seen += _letters(word)
        bounds.append(round(frames * seen / total))
    for i in range(len(bounds)):  # strictly increasing from the left
        bounds[i] = max(bounds[i], (bounds[i - 1] if i else 0) + 1)
    bounds[-1] = frames
    for i in range(len(bounds) - 2, -1, -1):  # and from the right
        bounds[i] = min(bounds[i], bounds[i + 1] - 1)
    return [b - (bounds[i - 1] if i else 0) for i, b in enumerate(bounds)]


def _groups(frames: Sequence[int], max_words: int, min_frames: int) -> List[int]:
    """Sizes of consecutive word groups.

    As many groups as possible while every group lasts ``min_frames``. When no
    grouping reaches that, the one whose shortest group is longest.
    """
    n = len(frames)
    span = lambda i, j: sum(frames[i:j])  # noqa: E731
    most: List[Optional[int]] = [0] + [None] * n       # most groups, all long enough
    most_cut = [0] * (n + 1)
    best = [(float("inf"), 0)] + [(-1.0, 0)] * n        # (shortest group, groups)
    best_cut = [0] * (n + 1)
    for j in range(1, n + 1):
        for i in range(max(0, j - max_words), j):
            length = span(i, j)
            if most[i] is not None and length >= min_frames and (most[j] is None or most[i] + 1 > most[j]):
                most[j], most_cut[j] = most[i] + 1, i
            candidate = (min(best[i][0], length), best[i][1] + 1)
            if candidate > best[j]:
                best[j], best_cut[j] = candidate, i
    cuts = most_cut if most[n] is not None else best_cut
    sizes, j = [], n
    while j:
        sizes.append(j - cuts[j])
        j = cuts[j]
    return sizes[::-1]


def pace_captions(captions: Sequence[Dict[str, Any]], *, fps: float, max_words: int = 2,
                  min_seconds: float = 0.17, fixes: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Plan the split of every caption into captions of at most ``max_words`` words.

    ``fixes`` replaces text inside each caption first (auto captions get names
    wrong). A caption with fewer frames than words is left alone and reported.
    """
    if not isinstance(max_words, int) or isinstance(max_words, bool) or max_words < 1:
        raise ValueError("max_words must be an integer of at least 1")
    if not isinstance(fps, (int, float)) or isinstance(fps, bool) or fps <= 0:
        raise ValueError("fps must be a positive number")
    if not isinstance(min_seconds, (int, float)) or isinstance(min_seconds, bool) or min_seconds < 0:
        raise ValueError("min_seconds must be zero or more")
    min_frames = round(min_seconds * fps)
    out: List[Dict[str, Any]] = []
    delete: List[str] = []
    skipped: List[Dict[str, str]] = []
    short: List[Dict[str, Any]] = []
    for caption in captions:
        text = str(caption["text"])
        for old, new in (fixes or {}).items():
            text = text.replace(old, new)
        words = text.split()
        start, end = int(caption["start"]), int(caption["end"])
        if not words:
            skipped.append({"id": str(caption["id"]), "reason": "no words"})
            continue
        if end - start < len(words):
            skipped.append({"id": str(caption["id"]), "reason": "fewer frames than words"})
            continue
        frames = _word_frames(words, end - start)
        delete.append(str(caption["id"]))
        cursor, index = start, 0
        for size in _groups(frames, max_words, min_frames):
            timed = []
            for word, length in zip(words[index:index + size], frames[index:index + size]):
                timed.append({"text": word, "start": cursor, "end": cursor + length})
                cursor += length
            index += size
            piece = {"text": " ".join(w["text"] for w in timed), "start": timed[0]["start"],
                     "end": timed[-1]["end"], "words": timed}
            out.append(piece)
            if piece["end"] - piece["start"] < min_frames:
                short.append({"text": piece["text"], "start": piece["start"],
                              "frames": piece["end"] - piece["start"]})
    return {"captions": out, "delete": delete, "skipped": skipped, "short_captions": short,
            "max_words": max_words, "min_frames": min_frames}
