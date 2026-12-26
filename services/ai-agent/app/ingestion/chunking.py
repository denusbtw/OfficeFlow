"""Heading-aware chunking. Chunks never cross a heading, so every chunk carries
the section it came from for citations. The algorithm is versioned: a change
must bump CHUNKING_VERSION and re-index."""

import re
from dataclasses import dataclass

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^(`{3,}|~{3,})")


@dataclass
class Piece:
    section: str
    text: str


def _sections(text: str) -> list[tuple[str, str]]:
    path: list[str] = []
    out: list[tuple[str, list[str]]] = [("", [])]
    fence_char: str | None = None
    fence_len = 0
    for line in text.split("\n"):
        stripped = line.strip()
        fm = _FENCE.match(stripped)
        if fm:
            marker = fm[1]
            if fence_char is None:
                fence_char, fence_len = marker[0], len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len and stripped == marker:
                fence_char, fence_len = None, 0
            out[-1][1].append(line)
            continue
        if fence_char is None:
            m = _HEADING.match(stripped)
            if m:
                level = len(m[1])
                path = path[: level - 1] + [m[2].strip()]
                out.append((" > ".join(path)[:300], []))
                continue
        out[-1][1].append(line)
    return [(sec, "\n".join(lines).strip()) for sec, lines in out if "\n".join(lines).strip()]


def _split_long(paragraph: str, size: int) -> list[str]:
    if len(paragraph) <= size:
        return [paragraph]
    parts, cur = [], ""
    for sent in re.split(r"(?<=[.!?;])\s+", paragraph):
        while len(sent) > size:  # no sentence boundary at all: hard cut
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(sent[:size])
            sent = sent[size:]
        if len(cur) + len(sent) + 1 > size and cur:
            parts.append(cur)
            cur = sent
        else:
            cur = f"{cur} {sent}".strip()
    if cur:
        parts.append(cur)
    return parts


def _trim_tail(text: str, max_len: int) -> str:
    if max_len <= 0 or not text:
        return ""
    tail = text[-max_len:]
    if len(text) > max_len and " " in tail:
        tail = tail[tail.find(" ") + 1 :]
    return tail.strip()


def chunk(text: str, size: int, overlap: int) -> list[Piece]:
    pieces: list[Piece] = []
    for section, body in _sections(text):
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        units = [u for p in paragraphs for u in _split_long(p, size)]
        cur = ""
        for u in units:
            if cur and len(cur) + len(u) + 2 > size:
                pieces.append(Piece(section, cur))
                max_tail = min(overlap, max(0, size - len(u) - 2)) if overlap else 0
                tail = _trim_tail(cur, max_tail)
                if tail and len(tail) + len(u) + 2 <= size:
                    cur = f"{tail}\n\n{u}".strip()
                else:
                    cur = u
            else:
                cur = f"{cur}\n\n{u}".strip()
        if cur:
            pieces.append(Piece(section, cur))
    return pieces
