// SPDX-License-Identifier: AGPL-3.0-or-later

package metrics

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func fakeGlances(version string, sensors string) *httptest.Server {
	pages := map[string]string{
		"cpu":  `{"total": 12.34, "user": 5}`,
		"mem":  `{"total": 4000000000, "used": 1000000000, "percent": 25.04}`,
		"load": `{"min1": 0.567, "min5": 0.4}`,
		"fs": `[
			{"device_name": "/dev/sda1", "fs_type": "ext4", "mnt_point": "/", "size": 100, "used": 40, "percent": 40},
			{"device_name": "/dev/sda1", "fs_type": "ext4", "mnt_point": "/etc/hosts", "size": 100, "used": 40, "percent": 40},
			{"device_name": "overlay", "fs_type": "overlay", "mnt_point": "/var/lib/docker/overlay2/x", "size": 100, "used": 1, "percent": 1},
			{"device_name": "/dev/sdb1", "fs_type": "ext4", "mnt_point": "/srv/data", "size": 2000, "used": 500, "percent": 25}
		]`,
		"sensors": sensors,
	}
	if version == "5" {
		pages["fs"] = `{"_key": "mnt_point", "_levels": {"/": {}}, "data": ` + pages["fs"] + `, "free_space": false}`
	}
	return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		prefix := "/api/" + version + "/"
		if r.Method != http.MethodGet || !strings.HasPrefix(r.URL.Path, prefix) {
			http.NotFound(w, r)
			return
		}
		body, ok := pages[strings.TrimPrefix(r.URL.Path, prefix)]
		if !ok {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Write([]byte(body))
	}))
}

const sensorsJSON = `[
	{"label": "cpu_thermal 0", "value": 48.3, "unit": "C", "type": "temperature_core", "critical": null},
	{"label": "Package id 0", "value": 122, "unit": "F", "type": "temperature_core", "critical": 221},
	{"label": "fan1", "value": 1450, "unit": "R", "type": "fan_speed"},
	{"label": "broken", "value": -273, "unit": "C", "type": "temperature_core"},
	{"label": "BAT", "value": 80, "unit": "%", "type": "battery"}
]`

func TestGlancesV4(t *testing.T) {
	srv := fakeGlances("4", sensorsJSON)
	defer srv.Close()
	c := &Collector{Adapters: []Adapter{&Glances{BaseURL: srv.URL}}}
	m := c.Collect(context.Background())
	if len(m.Errors) != 0 {
		t.Fatalf("errors: %v", m.Errors)
	}
	if *m.CPU != 12.3 || *m.MemPercent != 25 || *m.Load1 != 0.57 || m.MemTotal != 4000000000 {
		t.Fatalf("cpu/mem/load wrong: %+v", m)
	}
	if len(m.Disks) != 2 || m.Disks[0].Mount != "/" || m.Disks[1].Mount != "/srv/data" {
		t.Fatalf("disks: %+v", m.Disks)
	}
	if len(m.Temps) != 2 {
		t.Fatalf("temps: %+v", m.Temps)
	}
	if m.Temps[1].Value != 50 || m.Temps[1].Max != 105 || m.Temps[1].Unit != "C" {
		t.Fatalf("Fahrenheit not converted: %+v", m.Temps[1])
	}
	if len(m.Fans) != 1 || m.Fans[0].Value != 1450 || m.Fans[0].Unit != "rpm" {
		t.Fatalf("fans: %+v", m.Fans)
	}
	if m.Sources[0] != "glances" {
		t.Fatalf("sources: %v", m.Sources)
	}
}

func TestFilterDisksGlancesInContainer(t *testing.T) {
	// Glances in Docker with the host root at /mnt/root: Docker's file mounts
	// come first and share the root device.
	in := []glancesFS{
		{Device: "/dev/sda2", FSType: "ext4", Mount: "/etc/hostname", Size: 100, Used: 20, Percent: 20},
		{Device: "/dev/sda2", FSType: "ext4", Mount: "/etc/hosts", Size: 100, Used: 20, Percent: 20},
		{Device: "/dev/sda1", FSType: "vfat", Mount: "/mnt/root/boot/firmware", Size: 10, Used: 1, Percent: 10},
		{Device: "/dev/sda2", FSType: "ext4", Mount: "/mnt/root", Size: 100, Used: 20, Percent: 20},
		{Device: "/dev/sdb1", FSType: "ext4", Mount: "/mnt/root/srv/data", Size: 900, Used: 800, Percent: 88.9},
		{Device: "/dev/sdb1", FSType: "ext4", Mount: "/mnt/root/var/lib/docker", Size: 900, Used: 800, Percent: 88.9},
		{Device: "/dev/sdc1", FSType: "ext4", Mount: "/etc/resolv.conf", Size: 50, Used: 5, Percent: 10},
	}
	got := filterDisks(in)
	want := []string{"/", "/boot/firmware", "/etc/resolv.conf", "/srv/data"}
	if len(got) != len(want) {
		t.Fatalf("disks: %+v", got)
	}
	for i, w := range want {
		if got[i].Mount != w {
			t.Fatalf("disk %d: got %q, want %q (%+v)", i, got[i].Mount, w, got)
		}
	}
}

func TestHostMount(t *testing.T) {
	for in, want := range map[string]string{
		"/rootfs": "/", "/rootfs/srv/x": "/srv/x", "/hostfs/boot": "/boot",
		"/mnt/root": "/", "/mnt/rootless": "/mnt/rootless", "/srv/data": "/srv/data", "/host": "/",
	} {
		if got := hostMount(in); got != want {
			t.Errorf("hostMount(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestGlancesV5(t *testing.T) {
	// Version 5 wraps list plugins: {"_key": ..., "data": [...]}.
	srv := fakeGlances("5", `{"_key": "label", "_levels": {}, "data": `+sensorsJSON+`}`)
	defer srv.Close()
	g := &Glances{BaseURL: srv.URL}
	var m Metrics
	if err := g.Collect(context.Background(), &m); err != nil {
		t.Fatal(err)
	}
	if g.version != "5" || m.CPU == nil || len(m.Disks) != 2 || len(m.Temps) != 2 || len(m.Fans) != 1 {
		t.Fatalf("version %q, cpu %v, disks %+v, temps %+v, fans %+v", g.version, m.CPU, m.Disks, m.Temps, m.Fans)
	}
}

func TestGlancesFallsBackToV3(t *testing.T) {
	srv := fakeGlances("3", `[]`)
	defer srv.Close()
	g := &Glances{BaseURL: srv.URL}
	var m Metrics
	if err := g.Collect(context.Background(), &m); err != nil {
		t.Fatal(err)
	}
	if g.version != "3" || m.CPU == nil {
		t.Fatalf("version %q, cpu %v", g.version, m.CPU)
	}
}

func TestGlancesDownIsReportedNotFatal(t *testing.T) {
	c := &Collector{Adapters: []Adapter{&Glances{BaseURL: "http://127.0.0.1:1"}}}
	m := c.Collect(context.Background())
	if len(m.Errors) != 1 || !strings.HasPrefix(m.Errors[0], "glances:") || len(m.Sources) != 0 {
		t.Fatalf("got %+v", m)
	}
	if strings.Contains(m.Errors[0], "127.0.0.1:1/api") {
		t.Fatalf("error leaks the full URL: %q", m.Errors[0])
	}
}

func TestHTTPSource(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			t.Errorf("method %s", r.Method)
		}
		w.Write([]byte(`{"fan": {"duty": "62.5"}, "temps": [{"c": 51.2}]}`))
	}))
	defer srv.Close()
	list, err := ParseHTTPSources(`[
		{"name": "Case fan", "kind": "fan", "unit": "%", "url": "` + srv.URL + `/status", "field": "fan.duty"},
		{"name": "Board", "kind": "temperature", "url": "` + srv.URL + `/status", "field": "temps.0.c", "max": 90}
	]`)
	if err != nil {
		t.Fatal(err)
	}
	c := &Collector{}
	for _, s := range list {
		c.Adapters = append(c.Adapters, s)
	}
	m := c.Collect(context.Background())
	if len(m.Errors) != 0 {
		t.Fatalf("errors: %v", m.Errors)
	}
	if m.Fans[0] != (Reading{Label: "Case fan", Value: 62.5, Unit: "%", Max: 100}) {
		t.Fatalf("fan: %+v", m.Fans[0])
	}
	if m.Temps[0] != (Reading{Label: "Board", Value: 51.2, Unit: "C", Max: 90}) {
		t.Fatalf("temp: %+v", m.Temps[0])
	}
}

func TestParseHTTPSourcesRejectsBadInput(t *testing.T) {
	for _, raw := range []string{
		`{"name": "x"}`,
		`[{"name": "x", "kind": "fan", "url": "file:///etc/passwd", "field": "a"}]`,
		`[{"name": "x", "kind": "fan", "url": "http://u:p@127.0.0.1/", "field": "a"}]`,
		`[{"name": "x", "kind": "fan", "unit": "kW", "url": "http://127.0.0.1/", "field": "a"}]`,
		`[{"name": "x", "kind": "humidity", "url": "http://127.0.0.1/", "field": "a"}]`,
		`[{"name": "x", "kind": "fan", "url": "http://127.0.0.1/"}]`,
		`[{"name": "x", "kind": "fan", "url": "http://127.0.0.1/", "field": "a", "method": "POST"}]`,
	} {
		if _, err := ParseHTTPSources(raw); err == nil {
			t.Errorf("accepted %s", raw)
		}
	}
}

func TestLookupErrors(t *testing.T) {
	for _, path := range []string{"missing", "a.b", "list.5", "text"} {
		if _, err := lookup(map[string]any{"a": 1.0, "list": []any{1.0}, "text": "abc"}, path); err == nil {
			t.Errorf("lookup %q succeeded", path)
		}
	}
}
