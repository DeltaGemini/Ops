// SPDX-License-Identifier: AGPL-3.0-or-later

package config

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const fp = "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

func env(m map[string]string) func(string) string {
	return func(k string) string { return m[k] }
}

func keyFile(t *testing.T) string {
	p := filepath.Join(t.TempDir(), "key")
	if err := os.WriteFile(p, []byte("opsn_example\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	return p
}

func TestLoad(t *testing.T) {
	c, err := Load(env(map[string]string{
		"OPS_HUB_URLS":         "wss://hub-a.example.internal:8443, wss://hub-b.example.internal:8443/",
		"OPS_HUB_FINGERPRINTS": strings.ToUpper(fp[:7]) + fp[7:] + "," + fp,
		"OPS_AGENT_KEY_FILE":   keyFile(t),
		"OPS_POLL_INTERVAL":    "15",
	}))
	if err != nil {
		t.Fatal(err)
	}
	if len(c.Hubs) != 2 || c.Hubs[1].URL != "wss://hub-b.example.internal:8443" || c.Hubs[0].Fingerprint != fp {
		t.Fatalf("hubs: %+v", c.Hubs)
	}
	if c.Key != "opsn_example" || c.Interval != 15*time.Second || c.DockerHost != "tcp://127.0.0.1:2375" || c.HostRoot != "/" {
		t.Fatalf("config: %+v", c)
	}
}

func TestDockerOff(t *testing.T) {
	c, err := Load(env(map[string]string{
		"OPS_HUB_URLS": "wss://h:8443", "OPS_HUB_FINGERPRINTS": fp,
		"OPS_AGENT_KEY_FILE": keyFile(t), "OPS_DOCKER_HOST": "off",
	}))
	if err != nil || c.DockerHost != "" {
		t.Fatalf("got %v %+v", err, c)
	}
}

func TestErrors(t *testing.T) {
	k := keyFile(t)
	cases := map[string]map[string]string{
		"no hubs":          {"OPS_AGENT_KEY_FILE": k},
		"no fingerprint":   {"OPS_HUB_URLS": "wss://h:8443", "OPS_AGENT_KEY_FILE": k},
		"bad fingerprint":  {"OPS_HUB_URLS": "wss://h:8443", "OPS_HUB_FINGERPRINTS": "sha256:xyz", "OPS_AGENT_KEY_FILE": k},
		"plain ws":         {"OPS_HUB_URLS": "ws://h:8080", "OPS_AGENT_KEY_FILE": k},
		"https scheme":     {"OPS_HUB_URLS": "https://h:8443", "OPS_HUB_FINGERPRINTS": fp, "OPS_AGENT_KEY_FILE": k},
		"no key file":      {"OPS_HUB_URLS": "wss://h:8443", "OPS_HUB_FINGERPRINTS": fp},
		"missing key file": {"OPS_HUB_URLS": "wss://h:8443", "OPS_HUB_FINGERPRINTS": fp, "OPS_AGENT_KEY_FILE": "/nonexistent"},
		"bad interval":     {"OPS_HUB_URLS": "wss://h:8443", "OPS_HUB_FINGERPRINTS": fp, "OPS_AGENT_KEY_FILE": k, "OPS_POLL_INTERVAL": "1"},
	}
	for name, m := range cases {
		if _, err := Load(env(m)); err == nil {
			t.Errorf("%s: expected an error", name)
		}
	}
}

func TestPlainWSAllowedWhenAsked(t *testing.T) {
	c, err := Load(env(map[string]string{
		"OPS_HUB_URLS": "ws://127.0.0.1:8443", "OPS_ALLOW_PLAIN_WS": "1", "OPS_AGENT_KEY_FILE": keyFile(t),
	}))
	if err != nil || c.Hubs[0].Fingerprint != "" {
		t.Fatalf("got %v %+v", err, c)
	}
}

func TestMetricsSettings(t *testing.T) {
	base := func() map[string]string {
		return map[string]string{
			"OPS_HUB_URLS": "wss://hub-a.example.internal:8443", "OPS_HUB_FINGERPRINTS": fp,
			"OPS_AGENT_KEY_FILE": keyFile(t),
		}
	}
	m := base()
	c, err := Load(env(m))
	if err != nil {
		t.Fatal(err)
	}
	if c.GlancesURL != "http://127.0.0.1:61208" || c.MetricsInterval != 30*time.Second || c.HostMetrics != "auto" {
		t.Fatalf("defaults: %q %v", c.GlancesURL, c.MetricsInterval)
	}
	m["OPS_GLANCES_URL"] = "off"
	m["OPS_METRICS_INTERVAL"] = "60"
	if c, err = Load(env(m)); err != nil || c.GlancesURL != "" || c.MetricsInterval != time.Minute {
		t.Fatalf("got %+v, %v", c, err)
	}
	m["OPS_HOST_METRICS"] = "ON"
	if c, err = Load(env(m)); err != nil || c.HostMetrics != "on" {
		t.Fatalf("host metrics: %+v, %v", c, err)
	}
	for k, v := range map[string]string{"OPS_GLANCES_URL": "ftp://x", "OPS_METRICS_INTERVAL": "5", "OPS_HOST_METRICS": "maybe"} {
		bad := base()
		bad[k] = v
		if _, err := Load(env(bad)); err == nil {
			t.Errorf("%s=%s accepted", k, v)
		}
	}
}

func TestContainerLogsAreOffUnlessTurnedOn(t *testing.T) {
	base := map[string]string{"OPS_HUB_URLS": "wss://h:8443", "OPS_HUB_FINGERPRINTS": fp, "OPS_AGENT_KEY_FILE": keyFile(t)}
	for value, want := range map[string]bool{"": false, "off": false, "on": true, " ON ": true} {
		base["OPS_CONTAINER_LOGS"] = value
		c, err := Load(env(base))
		if err != nil || c.ContainerLogs != want {
			t.Errorf("%q: got %v, %v", value, c, err)
		}
	}
	base["OPS_CONTAINER_LOGS"] = "yes"
	if _, err := Load(env(base)); err == nil || !strings.Contains(err.Error(), "OPS_CONTAINER_LOGS") {
		t.Errorf("expected an error, got %v", err)
	}
}
