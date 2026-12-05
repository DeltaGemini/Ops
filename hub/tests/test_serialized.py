# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-modify-writes of settings don't lose each other's changes."""

from __future__ import annotations

import threading

from ops_hub import policies, stacks


def _hammer(fn, n=40):
    threads = [threading.Thread(target=fn, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def test_concurrent_policy_changes_all_land(state, monkeypatch):
    real_get = policies.get_policies

    def slow_get(db):
        value = real_get(db)
        threading.Event().wait(0.002)  # widen the window between read and write
        return value

    monkeypatch.setattr(policies, "get_policies", slow_get)
    _hammer(lambda i: policies.set_policy(state.db, f"container:node-a/c{i}", "auto-patch"))
    assert len(real_get(state.db)) == 40


def test_concurrent_stack_modes_all_land(state):
    _hammer(lambda i: stacks.set_together(state.db, "node-a", f"p{i}", False))
    assert len(stacks.modes(state.db)) == 40
