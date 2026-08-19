"""Generic text-alignment helpers shared by every field comparison:
normalizing text for fuzzy matching, diffing two strings word-by-word, and
aligning two ordered lists of text blocks (e.g. paragraphs, list items).
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass

_PUNCT_RE = re.compile(r"[^\w\s']", re.UNICODE)
_WS_RE = re.compile(r"\s+")

_QUOTE_MAP = str.maketrans({
    "‘": "'", "’": "'", "“": '"', "”": '"',
    "–": "-", "—": "-", " ": " ",
})


def normalize(text: str) -> str:
    text = text.translate(_QUOTE_MAP).lower()
    text = _WS_RE.sub(" ", text).strip()
    text = _PUNCT_RE.sub("", text)
    return text


def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, normalize(a), normalize(b), autojunk=False).ratio()


def word_level_diff(old_text: str, new_text: str) -> list[tuple[str, str]]:
    """Return a list of (tag, text) ops ("equal"/"delete"/"insert") turning
    old_text into new_text, word by word."""
    old_words = old_text.split(" ")
    new_words = new_text.split(" ")
    matcher = difflib.SequenceMatcher(None, old_words, new_words, autojunk=False)
    ops: list[tuple[str, str]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            ops.append(("equal", " ".join(old_words[i1:i2])))
        elif tag == "delete":
            ops.append(("delete", " ".join(old_words[i1:i2])))
        elif tag == "insert":
            ops.append(("insert", " ".join(new_words[j1:j2])))
        elif tag == "replace":
            ops.append(("delete", " ".join(old_words[i1:i2])))
            ops.append(("insert", " ".join(new_words[j1:j2])))
    return ops


@dataclass
class AlignedItem:
    status: str  # "same" | "modified" | "new" | "removed"
    old_text: str | None = None
    new_text: str | None = None


def _pair_blocks(
    old_slice: list[str], new_slice: list[str], threshold: float
) -> tuple[list[tuple[str, str]], list[str], list[str]]:
    candidates = []
    for oi, old_block in enumerate(old_slice):
        for ni, new_block in enumerate(new_slice):
            candidates.append((similarity(old_block, new_block), oi, ni))
    candidates.sort(key=lambda item: -item[0])

    used_old: set[int] = set()
    used_new: set[int] = set()
    pairs: list[tuple[str, str]] = []
    for ratio, oi, ni in candidates:
        if ratio < threshold:
            break
        if oi in used_old or ni in used_new:
            continue
        used_old.add(oi)
        used_new.add(ni)
        pairs.append((old_slice[oi], new_slice[ni]))

    leftover_old = [b for i, b in enumerate(old_slice) if i not in used_old]
    leftover_new = [b for i, b in enumerate(new_slice) if i not in used_new]
    return pairs, leftover_old, leftover_new


def align_blocks(
    old_list: list[str], new_list: list[str], threshold: float = 0.5
) -> list[AlignedItem]:
    """Align two ordered lists of text blocks, in order. Unlike a plain diff,
    every input block shows up in the output exactly once: identical blocks
    as "same", edited-but-recognizable blocks as "modified" (paired up),
    and anything left over as "new" or "removed"."""

    norm_old = [normalize(b) for b in old_list]
    norm_new = [normalize(b) for b in new_list]
    matcher = difflib.SequenceMatcher(None, norm_old, norm_new, autojunk=False)

    items: list[AlignedItem] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        old_slice = old_list[i1:i2]
        new_slice = new_list[j1:j2]
        if tag == "equal":
            for old_b, new_b in zip(old_slice, new_slice):
                items.append(AlignedItem("same", old_text=old_b, new_text=new_b))
        elif tag == "delete":
            for old_b in old_slice:
                items.append(AlignedItem("removed", old_text=old_b))
        elif tag == "insert":
            for new_b in new_slice:
                items.append(AlignedItem("new", new_text=new_b))
        elif tag == "replace":
            pairs, leftover_old, leftover_new = _pair_blocks(old_slice, new_slice, threshold)
            # keep pairs in their original relative order rather than
            # best-match order, so the report reads top-to-bottom
            pair_order = sorted(pairs, key=lambda p: new_slice.index(p[1]))
            for old_b, new_b in pair_order:
                items.append(AlignedItem("modified", old_text=old_b, new_text=new_b))
            for old_b in leftover_old:
                items.append(AlignedItem("removed", old_text=old_b))
            for new_b in leftover_new:
                items.append(AlignedItem("new", new_text=new_b))

    return items


def diff_field(old_text: str | None, new_text: str | None) -> AlignedItem | None:
    """Compare a single labeled field (e.g. 'Page Title') that exists at
    most once on each side, so there's no ambiguity about what to compare
    it to — unlike align_blocks, no similarity threshold is needed here;
    any difference at all just means the field was edited. Returns None if
    both sides are empty."""
    old_text = (old_text or "").strip()
    new_text = (new_text or "").strip()
    if not old_text and not new_text:
        return None
    if not old_text:
        return AlignedItem("new", new_text=new_text)
    if not new_text:
        return AlignedItem("removed", old_text=old_text)
    if normalize(old_text) == normalize(new_text):
        return AlignedItem("same", old_text=old_text, new_text=new_text)
    return AlignedItem("modified", old_text=old_text, new_text=new_text)
