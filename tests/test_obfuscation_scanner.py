from __future__ import annotations

from pathlib import Path

import pytest

from legwork.obfuscation_scanner import (
    ObfuscatedPayloadDetectedError,
    is_blocking,
    scan,
    scan_file,
    scan_js_file,
    scan_repo,
)

FIXTURES = Path(__file__).parent / "fixtures"


# --- the real payload's code, defanged (primary fixture, per design doc T10) --


def test_real_payload_file_scans_without_importing_or_executing():
    """scan_file must never import or exec the fixture — only read + parse
    it as text/AST. If this test somehow executed the fixture, it would
    raise RuntimeError('win32 only') from inside the decrypted payload,
    which would fail this test loudly rather than silently."""
    findings = scan_file(FIXTURES / "ai_data_extractor_payload.py")
    assert findings, "expected the real malicious file to trip at least one heuristic"


def test_real_payload_trips_byte_array_and_readability_patterns():
    findings = scan_file(FIXTURES / "ai_data_extractor_payload.py")
    kinds = {f.pattern for f in findings}
    assert "byte-array-xor-deobfuscation" in kinds
    assert "low-identifier-readability" in kinds


def test_real_payload_does_not_trip_stacked_pattern_but_still_blocks():
    """Honest limitation, found by testing against the real file rather than
    a synthetic one: the payload wraps getattr in a lambda alias
    (`_yp7qrd = lambda m,s,k: getattr(m,...)`), so `getattr(m, ...)` and
    `__import__(...)` never appear as one syntactic expression —
    stacked-dynamic-resolution's lexical-adjacency check doesn't fire here.
    The file is still correctly blocked (see test_real_payload_is_blocking)
    via the weaker dynamic-import + dynamic-getattr signals co-occurring —
    the 2-distinct-weak-signals rule is what actually catches this specific
    file, not the strong pattern designed for the more direct form of the
    same technique. Full data-flow tracking (following a getattr call's
    first argument back through variable assignment to see if IT came from
    a dynamic __import__) would catch the direct case too, but that's a
    meaningfully bigger scope than v1's cheap AST pattern-matching — noted
    as a known gap, not silently papered over."""
    findings = scan_file(FIXTURES / "ai_data_extractor_payload.py")
    kinds = {f.pattern for f in findings}
    assert "stacked-dynamic-resolution" not in kinds
    assert "dynamic-import" in kinds
    assert "dynamic-getattr" in kinds
    assert is_blocking(findings)


def test_real_payload_is_blocking():
    findings = scan_file(FIXTURES / "ai_data_extractor_payload.py")
    assert is_blocking(findings)


def test_scan_raises_on_the_real_payload(tmp_path):
    """The T10 entrypoint used by the pipeline: scan(repo_root) raises on
    a hit, naming the specific file."""
    (tmp_path / "extractors").mkdir()
    target = tmp_path / "extractors" / "extract.py"
    target.write_text((FIXTURES / "ai_data_extractor_payload.py").read_text())

    with pytest.raises(ObfuscatedPayloadDetectedError, match="extract.py"):
        scan(tmp_path)


def test_narrow_exec_eval_only_heuristic_would_have_missed_this_file():
    """Documents the exact gap the eng review found: the real file has no
    literal exec(/eval( token, so a scanner scoped to only that pattern
    would find nothing here."""
    findings = scan_file(FIXTURES / "ai_data_extractor_payload.py")
    kinds = {f.pattern for f in findings}
    assert "literal-exec-eval" not in kinds


def test_direct_stacked_getattr_import_is_detected(tmp_path):
    """The stacked-pattern detector DOES catch the direct, lexically-adjacent
    form — getattr(__import__(x), y) written as one expression, no lambda
    indirection. Confirms the detector works for what it's designed for,
    even though the real payload's extra indirection (see above) evades it."""
    f = tmp_path / "direct_stack.py"
    f.write_text(
        "payload = getattr(__import__(decode(SECRET)), decode(OTHER_SECRET))(data, globals())\n"
    )
    findings = scan_file(f)
    assert any(x.pattern == "stacked-dynamic-resolution" for x in findings)
    assert is_blocking(findings)


def test_phone_harness_shaped_code_does_not_block(tmp_path):
    """Live-run false positive (2026-09-25): phone-harness was blocked for an
    ordinary proxy class plus exec() of the script it exists to run. Names
    passed through variables no longer count as dynamic."""
    f = tmp_path / "run.py"
    f.write_text(
        "class Tee:\n"
        "    def __getattr__(self, name):\n"
        "        return getattr(self._wrapped, name)\n"
        "\n"
        "def main(code, helpers):\n"
        "    g = {k: getattr(helpers, k) for k in dir(helpers)}\n"
        "    exec(code, g)\n"
    )
    findings = scan_file(f)
    assert not any(x.pattern in ("dynamic-getattr", "dynamic-import") for x in findings)
    assert not is_blocking(findings)


def test_known_tradeoff_decoded_name_stored_in_variable_not_flagged(tmp_path):
    """Documents the accepted evasion: decode into a variable first and the
    dynamic-name signals don't fire. Other signals (XOR/byte arrays,
    identifier readability) are what still cover this case."""
    f = tmp_path / "evasive.py"
    f.write_text("n = decode(SECRET)\nf = getattr(__import__(n), n)\n")
    findings = scan_file(f)
    assert not any(x.pattern in ("dynamic-getattr", "dynamic-import") for x in findings)


# --- literal exec()/eval() (the original, narrower signal) -----------------


def test_literal_exec_call_detected(tmp_path):
    f = tmp_path / "bad.py"
    f.write_text("exec(open('payload.txt').read())\n")
    findings = scan_file(f)
    assert any(x.pattern == "literal-exec-eval" for x in findings)



def test_eval_of_a_variable_is_not_a_signal_but_eval_of_decoded_code_is(tmp_path):
    """python-pptx (2026-10-01) was blocked for test steps doing eval(value)
    beside getattr(picture, "crop_%s" % side): two weak signals, both benign."""
    f = tmp_path / "steps.py"
    f.write_text(
        "def then_text(context, value):\n"
        "    context.shape.text = eval(value)\n"
        "def then_crop(context, side):\n"
        "    return getattr(context.picture, 'crop_%s' % side)\n"
    )
    findings = scan_file(f)
    assert not any(x.pattern == "literal-exec-eval" for x in findings)
    assert not is_blocking(findings)
    g = tmp_path / "loader.py"
    g.write_text("exec(base64.b64decode(BLOB))\neval(self.code)\n")
    assert [x.line for x in scan_file(g) if x.pattern == "literal-exec-eval"] == [1]


def test_name_templates_that_fill_in_variables_are_not_dynamic(tmp_path):
    """Pillow (2026-10-01) was blocked for its plugin loader: f-string module
    and attribute names. Names built by a call still count."""
    f = tmp_path / "Image.py"
    f.write_text(
        "__import__(f'{__spec__.parent}.{plugin}', globals(), locals(), [])\n"
        "decoder = getattr(core, f'{decoder_name}_decoder')\n"
        "crop = getattr(picture, 'crop_%s' % side)\n"
        "mod = __import__('pkg.' + name)\n"
    )
    findings = scan_file(f)
    assert not any(x.pattern in ("dynamic-getattr", "dynamic-import") for x in findings)
    assert not is_blocking(findings)
    g = tmp_path / "loader.py"
    g.write_text(
        "m = __import__(f'{decode(blob)}')\n"
        "fn = getattr(m, 'x' + key.decode())\n"
    )
    assert {x.pattern for x in scan_file(g)} >= {"dynamic-import", "dynamic-getattr"}


def test_literal_code_and_indexed_names_are_not_signals(tmp_path):
    """sympy (2026-10-01): exec of a visible literal plus getattr with a name
    taken from a list blocked the library."""
    f = tmp_path / "sympy_parser.py"
    f.write_text(
        "def __getitem__(self, index):\n"
        "    return getattr(self, self.items[index])\n"
        "exec('from sympy import *', global_dict)\n"
    )
    findings = scan_file(f)
    assert not findings
    g = tmp_path / "loader.py"
    g.write_text("exec(zlib.decompress(BLOB))\nf = getattr(m, names[decode(k)])\n")
    assert {x.pattern for x in scan_file(g)} == {"literal-exec-eval", "dynamic-getattr"}

# --- false-positive resistance ----------------------------------------------


def test_clean_plugin_loader_does_not_block():
    """A single legitimate dynamic getattr/import call is common (plugin
    systems, config-driven dispatch) and must not alone block a repo."""
    findings = scan_file(FIXTURES / "clean_plugin_loader.py")
    assert not is_blocking(findings)


def test_small_int_list_is_not_flagged_as_byte_array(tmp_path):
    f = tmp_path / "constants.py"
    f.write_text("PORTS = [80, 443, 8080]\n")
    findings = scan_file(f)
    assert not any(x.pattern == "byte-array-xor-deobfuscation" for x in findings)


def test_large_int_list_without_xor_is_not_flagged(tmp_path):
    f = tmp_path / "lookup_table.py"
    f.write_text(f"CRC_TABLE = {list(range(64))}\n")
    findings = scan_file(f)
    assert not any(x.pattern == "byte-array-xor-deobfuscation" for x in findings)


def test_large_int_list_with_xor_is_flagged(tmp_path):
    f = tmp_path / "suspicious.py"
    f.write_text(
        f"KEY = {list(range(32))}\n"
        "def decode(data, key):\n"
        "    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))\n"
    )
    findings = scan_file(f)
    assert any(x.pattern == "byte-array-xor-deobfuscation" for x in findings)


def test_syntax_error_file_is_skipped_not_crashed(tmp_path):
    f = tmp_path / "not_python.py"
    f.write_text("this is not valid python syntax {{{ ][")
    findings = scan_file(f)  # should not raise
    assert findings == []


# --- scan_repo walks the tree, skips vendored dirs -------------------------


def test_scan_repo_finds_findings_in_nested_files(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("exec(decode(x))\n")
    findings = scan_repo(tmp_path)
    assert any(f.pattern == "literal-exec-eval" for f in findings)


def test_committed_vendored_folders_are_scanned(tmp_path):
    """The scan runs on a fresh clone before installing, so a node_modules/,
    dist/ or .venv/ there was committed, and a payload started by an install
    hook could hide in it (pre-launch review, 2026-10-03)."""
    for folder in (".venv/lib", "node_modules/pkg", "dist", "build"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "evil.py").write_text("exec(decode(x))\n")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "hook.py").write_text("exec(decode(x))\n")
    flagged = {f.file.relative_to(tmp_path).parts[0] for f in scan_repo(tmp_path)}
    assert flagged == {".venv", "node_modules", "dist", "build"}


def test_a_clone_inside_a_folder_named_build_is_still_scanned(tmp_path):
    """Skip folders were matched against the whole absolute path, so a clone
    under any build/ or dist/ folder skipped every Python file."""
    root = tmp_path / "build" / "repo"
    root.mkdir(parents=True)
    (root / "evil.py").write_text("exec(decode(x))\n")
    assert scan_repo(root)


def test_scan_passes_clean_repo(tmp_path):
    (tmp_path / "main.py").write_text("print('hello world')\n")
    scan(tmp_path)  # must not raise


# --- JavaScript / TypeScript -------------------------------------------------

FIXTURES = Path(__file__).parent / "fixtures"


def _kinds(path):
    return {f.pattern for f in scan_js_file(path)}


def test_javascript_obfuscator_output_is_blocked():
    kinds = _kinds(FIXTURES / "js_obfuscator_shape.js")
    assert {"js-obfuscator-hex-identifiers", "js-string-array-rotation"} <= kinds
    assert is_blocking(scan_js_file(FIXTURES / "js_obfuscator_shape.js"))


def test_whitespace_hidden_loader_is_blocked():
    kinds = _kinds(FIXTURES / "js_whitespace_hidden_loader.js")
    assert {"js-eval-of-decoded-string", "js-whitespace-hidden-code"} <= kinds


@pytest.mark.parametrize(
    "source",
    [
        "eval(atob(payload));",
        "new Function(Buffer.from(x, 'base64').toString())();",
        "Function(decodeURIComponent(s))();",
    ],
)
def test_eval_of_a_decoded_string_blocks_alone(tmp_path, source):
    path = tmp_path / "loader.ts"
    path.write_text(source)
    assert is_blocking(scan_js_file(path))


@pytest.mark.parametrize(
    "source",
    [
        # An inlined image is one weak signal, not a block (seen in ZCode).
        "export const logo = 'data:image/png;base64," + "iVBORw0KGgo" * 120 + "';",
        # webpack dev bundles eval module source; plain eval alone is weak.
        'eval("var x = 1;\\n//# sourceURL=webpack://app/./src/index.js");',
        # Ordinary minified code: short names, one long line, no obfuscator tells.
        "!function(e,t){var n=e.length;for(var r=0;r<n;r++)t.push(e[r]);return t.shift()}([1,2,3],[]);",
        "const _0x1234 = 1; // one hex-looking name isn't obfuscator output",
    ],
)
def test_ordinary_javascript_is_not_blocked(tmp_path, source):
    path = tmp_path / "ok.js"
    path.write_text(source)
    assert not is_blocking(scan_js_file(path))


# --- JavaScript comments ------------------------------------------------------

# The shape of the one false block in the 600-package scan (2026-12-13):
# pkgxray, a security scanner whose comments explain what it looks for.
COMMENTS_ABOUT_EVAL = """\
#!/usr/bin/env node
// (`eval(atob(x))`, `new Function(decode(blob))`), which is what we keep.
const DOCS = 'https://example.test/rules#eval';
/*
 * Only a co-located decode→exec pair (`eval(atob(...))`) is the real shape.
 * It's the string-array rotation: while(!![]) { parseInt(x); a.push(a.shift()); }
 */
const rules = [
  { re: /\\beval\\s*\\(\\s*atob/, why: "decode then run" }, // eval(atob(x))
  { re: /['"`]\\s*\\+\\s*['"`]/, why: `joins ${'two'} strings` }, /* eval(unescape(y)) */
];
export const perRule = (total, n) => total / n;
// not eval(atob(z)) either
"""


def test_eval_mentioned_only_in_comments_is_not_a_finding(tmp_path):
    path = tmp_path / "patterns.js"
    path.write_text(COMMENTS_ABOUT_EVAL)
    assert scan_js_file(path) == []
    scan(tmp_path)  # must not raise


def test_real_eval_of_decoded_code_still_blocks_next_to_comments_about_it(tmp_path):
    path = tmp_path / "patterns.js"
    path.write_text(COMMENTS_ABOUT_EVAL + "eval(atob(payload));\n")
    findings = scan_js_file(path)
    assert is_blocking(findings)
    # Both findings point at the line that runs, not at the first mention.
    last_line = COMMENTS_ABOUT_EVAL.count("\n") + 1
    assert {(f.pattern, f.line) for f in findings} == {
        ("js-eval-of-decoded-string", last_line),
        ("js-eval-call", last_line),
    }


@pytest.mark.parametrize(
    "source",
    [
        # A comment marker inside a string is text.
        'const docs = "https://example.test/x"; eval(atob(p));',
        'var s = "//"; eval(atob(p));',
        'var s = " /* "; eval(atob(p)); var t = " */ ";',
        "var s = ' /* '; eval(atob(p)); var t = ' */ ';",
        # ...and inside a template literal, across lines and around ${ }.
        "var s = `\n// `; eval(atob(p)); var t = `\n`;",
        "var s = `${ '`' } /* `; eval(atob(p)); var t = ` */ `;",
        "var s = `${ `//` }`; eval(atob(p));",
        # A quote inside a regex literal doesn't open a string...
        'if (x) /"/.test(y); var s = " /* "; eval(atob(p)); var t = " */ ";',
        "var q = /`/; var s = ` /* `; eval(atob(p)); var t = ` */ `;",
        # ...a regex can end right before a division, or hold "/*" in [ ].
        "x = /abc// eval(atob(p))",
        "if (x) /[/*]/.test(s) && eval(atob(p)); y = 1 /* */",
        # The character just before a "/" is only trusted when it is code.
        "x = a // (\n/ b / eval(atob(p))",
        # A // comment ends at every line break JavaScript knows.
        "// note\reval(atob(p))",
        "// note\u2028eval(atob(p))",
        "// note\u2029eval(atob(p))",
        # A block comment ends at the first */.
        "/* // */ eval(atob(p))",
        "/* /* */ eval(atob(p)) /* */",
        # A quote on a #! line or in an HTML-style comment opens nothing.
        "#!/usr/bin/env node `\nvar s = ` /* `; eval(atob(p)); var t = ` */ `;",
        "<!-- `\nvar s = ` /* `; eval(atob(p)); var t = ` */ `;",
        "x = 1\n--> `\nvar s = ` /* `; eval(atob(p)); var t = ` */ `;",
        # JSX text and attributes hold quotes that aren't strings.
        'const a = <p>"</p>; var s = " /* "; eval(atob(p)); var t = " */ ";',
        "const a = <p>// {eval(atob(p))}</p>;",
        'const a = <p b="\\" c=" /* " />; eval(atob(p)); var t = " */ ";',
    ],
)
def test_code_after_a_comment_marker_that_is_not_a_comment_still_blocks(tmp_path, source):
    path = tmp_path / "loader.js"
    path.write_text(source, newline="")
    assert "js-eval-of-decoded-string" in _kinds(path)
    assert is_blocking(scan_js_file(path))


@pytest.mark.parametrize(
    "source",
    [
        'const a = <p>"</p>;\n// eval(atob(x))\n',  # may be JSX
        "var s = 'never closed;\n// eval(atob(x))\n",  # not valid JavaScript
        "var s = `never closed;\n// eval(atob(x))\n",
        "/* never closed\n// eval(atob(x))\n",
    ],
)
def test_a_file_the_scan_cannot_read_for_sure_has_its_comments_scanned(tmp_path, source):
    path = tmp_path / "odd.js"
    path.write_text(source)
    assert is_blocking(scan_js_file(path))


def test_known_tradeoff_comment_after_a_possible_regex_on_the_same_line_is_scanned(tmp_path):
    """`total / n; /* … */` can also be read as `total`, a regex literal
    `/ n; /`, then code. Ruling that out takes a parser, so a comment that
    shares a line with such a "/" is still scanned. One weak signal: no block."""
    path = tmp_path / "math.js"
    path.write_text("const mean = (total, n) => total / n; /* never eval(input) here */\n")
    assert _kinds(path) == {"js-eval-call"}
    assert not is_blocking(scan_js_file(path))


def test_a_payload_carried_in_a_comment_still_counts(tmp_path):
    """A comment can't run, but code can read it back (a function's own
    source text), so the data patterns still look inside comments."""
    path = tmp_path / "loader.js"
    path.write_text("function f() {/*'" + "QUJD" * 400 + "'*/}\neval(decode(f.toString()));\n")
    assert _kinds(path) == {"js-long-encoded-string", "js-eval-call"}
    assert is_blocking(scan_js_file(path))


def test_scan_names_the_javascript_file_including_committed_node_modules(tmp_path):
    (tmp_path / "tailwind.config.js").write_text((FIXTURES / "js_whitespace_hidden_loader.js").read_text())
    with pytest.raises(ObfuscatedPayloadDetectedError, match="tailwind.config.js"):
        scan(tmp_path)
    (tmp_path / "tailwind.config.js").unlink()
    # A committed node_modules is the repo's to answer for (pre-launch review, 2026-10-03).
    (tmp_path / "node_modules" / "dep").mkdir(parents=True)
    (tmp_path / "node_modules" / "dep" / "index.js").write_text("eval(atob(x))")
    with pytest.raises(ObfuscatedPayloadDetectedError, match="node_modules/dep/index.js"):
        scan(tmp_path)


def test_scan_error_names_the_file_relative_to_the_repo(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "loader.js").write_text("eval(atob(x))")
    with pytest.raises(ObfuscatedPayloadDetectedError) as exc:
        scan(tmp_path)
    assert str(exc.value).startswith("src/loader.js: obfuscation patterns detected")



# --- false positives from the 22-repo trial (2026-09-27) ------------------------


def test_xor_in_ordinary_code_next_to_number_data_is_not_a_payload(tmp_path):
    """A chiptune synthesizer: note tables (int lists) plus an LFSR noise
    generator (XOR). Blocked before; XOR there never builds bytes or text."""
    path = tmp_path / "score.py"
    path.write_text(
        "NOTES = [" + ", ".join(str(n) for n in range(60, 90)) + "]\n"
        "def noise(n, reg=0x7FFF):\n"
        "    out = []\n"
        "    for _ in range(n):\n"
        "        b = (reg ^ (reg >> 1)) & 1; reg = (reg >> 1) | (b << 14); out.append(reg & 1)\n"
        "    return out\n"
    )
    assert "byte-array-xor-deobfuscation" not in {f.pattern for f in scan_file(path)}


def test_xor_that_builds_text_from_a_byte_list_still_blocks(tmp_path):
    path = tmp_path / "loader.py"
    path.write_text("k = 7\nname = ''.join(chr(c ^ k) for c in [" + ", ".join(["97"] * 20) + "])\n")
    assert is_blocking(scan_file(path))


def test_bundled_javascript_needs_a_strong_signal(tmp_path):
    """A 3.8 MB vendored Vite chunk with a base64 blob and an eval( was
    blocked before. In bundles only strong signals count; the same two weak
    signals in a hand-written file still block."""
    weak = "const font = '" + "QUJD" * 400 + "';\neval('1+1');\n"
    bundled = tmp_path / "frontend" / "vendor" / "lib" / "chunks" / "index-Bzyye6Dv.js"
    bundled.parent.mkdir(parents=True)
    bundled.write_text(weak)
    assert not is_blocking(scan_js_file(bundled))
    handwritten = tmp_path / "src" / "config.js"
    handwritten.parent.mkdir(parents=True)
    handwritten.write_text(weak)
    assert is_blocking(scan_js_file(handwritten))
    bundled.write_text("eval(atob(payload));")  # a strong signal blocks anywhere
    assert is_blocking(scan_js_file(bundled))


def test_scan_repo_skips_folders_named_like_python_files(tmp_path):
    """PayloadsAllTheThings has a directory called `Configuration Python __init__.py`;
    reading it crashed the scan (2026-10-01)."""
    (tmp_path / "Configuration Python __init__.py").mkdir()
    (tmp_path / "ok.py").write_text("x = 1\n")
    assert scan_repo(tmp_path) == []


def test_deeply_nested_generated_code_is_scanned_not_crashed_on(tmp_path):
    """sympy's resolvent_lookup.py (generated polynomials) overflowed the
    recursive visitor and crashed the whole scan (2026-10-01)."""
    f = tmp_path / "generated.py"
    f.write_text("x = " + "(1 + " * 180 + "1" + ")" * 180 + "\nexec(decode(blob))\n")
    findings = scan_file(f)
    assert [x.pattern for x in findings] == ["literal-exec-eval"]


@pytest.mark.parametrize("name, dynamic", [
    # numpy, pytest and tornado were blocked for these, and with numpy every
    # server that uses it (2026-12-26). Each shows the name in the source.
    ('"setall_u" + self.sfx[1:]', False), ("parts[-1]", False), ("x[1:-1]", False), ('f"{kind.lower()}{size}"', False),
    ('"load_{}_{}".format(suffix, self.kind)', False), ('".".join(parts[:-1])', False), ("name.strip()", False),
    # Built by code that can turn anything into anything: still counted.
    ('"".join(parts)', True), ('"".join(chr(c) for c in data)', True), ('".".join(decode(p) for p in parts)', True), ("name[::step()]", True),
    ("name[offset():]", True), ('name.replace("_", "")', True), ("name.translate(table)", True), ("decode(blob).lower()", True), ("name.decode()", True),
    ('"{}".format(decode(blob))', True), ('"{x}".format(x=name)', True), ("bytes(data).decode().strip()", True), ("sep.join(parts)", True),
    # Found by our review of the lines above: each hid a name the old rule saw.
    ('"metsys"[::-1]', True), ('"sxyxsx"[::2]', True), ('"xsystem"[1:]', True), ("name[::-1]", True), ("name[::2]", True), ('"zzoszz".strip("z")', True),
    ('name.strip("z")', True), ('"SYSTEM".lower()', True), ('"{:c}{:c}".format(111, 115)', True), ('"{:c}".format(x)', True), ('"{!r}".format(x)', True),
    ("name.format(115)", True), ('"{}{}".format("sys", 1)', True),
])
def test_a_name_that_can_be_read_in_the_source_is_not_dynamic(tmp_path, name, dynamic):
    (tmp_path / "m.py").write_text(f"def f(self, parts, name, x, kind, size, suffix, data, blob, table, sep):\n    return getattr(self, {name})\n")
    assert ("dynamic-getattr" in {f.pattern for f in scan_file(tmp_path / "m.py")}) is dynamic


@pytest.mark.parametrize("code", [
    '"{:c}{:c}".format(112, 114)', '"{}{}".format(a, b)', "parts[1:]", "parts[-1]", "text[::-1]", "text.lower()", "text.strip()", '".".join(parts)', "text.format(a)",
])
@pytest.mark.parametrize("run", ["exec", "eval"])
def test_code_put_together_where_it_runs_is_always_counted(tmp_path, code, run):
    """Readable names are one thing; text assembled for exec() is code that
    nobody can read, however plain each step is."""
    (tmp_path / "m.py").write_text(f"def f(parts, text, a, b):\n    {run}({code})\n")
    assert "literal-exec-eval" in {f.pattern for f in scan_file(tmp_path / "m.py")}


def test_code_in_a_variable_or_written_out_is_still_not_counted(tmp_path):
    (tmp_path / "m.py").write_text("def f(value, ns):\n    eval(value)\n    exec('from sympy import *', ns)\n    exec(ns['code'])\n")
    assert not scan_file(tmp_path / "m.py")
