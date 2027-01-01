"""The counting in scripts/measure_lock.py. No package is run here."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("measure_lock", Path(__file__).parent.parent / "scripts/measure_lock.py")
measure = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(measure)

A, B, C = ("a.example", 443), ("b.example", 443), ("c.example", 443)


@pytest.mark.parametrize("leads, named, done", [([], set(), True), ([A], {A}, True), ([A, B], {A, B}, True), ([A, B, C, ("d.example", 443)], {A, B, C}, False)])
def test_addresses_are_named_as_they_are_asked_for(leads, named, done, tmp_path):
    """Each leads to the next one."""
    def record(place, hosts):
        assert place.is_dir() and not list(place.iterdir())
        return None, 0, 0, [], set(leads[len(hosts):len(hosts) + 1])
    assert measure.with_addresses(record, tmp_path)[1:] == (named, done)


def test_what_is_counted():
    def update(named=0, more=(), done=True, failed=()):
        return {"new": [], "never": 0, "refused": 0, "failed": list(failed), "named": named, "more": list(more), "all_named": done}
    results = [{"updates": [update()], "errors": 0}, {"updates": [update(1), update(1, ["x:443"])], "errors": 0}, {"updates": [update(3, done=False)], "errors": 0}, {"updates": [update(1, failed=["npm rebuild"])], "errors": 0}]
    assert measure.total_of_addresses(results) == {"packages_that_asked_for_an_address": 3, "of_them_work_with_it": 1, "their_updates": 4, "that_want_another_address": 1}
