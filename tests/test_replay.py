"""The replay page of `legwork try`."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path

from legwork import bait, replay, tryout

E = tryout.Event


def result(*events, title="coding-test", hosts=()) -> tryout.Result:
    return tryout.Result(title, events=list(events), hosts=list(hosts), stages=[("npm install", "ended well")])


def story(page: str) -> dict:
    return json.loads(re.search(r'id="story">(.*?)</script>', page, re.DOTALL)[1])


def test_a_project_can_put_nothing_on_the_page_but_text():
    bad = "</script><script>alert(1)</script><!--"
    page = replay.page(result(E(1, bad, bad, "bait", "your SSH key"), E(2, "x", bad, "net", bad), title=bad, hosts=[{"host": bad, "port": 1, "refused": "x", "stage": bad}]), [("your SSH key", "~/.ssh/id_rsa")])
    assert page.count("<script") == 2 and page.count("</script>") == 2 and "<!--" not in page
    assert "innerHTML" not in page and "insertAdjacent" not in page and "document.write" not in page
    assert story(page)["events"][0]["who"].startswith("</script>")


def test_only_its_own_script_may_run_and_it_loads_nothing():
    page = replay.page(result(), [])
    policy = re.search(r'Content-Security-Policy" content="([^"]*)"', page)[1]
    script = re.search(r"</script>\n<script>(.*?)</script>", page, re.DOTALL)[1]
    assert "default-src 'none'" in policy and f"'sha256-{base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()}'" in policy
    assert "unsafe-inline" not in policy.split("script-src")[1] and not re.search(r"(?:src|href)=|url\(|@import|fetch\(", page)


def test_it_does_not_say_who_the_user_is(tmp_path):
    home = Path.home()
    page = replay.page(result(E(1, "x", "node", "home", "~/.zshrc"), title=f"{home}/work/coding-test"), [("your SSH key", "~/.ssh/id_rsa")])
    assert str(home) not in page and home.name not in story(page)["title"] and story(page)["title"] == "coding-test"
    assert story(replay.page(result(title="owner/repo"), []))["title"] == "owner/repo"


def test_an_example_says_that_it_is_one():
    assert story(replay.page(result(), [], example=True))["example"] is True and story(replay.page(result(), []))["example"] is False


def test_thousands_of_lines_keep_what_matters():
    many = [E(n / 10, "x", "node", "start", f"/bin/p{n}") for n in range(3000)]
    events = story(replay.page(result(*many, E(400, "x", "node", "bait", "your SSH key")), []))["events"]
    assert len(events) == 1 and events[0]["how"] == "taken"


def test_the_bait_is_laid_and_looks_used(tmp_path):
    for system, here in (("Darwin", "Library/Keychains/login.keychain-db"), ("Linux", ".local/share/keyrings/login.keyring")):
        home = tmp_path / system
        laid = bait.lay(home, system)
        assert (home / here).is_file() and len(laid) > 20
        assert all(b.path.is_file() and b.path.is_relative_to(home) and b.path.stat().st_mtime < 1_770_000_000 for b in laid)
        assert not {".npmrc", ".gitconfig", ".netrc"} & {b.path.name for b in laid}
