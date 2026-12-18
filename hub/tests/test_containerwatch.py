# SPDX-License-Identifier: AGPL-3.0-or-later
"""Container health alerts: unhealthy, restart loops and crashes."""

from __future__ import annotations

from ops_hub.containerwatch import ContainerWatch, exit_code, live_problems
from ops_hub.dashboard import build_alerts


def c(name="app", state="running", status="Up 2 hours"):
    return {"name": name, "state": state, "status": status}


def kinds(events):
    return [(e.container, e.kind) for e in events]


def test_exit_code():
    assert exit_code("Exited (137) 3 minutes ago") == 137
    assert exit_code("Exited (0) About an hour ago") == 0
    assert exit_code("Up 3 hours") is None


def test_first_look_is_a_baseline():
    w = ContainerWatch()
    assert w.step("node-a", [c(state="exited", status="Exited (1) 2 days ago")], 0) == []
    # Still exited: no transition, nothing to say.
    assert w.step("node-a", [c(state="exited", status="Exited (1) 2 days ago")], 10) == []


def test_crash_alerts_once_and_clean_stops_are_quiet():
    w = ContainerWatch()
    w.step("node-a", [c(), c("web")], 0)
    events = w.step("node-a", [c(state="exited", status="Exited (137) 1 second ago"),
                               c("web", state="exited", status="Exited (143) 1 second ago")], 10)
    assert kinds(events) == [("app", "crashed")]
    assert "exit code 137" in events[0].detail
    assert w.step("node-a", [c(state="exited", status="Exited (137) 1 minute ago")], 20) == []


def test_unhealthy_waits_then_clears():
    w = ContainerWatch()
    w.step("node-a", [c()], 0)
    sick = c(status="Up 3 hours (unhealthy)")
    assert w.step("node-a", [sick], 10) == []
    assert w.step("node-a", [sick], 100) == []
    assert kinds(w.step("node-a", [sick], 131)) == [("app", "unhealthy")]
    assert w.step("node-a", [sick], 300) == []
    assert kinds(w.step("node-a", [c(status="Up 3 hours (healthy)")], 310)) == [("app", "healthy_again")]


def test_a_short_unhealthy_blip_is_quiet():
    w = ContainerWatch()
    w.step("node-a", [c()], 0)
    w.step("node-a", [c(status="Up (unhealthy)")], 10)
    assert w.step("node-a", [c(status="Up (healthy)")], 60) == []


def test_restart_loop_alerts_once_until_it_settles():
    w = ContainerWatch()
    w.step("node-a", [c()], 0)
    restarting = c(state="restarting", status="Restarting (1) 2 seconds ago")
    assert w.step("node-a", [restarting], 10) == []
    w.step("node-a", [c()], 20)
    events = w.step("node-a", [restarting], 30)
    assert kinds(events) == [("app", "restart_loop")]
    # Keeps looping: no repeat.
    w.step("node-a", [c()], 40)
    assert w.step("node-a", [restarting], 50) == []
    # Runs steadily for over half an hour, then loops again: a new alert.
    w.step("node-a", [c()], 60)
    w.step("node-a", [c()], 2000)
    w.step("node-a", [restarting], 2010)
    w.step("node-a", [c()], 2020)
    assert kinds(w.step("node-a", [restarting], 2030)) == [("app", "restart_loop")]


def test_stuck_restarting_counts_as_a_loop():
    w = ContainerWatch()
    w.step("node-a", [c()], 0)
    restarting = c(state="restarting", status="Restarting (1) 2 seconds ago")
    w.step("node-a", [restarting], 10)
    assert kinds(w.step("node-a", [restarting], 75)) == [("app", "restart_loop")]


def test_removed_containers_and_offline_nodes_are_forgotten():
    w = ContainerWatch()
    w.step("node-a", [c()], 0)
    w.step("node-a", [], 10)
    assert w.seen == {}
    w.step("node-b", [c()], 20)
    w.forget_node("node-b")
    assert w.seen == {}


def test_live_problems_on_the_alerts_page():
    nodes = [
        {"name": "node-a", "online": True, "containers": [
            c("sick", status="Up 1 hour (unhealthy)"),
            c("loop", state="restarting", status="Restarting (1) 1 second ago"),
            c("fine", status="Up 1 hour (healthy)"),
        ], "outages": {"open": None}, "last_seen": 1},
        {"name": "node-b", "online": False, "containers": [c("old", status="Up (unhealthy)")],
         "outages": {"open": None}, "last_seen": 1},
    ]
    assert [(a["container"], a["problem"]) for a in live_problems(nodes)] == [("sick", "unhealthy"), ("loop", "restarting")]
    kinds_ = [a["kind"] for a in build_alerts(nodes)]
    assert kinds_.count("container") == 2
