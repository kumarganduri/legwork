"""The settings at the top of an agent or skill file, which are YAML.

Legwork installs nothing beside itself, so this reads the part of YAML that
such files are written in, and raises NotKnown for the rest. The file can be a
stranger's, written to be misread. So there is one rule: text that some app
could take for a setting is either read as YAML reads it, or not known. It is
never passed over. The one thing passed over is a line that no YAML reader
accepts, such as `description: Use it. Example: "x"`, which is common.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

MAX_DEPTH = 60
MAX_PAIRS = 100_000  # with what `<<` brings from elsewhere
MAX_AGAIN = 1_000_000  # letters read for values that then weren't understood
MAX_TEXT = 3_000_000  # letters in all texts of a setting: a long one can be there by its name, often


class NotKnown(Exception):
    """It is written in a form that isn't read here, or is no YAML."""


class _NotForAnyone(NotKnown):
    """No reader of YAML accepts it."""


class Pairs(list):
    """A table as (key, value), in order. A key that is there twice is there
    twice: which one counts is different from reader to reader."""


_PROPERTY = r"(?:&[^\s,\[\]{}]+|![^\s,\[\]{}]*)"
_PROPERTIES = re.compile(rf"(?:{_PROPERTY}[ \t]+){{0,2}}")
_ONE_PROPERTY = re.compile(_PROPERTY)
_ALIAS = re.compile(r"\*([^\s,\[\]{}]+)")
_DOUBLE = re.compile(r'"([^"\\]*(?:\\.[^"\\]*)*)"', re.DOTALL)
_SINGLE = re.compile(r"'([^']*(?:''[^']*)*)'")
_KEY_ENDS = re.compile(r":(?=[ \t\n]|\Z)|[ \t]#|\n")
_PLAIN_ENDS = re.compile(r"(:(?=[ \t\n]|\Z))|[ \t]#|\n|\Z")
_FLOW_WORD = re.compile(r"(?:[^\s,\[\]{}:]|:(?![\s,\[\]{}]|\Z))+")
_BLANK = re.compile(r"[ \t]*")
_HEADER = re.compile(r"[|>]([+-]?)([1-9]?)([+-]?)[ \t]*(?:(?<=[ \t])#[^\n]*)?(?:\n|\Z)")
_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|(.))", re.DOTALL)
_LETTERS = {"0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n", "v": "\v", "f": "\f", "r": "\r", "e": "\x1b", " ": " ", '"': '"', "/": "/",
            "\\": "\\", "N": "\x85", "_": "\xa0", "L": "\u2028", "P": "\u2029"}
_TAGS = {"!", "!!str", "!!map", "!!seq", "!!merge"}
# Some readers end a line at these and some don't; the others are allowed nowhere.
_ODD_LETTERS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x85\u2028\u2029\ufeff]")


def fronts(text: str) -> tuple[list[str], bool]:
    """The settings at the top, once for each place where an app may see
    their end, and whether they say that they are in another language. Claude
    Code ends them at the first ---, even in the middle of a line; others at
    the first line that begins with it, or with a line of its own."""
    # After the first --- Claude Code passes over all that is white to JavaScript.
    first = re.match(r"\ufeff?---(?:[^\S\r\n]|\ufeff)*([^\s-][^\r\n]*)?(?:\r\n|\r|\n)", text)
    if not first:
        return [], False
    rest = text[first.end():]
    if not first[1]:  # nor is a line that is all white a part of them
        rest = re.sub(r"\A(?:[\t\v\f\r \xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]*\n)+", "", rest)
    ends = [re.search(pattern, rest) for pattern in (r"---", r"(?:\A|(?<=\n))---", r"(?:\A|(?<=[\r\n]))(?:---|\.\.\.)[ \t]*(?:[\r\n]|\Z)")]
    return list(dict.fromkeys(rest[: end.start()] if end else rest for end in ends)), bool(first[1]) and first[1].strip().lower() not in ("yaml", "yml")


def read(text: str, named: re.Pattern) -> list[tuple[str, object]]:
    """The settings at the top level, as (key, value). Of a value: str, None,
    list or Pairs. One whose key isn't `named`, and that isn't understood, is
    left out; for any other that raises NotKnown."""
    if _ODD_LETTERS.search(text):
        raise NotKnown
    try:
        return _Reader(re.sub(r"\r\n?", "\n", text), named).whole()
    except RecursionError:
        raise NotKnown from None


def _letter(match: re.Match) -> str:
    number = match[1] or match[2] or match[3]
    if number is None:
        if match[4] not in _LETTERS:
            raise NotKnown
        return _LETTERS[match[4]]
    if int(number, 16) > 0x10FFFF:
        raise NotKnown
    return chr(int(number, 16))


def _folded(text: str, escapes: bool) -> str:
    """Quoted text over more lines: one line end is a space, more are fewer."""
    if "\n" not in text:
        return text
    lines = text.split("\n")
    out, ends, joined = [lines[0].rstrip(" \t")], 0, False
    for number, line in enumerate(lines[1:], 1):
        before = out[-1] if not ends else ""
        if not ends:
            joined = escapes and (len(before) - len(before.rstrip("\\"))) % 2 == 1
            if joined:
                if before[-2:-1] not in ("", " ", "\t"):
                    raise NotKnown  # one word to some readers, and two to Claude Code's
                out[-1] = before[:-1]
        line = line.lstrip(" \t") if number == len(lines) - 1 else line.strip(" \t")
        if not line and number < len(lines) - 1:
            ends += 1
            continue
        out += ["\n" * ends if ends else "" if joined else " ", line]
        ends = 0
    return "".join(out)


class _Reader:
    def __init__(self, text: str, named: re.Pattern) -> None:
        self.text, self.named = text, named
        # Where another setting could begin in what wasn't understood: at the
        # start of a line, or behind what ends a value, a name or a tag.
        begins = r"""(?:^|["'\]}]|(?:^|[\s"'\]}])[*&!][^\s,\[\]{}]*)\s*"""
        self.hints = re.compile(rf"""{begins}(?:["']?(?:{named.pattern}|<<)["']?[ \t]*:|\*\S+[ \t]*:|\?[ \t])|\\(?:[xuU][^\n]*:|$)""", re.IGNORECASE)
        self.at = self.line = 0  # where it reads, and where that line begins
        self.depth = self.pairs = self.again = 0
        self.anchors: dict[str, object] = {}
        self.given = set(re.findall(r"&([^\s,\[\]{}]+)", text))  # every name that could be one
        self.behind = False  # a value in quotes or brackets wasn't understood
        self.left_out = False  # then an anchor can be elsewhere than it seems
        self.edge = -1  # the column of the setting that is being read

    # --- between the values ---

    def here(self) -> str:
        return self.text[self.at: self.at + 1]

    def after(self, number: int = 1) -> bool:
        """Whether a space or the end of the line follows, so that the sign here is one."""
        return self.text[self.at + number: self.at + number + 1] in ("", " ", "\t", "\n")

    def gap(self, flow: bool = False) -> bool:
        """Over spaces, comments and line ends; whether a new line began."""
        new = False
        while True:
            blank = _BLANK.match(self.text, self.at)
            self.at = blank.end()
            here = self.here()
            if here == "#":
                if self.at and self.text[self.at - 1] not in " \t\n":
                    raise NotKnown
                end = self.text.find("\n", self.at)
                self.at = len(self.text) if end < 0 else end
            elif here == "\n":
                self.at += 1
                self.line, new = self.at, True
            else:
                if here and "\t" in blank[0] and new and not flow:
                    raise NotKnown
                return new or not here

    @property
    def column(self) -> int:
        return self.at - self.line

    def deeper(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise NotKnown

    def add(self, pairs: Pairs, key: object, value: object) -> None:
        if key is not None and not isinstance(key, str):
            raise NotKnown  # a list as a key is its text to some readers
        found = Pairs([(key or "", value)])
        if key == "<<":
            brought = value if isinstance(value, list) and not isinstance(value, Pairs) else [value]
            if not all(isinstance(one, Pairs) for one in brought):
                raise NotKnown
            found = [pair for one in brought for pair in one]
        self.pairs += len(found)
        if self.pairs > MAX_PAIRS:
            raise NotKnown
        pairs += found

    def properties(self, flow: bool = False) -> str:
        """Over the &name and !tag here, to what they are of; the name."""
        name = ""
        for _ in range(3):
            if self.here() not in ("&", "!"):
                return name
            one = _ONE_PROPERTY.match(self.text, self.at)
            if one is None or (one[0][0] == "&" and name) or (one[0][0] == "!" and one[0] not in _TAGS):
                raise NotKnown
            name = one[0][1:] if one[0][0] == "&" else name
            self.at = one.end()
            if not self.after(0) and not (flow and self.here() in ",]}"):
                raise NotKnown
            if not flow:
                return name
            self.gap(flow=True)
        raise NotKnown

    def alias(self) -> object:
        found = _ALIAS.match(self.text, self.at)
        if found is None or self.left_out or found[1] not in self.anchors:
            raise _NotForAnyone if found and found[1] not in self.given else NotKnown
        self.at = found.end()
        return self.anchors[found[1]]

    def quoted(self) -> str:
        double = self.here() == '"'
        found = (_DOUBLE if double else _SINGLE).match(self.text, self.at)
        if found is None:
            self.at = len(self.text)  # so much was read for it
            raise NotKnown
        # Where its next line isn't further in than the setting, some readers
        # refuse it. Claude Code then takes the first line alone, and reads on.
        if any(line.strip(" \t") and len(line) - len(line.lstrip(" ")) <= self.edge for line in found[0].split("\n")[1:]):
            self.at = found.end()  # where a reader that takes it goes on
            raise NotKnown
        self.at = found.end()
        if (end := self.text.rfind("\n", found.start(), found.end())) >= 0:
            self.line = end + 1
        if not double:
            return _folded(found[1], False).replace("''", "'")
        said = _ESCAPE.sub(_letter, _folded(found[1], True))
        # Two halves make one letter; a half alone is none.
        return said.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace") if re.search("[\ud800-\udfff]", said) else said

    # --- in brackets ---

    def flow(self) -> object:
        self.deeper()
        name = self.properties(flow=True)
        if name:
            self.anchors.pop(name, None)  # in its own value it stands for itself
        here = self.here()
        if here == "[":
            value: object = self.flow_list()
        elif here == "{":
            value = self.flow_table()
        elif here in ('"', "'"):
            value = self.quoted()
        elif here == "*":
            value = self.alias()
        elif here in ("", ",", "]", "}"):
            if name:
                raise NotKnown
            value = None
        else:
            value = self.flow_plain()
        if name:
            self.anchors[name] = value
        self.depth -= 1
        return value

    def flow_plain(self) -> str | None:
        if self.here() in "|>%@`#" or (self.here() in "-?:" and self.text[self.at + 1: self.at + 2] in ("", *" \t\n,[]{}")):
            raise NotKnown
        words: list[str] = []
        while word := _FLOW_WORD.match(self.text, self.at):
            if words and word[0][0] == "#":
                break
            words.append(word[0])
            self.at = word.end()
            blank = _BLANK.match(self.text, self.at)
            self.at = blank.end()
            between = blank[0]
            while self.here() == "\n":
                self.at += 1
                self.line = self.at
                self.at = _BLANK.match(self.text, self.at).end()
                between = " "
            words.append(between)
        return _plain("".join(words).rstrip(" \t"))

    def flow_pair(self) -> tuple[object, object, bool]:
        """(a key, its value, whether there was a colon), or an entry alone."""
        explicit = self.here() == "?" and self.after()
        if explicit:
            self.at += 1
            self.gap(flow=True)
        key = self.flow()
        self.gap(flow=True)
        if self.here() != ":":
            return key, None, explicit
        self.at += 1
        self.gap(flow=True)
        value = self.flow()
        self.gap(flow=True)
        return key, value, True

    def flow_list(self) -> list:
        found: list = []
        self.at += 1
        while True:
            self.gap(flow=True)
            if self.here() == "]":
                self.at += 1
                return found
            if self.here() in ("", ",", "}"):
                raise NotKnown
            key, value, pair = self.flow_pair()
            if pair:
                one = Pairs()
                self.add(one, key, value)
                found.append(one)
            else:
                found.append(key)
            self.comma("]")

    def flow_table(self) -> Pairs:
        found = Pairs()
        self.at += 1
        while True:
            self.gap(flow=True)
            if self.here() == "}":
                self.at += 1
                return found
            if self.here() in ("", ",", "]"):
                raise NotKnown
            key, value, _ = self.flow_pair()
            self.add(found, key, value)
            self.comma("}")

    def comma(self, end: str) -> None:
        if self.here() == ",":
            self.at += 1
        elif self.here() != end:
            raise NotKnown

    # --- by lines ---

    def key_here(self) -> int:
        """Where the colon is when `key:` stands here, or -1. Changes nothing."""
        start = _PROPERTIES.match(self.text, self.at).end()
        first = self.text[start: start + 1]
        if first in ('"', "'"):
            found = (_DOUBLE if first == '"' else _SINGLE).match(self.text, start, self.end_of_line(start))
            end = found.end() if found else -1
        elif first == "*":
            found = _ALIAS.match(self.text, start)
            end = found.end() if found else -1
        elif first in ("", *"\n,[]{}#&!|>%@`") or (first in "-?" and self.text[start + 1: start + 2] in ("", " ", "\t", "\n")):
            return -1
        else:
            found = _KEY_ENDS.search(self.text, start)
            return found.start() if found and found[0] == ":" else -1
        if end < 0:
            return -1
        end = _BLANK.match(self.text, end).end()
        return end if self.text[end: end + 1] == ":" and self.text[end + 1: end + 2] in ("", " ", "\t", "\n") else -1

    def end_of_line(self, at: int) -> int:
        end = self.text.find("\n", at)
        return len(self.text) if end < 0 else end

    def key(self, colon: int) -> object:
        name = ""
        while self.here() in ("&", "!"):
            one = self.properties()
            if one and name:
                raise NotKnown
            name = one or name
            self.at = _BLANK.match(self.text, self.at).end()
        here = self.here()
        value = self.quoted() if here in ('"', "'") else self.alias() if here == "*" else self.text[self.at: colon].rstrip(" \t")
        if name:
            if value == "":
                raise NotKnown  # a name for nothing is none to some readers, and an older one counts
            self.anchors[name] = value
        self.at = colon + 1
        return value

    def dash(self) -> bool:
        return self.here() == "-" and self.after()

    def value(self, parent: int, compact: bool, list_beside: bool) -> object:
        """What follows `key:`, `-` or `?`; then it stands at the next line's
        first word, or at the end. Compact: a table may begin on this line."""
        self.deeper()
        began = self.at
        new = self.gap()
        tabbed = not new and "\t" in self.text[began: self.at]
        name, tagged = "", False

        def nothing_more() -> bool:
            return not self.here() or (new and self.column <= parent and not (list_beside and self.column == parent and self.dash()))

        for _ in range(3):
            if nothing_more():
                if tagged:
                    raise NotKnown  # a name for nothing, or for what is below
                return self.done(name, None)
            if self.here() not in ("&", "!") or ((new or compact) and self.key_here() >= 0):
                break
            one = self.properties()
            if one and name:
                raise NotKnown
            name, tagged = one or name, True
            new = self.gap() or new
        else:
            raise NotKnown
        if name:
            self.anchors.pop(name, None)
        blocks = new or (compact and not tagged)
        if self.dash() or (self.here() == "?" and self.after()) or self.key_here() >= 0:
            if not blocks or tabbed:
                raise NotKnown
            return self.done(name, self.block_list(self.column) if self.dash() else self.block_table(self.column))
        here = self.here()
        if here in "|>":
            return self.done(name, self.block_text(parent))
        if here in "%@`,]}" or (here == ":" and self.after()):
            raise NotKnown
        self.edge = parent
        value = self.quoted() if here in "\"'" else self.flow() if here in "[{" else self.alias() if here == "*" else self.plain(parent)
        if not self.gap():
            raise NotKnown  # something stands behind it
        return self.done(name, value)

    def done(self, name: str, value: object) -> object:
        if name:
            self.anchors[name] = value
        self.depth -= 1
        return value

    def plain(self, parent: int) -> str | None:
        lines: list[str] = []
        while True:
            end = _PLAIN_ENDS.search(self.text, self.at)
            if end[1]:
                raise NotKnown  # a: b: c
            lines.append(self.text[self.at: end.start()].strip(" \t"))
            self.at = end.start()
            if end[0] != "\n":
                break
            look, blanks = self.at, 0
            while self.text[look: look + 1] == "\n":
                line = look + 1
                look = _BLANK.match(self.text, line).end()
                blanks += 1
            first = self.text[look: look + 1]
            spaces = len(self.text[line:look]) - len(self.text[line:look].lstrip(" "))
            if not first or first == "#" or spaces <= parent:
                break
            self.at, self.line = look, line
            lines.append("\n" * (blanks - 1) or " ")
        return _plain("".join(lines)) if len(lines) == 1 else "".join(lines)

    def block_text(self, parent: int) -> str:
        header = _HEADER.match(self.text, self.at)
        if header is None or (header[1] and header[3]):
            raise NotKnown
        folds, indent = self.here() == ">", max(parent, 0) + int(header[2]) if header[2] else 0
        self.at = self.line = header.end()
        lines: list[str] = []
        while self.at < len(self.text):
            end = self.end_of_line(self.at)
            line = self.text[self.at: end]
            bare = line.lstrip(" ")
            if bare:
                spaces = len(line) - len(bare)
                indent = indent or (spaces if spaces > parent else 0)
                if not indent or spaces < indent:
                    if (not bare.strip("\t") and not indent) or (bare.lstrip()[:1] == "#" and spaces > parent):
                        raise NotKnown  # a comment, or more of the text
                    break
            lines.append(line[indent:] if indent else "")
            self.at = self.line = min(end + 1, len(self.text))
            if end == len(self.text):
                break
        if not any(line.strip() for line in lines):
            raise NotKnown  # some readers take the next line for it
        self.gap()
        if self.here() and "\t" in self.text[self.line: self.at]:
            raise NotKnown
        if not folds:
            return "\n".join(lines)
        # A line end is a space, but not beside an empty or an indented line.
        parts, before, empty = [], "", 0
        for line in lines:
            if not line:
                empty += 1
                continue
            plain = before[:1] not in ("", " ", "\t") and line[0] not in " \t"
            parts += ["\n" * (empty + (not plain and bool(before))) or (" " if plain else ""), line]
            before, empty = line, 0
        return "".join(parts)

    def block_list(self, column: int) -> list:
        found: list = []
        while self.here() and self.column == column and self.dash():
            self.at += 1
            found.append(self.value(column, True, False))
            if found[-1] is None:
                raise NotKnown  # some readers take the next line for it
        if self.here() and self.column > column:
            raise NotKnown
        return found

    def entry(self, column: int) -> tuple[object, object] | None:
        """A key and its value, when one begins here."""
        if self.here() == "?" and self.after():
            self.at += 1
            key = self.value(column, True, True)
            if key is None:
                raise NotKnown
            if self.here() != ":" or not self.after() or self.column != column:
                raise NotKnown
            self.at += 1
            return key, self.value(column, True, True)
        colon = self.key_here()
        if colon < 0:
            return None
        return self.key(colon), self.value(column, False, True)

    def block_table(self, column: int) -> Pairs:
        found = Pairs()
        while self.here() and self.column == column:
            one = self.entry(column)
            if one is None:
                raise NotKnown
            self.add(found, *one)
        if self.here() and self.column > column:
            raise NotKnown
        return found

    # --- all of it ---

    def whole(self) -> Pairs:
        self.gap()
        if self.text.startswith("---", self.at) and self.column == 0:
            self.at += 3
            if not self.gap():
                raise NotKnown  # a setting on the same line
        if not self.here():
            return Pairs()
        left = self.column
        if "\t" in self.text[self.line: self.at]:
            raise NotKnown
        if self.key_here() < 0 and self.here() in "[{&!?*":
            if not (self.here() == "?" and self.after()):
                value = self.value(-1, True, False)
                if self.here():
                    raise NotKnown
                return value if isinstance(value, Pairs) else Pairs()
        found, close = Pairs(), False  # close: right behind a setting that is asked for
        while self.here():
            began, line = self.at, self.line
            colon = self.key_here() if self.column == left else -1
            explicit = self.column == left and self.here() == "?" and self.after()
            if colon < 0 and not explicit:
                # No setting begins here for any reader, but for a list or a
                # table as a key. Some take it for more of what is above it.
                if close or self.column < left or (self.here() in "[{&!*" and re.search(r":(?:[ \t]|$)", self.text[began: self.end_of_line(began)])):
                    raise NotKnown
                self.skip(began)
                continue
            try:
                key, strict = None, True
                if colon >= 0:
                    key = self.key(colon)
                    strict = not isinstance(key, str) or key == "<<" or self.asked_for(key)
                    value = self.value(left, False, True)
                else:
                    key, value = self.entry(left)
                if self.here() and self.column > left:
                    raise NotKnown
            except NotKnown as exc:
                if strict:
                    raise
                self.again += max(self.at, colon) - began + 1
                if self.again > MAX_AGAIN:
                    raise
                if not isinstance(exc, _NotForAnyone) and re.match(r"[ \t]*[\"'\[{*&!|>?-]", self.text[colon + 1: colon + 200]):
                    self.behind = True
                    self.suspect(self.at, self.end_of_line(self.at))
                self.line, self.depth = line, 0
                self.skip(self.end_of_line(began))
                continue
            close = self.asked_for(key)
            if not close:
                self.suspect(began, colon + 1)
            self.add(found, key, value)
        return found

    def asked_for(self, key: object) -> bool:
        return isinstance(key, str) and self.named.fullmatch(key.strip()) is not None

    def suspect(self, start: int, end: int) -> None:
        """Some readers begin a setting right behind a closed quote or
        bracket: `name: "x"hooks: {...}`."""
        if self.behind and self.may_begin(start, end):
            raise NotKnown

    def may_begin(self, start: int, end: int) -> bool:
        """Whether a setting that is asked for may begin anywhere here, its
        name perhaps written by its letters' numbers or by another's name."""
        return any(self.hints.search(line) for line in self.text[start:end].split("\n"))

    def skip(self, began: int) -> None:
        """To the next line that something stands on. What was there may have
        named a part of itself, and so no name holds from here on."""
        self.left_out = True
        self.at = self.line = self.end_of_line(began)
        while self.here():
            self.at += 1
            self.line = self.at
            self.at = _BLANK.match(self.text, self.at).end()
            if self.here() == "#":
                self.at = self.end_of_line(self.at)
            if self.here() != "\n":
                # A tab in front is no indentation, and no setting begins so.
                if "\t" in self.text[self.line: self.at]:
                    if (self.here() == "?" and self.after()) or self.may_begin(self.at, self.end_of_line(self.at)):
                        raise NotKnown  # to all but a few
                    self.at = self.end_of_line(self.at)
                    continue
                break
        self.suspect(began, self.line)


def _plain(text: str) -> str | None:
    return None if text in ("", "~", "null", "Null", "NULL") else text


def texts(value: object, key: str = "", around: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], list[tuple[str, str]]]]:
    """For each table in a value: (the folders its `cwd` names, its texts as
    (key, text)), with a command and its arguments also as one. What is there
    under two names comes once."""
    seen: set[int] = set()
    left = MAX_TEXT

    def count(words: list[str]) -> list[str]:
        nonlocal left
        left -= sum(map(len, words)) + len(words)
        if left < 0:
            raise NotKnown
        return words

    waiting: list[tuple[object, str, tuple[str, ...]]] = [(value, key, around)]
    while waiting:
        one, key, around = waiting.pop()
        if isinstance(one, str):
            count([one])
            yield around, [(key, one)]
            continue
        if not isinstance(one, list) or id(one) in seen:
            continue
        seen.add(id(one))
        if not isinstance(one, Pairs):
            waiting += [(each, key, around) for each in one]
            words = [each for each in one if isinstance(each, str)]
            if len(words) > 1:
                yield around, [(key, _joined(count(words)))]
            continue
        own = [(name.strip().lower(), what) for name, what in one]
        around = (*around, *(what for name, what in own if name == "cwd" and isinstance(what, str)))
        starts = [what for name, what in own if name in COMMANDS and isinstance(what, str)]
        lists = [[each for each in what if isinstance(each, str)] for name, what in own if name == "args" and isinstance(what, list)]
        lists += [[what] for name, what in own if name == "args" and isinstance(what, str)]
        if len(starts) * len(lists) > 10:
            raise NotKnown  # only one of each counts, and not the same for every reader
        for command in starts:
            for words in lists:
                count([command, *words])
        both = [("command", f"{command} {_joined(words)}") for command in starts for words in lists]
        if both:
            yield around, both
        yield around, [("", name) for name, _ in one]  # [a:] is a table to some, and a text to others
        waiting += [(what, name, around) for name, what in own if name != "cwd"]


COMMANDS = {"command", "cmd", "bash", "run", "powershell", "program"}


def _joined(words: list[str]) -> str:
    return " ".join(f'"{word}"' if re.search(r"\s", word) and '"' not in word and "\n" not in word else word for word in words)
