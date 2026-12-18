# SPDX-License-Identifier: AGPL-3.0-or-later
"""Image scans: worker keys, handing out jobs, results and CVE findings."""

from __future__ import annotations

import time

import pytest

from ops_hub import audit, scans
from ops_hub.config import ConfigError, Settings
from ops_hub.models import PackageSummary, ScanResult, WorkerPoll

KEY = "opsn_test-key"
WKEY = "opsw_test-worker-key"
MANIFEST = "sha256:" + "a" * 64
CONFIG = "sha256:" + "c" * 64
OTHER = "sha256:" + "b" * 64


def _updates(state, manifest=MANIFEST, arch="amd64", error=None):
    state.db.set_setting("image_updates", {"images": {
        f"docker.io/library/nginx:1.27|{arch}": {
            "image": "nginx:1.27", "registry": "docker.io", "repository": "library/nginx", "tag": "1.27",
            "arch": arch, "ids": {"index": None, "manifest": manifest, "config": CONFIG}, "error": error,
        }}})


def _node(state, image_id=CONFIG):
    state.db.add_node("node-a", KEY)
    state.db.set_snapshot("node-a", {"collected_at": time.time(), "host": {"arch": "amd64"}, "containers": [
        {"id": "1", "name": "web", "image": "nginx:1.27", "image_id": image_id, "state": "running",
         "status": "Up", "labels": {}, "ports": []}]})


def _result(digest=MANIFEST, crit=1, crit_fix=1, high=2, high_fix=0, version="0.76.2", ok=True):
    vulns = [{"id": f"CVE-2026-{i:04d}", "severity": "critical", "package": "openssl", "installed": "3.0.1",
              "fixed": "3.0.2" if i < crit_fix else "", "url": "https://example.com/x"} for i in range(crit)]
    vulns += [{"id": f"CVE-2026-{100 + i:04d}", "severity": "high", "package": "zlib", "installed": "1.2",
               "fixed": "1.3" if i < high_fix else ""} for i in range(high)]
    vulns.append({"id": "CVE-2026-9999", "severity": "medium", "package": "x"})
    return ScanResult.model_validate({
        "digest": digest, "ok": ok, "error": None if ok else "registry said no",
        "scanner": {"name": "trivy", "version": version, "db_updated_at": "2026-12-03T00:00:00Z"},
        "os": "debian 12.8", "counts": {"critical": crit, "high": high, "medium": 1},
        "fixable": {"critical": crit_fix, "high": high_fix}, "vulns": vulns,
    })


POLL = WorkerPoll.model_validate({"version": "0.6.1", "scanner": {"name": "trivy", "version": "0.76.2"}})


def test_scan_window_setting():
    assert Settings.from_env({}).scan_window == (1, 6)
    assert Settings.from_env({"OPS_SCAN_WINDOW": "22-05"}).scan_window == (22, 5)
    assert Settings.from_env({"OPS_SCAN_WINDOW": "any"}).scan_window is None
    for bad in ("1-1", "25-3", "nightly"):
        with pytest.raises(ConfigError):
            Settings.from_env({"OPS_SCAN_WINDOW": bad})


def test_window_and_due():
    t = time.mktime((2026, 12, 3, 3, 0, 0, 0, 0, -1))  # 03:00 local
    assert scans.in_window((1, 6), t) and not scans.in_window((4, 6), t)
    assert scans.in_window((22, 5), t) and not scans.in_window((22, 2), t)
    assert scans.is_due(None, (4, 6), t)  # never scanned: any time
    assert not scans.is_due({"ok": True, "scanned_at": t - 3600}, None, t)
    assert scans.is_due({"ok": True, "scanned_at": t - 86400}, (1, 6), t)
    assert not scans.is_due({"ok": True, "scanned_at": t - 86400}, (4, 6), t)  # outside the window
    assert scans.is_due({"ok": False, "scanned_at": t - 7 * 3600}, (4, 6), t)  # retries any time


def test_worker_keys_hashed_and_travel_with_the_setup(state, tmp_path):
    from ops_hub.db import Database

    assert scans.add_worker(state.db, "scanner", WKEY)
    assert not scans.add_worker(state.db, "scanner", "opsw_other")
    assert WKEY not in str(state.db.get_setting("workers"))
    assert scans.worker_for_key(state.db, WKEY) == "scanner"
    assert scans.worker_for_key(state.db, "opsw_nope") is None
    other = Database(tmp_path / "other.db")
    other.import_setup(state.db.export_setup())
    assert scans.worker_for_key(other, WKEY) == "scanner"
    other.close()
    assert scans.set_worker_key(state.db, "scanner", "opsw_new")
    assert scans.worker_for_key(state.db, WKEY) is None
    assert scans.remove_worker(state.db, "scanner") and not scans.remove_worker(state.db, "scanner")


def test_jobs_are_leased_once_and_results_kept(state):
    _updates(state)
    first = state.scans.poll("scanner", POLL, now=1000)
    [job] = first["jobs"]
    assert job == {"digest": MANIFEST, "ref": f"docker.io/library/nginx@{MANIFEST}", "platform": "linux/amd64",
                   "image": "nginx:1.27"}
    assert state.scans.poll("scanner", POLL, now=1001)["jobs"] == []  # leased
    assert state.scans.record("scanner", _result(), now=1100)
    entry = scans.scans(state.db)[MANIFEST]
    assert entry["ok"] and entry["counts"]["critical"] == 1 and entry["os"] == "debian 12.8"
    # Medium ones are counted but not listed; fixable critical first.
    assert [v["severity"] for v in entry["vulns"]] == ["critical", "high", "high"]
    assert state.scans.poll("scanner", POLL, now=1200) == {"jobs": [], "wait": scans.IDLE_WAIT}


def test_a_lost_job_is_handed_out_again(state):
    _updates(state)
    assert state.scans.poll("scanner", POLL, now=1000)["jobs"]
    assert state.scans.poll("scanner", POLL, now=1000 + scans.LEASE + 1)["jobs"]


def test_images_the_checker_couldnt_read_are_skipped(state):
    _updates(state, error="401 from registry")
    assert state.scans.poll("scanner", POLL, now=1000)["jobs"] == []


def test_a_null_list_is_empty():
    r = ScanResult.model_validate({"digest": MANIFEST, "ok": True, "vulns": None})
    assert r.vulns == []


def test_unknown_results_and_banned_scanners(state):
    _updates(state)
    assert not state.scans.record("scanner", _result(digest=OTHER), now=1000)
    banned = WorkerPoll.model_validate({"scanner": {"name": "trivy", "version": "0.69.4"}})
    r = state.scans.poll("scanner", banned, now=1000)
    assert r["jobs"] == [] and "must not be used" in r["refused"]
    assert state.scans.record("scanner", _result(version="v0.69.5"), now=1000)
    entry = scans.scans(state.db)[MANIFEST]
    assert not entry["ok"] and "compromised" in entry["error"] and entry["vulns"] == []


def test_old_images_are_forgotten(state):
    _updates(state)
    state.scans.record("scanner", _result(), now=1000)
    _updates(state, manifest=OTHER)
    state.scans.poll("scanner", POLL, now=2000)
    state.scans.record("scanner", _result(digest=OTHER), now=2100)
    assert list(scans.scans(state.db)) == [OTHER]


def _cve_findings(state):
    return [f for f in audit.findings(state) if f["rule"] == "image_cves"]


def test_cve_finding_severity_and_detail(state):
    _updates(state)
    _node(state)
    assert _cve_findings(state) == []  # nothing scanned yet
    state.scans.record("scanner", _result(), now=time.time())
    [f] = _cve_findings(state)
    assert f["severity"] == "critical" and f["id"] == "image_cves:aaaaaaaaaaaa:node-a/web"
    assert f["title"] == "Known vulnerabilities in its image: 1 critical, 2 high"
    assert "1 of 3 have a fixed version" in f["detail"] and "trivy 0.76.2 (debian 12.8)" in f["detail"]
    assert f["cve_total"] == 3 and len(f["cves"]) == 3 and "older image" not in f["detail"]

    state.scans.record("scanner", _result(crit_fix=0, high_fix=0), now=time.time())
    [f] = _cve_findings(state)
    assert f["severity"] == "high" and "None of them has a fix yet" in f["detail"]
    state.scans.record("scanner", _result(crit=0, crit_fix=0, high_fix=0), now=time.time())
    assert _cve_findings(state)[0]["severity"] == "medium"
    state.scans.record("scanner", _result(crit=0, crit_fix=0, high=0), now=time.time())
    assert _cve_findings(state) == []  # medium and low vulnerabilities make no finding


def test_cve_finding_sums_up_packages(state):
    _updates(state)
    _node(state)
    # An older worker sends no summary: the hub sums up what's listed.
    state.scans.record("scanner", _result(crit=2, crit_fix=2, high=1), now=time.time())
    [f] = _cve_findings(state)
    assert f["packages"] == [
        {"name": "openssl", "installed": "3.0.1", "fixed": "3.0.2", "critical": 2, "high": 0, "fixable": 2},
        {"name": "zlib", "installed": "1.2", "fixed": "", "critical": 0, "high": 1, "fixable": 0},
    ]
    assert f["packages_partial"] is False

    # A newer worker's summary covers more than the listed vulnerabilities.
    r = _result(crit=1, high=2)
    r = r.model_copy(update={"counts": r.counts.model_copy(update={"high": 300}), "packages": [
        PackageSummary(name="chromium, chromium-common", installed="152", fixed="153.0.1, 155.0.8, 154.2",
                       high=298, fixable=298),
        PackageSummary(name="openssl", installed="3.0.1", fixed="3.0.2", critical=1, fixable=1),
    ]})
    state.scans.record("scanner", r, now=time.time())
    [f] = _cve_findings(state)
    assert [(p["name"], p["fixed"], p["high"]) for p in f["packages"]] == [
        ("chromium, chromium-common", "155.0.8", 298), ("openssl", "3.0.2", 0)]
    assert f["packages_partial"] is False


def test_package_summary_without_a_worker_summary_says_partial():
    scan = {"counts": {"critical": 1, "high": 40},
            "vulns": [{"id": "CVE-1", "severity": "critical", "package": "perl-base", "installed": "5.36",
                       "fixed": "5.36.0-7+deb12u4, 5.36.0-7+deb12u10"}]}
    packages, partial = scans.package_summary(scan)
    assert partial and packages[0]["fixed"] == "5.36.0-7+deb12u10"
    assert scans.highest_version("1.2.13, 1.2.9, 1.10") == "1.10" and scans.highest_version("") == ""


def test_cve_finding_notes_an_older_running_image(state):
    _updates(state)
    _node(state, image_id="sha256:" + "d" * 64)
    state.scans.record("scanner", _result(), now=time.time())
    [f] = _cve_findings(state)
    assert "older image than its tag now points to" in f["detail"]


def _worker_client(state):
    from fastapi.testclient import TestClient

    from ops_hub.app import create_apps

    return TestClient(create_apps(state)[1])


def test_worker_endpoints(state, admin):
    _updates(state)
    _node(state)
    scans.add_worker(state.db, "scanner", WKEY)
    client = _worker_client(state)
    h = {"Authorization": f"Bearer {WKEY}"}
    assert client.post("/worker/v1/poll", json={}).status_code == 401
    assert client.post("/worker/v1/poll", json={}, headers={"Authorization": "Bearer opsw_x"}).status_code == 401
    r = client.post("/worker/v1/poll", json=POLL.model_dump(), headers=h)
    assert r.status_code == 200 and r.json()["jobs"][0]["digest"] == MANIFEST
    assert client.post("/worker/v1/poll", json={}, headers=h).status_code == 429
    r = client.post("/worker/v1/results", content=_result().model_dump_json(), headers=h)
    assert r.status_code == 200, r.text
    assert client.post("/worker/v1/results", json={"digest": "nope", "ok": True}, headers=h).status_code == 400
    body = admin.get("/api/v1/security/findings").json()
    assert body["scanner"]["scanned"] == 1 and body["scanner"]["workers"][0]["name"] == "scanner"
    assert body["scanner"]["workers"][0]["scanner_version"] == "0.76.2"
    assert any(f["rule"] == "image_cves" for f in body["items"])


def test_a_hub_not_in_control_sends_workers_away(make_state):
    standby = make_state(role="standby")
    scans.add_worker(standby.db, "scanner", WKEY)
    r = _worker_client(standby).post("/worker/v1/poll", json={}, headers={"Authorization": f"Bearer {WKEY}"})
    assert r.status_code == 409


def test_vulnerability_report(state, admin):
    from ops_hub import vulnreport

    _updates(state)
    _node(state)
    assert "No image has been scanned yet" in vulnreport.report(state)
    state.scans.record("scanner", _result(), now=time.time())
    text = vulnreport.report(state)
    assert "Image: nginx:1.27 (amd64)" in text and "Used by: web on node-a" in text
    assert "Found: 1 critical (1 fixable), 2 high, 1 medium, 0 low, 0 unknown" in text
    assert "CVE-2026-0000  CRITICAL  openssl 3.0.1 (fixed in 3.0.2)" in text
    assert "CVE-2026-0100  HIGH  zlib 1.2 (no fix yet)" in text and "https://example.com/x" in text
    assert "CVE-2026-9999" not in text  # medium ones are counted, not kept
    [f] = _cve_findings(state)
    audit.set_accepted(state.db, f["id"], True)
    text = vulnreport.report(state)
    assert "Used by: web on node-a (accepted, pinned to a version tag)" in text
    # A version tag with a fixable critical: nothing else flags it.
    assert "Pinned images with fixable critical vulnerabilities" in text
    assert "web on node-a: 1 fixable critical. Its image is pinned to the version tag 1.27" in text

    r = admin.get("/api/v1/security/vulnerabilities.txt")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert 'attachment; filename="ops-vulnerabilities-' in r.headers["content-disposition"]
    assert "CVE-2026-0000" in r.text
    shown = admin.get("/api/v1/security/vulnerabilities.txt?view=true")
    assert shown.headers["content-disposition"].startswith("inline;")


def test_vulnerability_report_needs_login(web):
    assert web.get("/api/v1/security/vulnerabilities.txt").status_code == 401


def test_merge_vulns_one_line_per_cve_without_kernel_packages():
    merged = scans.merge_vulns([
        {"id": "CVE-1", "severity": "high", "package": "libauth", "installed": "1.20", "fixed": "1.21", "title": "krb5"},
        {"id": "CVE-1", "severity": "critical", "package": "libgss", "installed": "1.20", "fixed": "1.21"},
        {"id": "CVE-2", "severity": "critical", "package": "linux-libc-dev", "installed": "6.1", "fixed": "6.2"},
        {"id": "CVE-3", "severity": "high", "package": "linux-headers-6.1.0-amd64, libc6", "installed": "6.1, 2.36"},
        {"id": "CVE-4", "severity": "medium", "package": "x"},
    ])
    assert [v["id"] for v in merged] == ["CVE-1", "CVE-3"]
    assert merged[0] | {} == {"id": "CVE-1", "severity": "critical", "package": "libauth, libgss",
                             "installed": "1.20", "fixed": "1.21", "title": "krb5", "url": ""}
    assert merged[1]["package"] == "libc6"
    assert scans.is_kernel_package("linux-libc-dev") and not scans.is_kernel_package("util-linux")


def test_pinned():
    assert scans.pinned("nginx:latest", {}) is None
    assert scans.pinned("nginx:1.27", {"newer": ["1.28"]}) == {"by": "tag", "image": "nginx:1.27", "newer": ["1.28"],
                                                              "major": []}
    pin = scans.pinned("example/proxy@sha256:" + "c" * 64, {})
    assert pin and pin["by"] == "digest"
    assert "1.28" in scans.pinned_advice(scans.pinned("nginx:1.27", {"newer": ["1.28"]}))


def test_report_kernel_unverified_and_order(state):
    from ops_hub import vulnreport

    a, b, c = ("sha256:" + ch * 64 for ch in "abc")
    base = {"ok": True, "scanned_at": time.time(), "scanner": "trivy", "scanner_version": "0.77.0", "vulns": []}
    state.db.set_setting(scans.SCANS_SETTING, {
        # Most criticals, none fixable.
        a: base | {"image": "tool:1", "os": "debian 12", "checked": ["os-pkgs (debian)"],
                   "counts": {"critical": 9}, "fixable": {}, "kernel": {"critical": 4, "high": 7}},
        # One fixable critical: sorts first.
        b: base | {"image": "db:11.4", "os": "ubuntu 24.04", "checked": ["os-pkgs (ubuntu)"],
                   "counts": {"critical": 1}, "fixable": {"critical": 1}},
        # Nothing to check.
        c: base | {"image": "proxy:latest", "os": "", "checked": [], "counts": {}, "fixable": {}},
    })
    text = vulnreport.report(state)
    assert text.index("Image: db:11.4") < text.index("Image: tool:1") < text.index("Image: proxy:latest")
    assert "Vulnerabilities: 10 critical (1 fixable), 0 high" in text
    assert "Only in kernel packages (not counted above; containers use the host's kernel): 4 critical, 7 high" in text
    assert "Unverified: 1 image(s)" in text
    section = text[text.index("Image: proxy:latest"):]
    assert "Operating system: none detected" in section and "UNVERIFIED: The scanner found no" in section
    assert "No critical or high vulnerabilities." not in section
    # A worker older than 0.21 doesn't say what it checked.
    state.db.set_setting(scans.SCANS_SETTING, {c: base | {"image": "proxy:latest", "os": "", "counts": {}}})
    assert "older than 0.21" in vulnreport.report(state)


def test_report_by_container_and_by_package(state):
    from ops_hub import vulnreport

    _updates(state)
    _node(state)
    r = _result(crit=1, high=2)
    r = r.model_copy(update={"packages": [
        PackageSummary(name="openssl", installed="3.0.1", fixed="3.0.2", critical=1, fixable=1),
        PackageSummary(name="zlib", installed="1.2", high=2),
    ]})
    state.scans.record("scanner", r, now=time.time())
    text = vulnreport.report(state)
    head = text[text.index("By container"):text.index("Image:")]
    assert "  web on node-a: 1 critical (1 fixable), 2 high. Mostly in: openssl (1), zlib (2)" in head
    section = text[text.index("Image:"):]
    assert "Critical and high by package:" in section
    assert "  openssl 3.0.1: 1 critical (1 fixable, fixed in 3.0.2)" in section
    assert "  zlib 1.2: 2 high (no fix yet)" in section
    assert section.index("by package") < section.index("CVE-2026-0000")

    # Without the worker's summary, and fewer listed than found: says so.
    stored = scans.scans(state.db)
    entry = stored[MANIFEST]
    entry.pop("packages")
    entry["counts"]["high"] = 40
    state.db.set_setting(scans.SCANS_SETTING, stored)
    assert "Critical and high by package (from the 3 listed below only):" in vulnreport.report(state)


def test_record_keeps_kernel_and_checked_and_flags_pinned(state):
    _updates(state)
    _node(state)
    result = _result()
    result = result.model_copy(update={"kernel": result.kernel.model_copy(update={"high": 3}),
                                       "checked": ["os-pkgs (debian)"]})
    assert state.scans.record("scanner", result, now=time.time())
    stored = scans.scans(state.db)[MANIFEST]
    assert stored["kernel"]["high"] == 3 and stored["checked"] == ["os-pkgs (debian)"]
    [f] = _cve_findings(state)
    assert f["pinned"] == "tag" and "pinned to the version tag 1.27" in f["detail"]
