"""SilverBullet Markdown helpers: frontmatter, tags, links, protected segments.

Everything here edits text *minimally*: frontmatter keys are changed line by
line so the user's own formatting (e.g. ``tags: uol, compsci`` as one comma
string) survives untouched.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Any

import yaml

_FM = re.compile(r"\A---[ \t]*\r?\n(.*?)^---[ \t]*(?:\r?\n|\Z)", re.DOTALL | re.MULTILINE)
_KEY_LINE = re.compile(r"^([A-Za-z0-9_][A-Za-z0-9_.-]*)[ \t]*:(.*)$")
_FENCE_OPEN = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
WIKI_LINK = re.compile(r"\[\[([^\[\]]+?)\]\]")
# SilverBullet hashtags: '#' at start or after whitespace/punctuation, not a heading.
HASHTAG = re.compile(r"(?:(?<=^)|(?<=[\s(,;]))#([^\s#\[\](){}<>,;.!?:\"'`]+)", re.MULTILINE)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_URL = re.compile(r"https?://\S+")


def split_frontmatter(text: str) -> tuple[str | None, str]:
    """``(frontmatter_text_without_dashes, body)``; ``None`` when there is none."""
    m = _FM.match(text)
    if not m:
        return None, text
    return m.group(1), text[m.end() :]


def parse_frontmatter(text: str) -> dict[str, Any]:
    fm, _ = split_frontmatter(text)
    if not fm:
        return {}
    try:
        data = yaml.safe_load(fm)
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _key_span(lines: list[str], key: str) -> tuple[int, int] | None:
    """Line range [start, end) of a top-level key, including indented continuation lines."""
    for i, line in enumerate(lines):
        m = _KEY_LINE.match(line)
        if m and m.group(1) == key:
            j = i + 1
            # Continuations: indented lines, or "- item" block-list entries (may be unindented).
            while (
                j < len(lines)
                and lines[j].strip()
                and (lines[j][:1] in (" ", "\t") or lines[j].startswith("-"))
            ):
                j += 1
            return i, j
    return None


def _yaml_scalar(value: str) -> str:
    """Render a string the way a human would write it, quoting only when needed."""
    dumped = yaml.safe_dump(value, default_flow_style=True, allow_unicode=True).strip()
    if dumped.endswith("\n..."):
        dumped = dumped[:-4].strip()
    return dumped.removesuffix("...").strip()


def set_frontmatter_lines(text: str, key: str, new_lines: list[str] | None) -> str:
    """Replace (or remove with ``None``) a top-level key; adds frontmatter if missing."""
    fm, body = split_frontmatter(text)
    if fm is None:
        if new_lines is None:
            return text
        return "---\n" + "\n".join(new_lines) + "\n---\n" + text
    lines = fm.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    span = _key_span(lines, key)
    if span is None:
        if new_lines is None:
            return text
        lines.extend(new_lines)
    else:
        lines[span[0] : span[1]] = new_lines or []
    if not lines:  # last key removed: drop the empty frontmatter block
        return body
    return "---\n" + "\n".join(lines) + ("\n" if lines else "") + "---\n" + body


def set_frontmatter_value(text: str, key: str, value: str | None) -> str:
    """Set ``key: value`` (a plain string) or remove the key (``None``)."""
    if value is None:
        return set_frontmatter_lines(text, key, None)
    return set_frontmatter_lines(text, key, [f"{key}: {_yaml_scalar(value)}"])


def normalize_tag(tag: str) -> str:
    t = str(tag).strip().lstrip("#").strip().lower()
    t = re.sub(r"\s+", "-", t)
    return re.sub(r"[^\w/-]", "", t).strip("-/")


def flag_value(text: str, key: str) -> str:
    """The agent flag (``fix``/``fixing``/``off``) from the frontmatter, normalised.

    YAML 1.1 reads a bare ``off``/``no``/``false`` as a boolean, so map those back.
    """
    raw = parse_frontmatter(text).get(key)
    if raw is False:
        return "off"
    if raw is None or raw is True:
        return ""
    return str(raw).strip().lower()


def frontmatter_tags(text: str) -> list[str]:
    raw = parse_frontmatter(text).get("tags")
    if raw is None:
        return []
    if isinstance(raw, str):
        items = re.split(r"[,\s]+", raw)
    elif isinstance(raw, list):
        items = [str(x) for x in raw]
    else:
        items = [str(raw)]
    return [t for t in (normalize_tag(x) for x in items) if t]


def body_tags(text: str) -> list[str]:
    _, body = split_frontmatter(text)
    found: list[str] = []
    for kind, seg in segments(body):
        if kind != "text":
            continue
        for line in seg.split("\n"):
            if re.match(r"^\s{0,3}#{1,6}\s", line):  # heading, not a tag
                continue
            clean = _INLINE_CODE.sub(" ", _URL.sub(" ", line))
            found += [normalize_tag(m) for m in HASHTAG.findall(clean)]
    return [t for t in found if t]


def all_tags(text: str) -> list[str]:
    return _unique(frontmatter_tags(text) + body_tags(text))


def add_tags(text: str, tags: list[str]) -> str:
    """Add tags to the frontmatter, keeping the existing style (comma string, flow or block list)."""
    have = set(frontmatter_tags(text))
    new = [t for t in _unique(normalize_tag(x) for x in tags) if t and t not in have]
    if not new:
        return text
    fm, _ = split_frontmatter(text)
    lines = (fm or "").split("\n")
    span = _key_span(lines, "tags") if fm is not None else None
    if span is None:
        return set_frontmatter_lines(text, "tags", [f"tags: {', '.join(new)}"])
    block = lines[span[0] : span[1]]
    first = block[0]
    value = _KEY_LINE.match(first).group(2).strip()  # type: ignore[union-attr]
    if value.startswith("["):  # flow list: tags: [a, b]
        inner = value.strip("[] ")
        joined = ", ".join(([inner] if inner else []) + new)
        out = [f"tags: [{joined}]"] + block[1:]
    elif value == "":  # block list
        items = [ln for ln in block[1:] if ln.strip()]
        indent = re.match(r"^(\s*)", items[0]).group(1) if items else "  "  # type: ignore[union-attr]
        dash = "- " if not items or items[0].strip().startswith("- ") else "-"
        out = [first] + items + [f"{indent}{dash}{t}" for t in new]
    else:  # comma / space separated string (also quoted)
        quote = value[0] if value[:1] in ("'", '"') and value[-1:] == value[:1] else ""
        inner = value[1:-1] if quote else value
        sep = ", " if "," in inner or " " not in inner.strip() else " "
        inner = inner.rstrip().rstrip(",")
        joined = sep.join(([inner] if inner else []) + new)
        out = [f"tags: {quote}{joined}{quote}"] + block[1:]
    return set_frontmatter_lines(text, "tags", out)


def segments(body: str) -> list[tuple[str, str]]:
    """Split into ``("text"|"code"|"table", chunk)``; joining the chunks gives ``body`` back.

    Fenced code (incl. ``space-lua``) and tables are never sent to the LLM.
    """
    lines = body.splitlines(keepends=True)
    out: list[tuple[str, str]] = []
    buf: list[str] = []
    kind = "text"

    def flush(new_kind: str) -> None:
        nonlocal buf, kind
        if buf:
            out.append((kind, "".join(buf)))
        buf, kind = [], new_kind

    i = 0
    while i < len(lines):
        line = lines[i]
        m = _FENCE_OPEN.match(line)
        if m:
            flush("code")
            fence = m.group(1)
            buf.append(line)
            i += 1
            while i < len(lines):
                buf.append(lines[i])
                if (
                    lines[i].strip().startswith(fence[0] * len(fence))
                    and lines[i].strip().strip(fence[0]) == ""
                ):
                    i += 1
                    break
                i += 1
            flush("text")
            continue
        if line.lstrip().startswith("|"):
            if kind != "table":
                flush("table")
            buf.append(line)
        else:
            if kind != "text":
                flush("text")
            buf.append(line)
        i += 1
    flush("text")
    return out


def wiki_links(text: str) -> list[str]:
    """Targets of ``[[links]]`` (without alias / heading anchors)."""
    _, body = split_frontmatter(text)
    out = []
    for kind, seg in segments(body):
        if kind == "code":
            continue
        for m in WIKI_LINK.finditer(seg):
            target = re.split(r"[|#@]", m.group(1), maxsplit=1)[0].strip()
            if target:
                out.append(target)
    return _unique(out)


def title_of(text: str, fallback: str) -> str:
    fm = parse_frontmatter(text)
    if isinstance(fm.get("title"), str) and fm["title"].strip():
        return fm["title"].strip()
    _, body = split_frontmatter(text)
    m = re.search(r"^#\s+(.+?)\s*#*\s*$", body, re.MULTILINE)
    return m.group(1).strip() if m else fallback


def word_count(text: str) -> int:
    return len(re.findall(r"\w+", split_frontmatter(text)[1]))


def similarity(a: str, b: str) -> float:
    """Character similarity 0..1 with whitespace collapsed (typo fixes score high,
    rewrites and dropped sentences score low)."""
    na, nb = " ".join(a.split()), " ".join(b.split())
    if not na and not nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb, autojunk=False).ratio()


def protected_tokens(text: str) -> set[str]:
    """Things a text fix must never drop: links, tags, URLs, inline code, Lua expressions."""
    toks = {m.group(0) for m in WIKI_LINK.finditer(text)}
    toks |= {m.group(0) for m in _URL.finditer(text)}
    toks |= {m.group(0) for m in _INLINE_CODE.finditer(text)}
    toks |= set(re.findall(r"\$\{[^}\n]*\}", text))
    toks |= {"#" + t for t in HASHTAG.findall(text)}
    return toks


def unified_diff(old: str, new: str, name: str) -> str:
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"{name} (before)",
            tofile=f"{name} (after)",
        )
    )


@dataclass
class LinkResult:
    text: str
    linked: list[str]


def link_mentions(text: str, targets: list[str]) -> LinkResult:
    """Turn the first plain-text mention of each target page's title into a wiki link.

    Skips frontmatter, code, tables, headings, existing links, inline code and URLs.
    """
    _fm_raw, body = split_frontmatter(text)
    head = text[: len(text) - len(body)]
    segs = segments(body)
    already = {t.lower() for t in wiki_links(text)}
    linked: list[str] = []
    for target in targets:
        if target.lower() in already:
            continue
        title = target.rsplit("/", 1)[-1]
        pat = re.compile(r"(?<![\w\[])" + re.escape(title) + r"(?![\w\]])", re.IGNORECASE)
        done = False
        for idx, (kind, seg) in enumerate(segs):
            if kind != "text" or done:
                continue
            new_lines = []
            for line in seg.splitlines(keepends=True):
                if done or re.match(r"^\s{0,3}#{1,6}\s", line):
                    new_lines.append(line)
                    continue
                masked = _mask(line)
                m = pat.search(masked)
                if m:
                    found = line[m.start() : m.end()]
                    link = f"[[{target}]]" if found == target else f"[[{target}|{found}]]"
                    line = line[: m.start()] + link + line[m.end() :]
                    done = True
                new_lines.append(line)
            segs[idx] = (kind, "".join(new_lines))
        if done:
            linked.append(target)
            already.add(target.lower())
    return LinkResult(head + "".join(s for _, s in segs), linked)


def _mask(line: str) -> str:
    """Blank out spans that must not be linked, keeping offsets."""
    for rx in (WIKI_LINK, _INLINE_CODE, _URL, re.compile(r"\[[^\]]*\]\([^)]*\)")):
        line = rx.sub(lambda m: " " * len(m.group(0)), line)
    return line


def mentions(text: str, title: str) -> bool:
    _, body = split_frontmatter(text)
    pat = re.compile(r"(?<![\w\[])" + re.escape(title) + r"(?![\w\]])", re.IGNORECASE)
    return any(
        kind == "text" and pat.search(_mask(seg)) is not None for kind, seg in segments(body)
    )


def append_related(text: str, targets: list[str], heading: str = "Related") -> str:
    if not targets or re.search(rf"^#+\s+{re.escape(heading)}\s*$", text, re.MULTILINE):
        return text
    items = "\n".join(f"- [[{t}]]" for t in targets)
    return text.rstrip("\n") + f"\n\n## {heading}\n{items}\n"


def _unique(items) -> list:
    seen, out = set(), []
    for x in items:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out
