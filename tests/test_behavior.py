"""legwork.lock: what may be written down, and what never can be."""

from __future__ import annotations

from pathlib import Path

import pytest

from legwork import behavior, tryout

E, BOX = tryout.Event, Path("/tmp/work-1")
PROJECT = BOX / "home/projects/app"


def run(*events, hosts=(), box=BOX) -> tuple[behavior.Lock, list[str], list[str]]:
    result = tryout.Result("app", events=list(events), hosts=[{"host": h, "port": 443, "connections": 1, "refused": "", "stage": "npm install"} for h in hosts], stages=[("npm install", "ended well")])
    return behavior.record(result, box / "home/projects/app", box)


def start(program: str) -> tryout.Event:
    return E(1, "npm install", "npm", "start", program)


def test_the_same_project_gives_the_same_file_on_two_computers():
    other = Path("/var/folders/x/T/work-2")
    one, _, _ = run(start("/opt/homebrew/bin/node"), start(f"{PROJECT}/node_modules/esbuild/bin/esbuild"), hosts=["registry.npmjs.org"])
    two, _, _ = run(start(f"{other}/home/projects/app/node_modules/esbuild/bin/esbuild"), start("/usr/local/bin/node"), hosts=["registry.npmjs.org"], box=other)
    assert one.text() == two.text() and "<project>/node_modules/esbuild/bin/esbuild" in one.text()
    assert behavior.read(one.text()) == one and not behavior.new_in(two, one)


def test_an_update_that_does_something_new_is_one_line():
    before, _, _ = run(start("/bin/node"), hosts=["registry.npmjs.org"])
    now, _, _ = run(start("/bin/node"), start("/usr/bin/curl"), hosts=["registry.npmjs.org", "drop.example.com"])
    assert behavior.new_in(now, before) == [("npm install", "reaches", "drop.example.com:443"), ("npm install", "starts", "curl")]
    assert not behavior.new_in(before, now)


@pytest.mark.parametrize("kind", ["bait", "home", "service", "write"])
def test_a_theft_has_no_line_in_the_file(kind):
    lock, never, _ = run(start("/bin/node"), E(2, "npm install", "node", kind, "your SSH key"))
    assert len(never) == 1 and "SSH" not in lock.text() and lock.steps["npm install"].lines() == {("starts", "node")}


@pytest.mark.parametrize("text", [
    "", "[]", "{}", '{"schema": 2, "steps": {}}', '{"schema": 1, "steps": {}, "allow": "all"}', '{"schema": 1, "steps": {"x": {"reads": ["~/.ssh"]}}}',
    '{"schema": 1, "steps": {"x": {"starts": ["<project>/../../sh"]}}}', '{"schema": 1, "steps": {"x": {"starts": ["a\\") (allow default"]}}}',
    '{"schema": 1, "steps": {"x": {"reaches": ["*:443"]}}}', '{"schema": 1, "steps": {"x": {"reaches": ["example.com"]}}}', '{"schema": 1, "steps": {"x": {"starts": "sh"}}}',
])
def test_a_file_with_anything_unknown_in_it_is_refused(text):
    with pytest.raises(behavior.LockError):
        behavior.read(text)


def test_several_recordings_make_one():
    first, second = run(start("/bin/node"))[0], run(start("/bin/sh"))[0]
    assert behavior.together([first, second]).steps["npm install"].starts == {"node", "sh"}


GOOD = behavior.Lock({"npm run x": behavior.Step({"node"}, {"a.example.com:443"})}).text()


@pytest.mark.parametrize("change", [
    lambda t: t.replace('"node"', '"\\u006eode"'), lambda t: t.replace('"node"', " " * 900 + '"node"'), lambda t: t.replace('"starts": [', '"starts": ["curl"], "starts": [', 1),
    lambda t: t.replace("\n", ""), lambda t: t + "\n",
])
def test_a_lock_that_reads_otherwise_than_it_counts_is_refused(change):
    assert behavior.read(GOOD).text() == GOOD and behavior.read(GOOD.replace("\n", "\r\n")).text() == GOOD
    with pytest.raises(behavior.LockError):
        behavior.read(change(GOOD))


def test_what_it_tried_is_said_and_not_written():
    lock, never, tried = run(start("/bin/node"), E(2, "npm install", "node", "net", "tried to reach the internet (port 1224)"))
    assert tried == ["node tried to reach the internet (port 1224)"] and not never and not lock.steps["npm install"].reaches


def test_a_name_that_cannot_be_written_down_stops_the_lock():
    lock, never, _ = run(start("/bin/x\x1b[8m"), start("/bin/["))
    assert len(never) == 1 and lock.steps["npm install"].starts == {"["} and behavior.read(lock.text()) == lock
