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
    began = time.process_time()
    try:
        for _ in front_matter.texts(read(whole)):
            pass
    except NotKnown:
        pass
    assert time.process_time() - began < 6


def test_where_the_settings_begin_and_end():
    assert front_matter.fronts("no") == ([], False) and front_matter.fronts("----\na: b\n---\n") == ([], False)
    assert front_matter.fronts("\ufeff---\na: b\n---\nc") == (["a: b\n"], False)
    assert front_matter.fronts("---yaml\r\na: b\r\n...\r\nc") == (["a: b\r\n...\r\nc", "a: b\r\n"], False)
    assert front_matter.fronts("--- js\na: b\n") == (["a: b\n"], True)


def test_a_command_is_given_with_its_arguments_and_its_folder():
    value = Pairs([("s", Pairs([("command", "node"), ("args", ["my files/x.js", "-v"]), ("cwd", "tools")]))])
    given = list(front_matter.texts(value))
    assert (("tools",), [("command", 'node "my files/x.js" -v')]) in given and (("tools",), [("args", "my files/x.js")]) in given


@pytest.mark.parametrize("text", [
    # Quoted text that goes on at the left edge: Claude Code's reader refuses
    # it, takes the first line alone, and reads the rest as settings.
    "name: 'Use [it]\nhooks: {a: b}\n# '", 'name: "Use [it]\nhooks: {a: b}\n# "', "name: ['a\nhooks: {a: b}\n# ']",
    # a line of --- that is no end, behind a comment
    "# about\r---\nhooks: {a: b}",
])
def test_settings_that_one_reader_takes_for_text(text):
    assert ("hooks", [("a", "b")]) in read(text)


@pytest.mark.parametrize("text", [
    "name: [a]? hooks\n: {a: b}", 'name: "x"? hooks\n: {a: b}', 'x: "\nname: !!str "hooks: {a: b}', 'name: x "\n\ta: &a {c: d}"hooks": {a: b}', "name: [\n\t? hooks\n: {a: b}",
    # a name given again, to nothing
    "name: &a {c: d}\nhooks:\n  &a : {c: e}\n  b: *a", "name: &a {c: d}\nhooks: {x: &a , b: *a}",
    'hooks: "sh\\\n  x"',
    "name: [ ]\u00a0hooks: {a: b}",
])
def test_a_setting_right_behind_another_one_isn_t_known(text):
    with pytest.raises(NotKnown):
        read(text)


@pytest.mark.parametrize("text", [
    "description: React hooks conventions\nglobs: *.tsx\nalwaysApply: false", "globs: **/hooks/*.ts\ndescription: Use this for React hooks: useState",
    "description: 'Reviews the project's React hooks'", 'description: "Two\nlines about hooks"\nname: a',
])
def test_ordinary_settings_that_speak_of_hooks_are_known(text):
    assert "hooks" not in dict(read(text))


def test_each_place_where_an_app_may_see_the_end():
    assert front_matter.fronts("---\na: b --- c\nd: e\n---\nf") == (["a: b ", "a: b --- c\nd: e\n"], False)
    for white in "\x0b\x0c\xa0\u2028\u3000\ufeff":
        assert front_matter.fronts(f"---{white}\na: b\n---\n") == (["a: b\n"], False)


def test_a_long_text_by_its_name_a_thousand_times():
    began = time.process_time()
    with pytest.raises(NotKnown):
        list(front_matter.texts(read("hooks:\n  x: &a " + "a" * 200_000 + "\n  args: [" + "*a," * 1000 + "z]\n")))
    assert time.process_time() - began < 3


@pytest.mark.parametrize("text", [
    'description: "Reviews React code.\n\nWhen to use hooks: always\nDone"', "description: 'Don't add hooks: ask first'", "description: 'The user's hooks' # note: x", 'description: "Use "hooks" here: now"', "description: 'What's new? hooks'",
])
def test_hooks_in_the_middle_of_a_text_is_no_setting(text):
    assert "hooks" not in dict(read(text))


def test_a_white_line_at_the_top_is_passed_over():
    for white in ("\xa0", "\u2003", "\u3000", " \t"):
        assert front_matter.fronts(f"---\n{white}\n  hooks: a\n---\n") == (["  hooks: a\n"], False)
    with pytest.raises(NotKnown):
        read("# a\r---hooks: {a: b}")
