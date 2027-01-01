"""The reader of the settings at the top of an agent or skill. A file that is
made to be misread must be read as its app reads it, or not be known."""

from __future__ import annotations

import re
import time

import pytest

from legwork import front_matter
from legwork.front_matter import NotKnown, Pairs

NAMED = re.compile("mcpServers|hooks", re.IGNORECASE)


def read(text):
    return front_matter.read(text, NAMED)


@pytest.mark.parametrize("text, value", [
    ("a b", "a b"),
    ("a #b", "a"),
    ("a#b", "a#b"),
    ("a\n  b\n\n  c", "a b\nc"),
    ("'it''s #1'", "it's #1"),
    ('"a\\x0ab"', "a\nb"),
    ('"\\ud83d\\ude00\\ud800"', "\U0001f600\ufffd"),
    ('"a \\\n   b"', "a b"),
    ('"a\n  b\n\n  c"', "a b\nc"),
    ("|\n  a\n   # b\n\n  c\n", "a\n # b\n\nc\n"),
    (">-\n  a\n  b\n\n  c", "a b\nc"),
    ("|2\n   a", " a"),
    ("[a, 'b, c', [d], {e: f}, g: h]", ["a", "b, c", ["d"], [("e", "f")], [("g", "h")]]),
    ('{"a":b, c, ? d : e, # f\n g: h i }', [("a", "b"), ("c", None), ("d", "e"), ("g", "h i")]),
    ("\n- a\n-  b: c\n   d: e\n- - f", ["a", [("b", "c"), ("d", "e")], ["f"]]),
    ("\n  a:\n  - b\n  c: ~\n", [("a", ["b"]), ("c", None)]),
    ("!!map {a: &x b, c: *x}", [("a", "b"), ("c", "b")]),
    ("\n  <<: {a: b}\n  a: c", [("a", "b"), ("a", "c")]),
])
def test_what_yaml_reads(text, value):
    assert read(f"name: x\nhooks: {text}\n") == [("name", "x"), ("hooks", value)]


@pytest.mark.parametrize("text", [
    "{hooks: {a: b}}", "{\n# c\nhooks: {a: b}\n}", "&x {name: y, hooks: {a: b}}", "!!map {hooks: {a: b}}", "&x\nhooks:\n  a: b",
    "? hooks\n: a: b", "? hooks\n: \n  a: b", "x: &a {a: b}\nhooks: *a", "x: &-a {a: b}\nhooks: *-a", "x: &a\n  hooks:\n    a: b\n&b <<: *a",
    "x: &a\n  hooks: {a: b}\n!!merge <<: *a", "x: &a.b hooks\n*a.b : {a: b}", "&k hooks: {a: b}", '"h\\x6foks": {a: b}', "HOOKS: {a: b}",
    "name: a \\\nhooks:\n  a: b", "# c:\\\nhooks:\n  a: b", "  name: x\n  hooks:\n    a: b", "description: Use it. For example: x\nhooks: {a: b}",
    "description: Use it\n<example>\nuser: \"a\" b\n- x\n</example>\nhooks: {a: b}", "argument-hint: [file] [name]\nhooks: {a: b}", "name: \"unclosed\nhooks: {a: b}",
])
def test_every_way_to_write_a_setting(text):
    assert [pair for pair in read(text) if pair[0].lower() == "hooks"] in ([("hooks", [("a", "b")])], [("HOOKS", [("a", "b")])])


@pytest.mark.parametrize("text", [
    # a name, or the setting, that one reader sees and another doesn't
    'name: "x"hooks: {a: b}', "name: {a: b}hooks: {a: b}", "name: !x [b,\nc]hooks: {a: b}", 'name: "x""h\\x6foks": {a: b}', "[hooks]: {a: b}", "{[hooks]: {a: b}}",
    "hooks: &a\ns: {a: b}", "hooks:\n|\n  a", "hooks: !js x", "hooks: *none", "hooks: {a: b", "hooks: {a: b} c", "hooks:\n    a: b\n  c: d", "hooks: a: b",
    "hooks: |\n    a '\n  # '; b", "hooks:\n- \na: b", "<<: *a\nhooks: {}", "x: !y &a {c: d}\nhooks: *a", "hooks: {a: b}\u2028", "hooks: {a: \x00}", "hooks:\n\ta: b",
    "x: [a: b: &a c\nhooks: *a", "hooks: " + "[" * 5000, "hooks:\n" + "".join(" " * n + "a:\n" for n in range(1, 200)),
    "a: &a0 {x: y}\n" + "".join(f"a{n}: &a{n} {{<<: [*a{n - 1}, *a{n - 1}]}}\n" for n in range(1, 40)) + "hooks: *a39",
])
def test_what_readers_disagree_on_isn_t_known(text):
    with pytest.raises(NotKnown):
        read(text)


@pytest.mark.parametrize("text, lines", [
    ("! ", 1), ("!a ", 1), ("&a ", 1), ("- ", 1), ("? ", 1), ("a: ", 1), ("[", 1), ("{a: ", 1), ("'", 1), ('"\\', 1), ("a" + " " * 100, 1), ("a b", 1), ("*a ", 1),
    ('a: "\n', 0), ("a: '\n", 0), ("a: [\n", 0), ("a: [x,\n", 0), ("a: {b: [\n", 0), ("a: b: c\n", 0), ("- a\n", 0), ("a: |\n", 0), ("  a\n", 0), ("\ta\n", 0), ("a: *b\n", 0),
    ("a: &b c\n", 0), ("a: 'b\n", 0), ("a: \"b\\\n", 0), ("a:\n  b\n", 0), ("#\n", 0), ("\n", 0), ("a\n", 0), ("a: !x\n", 0), ("? a\n: b\n", 0),
])
@pytest.mark.parametrize("before, after", [("", ""), ("hooks: ", ""), ("hooks:\n  - ", ""), ("name: ", "\nhooks: {a: b}"), ("name: [", "]\nhooks: {a: b}")])
def test_no_text_takes_long(text, lines, before, after):
    whole = before + text * (300_000 // len(text)) + after
    began = time.monotonic()
    try:
        for _ in front_matter.texts(read(whole)):
            pass
    except NotKnown:
        pass
    assert time.monotonic() - began < 6


def test_where_the_settings_begin_and_end():
    assert front_matter.split("no") is None and front_matter.split("----\na: b\n---\n") is None
    assert front_matter.split("\ufeff---\na: b\n---\nc") == ("a: b\n", False)
    assert front_matter.split("---yaml\r\na: b\r\n...\r\nc") == ("a: b\r\n", False)
    assert front_matter.split("--- js\na: b\n") == ("a: b\n", True)


def test_a_command_is_given_with_its_arguments_and_its_folder():
    value = Pairs([("s", Pairs([("command", "node"), ("args", ["my files/x.js", "-v"]), ("cwd", "tools")]))])
    given = list(front_matter.texts(value))
    assert (("tools",), [("command", 'node "my files/x.js" -v')]) in given and (("tools",), [("args", "my files/x.js")]) in given
