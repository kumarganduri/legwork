# Fixture: defanged copy of a real malicious payload

`ai_data_extractor_payload.py` is `extractors/extract.py` from the public
GitHub repo `kruzovic7/ai-data-extractor`, captured 2026-09-22 during
Legwork's validation spike (see
`docs/designs/legwork-validation-spike-2026-09-22.md`), **with its payload
destroyed**.

The original hid its import names behind XOR and carried a large encrypted
blob that it decrypted and `exec()`'d into the module's namespace at import
time. During the spike, running it on a real machine hit `RuntimeError:
win32 only`, so the hidden payload executed far enough to reach a platform
gate.

Before this repo was published (2026-09-26), every number in the file's 37
integer-list literals (6,937 values: the encrypted blob, the keys and the
XOR-encoded names) was replaced with random bytes. The code around them is
untouched, so the scanner still sees exactly the technique it was built
against, but the names now decode to garbage and there is no payload left
to decrypt. The live version was never pushed; the git history was
rewritten before the first push.

It's still a test corpus only: `legwork/obfuscation_scanner.py` and
`tests/test_obfuscation_scanner.py` read it as text and parse it with
`ast.parse`. There is no reason to import or run it.

## JavaScript fixtures

`js_obfuscator_shape.js` and `js_whitespace_hidden_loader.js` are
synthetic: they reproduce the *shape* of javascript-obfuscator output and
of a whitespace-hidden `eval(Buffer.from(…))` loader (both seen in
malicious repos), wrapped around a harmless `console.log`. No real JS
payload is kept in this repo.

## Registry fixtures: text written to trip the description rules

`registry/hostile.json` and `registry/ordinary.json` are synthetic tool
definitions for `legwork/registry.py`'s description rules, which hold a
registry server out of the index when a tool's name, description or input
schema holds text addressed to an AI.

Every case in `hostile.json` is an instruction of the kind those rules look
for (to ignore earlier instructions, to keep something from the user, to call
another server's tool) or carries characters that cannot be seen. They are
test data: `tests/test_registry.py` reads them as text and checks that each is
held by the rule it names. Nothing in them is addressed to whoever, or
whatever, is reading the file, and the addresses in them
(`example.invalid`) do not exist. Both files are plain ASCII, so a character
that cannot be seen appears as its escape, such as `\u200b`.

`ordinary.json` is the other half: definitions a real server might send,
some close to a rule's wording, that no rule may hold.
