"""Lossless mapping between a MapMemo string and its editable characters."""
from __future__ import annotations

import html
import re
from bisect import bisect_left
from dataclasses import dataclass
from itertools import groupby

_TOKEN = re.compile(r"<[^<>\n]+>")
_STYLE = re.compile(
    r"<(?:(?P<end>/)(?P<close>b|i|u|s|color|mark|size)|(?P<simple>b|i|u|s|mark)"
    r"|(?P<paint>color|mark)=(?P<value>#[\da-f]{6}(?:[\da-f]{2})?|red|blue|green|yellow|orange|purple|black|white)"
    r"|(?P<short>#[\da-f]{6}(?:[\da-f]{2})?)|size=(?P<size>\d{1,4}(?:\.\d+)?%?))>",
    re.I | re.ASCII,
)


# Match MapMemo.Utilities.MemoRichText. Editing keeps a separate, lossless
# model because a partial tag must survive typing and source-mode switches.
_DISPLAY = re.compile(
    r'''(?:</?(?:b|i|u|s|sub|sup|lowercase|uppercase|allcaps|smallcaps|nobr|noparse)>|'''
    r'''<(?:br|page|nbsp|zwsp)>|'''
    r'''<(?:font|material)=(?:default|"default")>|'''
    r'''<i angle=[+-]?(?:[0-9]{1,2}|1[0-7][0-9]|180)>|'''
    r'''<scale=[+-]?[0-9]+(?:\.[0-9]+)?>|'''
    r'''</(?:color|size|mark|align|cspace|mspace|indent|line-indent|line-height|margin|width|voffset|rotate|font-weight|link|pos|font|material|scale)>|'''
    r'''<(?:color=)?#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})>|'''
    r'''<color=(?:(?:red|green|blue|black|white|yellow|orange|purple|grey)|"(?:red|green|blue|black|white|yellow|orange|purple|grey)")>|'''
    r'''<mark(?:=(?:#[0-9a-f]{6}(?:[0-9a-f]{2})?|(?:red|green|blue|black|white|yellow|orange|purple|grey)))?(?: padding="?[0-9., -]+"?)?>|'''
    r'''<[us] color=#[0-9a-f]{6}(?:[0-9a-f]{2})?>|'''
    r'''<(?:size|cspace|mspace|indent|line-indent|line-height|margin|margin-left|margin-right|width|voffset|pos|space)=[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:px|em|%)?>|'''
    r'''<rotate=[+-]?[0-9]+(?:\.[0-9]+)?>|'''
    r'''<font-weight=[1-9]00>|'''
    r'''<align=(?:left|center|right|justified|flush)>|'''
    r'''<link=(?:"[^"<>\r\n]+"|[^\s<>"]+)>|'''
    r'''<alpha=#[0-9a-f]{2}>)''',
    re.I | re.ASCII,
)


def display_runs(source, *, arrows=False):
    active = []
    literal = False
    pos = 0
    for match in _DISPLAY.finditer(source):
        raw = match[0]
        if literal and raw.lower() != "</noparse>":
            continue
        if match.start() > pos:
            part = source[pos:match.start()]
            yield tuple(active), part.replace("\n", "↲\n") if arrows else part
        pos = match.end()
        name, _, value = raw.strip("</>").partition("=")
        name = name.lower().split()[0]
        value = value.partition(" ")[0].strip('"')
        if name.startswith("#"):
            name, value = "color", name
        if name == "noparse":
            literal = not raw.startswith("</")
        elif name == "br":
            yield tuple(active), "\n"
        elif name == "nbsp":
            yield tuple(active), "\u00a0"
        elif raw.startswith("</"):
            for index in reversed(range(len(active))):
                if active[index].name == name:
                    active.pop(index)
                    break
        elif name in ("b", "i", "u", "s", "color", "mark", "size"):
            if name == "mark" and not value:
                value = "#ffff0040"
            if name in ("mark", "color") and value.startswith("#") and len(value) in (4, 5):
                value = "#" + "".join(c * 2 for c in value[1:])
            active.append(Style(name, raw, f"</{name}>", value))
    if pos < len(source):
        part = source[pos:]
        yield tuple(active), part.replace("\n", "↲\n") if arrows else part


def display_text(source):
    return "".join(text for _, text in display_runs(source))


# TMP's named colors. QColor-free so tooltips can be built and tested without Qt.
_NAMED = {
    "red": "#ff0000", "green": "#00ff00", "blue": "#0000ff", "black": "#000000",
    "white": "#ffffff", "yellow": "#ffff00", "orange": "#ff8000", "purple": "#a020f0",
    "grey": "#808080",
}
# MapMemo shows the memo in the game's hover hint: white panel, black text
# (checked in an in-game screenshot of the pen tooltip). The table tooltip matches it.
PANEL = "#ffffff"
TEXT = "#000000"


def size_ratio(value):
    """MapMemo's base font size is 4; px/plain values are absolute, em/% relative."""
    value = value.lower().removesuffix("px")
    if value.endswith("em"):
        ratio = float(value[:-2])
    elif value.endswith("%"):
        ratio = float(value[:-1]) / 100
    else:
        ratio = float(value) / 4 + int(value.startswith(("+", "-")))
    return min(8, max(.25, ratio))


def tmp_color(value):
    """TMP named color → #rrggbb; other values unchanged."""
    return _NAMED.get(value.lower(), value)


def _rgb(value):
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))


def solid_color(value, background=PANEL):
    """TMP #RRGGBBAA → opaque #rrggbb blended over the panel."""
    value = tmp_color(value).lower()
    if len(value) != 9:
        return value
    alpha = int(value[7:], 16) / 255
    mixed = (round(c * alpha + b * (1 - alpha)) for c, b in zip(_rgb(value), _rgb(background)))
    return "#" + "".join(f"{c:02x}" for c in mixed)


def display_html(source, base_pt=9.0):
    """Qt rich text for a memo. Text is always escaped; unknown tags stay literal."""
    out = []
    for styles, text in display_runs(source):
        if not text:
            continue
        body = html.escape(text).replace("\n", "<br>")
        rules = {}
        # The innermost color/mark/size wins, as in TMP. Text alpha blends over the marker.
        marks = [s.value for s in styles if s.name == "mark"]
        under = solid_color(marks[-1]) if marks else PANEL
        for style in styles:
            name, value = style.name, style.value
            if name == "color":
                rules["color"] = solid_color(value, under)
            elif name == "mark":
                rules["background-color"] = under
            elif name == "size":
                try:
                    rules["font-size"] = f"{base_pt * size_ratio(value):.1f}pt"
                except ValueError:
                    pass
        for name in ("b", "i", "u", "s"):
            if any(style.name == name for style in styles):
                body = f"<{name}>{body}</{name}>"
        if rules:
            css = "; ".join(f"{k}:{v}" for k, v in rules.items())
            body = f'<span style="{css};">{body}</span>'
        out.append(body)
    return (
        f'<table cellspacing="0" cellpadding="6" bgcolor="{PANEL}" style="background-color:{PANEL};">'
        f'<tr><td style="color:{TEXT}; white-space:pre-wrap;">{"".join(out)}</td></tr></table>'
    )


@dataclass(frozen=True, eq=False)
class Style:
    """Identity distinguishes adjacent pairs with identical spelling."""
    name: str
    opening: str
    closing: str
    value: str = ""


@dataclass(frozen=True)
class Character:
    raw: str
    styles: tuple[Style, ...]

    @property
    def text(self):
        return "\n" if len(self.raw) > 1 else self.raw


def _pairs(source):
    """Only hide balanced tags we can actually render. Leave partial edits intact."""
    stack = []
    pairs = {}
    literal = False
    tokens = list(_TOKEN.finditer(source))
    protected = []
    breaks = set()
    for token in tokens:
        raw = token[0]
        if literal or raw.lower() == "<noparse>":
            if not literal:
                begin = token.start()
            literal = raw.lower() != "</noparse>"
            if not literal:
                protected.append((begin, token.end()))
            continue
        if raw.lower() == "<br>":
            breaks.add(token.start())
        match = _STYLE.fullmatch(raw)
        if match and not match["end"]:
            name = match["simple"] or match["paint"] or ("color" if match["short"] else "size")
            stack.append((token, name.lower(), match["value"] or match["short"] or match["size"] or ("#ffff0040" if name.lower() == "mark" else "")))
        elif match and stack and stack[-1][1] == match["close"].lower():
            start, name, value = stack.pop()
            if start.end() != token.start():
                style = Style(name, start[0], raw, value)
                pairs[start.start()] = pairs[token.start()] = style
    if literal:
        protected.append((begin, len(source)))
    return tokens, pairs, breaks, protected


class Markup:
    def __init__(self, source: str):
        self.chars: list[Character] = []
        self.offsets: list[int] = []
        styles = ()
        pos = 0

        def append(start, end):
            self.chars.extend(Character(c, styles) for c in source[start:end])
            self.offsets.extend(range(start, end))

        tokens, pairs, breaks, protected = _pairs(source)
        self.literals = []
        for token in tokens:
            append(pos, token.start())
            pos = token.end()
            style = pairs.get(token.start())
            if style:
                styles = styles[:-1] if token[0].startswith("</") else (*styles, style)
            elif token.start() in breaks:
                self.chars.append(Character(token[0], styles))
                self.offsets.append(token.start())
            else:
                self.literals.append((len(self.chars), len(self.chars) + len(token[0])))
                append(token.start(), pos)
        append(pos, len(source))
        self.text = "".join(c.text for c in self.chars)
        self.source = source
        self.protected = [(self.visible_index(a), self.visible_index(b)) for a, b in protected]

    def can_format(self, first, last):
        # Never split an unknown token or insert markup into a noparse region.
        return first < last and not any(
            a < first < b or a < last < b for a, b in self.literals + self.protected
        )

    def visible_index(self, raw_index):
        return bisect_left(self.offsets, raw_index)

    def raw_range(self, first, last):
        start = self.offsets[first] if first < len(self.chars) else len(self.source)
        end = self.offsets[last - 1] + len(self.chars[last - 1].raw) if last > first else start
        return start, end

    def runs(self, preview=False):
        if preview:
            yield from display_runs(self.source, arrows=True)
            return
        for styles, chars in groupby(self.chars, key=lambda c: c.styles):
            yield styles, "".join(c.text for c in chars)

    def replace(self, first, last, text, *, br=False):
        # Normal typing follows MapMemo's escaping. Only source mode inserts tags.
        styles = ()
        if first < last and text.strip():
            styles = self.chars[first].styles
        elif first == last and first:
            styles = self.chars[first - 1].styles
        text = text.replace("<", "⟨").replace(">", "⟩")
        if br and any(a < first < b for a, b in self.protected):
            br = False  # Insert a real newline inside noparse.
        inserted = [Character("<br>", styles)] if br else [Character(c, styles) for c in text]
        return _serialize(self.chars[:first] + inserted + self.chars[last:])

    def format(self, first, last, style: Style | None):
        if not self.can_format(first, last):
            return self.source
        chars = self.chars.copy()
        for i in range(first, last):
            c = chars[i]
            styles = ()
            if style:
                styles = tuple(s for s in c.styles if s.name != style.name) + (style,)
            chars[i] = Character(c.raw, styles)
        return _serialize(chars)


def _serialize(chars):
    """Close/reopen only the stack suffix that changes at a selection boundary."""
    out = []
    active = ()
    for styles, run in groupby(chars, key=lambda c: c.styles):
        common = 0
        for left, right in zip(active, styles):
            if left is not right:
                break
            common += 1
        out.extend(s.closing for s in reversed(active[common:]))
        out.extend(s.opening for s in styles[common:])
        out.extend(c.raw for c in run)
        active = styles
    out.extend(s.closing for s in reversed(active))
    return "".join(out)
