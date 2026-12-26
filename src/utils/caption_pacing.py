"""Re-pace subtitle captions into short captions (one or two words at a time).

Pure planning: takes the captions ``list_captions_live`` returns and gives back
the delete/add lists ``write_captions_live`` takes. No Resolve access.

A caption is split where Resolve heard each word start, when the caption
carries usable word times. Otherwise its frames are shared by letter count.

Emphasis (measured on the Word Highlight preset, Studio 21.1.1.10): Resolve
highlights the last listed word that has started, while it has not ended. So a
word that ended before its caption shows stays in the text colour ("muted"),
and one word covering the whole caption stays in the highlight colour.

A weak caption joins the caption it touches, the one after it first: one too
short to read, or a lone emphasised connective (a highlighted "de" on its own
reads as a mistake). The join may cross the original caption boundary.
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


def _spoken_frames(heard: Sequence[Any], count: int, start: int, end: int) -> Optional[List[int]]:
    """Frames per word from Resolve's word starts; None when they cannot be used."""
    if len(heard) != count:
        return None
    try:
        bounds = [start, *(round(float(w["start"])) for w in heard[1:]), end]
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if any(b <= a for a, b in zip(bounds, bounds[1:])):
        return None
    return [b - a for a, b in zip(bounds, bounds[1:])]


def _norm(word: str) -> str:
    return "".join(ch for ch in word.casefold() if ch.isalnum())


def _emphasis_flags(word_lists: Sequence[Sequence[str]], emphasis: Sequence[str]):
    """One flag per word. A phrase may run across caption boundaries."""
    flat = [_norm(word) for words in word_lists for word in words]
    flags, unmatched = [False] * len(flat), []
    for entry in emphasis:
        phrase = [part for part in map(_norm, entry.split()) if part]
        hits = [i for i in range(len(flat) - len(phrase) + 1) if phrase and flat[i:i + len(phrase)] == phrase]
        for i in hits:
            flags[i:i + len(phrase)] = [True] * len(phrase)
        if not hits:
            unmatched.append(entry)
    return flags, unmatched


def _groups(frames: Sequence[int], max_words: int, min_frames: int,
            lit: Optional[Sequence[bool]] = None) -> List[int]:
    """Sizes of consecutive word groups.

    As many groups as possible while every group lasts ``min_frames``. When no
    grouping reaches that, the one whose shortest group is longest. With ``lit``
    (emphasised words), a group never has a plain word after an emphasised one.
    """
    n = len(frames)
    span = lambda i, j: sum(frames[i:j])  # noqa: E731
    most: List[Optional[int]] = [0] + [None] * n       # most groups, all long enough
    most_cut = [0] * (n + 1)
    best = [(float("inf"), 0)] + [(-1.0, 0)] * n        # (shortest group, groups)
    best_cut = [0] * (n + 1)
    for j in range(1, n + 1):
        for i in range(max(0, j - max_words), j):
            if lit and any(a and not b for a, b in zip(lit[i:j], lit[i + 1:j])):
                continue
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


def _weak(piece: Dict[str, Any], min_frames: int) -> bool:
    if sum(piece["lengths"]) < min_frames:
        return True
    word = _norm(piece["words"][0])
    return len(piece["words"]) == 1 and bool(piece["lit"] and piece["lit"][0]) and len(word) <= 2 and word.isalpha()


def _join_weak(pieces: List[Dict[str, Any]], max_words: int, min_frames: int) -> List[Dict[str, Any]]:
    """Merge each weak piece into the piece it touches: the next one first, then the previous."""
    def joined(a, b):
        lit = (a["lit"] or []) + (b["lit"] or [])
        if a["start"] + sum(a["lengths"]) != b["start"] or len(a["words"]) + len(b["words"]) > max_words:
            return None
        if any(first and not second for first, second in zip(lit, lit[1:])):
            return None  # a plain word after an emphasised one blanks the highlight
        return {"words": a["words"] + b["words"], "lengths": a["lengths"] + b["lengths"],
                "start": a["start"], "lit": lit if a["lit"] is not None else None}

    i = 0
    while i < len(pieces):
        if _weak(pieces[i], min_frames):
            after = joined(pieces[i], pieces[i + 1]) if i + 1 < len(pieces) else None
            before = joined(pieces[i - 1], pieces[i]) if i and not after else None
            if after:
                pieces[i:i + 2] = [after]
                continue  # the joined piece may still be weak
            if before:
                pieces[i - 1:i + 1] = [before]
                continue
        i += 1
    return pieces


def pace_captions(captions: Sequence[Dict[str, Any]], *, fps: float, max_words: int = 2,
                  min_seconds: float = 0.17, fixes: Optional[Dict[str, str]] = None,
                  emphasis: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Plan the split of every caption into captions of at most ``max_words`` words.

    ``fixes`` replaces text inside each caption first (auto captions get names
    wrong). A caption with fewer frames than words is left alone and reported.

    ``emphasis`` lists the words or phrases to show in the highlight colour; every
    other word is muted. Matching ignores case and punctuation. Leave it out to
    keep the usual spoken-word highlight.
    """
    if not isinstance(max_words, int) or isinstance(max_words, bool) or max_words < 1:
        raise ValueError("max_words must be an integer of at least 1")
    if not isinstance(fps, (int, float)) or isinstance(fps, bool) or fps <= 0:
        raise ValueError("fps must be a positive number")
    if not isinstance(min_seconds, (int, float)) or isinstance(min_seconds, bool) or min_seconds < 0:
        raise ValueError("min_seconds must be zero or more")
    if emphasis is not None and (isinstance(emphasis, str) or not all(isinstance(e, str) for e in emphasis)):
        raise ValueError("emphasis must be a list of words or phrases")
    min_frames = round(min_seconds * fps)
    pieces: List[Dict[str, Any]] = []
    delete: List[str] = []
    skipped: List[Dict[str, str]] = []
    short: List[Dict[str, Any]] = []
    word_lists = []
    for caption in captions:
        text = str(caption["text"])
        for old, new in (fixes or {}).items():
            text = text.replace(old, new)
        word_lists.append(text.split())
    flags, unmatched = _emphasis_flags(word_lists, emphasis) if emphasis is not None else (None, [])
    seen = 0
    for caption, words in zip(captions, word_lists):
        lit = flags[seen:seen + len(words)] if flags is not None else None
        seen += len(words)
        start, end = int(caption["start"]), int(caption["end"])
        if not words:
            skipped.append({"id": str(caption["id"]), "reason": "no words"})
            continue
        if end - start < len(words):
            skipped.append({"id": str(caption["id"]), "reason": "fewer frames than words"})
            continue
        frames = (_spoken_frames(caption.get("words") or [], len(words), start, end)
                  or _word_frames(words, end - start))
        delete.append(str(caption["id"]))
        cursor, index = start, 0
        for size in _groups(frames, max_words, min_frames, lit):
            lengths = frames[index:index + size]
            pieces.append({"words": words[index:index + size], "lengths": lengths, "start": cursor,
                           "lit": lit[index:index + size] if lit is not None else None})
            cursor += sum(lengths)
            index += size
    out: List[Dict[str, Any]] = []
    for joined in _join_weak(pieces, max_words, min_frames):
        group, piece_start, cursor = joined["words"], joined["start"], joined["start"]
        timed = []
        for word, length in zip(group, joined["lengths"]):
            timed.append({"text": word, "start": cursor, "end": cursor + length})
            cursor += length
        if joined["lit"] is not None:
            plain = [w for w, on in zip(group, joined["lit"]) if not on]
            muted_end = max(piece_start, 0.5)  # frame 0 has nothing before it
            timed = [{"text": w, "start": muted_end - 0.5, "end": muted_end} for w in plain]
            if len(plain) < len(group):  # emphasised words light up together, as one word
                timed.append({"text": " ".join(group[len(plain):]), "start": piece_start, "end": cursor})
        piece = {"text": " ".join(group), "start": piece_start, "end": cursor, "words": timed}
        out.append(piece)
        if piece["end"] - piece["start"] < min_frames:
            short.append({"text": piece["text"], "start": piece["start"],
                          "frames": piece["end"] - piece["start"]})
    plan = {"captions": out, "delete": delete, "skipped": skipped, "short_captions": short,
            "max_words": max_words, "min_frames": min_frames}
    if emphasis is not None:
        plan["unmatched_emphasis"] = unmatched
    return plan
