"""Static pre-execution scan for obfuscated/malicious code patterns.

Design doc: docs/designs/legwork-jit-ai-runtime.md, T10. Runs against the
full cloned repo tree (see repo_fetcher.py) before README parsing, codegen,
install, or invoke ever touch it.

Written specifically against a real malicious file found in the validation
spike (kruzovic7/ai-data-extractor, 2026-09-22): XOR-decoded string
literals resolved into an exec() call via
`getattr(__import__(xor_decoded), xor_decoded)`, with zero literal
`exec(` or `eval(` token anywhere in the source — built specifically to
evade a naive grep for those two names. See
tests/fixtures/ai_data_extractor_payload.py for the real file's code
(captured from the public repo, payload bytes randomized so it's inert;
used purely as a static-analysis test corpus).

Scope, stated plainly: this is a Python-AST scanner. It covers `.py` files
in the clone; it does not (in v1) analyze other languages (compiled
binaries, JS/TS, Go, etc.) a target repo might contain. Not foolproof — a
sufficiently determined attacker can still evade static heuristics — but
this scope is what actually would have caught the real case above, not
just a narrower exec()/eval() grep.

Severity tiering (why a single dynamic __import__ doesn't auto-block):
legitimate code does use dynamic imports and getattr for real reasons
(plugin loading, lazy imports). A lone weak signal is too noisy to hard-fail
on. The real payload trips several signals AT ONCE in the same file — that
co-occurrence is the actual tell, not any one pattern alone.
"""

from __future__ import annotations

import ast
import functools
import re
import sys
import threading
import warnings
from dataclasses import dataclass
from pathlib import Path

# Only git's own data. The scan runs on a fresh clone before anything is
# installed, so a node_modules/, dist/, build/ or venv/ there was committed by
# the repo, which is where a payload started by an install hook would hide
# (pre-launch review, 2026-10-03).
_SKIP_DIRS = {".git", "__pycache__"}

# Patterns strong enough to block on their own — each is rare in ordinary
# code and was actually present in the real malicious file.
_STRONG_PATTERNS = {"byte-array-xor-deobfuscation", "stacked-dynamic-resolution"}

# Below this many distinct constant ints, a list literal is probably just
# data (a lookup table, test fixture, etc.), not a reconstructed key/payload.
_BYTE_ARRAY_MIN_LEN = 16

# Identifiers matching this shape (leading underscore, 5+ random-looking
# lowercase-alnum chars, no vowel-heavy or word-like structure) are the
# generated-junk-name style the real payload used throughout
# (`_a4jgwq6195`, `_phd7ypcw4d`, `_pha24b`, ...).
_GIBBERISH_NAME_RE = re.compile(r"^_[a-z0-9]{5,}$")
_MIN_GIBBERISH_NAMES = 5
_MIN_GIBBERISH_FRACTION = 0.3


class ObfuscatedPayloadDetectedError(Exception):
    """Static scan found obfuscation patterns strongly associated with a
    hidden, dynamically-executed payload. Repo is refused before install
    or invoke ever run."""


@dataclass(frozen=True)
class Finding:
    file: Path
    line: int
    pattern: str
    detail: str


def _is_literal_str(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _is_computed_name(node: ast.expr) -> bool:
    """True when a module/attribute name is built by an inline expression
    (e.g. `decode(blob).decode()`), not a string literal and not a name
    simply passed in through a variable or attribute.

    Why variables don't count (live-run finding, 2026-09-25): the scanner
    blocked phone-harness on an ordinary proxy class
    (`def __getattr__(self, name): return getattr(self._wrapped, name)`)
    plus the exec() of the script the tool exists to run — two legitimate
    patterns. The real malicious fixture builds its names inline, so it
    still trips this (and its XOR/byte-array signal blocks it on its own).
    Known trade-off: an attacker can store the decoded name in a variable
    first to dodge this particular signal.

    Templates count as plain too (2026-10-01): Pillow's plugin loader does
    `__import__(f"{__spec__.parent}.{plugin}")` and
    `getattr(core, f"{decoder_name}_decoder")`, which blocked the library.
    An f-string or `%`/`+` template that only fills in variables shows the
    name in the source; the real payloads build every name from a call
    (`__import__(_a4jgwq6195([...], 181).decode())`), and still trip this."""
    return not _is_plain_name(node)


def _is_computed_code(node: ast.expr) -> bool:
    """The same for what exec() and eval() run. Text put together there is
    code nobody can read, however plain each step is."""
    return not _is_plain_name(node, code=True)


def _is_whole_number(node: ast.expr) -> bool:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        node = node.operand
    return isinstance(node, ast.Constant) and type(node.value) is int


def _is_plain_name(node: ast.expr, code: bool = False) -> bool:
    if _is_literal_str(node) or isinstance(node, (ast.Name, ast.Attribute)):
        return True
    if code:
        plain = functools.partial(_is_plain_name, code=True)
    else:
        plain = _is_plain_name
    if isinstance(node, ast.JoinedStr):
        return all(_is_literal_str(v) or (isinstance(v, ast.FormattedValue) and plain(v.value)) for v in node.values)
    if isinstance(node, ast.Subscript):  # getattr(self, self.items[i]) (sympy)
        if isinstance(node.slice, ast.Slice):  # "setall_u" + self.sfx[1:] (numpy)
            # Not of a literal, and not with a step: "metsys"[::-1] hides a name.
            return not code and node.slice.step is None and not _is_literal_str(node.value) and plain(node.value) and all(
                part is None or _is_whole_number(part) for part in (node.slice.lower, node.slice.upper))
        return plain(node.value) and (
            isinstance(node.slice, ast.Constant) or (not code and _is_whole_number(node.slice)) or plain(node.slice))
    if not code and isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and not node.keywords:
        return _keeps_the_name(node.func.attr, node.func.value, node.args)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        right = node.right.elts if isinstance(node.right, ast.Tuple) else [node.right]
        return plain(node.left) and all(plain(r) for r in right)
    return False


def _keeps_the_name(method: str, base: ast.expr, args: list[ast.expr]) -> bool:
    """A string method that leaves a name readable in the source. Not replace,
    join, translate or decode: those can turn anything into anything. Nor
    these on a literal, where the plain word could have been written."""
    if method in ("lower", "upper", "title", "capitalize", "strip"):  # f"{kind.lower()}{size}" (numpy)
        return not args and not _is_literal_str(base) and _is_plain_name(base)
    if method == "format":  # "load_{}".format(suffix) (numpy). "{:c}".format(115) spells with numbers.
        readable = not _is_literal_str(base) or not re.search(r"\{[^}]*[:!]", base.value)
        return readable and _is_plain_name(base) and all(_is_plain_name(a) for a in args)
    if method == "join":  # a module's path: ".".join(parts[:-1]) (tornado). Never "".join(...)
        return isinstance(base, ast.Constant) and base.value == "." and len(args) == 1 and _is_plain_name(args[0])
    return False


def _is_int_list_literal(node: ast.expr, min_len: int = _BYTE_ARRAY_MIN_LEN) -> bool:
    if not isinstance(node, (ast.List, ast.Tuple)):
        return False
    if len(node.elts) < min_len:
        return False
    return all(isinstance(e, ast.Constant) and isinstance(e.value, int) for e in node.elts)


_BYTE_BUILDERS = {"bytes", "bytearray", "chr"}


class _Visitor(ast.NodeVisitor):
    def __init__(self, file: Path):
        self.file = file
        self.findings: list[Finding] = []
        self._xor_builds_bytes = False
        self._has_byte_array_literal = False
        self._all_names: set[str] = set()

    def visit_Name(self, node: ast.Name) -> None:
        self._all_names.add(node.id)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._all_names.add(node.name)
        self.generic_visit(node)

    def visit_List(self, node: ast.List) -> None:
        if _is_int_list_literal(node):
            self._has_byte_array_literal = True
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        # XOR feeding bytes()/bytearray()/chr() is how both real payloads
        # decode hidden strings: bytes(v ^ k for v in data). XOR elsewhere
        # (a chiptune noise generator, hashing, bit tricks) isn't — a file
        # with music data and an LFSR was blocked before (2026-09-27 trial).
        if isinstance(func, ast.Name) and func.id in _BYTE_BUILDERS and any(
            isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitXor) for arg in node.args for n in ast.walk(arg)
        ):
            self._xor_builds_bytes = True
        is_dynamic_import = (
            isinstance(func, ast.Name)
            and func.id == "__import__"
            and node.args
            and _is_computed_name(node.args[0])
        )
        is_dynamic_getattr = (
            isinstance(func, ast.Name)
            and func.id == "getattr"
            and len(node.args) >= 2
            and _is_computed_name(node.args[1])
        )

        # Like getattr above, only code that's built inline counts: payloads
        # run what they decode, exec(decode(blob)). Code passed in through a
        # variable (python-pptx's test steps: eval(value)) or written as a
        # literal (sympy: exec('from sympy import *', ns)) isn't hidden;
        # both blocked well-known libraries, 2026-10-01.
        if isinstance(func, ast.Name) and func.id in ("exec", "eval") and node.args and _is_computed_code(node.args[0]):
            self.findings.append(
                Finding(self.file, node.lineno, "literal-exec-eval", f"direct call to {func.id}()")
            )

        if is_dynamic_getattr and isinstance(node.args[0], ast.Call):
            inner = node.args[0]
            inner_is_dynamic_import = (
                isinstance(inner.func, ast.Name)
                and inner.func.id == "__import__"
                and inner.args
                and _is_computed_name(inner.args[0])
            )
            if inner_is_dynamic_import:
                self.findings.append(
                    Finding(
                        self.file,
                        node.lineno,
                        "stacked-dynamic-resolution",
                        "getattr() with a computed attribute name, called on the result of "
                        "__import__() with a computed module name — resolves an arbitrary "
                        "function from an arbitrary module without either name appearing "
                        "as a literal anywhere in the source",
                    )
                )
        elif is_dynamic_import:
            self.findings.append(
                Finding(self.file, node.lineno, "dynamic-import", "__import__() called with a computed module name")
            )
        elif is_dynamic_getattr:
            self.findings.append(
                Finding(self.file, node.lineno, "dynamic-getattr", "getattr() called with a computed attribute name")
            )

        self.generic_visit(node)

    def finalize(self) -> list[Finding]:
        if self._xor_builds_bytes and self._has_byte_array_literal:
            self.findings.append(
                Finding(
                    self.file,
                    0,
                    "byte-array-xor-deobfuscation",
                    "a large integer/byte-array literal and XOR used to build bytes or "
                    "text — the shape of a string/bytes deobfuscation routine",
                )
            )

        gibberish = [n for n in self._all_names if _GIBBERISH_NAME_RE.match(n)]
        if len(gibberish) >= _MIN_GIBBERISH_NAMES and self._all_names:
            fraction = len(gibberish) / len(self._all_names)
            if fraction >= _MIN_GIBBERISH_FRACTION:
                self.findings.append(
                    Finding(
                        self.file,
                        0,
                        "low-identifier-readability",
                        f"{len(gibberish)}/{len(self._all_names)} names "
                        f"({fraction:.0%}) look machine-generated, not authored",
                    )
                )
        return self.findings


def scan_file(path: Path) -> list[Finding]:
    """Parse and scan one Python file. Returns an empty list for files that
    fail to parse (a file that isn't valid Python isn't in scope for a
    Python-AST scanner — noted as a scope limit, not silently ignored)."""
    return _scan_python(path)[0]


def _scan_python(path: Path) -> tuple[list[Finding], str | None]:
    """(findings, why the file wasn't analysed, if it wasn't)."""
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
        with warnings.catch_warnings():  # the repo's own SyntaxWarnings are noise here
            warnings.simplefilter("ignore")
            tree = ast.parse(source, filename=str(path))
    except (SyntaxError, ValueError, UnicodeDecodeError, RecursionError, MemoryError):
        return [], "this Python can't parse it"
    visitor = _Visitor(path)
    try:
        visitor.visit(tree)
    except RecursionError:
        # Generated code can nest deeper than the default limit (sympy's
        # resolvent_lookup.py crashed the scan, 2026-10-01). Retry with room.
        visitor = _Visitor(path)
        if not _visit_deep(visitor, tree):
            return [Finding(path, 0, "too-deep-to-scan", "nested too deeply to scan")], None
    return visitor.finalize(), None


def _visit_deep(visitor: ast.NodeVisitor, tree: ast.AST) -> bool:
    """Visit `tree` on a thread with a large stack and a raised recursion
    limit. False if even that isn't enough."""
    done = []

    def run():
        try:
            visitor.visit(tree)
            done.append(True)
        except RecursionError:
            pass

    old_limit, old_stack = sys.getrecursionlimit(), threading.stack_size()
    sys.setrecursionlimit(max(old_limit, 100_000))
    threading.stack_size(512 * 1024 * 1024)
    try:
        worker = threading.Thread(target=run)
        worker.start()
        worker.join()
    finally:
        threading.stack_size(old_stack)
        sys.setrecursionlimit(old_limit)
    return bool(done)


# --- JavaScript / TypeScript ------------------------------------------------
#
# No JS parser in the standard library (and Legwork has no dependencies), so
# these are text patterns — each aimed at a specific, common way real JS
# malware hides: javascript-obfuscator output, eval of a decoded string,
# big encoded blobs, and code pushed far off-screen with whitespace (seen in
# fake-repo campaigns that hide a loader at column 500 of a config file).
# Added 2026-09-26: one of the trending trial's three builds was an npm
# package, and the Python-only scan never looked at its code.

_JS_SUFFIXES = {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"}
_JS_MAX_BYTES = 5 * 1024 * 1024

_JS_HEX_IDENT_RE = re.compile(r"\b_0x[0-9a-fA-F]{4,}\b")
_JS_MIN_HEX_IDENTS, _JS_MIN_DISTINCT_HEX_IDENTS = 30, 5
_JS_ROTATION_RE = re.compile(r"while\s*\(\s*!!\s*\[\s*\]\s*\)")
# The obfuscator writes these as ['push'](...) as often as .push(...).
_JS_PUSH_RE = re.compile(r"""\.push\(|\[\s*['"]push['"]\s*\]""")
_JS_SHIFT_RE = re.compile(r"""\.shift\(|\[\s*['"]shift['"]\s*\]""")
_JS_EVAL_DECODED_RE = re.compile(
    r"\b(?:eval|Function)\s*\(\s*(?:atob|Buffer\.from|unescape|decodeURIComponent)\s*\("
    r"|\bnew\s+Function\s*\([^)]*(?:atob|Buffer\.from)\s*\("
)
_JS_B64_BLOB_RE = re.compile(r"""["'`][A-Za-z0-9+/=]{1000,}["'`]""")
_JS_HEX_ESCAPES_RE = re.compile(r"(?:\\x[0-9a-fA-F]{2}){100,}")
_JS_FROMCHARCODE_RE = re.compile(r"fromCharCode\s*\(\s*(?:\d+\s*,\s*){19,}\d+")
_JS_WHITESPACE_HIDDEN_RE = re.compile(r"\S[ \t]{300,}\S")
_JS_EVAL_RE = re.compile(r"(?<![.\w])eval\s*\(")
# The patterns that describe code. A match inside a comment doesn't count.
_JS_CODE_RES = (_JS_HEX_IDENT_RE, _JS_ROTATION_RE, _JS_EVAL_DECODED_RE, _JS_FROMCHARCODE_RE, _JS_EVAL_RE)

_STRONG_PATTERNS |= {"js-obfuscator-hex-identifiers", "js-string-array-rotation", "js-eval-of-decoded-string"}


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


_JS_BUNDLE_DIRS = {"vendor", "vendors", "chunks", "assets", "static", "public", "lib"}
_JS_HASHED_NAME_RE = re.compile(r"[-.][A-Za-z0-9_]{8,}\.(?:m?js|cjs)$")
_JS_MINIFIED_LINE = 5000


def _looks_bundled(path: Path, text: str) -> bool:
    """Built or vendored JavaScript (a Vite chunk, a .min.js, a vendor copy)
    routinely carries base64 blobs (fonts, wasm) and eval; in such files
    only the strong signals count. A 3.8 MB vendored chunk was blocked on
    those two weak signals before (2026-09-27 trial)."""
    return (
        path.name.endswith((".min.js", ".min.mjs"))
        or bool(_JS_HASHED_NAME_RE.search(path.name))
        or bool(_JS_BUNDLE_DIRS & {p.lower() for p in path.parts[:-1]})
        or len(text) > 500_000
        or any(len(line) > _JS_MINIFIED_LINE for line in text.splitlines()[:50])
    )


# --- Comments ---------------------------------------------------------------
#
# A comment can't run, so the patterns that describe code (eval, the
# obfuscator's shapes) shouldn't count a mention inside one. A scan of 600
# registry packages (2026-12-13) blocked exactly one, pkgxray, a security
# scanner whose comments explain `eval(atob(x))`.
#
# Wrongly calling code a comment would be a way past the scan, so
# _blank_js_comments() blanks only what is a comment on every possible
# reading of the file, and leaves the file as it is when it can't tell:
#   - strings, template literals (with nested ${ }) and regex literals are
#     read as the language reads them, so "//" in a string or a URL is text;
#   - a "/" that could be a division or the start of a regex is followed
#     both ways, and readings that end in broken syntax are dropped (such a
#     file doesn't run under that reading);
#   - a file that may hold JSX is left alone: JSX text and attributes can
#     hold quotes that aren't strings, and telling them apart needs a parser.

_JS_LT = "\n\r\u2028\u2029"  # where JavaScript ends a line (and a // comment)
_JS_LT_RE = re.compile(f"[{_JS_LT}]")
_JS_NOT_LT_RE = re.compile(f"[^{_JS_LT}]")
_JS_HASHBANG_RE = re.compile(f"\ufeff?#![^{_JS_LT}]*")
# Where plain code stops being plain. Braces only matter inside `${ }`.
# `<!--` and `-->` start a comment in a script but not in a module.
_JS_STOP_RE = re.compile(r"""['"`/]|<!--|-->""")
_JS_STOP_IN_TEMPLATE_RE = re.compile(r"""['"`/{}]|<!--|-->""")
_JS_STRING_RES = {q: re.compile(rf"{q}(?:[^{q}\\\n\r]|\\(?:\r\n|[\s\S]))*{q}") for q in "'\""}
_JS_TEMPLATE_RE = re.compile(r"(?:[^`\\$]|\\[\s\S]|\$(?!\{))*(`|\$\{)")
# The body of a regex literal after its opening slash, up to the closing one:
# one line, and a "/" inside [ ] doesn't close it.
_JS_REGEX_BODY_RE = re.compile(
    rf"(?:[^/\\\[{_JS_LT}]|\\[^{_JS_LT}]|\[(?:[^\]\\{_JS_LT}]|\\[^{_JS_LT}])*\])+/"
)
# Straight after one of these a "/" can only start a regex: a division needs
# a value on its left. Anything else (a name, a number, ")", "}", "!", "+")
# is followed both ways.
_JS_REGEX_ONLY_AFTER = frozenset("(,=:[&|?{;")
# Every JSX element has a closing tag (`</`) or closes itself (`/>`), with
# only spaces or comments allowed in between.
_JS_MAYBE_JSX_RE = re.compile(
    r"<[\s\ufeff]*(?:/|<!--|-->)"
    r"|/[\s\ufeff]*>"
    rf"|(?://|<!--|-->)[^{_JS_LT}]*[{_JS_LT}][\s\ufeff]*>"
)
_JS_LEX_MAX_NODES = 200_000
_JS_LEX_MAX_DEPTH = 64
_JS_CODE, _JS_TEMPLATE = 0, 1


def _js_lex_steps(text: str, node: tuple):
    """Where the tokenizer can be next from `node` = (position, in code or in
    template text, brace depth per open `${`). Yields (next node, where the
    comment starts): the step covers the text up to the next node's position,
    and a comment, if there is one, is the last part of it. A next node of
    None is a clean end of file. Yielding nothing means this reading isn't
    valid JavaScript."""
    pos, mode, stack = node
    if mode == _JS_TEMPLATE:
        m = _JS_TEMPLATE_RE.match(text, pos)
        if m:
            yield (m.end(), _JS_CODE, stack + (0,) if m.group(1) == "${" else stack), m.end()
        return
    m = (_JS_STOP_IN_TEMPLATE_RE if stack else _JS_STOP_RE).search(text, pos)
    if not m:
        if not stack:
            yield None, len(text)
        return
    i, token = m.start(), m.group()

    def code(at: int, comment_from: int | None = None):
        return (at, _JS_CODE, stack), at if comment_from is None else comment_from

    def line_end() -> int:
        end = _JS_LT_RE.search(text, i)
        return end.start() if end else len(text)

    if token in _JS_STRING_RES:
        string = _JS_STRING_RES[token].match(text, i)
        if string:
            yield code(string.end())
    elif token == "`":
        yield (i + 1, _JS_TEMPLATE, stack), i + 1
    elif token == "{":
        yield (i + 1, _JS_CODE, stack[:-1] + (stack[-1] + 1,)), i + 1
    elif token == "}":
        if stack[-1]:
            yield (i + 1, _JS_CODE, stack[:-1] + (stack[-1] - 1,)), i + 1
        else:
            yield (i + 1, _JS_TEMPLATE, stack[:-1]), i + 1
    elif token in ("<!--", "-->"):
        yield code(line_end(), i)
        yield code(i + 1 if token == "<!--" else i + 3)
    elif text.startswith("//", i):
        yield code(line_end(), i)
    elif text.startswith("/*", i):
        close = text.find("*/", i + 2)
        if close >= 0:
            yield code(close + 2, i)
    else:
        regex = _JS_REGEX_BODY_RE.match(text, i + 1)
        if regex:
            yield code(regex.end())
        # Only what this step itself read as code counts as "just before".
        if text[pos:i].rstrip()[-1:] not in _JS_REGEX_ONLY_AFTER:
            yield code(i + 1)


def _blank_js_comments(text: str) -> str:
    """`text` with every character that is certainly inside a comment
    replaced by a space. Same length, same line breaks, so a match found in
    the result is at the same place in the file. Returns `text` unchanged
    when it can't be sure of anything."""
    if _JS_MAYBE_JSX_RE.search(text):
        return text
    hashbang = _JS_HASHBANG_RE.match(text)
    start = (hashbang.end() if hashbang else 0, _JS_CODE, ())
    steps: dict[tuple, list] = {}
    todo = [start]
    while todo:
        node = todo.pop()
        if node in steps:
            continue
        if len(steps) >= _JS_LEX_MAX_NODES or len(node[2]) > _JS_LEX_MAX_DEPTH:
            return text
        steps[node] = list(_js_lex_steps(text, node))
        todo.extend(nxt for nxt, _ in steps[node] if nxt is not None)
    # Keep only readings that reach a clean end of file. Every step moves
    # forward, so going through the nodes from the back settles each in turn.
    reaches_end: dict[tuple, bool] = {}
    for node in sorted(steps, key=lambda n: n[0], reverse=True):
        reaches_end[node] = any(nxt is None or reaches_end[nxt] for nxt, _ in steps[node])
    if not reaches_end[start]:
        return text
    # Mark what some surviving reading takes for code. The #! line is kept
    # too: the operating system reads it.
    marks = [(0, 1), (start[0], -1)]
    for node, outs in steps.items():
        for nxt, comment_start in outs:
            if nxt is None or reaches_end[nxt]:
                marks += [(node[0], 1), (comment_start, -1)]
    out, readings, last = [], 0, 0
    for at, delta in sorted(marks):
        if at > last:
            out.append(text[last:at] if readings else _JS_NOT_LT_RE.sub(" ", text[last:at]))
            last = at
        readings += delta
    out.append(text[last:])
    return "".join(out)


def scan_js_file(path: Path) -> list[Finding]:
    return _scan_js(path)[0]


def _scan_js(path: Path) -> tuple[list[Finding], str | None]:
    """(findings, why the file wasn't analysed, if it wasn't)."""
    if path.stat().st_size > _JS_MAX_BYTES:
        return [], f"larger than {_JS_MAX_BYTES // (1024 * 1024)} MB"
    text = path.read_text(encoding="utf-8", errors="replace")
    findings: list[Finding] = []

    def add(pattern: str, match: re.Match | None, detail: str) -> None:
        findings.append(Finding(path, _line_of(text, match.start()) if match else 1, pattern, detail))

    # The patterns that describe code look at `code`, the file without its
    # comments. The patterns that describe data or layout (a long encoded
    # string, code pushed off-screen) look at everything: a comment can't
    # run, but it can carry a payload that code reads back.
    code = text
    if any(regex.search(text) for regex in _JS_CODE_RES):
        code = _blank_js_comments(text)

    hex_idents = _JS_HEX_IDENT_RE.findall(code)
    if len(hex_idents) >= _JS_MIN_HEX_IDENTS and len(set(hex_idents)) >= _JS_MIN_DISTINCT_HEX_IDENTS:
        add("js-obfuscator-hex-identifiers", _JS_HEX_IDENT_RE.search(code),
            f"{len(hex_idents)} _0x… identifiers ({len(set(hex_idents))} distinct)")
    rotation = _JS_ROTATION_RE.search(code)
    if rotation and "parseInt(" in code and _JS_PUSH_RE.search(code) and _JS_SHIFT_RE.search(code):
        add("js-string-array-rotation", rotation, "string-array rotation loop (while(!![]) + parseInt + push/shift)")
    for pattern, regex, detail, where in (
        ("js-eval-of-decoded-string", _JS_EVAL_DECODED_RE, "eval/Function of a decoded string", code),
        ("js-long-encoded-string", _JS_B64_BLOB_RE, "base64-looking string of 1000+ chars", text),
        ("js-long-encoded-string", _JS_HEX_ESCAPES_RE, "100+ consecutive \\x escapes", text),
        ("js-fromcharcode-array", _JS_FROMCHARCODE_RE, "String.fromCharCode with 20+ numbers", code),
        ("js-whitespace-hidden-code", _JS_WHITESPACE_HIDDEN_RE, "code after 300+ spaces on one line", text),
        ("js-eval-call", _JS_EVAL_RE, "eval(", code),
    ):
        match = regex.search(where)
        if match:
            add(pattern, match, detail)
    if _looks_bundled(path, text):
        findings = [f for f in findings if f.pattern in _STRONG_PATTERNS]
    return findings, None


def _iter_python_files(root: Path):
    for path in root.rglob("*.py"):
        # A folder can be named x.py (PayloadsAllTheThings has one), and a
        # symlink can point outside the repo: only regular files are read.
        # Parts inside the repo only: a clone under a folder named build/ or
        # dist/ used to skip every Python file.
        if any(part in _SKIP_DIRS for part in path.relative_to(root).parts) or not path.is_file() or path.is_symlink():
            continue
        yield path


def _iter_source_files(root: Path):
    """(path, scanner) for every Python and JS/TS file worth scanning."""
    yield from ((path, _scan_python) for path in _iter_python_files(root))
    for path in sorted(root.rglob("*")):
        if (
            path.suffix in _JS_SUFFIXES
            and path.is_file()
            and not path.is_symlink()
            and not any(part in _SKIP_DIRS for part in path.relative_to(root).parts)
        ):
            yield path, _scan_js


def is_blocking(findings: list[Finding]) -> bool:
    kinds = {f.pattern for f in findings}
    if kinds & _STRONG_PATTERNS:
        return True
    # No single strong pattern, but 2+ distinct weak signals in the same
    # file is also a block — the co-occurrence is the actual tell.
    return len(kinds) >= 2


def scan_repo(root: Path) -> list[Finding]:
    """Scan every Python and JS/TS file under `root`. Returns all findings across all
    files (not just blocking ones) — callers decide what to do with them."""
    all_findings: list[Finding] = []
    for path, scanner in _iter_source_files(root):
        all_findings.extend(scanner(path)[0])
    return all_findings


@dataclass(frozen=True)
class FileResult:
    """What the scan did with one file: `skipped` says why it wasn't
    analysed (and then it has no findings, which is not the same as clean)."""

    file: Path
    kind: str  # "python" or "javascript"
    findings: tuple[Finding, ...]
    skipped: str | None

    @property
    def blocks(self) -> bool:
        return is_blocking(list(self.findings))


def scan_files(root: Path) -> list[FileResult]:
    """Every Python and JS/TS file under `root`, each with its own result,
    for a receipt (`legwork scan`): the same files and the same blocking
    rule as scan(), which stops at the first file that blocks."""
    return [
        FileResult(path, "python" if scanner is _scan_python else "javascript", *_as_result(scanner(path)))
        for path, scanner in _iter_source_files(root)
    ]


def _as_result(scanned: tuple[list[Finding], str | None]) -> tuple[tuple[Finding, ...], str | None]:
    return tuple(scanned[0]), scanned[1]


def scan(root: Path) -> None:
    """The T10 entrypoint: scan `root`, raise ObfuscatedPayloadDetectedError
    on the first file whose findings meet the blocking bar. Scans file by
    file so the error names the specific offending file, not just "somewhere
    in this repo"."""
    for path, scanner in _iter_source_files(root):
        findings, _skipped = scanner(path)
        if is_blocking(findings):
            patterns = ", ".join(sorted({f.pattern for f in findings}))
            # Relative to the repo: the build folder's absolute path is noise.
            where = path.relative_to(root) if path.is_relative_to(root) else path
            raise ObfuscatedPayloadDetectedError(
                f"{where}: obfuscation patterns detected ({patterns}) — refusing "
                "to install or invoke this repo"
            )
