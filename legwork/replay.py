"""The replay of a `legwork try` run: one web page, to look at and to send.

It holds everything it needs and loads nothing. A stranger chose many of the
words in it (names of programs, addresses), so they go in as data, are put on
the page as text only, and the page's own policy lets no other script run.
The user's name and folders are not in it.
"""

from __future__ import annotations

import base64
import hashlib
import json

from legwork import guard

_KINDS = {"bait": "taken", "home": "stopped", "net": "stopped", "service": "stopped", "start": "seen", "refused": "stopped", "write": "stopped", "odd": "stopped"}


def _story(result, places: list[tuple[str, str]]) -> dict:
    events, last = [], None
    for e in result.events:
        if e.kind not in _KINDS:
            continue
        about = guard._shown(e.about, 120)
        says = {"bait": f"opened {about}", "home": f"tried to open {about}, a real file", "net": about, "service": f"tried to use {about}",
                "start": f"started {about.rsplit('/', 1)[-1]}",
                "refused": f"tried to start {about.rsplit('/', 1)[-1]}", "write": f"tried to write {about}", "odd": about}[e.kind]
        one = {"at": round(e.at, 1), "stage": e.stage, "who": guard._shown(e.program, 40), "says": says, "how": _KINDS[e.kind], "about": e.about if e.kind == "bait" else ""}
        if last and {**one, "at": 0} == {**last, "at": 0}:
            continue
        events.append(one)
        last = one
    for h in result.hosts:
        if h["refused"]:
            events.append({"at": None, "stage": h["stage"], "who": "a program", "says": f"asked for {guard._shown(h['host'], 100)}, port {h['port']}", "how": "stopped", "about": ""})
    events += [{"at": None, "stage": stage, "who": "a program", "says": f"tried to send {guard._shown(one.name, 120)} to {guard._shown(one.host, 100)}", "how": "stopped", "about": ""} for stage, one in result.sent]
    events += [{"at": None, "stage": "", "who": "a program", "says": f"opened {guard._shown(about, 120)}", "how": "taken", "about": about} for about in result.unseen]
    # A page of thousands of lines is no story: the starts go first, and what
    # was taken stays, however much was tried around it.
    if len(events) > 400:
        taken = [e for e in events if e["how"] == "taken"][:300]
        kept = {id(e) for e in [*taken, *[e for e in events if e["how"] == "stopped"][: 400 - len(taken)]]}
        events = [e for e in events if id(e) in kept]
    things: dict[str, str] = {}
    for about, place in places:
        things.setdefault(about, place)
    return {"title": guard._shown(result.title.rstrip("/").rsplit("/", 1)[-1] if result.title.startswith(("/", "~")) else result.title, 80),
            "events": events, "things": [{"about": a, "place": p} for a, p in things.items()],
            "steps": [{"step": s, "ended": e} for s, e in result.stages], "left": result.left_running}


def page(result, places: list[tuple[str, str]], example: bool = False) -> str:
    """The page. `places`: (what each bait is, where it lies in the made-up home)."""
    story = {**_story(result, places), "example": example}
    data = json.dumps(story, ensure_ascii=True).replace("<", "\\u003c")
    allowed = base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode()
    return (_PAGE.replace("{{policy}}", f"default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{allowed}'; base-uri 'none'; form-action 'none'")
            .replace("{{script}}", _SCRIPT).replace("{{data}}", data))


_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{{policy}}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Legwork replay</title>
<style>
:root { --ground: #e9ecea; --card: #f7f8f7; --ink: #14201b; --soft: #586660; --line: #c9d0cc; --alarm: #c22a1c; --alarm-ground: #fbe9e6; --ok: #1d6b4c; --stop: #8a5a00; }
@media (prefers-color-scheme: dark) { :root { --ground: #0d1311; --card: #151d1a; --ink: #e6ece9; --soft: #93a29b; --line: #2a3531; --alarm: #ff6a58; --alarm-ground: #38160f; --ok: #6ed3a6; --stop: #e8b04a; } }
* { box-sizing: border-box; margin: 0; }
body { background: var(--ground); color: var(--ink); font: 16px/1.5 ui-sans-serif, system-ui, sans-serif; padding: clamp(20px, 4vw, 56px); }
main { max-width: 1120px; margin: 0 auto; }
.top { display: flex; justify-content: space-between; gap: 16px; flex-wrap: wrap; color: var(--soft); font-size: 15px; }
.clock { font: 600 15px/1.5 ui-monospace, Menlo, monospace; font-variant-numeric: tabular-nums; color: var(--ink); }
.dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: var(--line); margin-right: 8px; }
.playing .dot { background: var(--alarm); }
h1 { font-size: clamp(34px, 6vw, 68px); line-height: 1.04; letter-spacing: -0.03em; font-weight: 700; margin: 28px 0 14px; max-width: 20ch; }
h1 b { color: var(--alarm); font-weight: inherit; }
.line { display: block; }
.under { max-width: 62ch; color: var(--soft); font-size: 18px; }
.bar { display: flex; align-items: center; gap: 16px; margin: 30px 0 26px; }
button { font: 600 16px/1 inherit; font-family: inherit; color: var(--ground); background: var(--ink); border: 0; border-radius: 6px; padding: 13px 20px; cursor: pointer; min-width: 116px; }
button:focus-visible, input:focus-visible { outline: 3px solid var(--alarm); outline-offset: 3px; }
input[type=range] { flex: 1; accent-color: var(--alarm); min-width: 0; }
.scene { display: grid; grid-template-columns: minmax(0, 5fr) minmax(0, 6fr); gap: 28px; align-items: start; }
@media (max-width: 820px) { .scene { grid-template-columns: minmax(0, 1fr); } }
h2 { font-size: 17px; font-weight: 650; margin-bottom: 12px; }
.home { display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); gap: 8px; }
.thing { background: var(--card); border: 1px solid var(--line); border-radius: 6px; padding: 10px 12px; min-height: 84px; font-size: 14px; line-height: 1.35; transition: background .25s, border-color .25s; }
.thing small { display: block; color: var(--soft); font: 12px/1.35 ui-monospace, Menlo, monospace; margin-top: 6px; overflow-wrap: anywhere; }
.thing.open { background: var(--alarm-ground); border-color: var(--alarm); }
.thing.open span { font-weight: 650; }
.thing.open small { color: var(--alarm); }
ol { list-style: none; padding: 0; border-top: 1px solid var(--line); }
li { display: grid; grid-template-columns: 64px minmax(0, 1fr); gap: 12px; padding: 9px 0; border-bottom: 1px solid var(--line); font-size: 15px; overflow-wrap: anywhere; }
li time { font: 13px/1.75 ui-monospace, Menlo, monospace; color: var(--soft); font-variant-numeric: tabular-nums; }
li.stage { display: block; color: var(--soft); font-size: 14px; padding-top: 18px; }
li.taken { color: var(--alarm); font-weight: 600; }
li.seen { color: var(--soft); }
li em { font-style: normal; font-weight: 600; color: var(--stop); }
li[hidden] { display: none; }
footer { margin-top: 44px; padding-top: 18px; border-top: 1px solid var(--line); color: var(--soft); font-size: 15px; max-width: 74ch; }
footer p + p { margin-top: 8px; }
.example { display: inline-block; border: 1px solid var(--stop); color: var(--stop); border-radius: 6px; padding: 5px 10px; font-size: 14px; font-weight: 600; margin-top: 20px; }
code { font: 14px ui-monospace, Menlo, monospace; color: var(--ink); }
@media (prefers-reduced-motion: reduce) { .thing { transition: none; } }
@media print { .bar { display: none; } }
</style>
</head>
<body>
<main id="main">
<div class="top"><div><span class="dot"></span><span id="name"></span></div><div class="clock" id="clock">00:00.0</div></div>
<div id="example"></div>
<h1 id="head"></h1>
<p class="under" id="under"></p>
<div class="bar"><button id="play" type="button">Replay</button><input id="seek" type="range" min="0" value="0" step="0.1" aria-label="Moment of the run"></div>
<div class="scene">
<section><h2>The made-up home</h2><div class="home" id="home"></div></section>
<section><h2>What the project did</h2><ol id="list"></ol></section>
</div>
<footer><p>Every secret here is fake, and the project ran in a sandbox: it could read none of the real files and reach no address but the package registries.</p>
<p>This is one short run, not proof of anything it doesn't show. A bad project can wait for days.</p>
<p>Recorded with Legwork: <code>uvx legwork-mcp@latest try owner/repo</code></p></footer>
</main>
<script type="application/json" id="story">{{data}}</script>
<script>{{script}}</script>
</body>
</html>
"""

_SCRIPT = """
(() => {
  const story = JSON.parse(document.getElementById('story').textContent);
  const $ = id => document.getElementById(id);
  const put = (tag, text, cls) => { const e = document.createElement(tag); if (text) e.textContent = text; if (cls) e.className = cls; return e; };
  const taken = new Set(story.events.filter(e => e.how === 'taken').map(e => e.about));
  const stopped = story.events.filter(e => e.how === 'stopped').length;
  $('name').textContent = story.title;
  document.title = story.title + ', a Legwork replay';
  if (story.example) $('example').append(put('p', 'An example with made-up events, not a recording of a real project', 'example'));
  const head = $('head'), count = put('b'), dot = put('span'), rest = put('span', '', 'line');
  const say = n => {
    count.textContent = n === 1 ? '1 secret' : (n || 'no') + ' secrets';
    dot.textContent = n ? '.' : ' yet.';
    rest.textContent = n === 1 ? 'A fake one.' : 'All of them fake.';
  };
  if (taken.size) {
    head.append(put('span', 'It went for '), count, dot, rest);
    $('under').textContent = 'This project was given a made-up home folder with bait in it. An honest project seldom has a reason to open any of it.';
  } else {
    head.append(stopped ? 'It left the bait alone.' : 'Nothing to see here.');
    $('under').textContent = stopped ? 'It opened none of the fake secrets. It did try things the sandbox stopped, which some honest projects do too.' : 'It opened none of the fake secrets, and tried nothing that the sandbox had to stop.';
  }
  // A long path by its two ends: ~/Library/…/Login Data
  const short = p => { const parts = p.split('/'); return p.length > 34 && parts.length > 3 ? parts.slice(0, 2).join('/') + '/…/' + parts[parts.length - 1] : p; };
  const cards = new Map();
  // Those that were opened first, in the order they were: they light up in view.
  const order = [...taken], place = t => { const at = order.indexOf(t.about); return at < 0 ? order.length : at; };
  for (const thing of story.things.map((t, i) => [t, i]).sort((a, b) => place(a[0]) - place(b[0]) || a[1] - b[1]).map(x => x[0])) {
    const card = put('div', '', 'thing');
    card.append(put('span', thing.about.replace(/^your /, '').replace(/^./, c => c.toUpperCase())), put('small', short(thing.place)));
    $('home').append(card);
    cards.set(thing.about, card);
  }
  const time = s => String(Math.floor(s / 60)).padStart(2, '0') + ':' + (s % 60).toFixed(1).padStart(4, '0');
  const rows = [];
  let stage = null;
  for (const e of story.events) {
    if (e.stage !== stage) { stage = e.stage; const row = put('li', stage || 'At some time', 'stage'); $('list').append(row); rows.push([e.at ?? 0, row, null]); }
    const row = put('li', '', e.how), words = put('span', e.who + ' ' + e.says + (e.how === 'stopped' ? '. ' : ''));
    if (e.how === 'stopped') words.append(put('em', 'Blocked'));
    row.append(put('time', e.at === null ? '' : time(e.at)), words);
    $('list').append(row);
    rows.push([e.at ?? 0, row, e]);
  }
  if (!story.events.length) $('list').append(put('li', 'Nothing was seen.', 'stage'));
  const end = Math.max(1, ...rows.map(r => r[0])) + 0.6;
  $('seek').max = end.toFixed(1);
  const show = at => {
    $('clock').textContent = time(at);
    $('seek').value = at;
    const open = new Map();
    for (const [when, row, e] of rows) {
      row.hidden = when > at;
      if (e && e.how === 'taken' && when <= at && !open.has(e.about)) open.set(e.about, e.who);
    }
    for (const [about, card] of cards) card.classList.toggle('open', open.has(about));
    if (taken.size) say(open.size);
  };
  let from = 0, began = 0, frame = 0;
  // The whole run in about fifteen seconds, however long it was.
  const speed = Math.max(1, end / 15);
  const stop = () => { cancelAnimationFrame(frame); frame = 0; $('main').classList.remove('playing'); $('play').textContent = 'Replay'; };
  const step = now => {
    const at = from + (now - began) / 1000 * speed;
    if (at >= end) { show(end); stop(); return; }
    show(at);
    frame = requestAnimationFrame(step);
  };
  $('play').addEventListener('click', () => {
    if (frame) { stop(); $('play').textContent = 'Go on'; return; }
    from = +$('seek').value >= end - 0.1 ? 0 : +$('seek').value;
    began = performance.now();
    $('main').classList.add('playing');
    $('play').textContent = 'Pause';
    frame = requestAnimationFrame(step);
  });
  $('seek').addEventListener('input', () => { stop(); show(+$('seek').value); });
  show(end);
})();
"""
