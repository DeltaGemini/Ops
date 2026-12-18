// SPDX-License-Identifier: AGPL-3.0-or-later

package executor

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"ops/agent/internal/hostreport"
)

var now = time.Unix(1_800_000_000, 0)

type hubKey struct {
	name string
	priv ed25519.PrivateKey
	pub  ed25519.PublicKey
}

func newHub(t *testing.T, name string) hubKey {
	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	return hubKey{name, priv, pub}
}

var nonceN int

func payload(h hubKey, cmd, container string, mod ...func(*Payload)) Payload {
	nonceN++
	p := Payload{
		V: 1, ID: fmt.Sprintf("cmd-%d", nonceN), Hub: h.name, Term: 1, IssuedAt: float64(now.Unix()),
		Nonce: fmt.Sprintf("nonce-%016d", nonceN), Node: "node-a", Command: cmd, Container: container,
	}
	if cmd == CmdPreview {
		p.Action = "pull"
	}
	for _, m := range mod {
		m(&p)
	}
	return p
}

func seal(h hubKey, p Payload) Envelope {
	raw, _ := json.Marshal(p)
	return Envelope{
		Payload: base64.StdEncoding.EncodeToString(raw),
		Sig:     base64.StdEncoding.EncodeToString(ed25519.Sign(h.priv, raw)),
		Hub:     h.name,
	}
}

// fakeBackend records calls; images[ref] is what the ref points to after a pull.
type fakeBackend struct {
	mu      sync.Mutex
	calls   []string
	target  Target
	pullTo  string
	failUp  bool
	tagged  map[string]string
	resolve error
	gone    bool   // the container's image no longer exists
	badID   string // a container running this image never becomes healthy
	// followers share the container's network; failFollow makes recreating
	// one of them fail.
	followers  []string
	failFollow string
	// health overrides the container's state and health check ("state/health").
	health  string
	untag   []string
	untagFn func(string) error
}

func (f *fakeBackend) Untag(_ context.Context, ref string) error {
	f.log("untag " + ref)
	if f.untagFn != nil {
		if err := f.untagFn(ref); err != nil {
			return err
		}
	}
	f.untag = append(f.untag, ref)
	return nil
}

func (f *fakeBackend) Followers(_ context.Context, c string) ([]string, error) {
	f.log("followers " + c)
	return f.followers, nil
}

func (f *fakeBackend) Recreate(_ context.Context, t Target) (string, error) {
	f.log("recreate " + t.Container)
	if t.Container == f.failFollow {
		return "", fmt.Errorf("compose failed")
	}
	return "recreated " + t.Container, nil
}

func (f *fakeBackend) Health(context.Context, string) (string, string, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls = append(f.calls, "health")
	if f.badID != "" && f.target.ImageID == f.badID {
		return "restarting", "", nil
	}
	if f.health != "" {
		st, h, _ := strings.Cut(f.health, "/")
		return st, h, nil
	}
	return "running", "healthy", nil
}

func (f *fakeBackend) log(s string) { f.mu.Lock(); f.calls = append(f.calls, s); f.mu.Unlock() }
func (f *fakeBackend) Name() string { return "fake" }
func (f *fakeBackend) Resolve(_ context.Context, c string) (Target, error) {
	f.log("resolve " + c)
	if f.resolve != nil {
		return Target{}, f.resolve
	}
	if c != f.target.Container && f.target.Container != "" {
		for _, x := range f.followers {
			if x == c {
				return Target{Container: c, Stack: f.target.Stack, Service: c}, nil
			}
		}
	}
	return f.target, nil
}
func (f *fakeBackend) Preview(_ context.Context, t Target, a string) (string, error) {
	f.log("preview " + a)
	return "docker compose --file x.yml " + a + " " + t.Service, nil
}
func (f *fakeBackend) Pull(context.Context, Target) (string, error) {
	f.log("pull")
	return "pulled", nil
}
func (f *fakeBackend) Up(context.Context, Target) (string, error) {
	f.log("up")
	if f.failUp {
		return "boom", fmt.Errorf("compose failed")
	}
	if id, ok := f.tagged[f.target.ImageRef]; ok {
		f.target.ImageID = id
	} else if f.pullTo != "" {
		f.target.ImageID = f.pullTo
	}
	return "started", nil
}
func (f *fakeBackend) ImageID(context.Context, string) (string, error) {
	f.log("imageid")
	if f.pullTo != "" {
		return f.pullTo, nil
	}
	return f.target.ImageID, nil
}
func (f *fakeBackend) HasImage(_ context.Context, id string) (bool, error) {
	f.log("hasimage")
	return !f.gone || id != f.target.ImageID, nil
}
func (f *fakeBackend) Tag(_ context.Context, id, ref string) error {
	f.log("tag " + ref)
	if f.tagged == nil {
		f.tagged = map[string]string{}
	}
	f.tagged[ref] = id
	return nil
}

const (
	idOld = "sha256:1111111111111111111111111111111111111111111111111111111111111111"
	idNew = "sha256:2222222222222222222222222222222222222222222222222222222222222222"
)

func setup(t *testing.T, hubs ...hubKey) (*Executor, *fakeBackend, string) {
	dir := t.TempDir()
	st, err := LoadState(filepath.Join(dir, "state.json"))
	if err != nil {
		t.Fatal(err)
	}
	keys := map[string]ed25519.PublicKey{}
	for _, h := range hubs {
		keys[h.name] = h.pub
	}
	fb := &fakeBackend{target: Target{
		Container: "app", Stack: "App", Path: "/srv/compose/App/App.yml", Service: "app",
		ImageRef: "example/app:latest", ImageID: idOld,
	}}
	auditPath := filepath.Join(dir, "audit.log")
	return &Executor{
		Node: "node-a", Keys: keys, Window: 120 * time.Second, State: st,
		Audit: NewAudit(auditPath), Backend: fb, Now: func() time.Time { return now },
	}, fb, auditPath
}

func TestRefusals(t *testing.T) {
	hubA, hubB, stranger := newHub(t, "hub-a"), newHub(t, "hub-b"), newHub(t, "evil")
	ex, fb, auditPath := setup(t, hubA, hubB)
	ctx := context.Background()

	cases := map[string]Envelope{
		"unknown hub":           seal(stranger, payload(stranger, CmdPull, "app")),
		"wrong node":            seal(hubA, payload(hubA, CmdPull, "app", func(p *Payload) { p.Node = "node-b" })),
		"old":                   seal(hubA, payload(hubA, CmdPull, "app", func(p *Payload) { p.IssuedAt -= 600 })),
		"future":                seal(hubA, payload(hubA, CmdPull, "app", func(p *Payload) { p.IssuedAt += 600 })),
		"not allowed":           seal(hubA, payload(hubA, "shell", "app")),
		"bad container":         seal(hubA, payload(hubA, CmdPull, "../etc")),
		"preview action":        seal(hubA, payload(hubA, CmdPreview, "app", func(p *Payload) { p.Action = "down -v" })),
		"action on pull":        seal(hubA, payload(hubA, CmdPull, "app", func(p *Payload) { p.Action = "up" })),
		"hub name swap":         seal(hubA, payload(hubA, CmdPull, "app", func(p *Payload) { p.Hub = "hub-b" })),
		"bad version":           seal(hubA, payload(hubA, CmdPull, "app", func(p *Payload) { p.V = 2 })),
		"short nonce":           seal(hubA, payload(hubA, CmdPull, "app", func(p *Payload) { p.Nonce = "abc" })),
		"report with container": seal(hubA, payload(hubA, CmdHostReport, "app")),
		"wake without target":   seal(hubA, payload(hubA, CmdWake, "")),
		"wake with container": seal(hubA, payload(hubA, CmdWake, "app", func(p *Payload) {
			p.Wake = &WakeTarget{MAC: "aa:bb:cc:00:11:22", Broadcast: "192.168.0.255"}
		})),
		"wake public address": seal(hubA, payload(hubA, CmdWake, "", func(p *Payload) {
			p.Wake = &WakeTarget{MAC: "aa:bb:cc:00:11:22", Broadcast: "8.8.8.8"}
		})),
		"wake bad mac": seal(hubA, payload(hubA, CmdWake, "", func(p *Payload) {
			p.Wake = &WakeTarget{MAC: "aa:bb:cc", Broadcast: "192.168.0.255"}
		})),
		"target on pull": seal(hubA, payload(hubA, CmdPull, "app", func(p *Payload) {
			p.Wake = &WakeTarget{MAC: "aa:bb:cc:00:11:22", Broadcast: "192.168.0.255"}
		})),
		"signed by other": func() Envelope { e := seal(hubB, payload(hubA, CmdPull, "app")); e.Hub = "hub-a"; return e }(),
	}
	for name, env := range cases {
		res := ex.Handle(ctx, env)
		if res.Status != "refused" {
			t.Errorf("%s: status %q, want refused", name, res.Status)
		}
	}
	// A tampered payload fails the signature.
	env := seal(hubA, payload(hubA, CmdPreview, "app"))
	raw, _ := base64.StdEncoding.DecodeString(env.Payload)
	env.Payload = base64.StdEncoding.EncodeToString([]byte(strings.Replace(string(raw), `"pull"`, `"up"`, 1)))
	if res := ex.Handle(ctx, env); res.Status != "refused" || !strings.Contains(res.Error, "signature") {
		t.Errorf("tampered: %+v", res)
	}
	if len(fb.calls) != 0 {
		t.Errorf("backend was called for refused commands: %v", fb.calls)
	}
	b, _ := os.ReadFile(auditPath)
	if got := strings.Count(string(b), `"status":"refused"`); got != len(cases)+1 {
		t.Errorf("audit log has %d refusals, want %d", got, len(cases)+1)
	}
}

func TestReplayAndTerms(t *testing.T) {
	hubA, hubB := newHub(t, "hub-a"), newHub(t, "hub-b")
	ex, _, _ := setup(t, hubA, hubB)
	ctx := context.Background()

	env := seal(hubA, payload(hubA, CmdPreview, "app"))
	if res := ex.Handle(ctx, env); res.Status != "done" {
		t.Fatalf("first: %+v", res)
	}
	if res := ex.Handle(ctx, env); res.Status != "refused" || !strings.Contains(res.Error, "replayed") {
		t.Fatalf("replay: %+v", res)
	}
	// The standby takes over: term 2. The old primary is refused from then on.
	if res := ex.Handle(ctx, seal(hubB, payload(hubB, CmdPreview, "app", func(p *Payload) { p.Term = 2 }))); res.Status != "done" {
		t.Fatalf("term 2: %+v", res)
	}
	if res := ex.Handle(ctx, seal(hubA, payload(hubA, CmdPreview, "app"))); res.Status != "refused" || !strings.Contains(res.Error, "older than the current term 2") {
		t.Fatalf("old term: %+v", res)
	}
	// The term and nonces survive a restart.
	st, err := LoadState(ex.State.path)
	if err != nil || st.Term != 2 || len(st.Nonces) != 2 {
		t.Fatalf("reloaded state: %+v %v", st, err)
	}
	ex.State = st
	if res := ex.Handle(ctx, env); res.Status != "refused" {
		t.Fatalf("replay after restart: %+v", res)
	}
}

func TestUpdateAndRollback(t *testing.T) {
	hub := newHub(t, "hub-a")
	ex, fb, auditPath := setup(t, hub)
	ctx := context.Background()

	res := ex.Handle(ctx, seal(hub, payload(hub, CmdPreview, "app")))
	if res.Status != "done" || res.Preview != "docker compose --file x.yml pull app" || res.Stack != "App" {
		t.Fatalf("preview: %+v", res)
	}

	if res := ex.Handle(ctx, seal(hub, payload(hub, CmdRollback, "app"))); res.Status != "refused" {
		t.Fatalf("rollback before any pull: %+v", res)
	}

	fb.pullTo = idNew
	res = ex.Handle(ctx, seal(hub, payload(hub, CmdPull, "app")))
	if res.Status != "done" || res.ImageBefore != idOld || res.ImageAfter != idNew {
		t.Fatalf("pull: %+v", res)
	}
	if fb.tagged["ops-rollback/app:previous"] != idOld {
		t.Fatalf("previous image not kept: %v", fb.tagged)
	}
	rp, ok := ex.State.GetRollback("app")
	if !ok || rp.ImageID != idOld || rp.ImageRef != "example/app:latest" {
		t.Fatalf("rollback point: %+v", rp)
	}

	res = ex.Handle(ctx, seal(hub, payload(hub, CmdRedeploy, "app")))
	if res.Status != "done" || res.ImageAfter != idNew {
		t.Fatalf("redeploy: %+v", res)
	}

	fb.pullTo = ""
	res = ex.Handle(ctx, seal(hub, payload(hub, CmdRollback, "app")))
	if res.Status != "done" || fb.tagged["example/app:latest"] != idOld || res.ImageAfter != idOld {
		t.Fatalf("rollback: %+v tagged=%v", res, fb.tagged)
	}
	if res := ex.Handle(ctx, seal(hub, payload(hub, CmdRollback, "app"))); res.Status != "refused" {
		t.Fatalf("second rollback should be refused: %+v", res)
	}

	fb.failUp = true
	if res := ex.Handle(ctx, seal(hub, payload(hub, CmdRedeploy, "app"))); res.Status != "failed" || res.Output != "boom" {
		t.Fatalf("failed up: %+v", res)
	}
	b, _ := os.ReadFile(auditPath)
	for _, want := range []string{`"command":"pull_image"`, `"command":"rollback"`, `"status":"failed"`, `"image_before":"` + idOld} {
		if !strings.Contains(string(b), want) {
			t.Errorf("audit log lacks %s", want)
		}
	}
}

func TestPullWithoutChangeKeepsNoRollback(t *testing.T) {
	hub := newHub(t, "hub-a")
	ex, fb, _ := setup(t, hub)
	res := ex.Handle(context.Background(), seal(hub, payload(hub, CmdPull, "app")))
	if res.Status != "done" || res.ImageAfter != idOld {
		t.Fatalf("pull: %+v", res)
	}
	if _, ok := ex.State.GetRollback("app"); ok || len(fb.tagged) != 0 {
		t.Fatal("nothing changed, so nothing should be kept")
	}
}

func TestNotManagedIsRefused(t *testing.T) {
	hub := newHub(t, "hub-a")
	ex, fb, _ := setup(t, hub)
	fb.resolve = refuse("app is not managed by OpenMediaVault")
	if res := ex.Handle(context.Background(), seal(hub, payload(hub, CmdPull, "app"))); res.Status != "refused" {
		t.Fatalf("%+v", res)
	}
}

func TestRollbackTag(t *testing.T) {
	for in, want := range map[string]string{
		"immich_postgres": "ops-rollback/immich_postgres:previous",
		"AdGuard-Home.1":  "ops-rollback/adguard-home.1:previous",
		"dozzle-dozzle-1": "ops-rollback/dozzle-dozzle-1:previous",
		"__":              "ops-rollback/container:previous",
	} {
		if got := RollbackTag(in); got != want {
			t.Errorf("RollbackTag(%q) = %q, want %q", in, got, want)
		}
	}
}

// --- OpenMediaVault backend with a fake runner --------------------------------

type fakeRunner struct {
	calls   [][]string
	answers func(args []string) (string, string, error)
}

func (f *fakeRunner) Run(_ context.Context, name string, args ...string) ([]byte, []byte, error) {
	call := append([]string{name}, args...)
	f.calls = append(f.calls, call)
	out, errs, err := f.answers(call)
	return []byte(out), []byte(errs), err
}

func inspectJSON(files, service, image string) string {
	b, _ := json.Marshal([]map[string]any{{
		"Name": "/app", "Image": idOld,
		"Config": map[string]any{"Image": image, "Labels": map[string]string{
			"com.docker.compose.project.config_files": files,
			"com.docker.compose.service":              service,
		}},
	}})
	return string(b)
}

func omvAnswers(files string, jobFails bool) func([]string) (string, string, error) {
	polls := 0
	return func(a []string) (string, string, error) {
		switch {
		case a[0] == "docker" && a[1] == "container":
			return inspectJSON(files, "app", "example/app:latest"), "", nil
		case a[0] == "omv-rpc" && a[4] == "getFileList":
			return `{"total":2,"data":[{"uuid":"u1","name":"My App"},{"uuid":"u2","name":"Other"}]}`, "", nil
		case a[0] == "omv-rpc" && a[4] == "doServiceCommand":
			return `"\/tmp\/bgstatusABC"`, "", nil
		case a[0] == "omv-rpc" && a[4] == "getOutput":
			polls++
			if polls == 1 {
				return `{"filename":"/tmp/bgstatusABC","pos":12,"output":"Pulling app\n","pendingOutput":false,"running":true}`, "", nil
			}
			// Like OpenMediaVault: getOutput raises a failed job's error
			// itself, and the status file is gone once it reported the end.
			if jobFails {
				return "", "ERROR: docker compose exited with 1", fmt.Errorf("exit status 1")
			}
			return `{"filename":"/tmp/bgstatusABC","pos":20,"output":"Pulled\n","pendingOutput":false,"running":false}`, "", nil
		case a[0] == "omv-rpc" && a[4] == "isRunning":
			return "", `Failed to open file (filename=/tmp/bgstatusABC, mode=r).`, fmt.Errorf("exit status 1")
		case a[0] == "omv-compose-run":
			return "docker compose --file '/srv/c/My App/My App.yml' " + strings.Join(a[3:], " "), "", nil
		}
		return "", "unexpected call", fmt.Errorf("unexpected %v", a)
	}
}

func TestOMVBackend(t *testing.T) {
	ctx := context.Background()
	r := &fakeRunner{answers: omvAnswers("/srv/c/My App/My App.yml,/srv/c/My App/compose.override.yml", false)}
	o := &OMV{Run: r, Poll: time.Millisecond}
	tg, err := o.Resolve(ctx, "app")
	if err != nil {
		t.Fatal(err)
	}
	if tg.Stack != "My App" || tg.Path != "/srv/c/My App/My App.yml" || tg.Service != "app" || tg.ImageID != idOld {
		t.Fatalf("target: %+v", tg)
	}
	cmd, err := o.Preview(ctx, tg, "up")
	if err != nil || !strings.HasSuffix(cmd, "up -d app") {
		t.Fatalf("preview: %q %v", cmd, err)
	}
	out, err := o.Pull(ctx, tg)
	if err != nil || out != "Pulling app\nPulled\n" {
		t.Fatalf("pull: %q %v", out, err)
	}
	var sent map[string]string
	for _, c := range r.calls {
		if c[0] == "omv-rpc" && c[4] == "doServiceCommand" {
			if err := json.Unmarshal([]byte(c[5]), &sent); err != nil {
				t.Fatal(err)
			}
		}
		if c[0] == "omv-compose-run" && c[1] != "--dry-run" {
			t.Fatalf("omv-compose-run run without --dry-run: %v", c)
		}
	}
	if sent["path"] != "/srv/c/My App/My App.yml" || sent["service"] != "app" || sent["command"] != "pull" || sent["command2"] != "" {
		t.Fatalf("doServiceCommand params: %v", sent)
	}
	if _, err := o.Up(ctx, tg); err != nil {
		t.Fatal(err)
	}
	var last []string
	for _, c := range r.calls {
		if c[0] == "omv-rpc" && c[4] == "doServiceCommand" {
			last = c
		}
	}
	if !strings.Contains(last[5], `"command":"up -d"`) {
		t.Fatalf("up sent: %v", last)
	}
	if _, err := o.Recreate(ctx, tg); err != nil {
		t.Fatal(err)
	}
	for _, c := range r.calls {
		if c[0] == "omv-rpc" && c[4] == "doServiceCommand" {
			last = c
		}
	}
	if !strings.Contains(last[5], `"command":"up -d --no-deps --force-recreate"`) || !strings.Contains(last[5], `"service":"app"`) {
		t.Fatalf("recreate sent: %v", last)
	}

	// A failed compose run is an error carrying OpenMediaVault's message.
	r2 := &fakeRunner{answers: omvAnswers("/srv/c/My App/My App.yml", true)}
	o2 := &OMV{Run: r2, Poll: time.Millisecond}
	if _, err := o2.Pull(ctx, tg); err == nil || !strings.Contains(err.Error(), "exited with 1") {
		t.Fatalf("failed job: %v", err)
	}
}

func TestOMVRefusesUnmanaged(t *testing.T) {
	ctx := context.Background()
	for _, files := range []string{
		"",                                      // not started by compose
		"/home/someone/proj/docker-compose.yml", // a compose project outside OpenMediaVault
		"/srv/c/Other/../My App/My App.yml",     // not a clean path
		"/srv/c/Unknown/Unknown.yml",            // no such OpenMediaVault stack
	} {
		r := &fakeRunner{answers: omvAnswers(files, false)}
		_, err := (&OMV{Run: r}).Resolve(ctx, "app")
		if _, ok := err.(*Refusal); !ok {
			t.Errorf("%q: got %v, want a refusal", files, err)
		}
	}
}

func TestLoadConfig(t *testing.T) {
	dir := t.TempDir()
	hub := newHub(t, "hub-a")
	good := fmt.Sprintf(`{"node":"node-a","hub_keys":{"hub-a":%q},"socket_gid":65532}`, base64.StdEncoding.EncodeToString(hub.pub))
	p := filepath.Join(dir, "c.json")
	os.WriteFile(p, []byte(good), 0o644)
	c, keys, err := LoadConfig(p)
	if err != nil || c.Socket != defaultSocket || c.MaxSkew != 120 || len(keys) != 1 || *c.RollbackKeepDays != 7 {
		t.Fatalf("%+v %v", c, err)
	}
	key := base64.StdEncoding.EncodeToString(hub.pub)
	os.WriteFile(p, []byte(`{"node":"node-a","rollback_keep_days":0,"hub_keys":{"hub-a":"`+key+`"}}`), 0o644)
	if c, _, err := LoadConfig(p); err != nil || *c.RollbackKeepDays != 0 {
		t.Fatalf("rollback_keep_days 0: %+v %v", c, err)
	}
	for _, bad := range []string{
		`{"node":"node-a","rollback_keep_days":-1,"hub_keys":{"hub-a":"` + key + `"}}`,
		`{"node":"node-a","rollback_keep_days":366,"hub_keys":{"hub-a":"` + key + `"}}`,
		`{"node":"","hub_keys":{"a":"x"}}`,
		`{"node":"node-a","hub_keys":{}}`,
		`{"node":"node-a","hub_keys":{"a":"bm90IGEga2V5"}}`,
		`{"node":"node-a","backend":"k8s","hub_keys":{"hub-a":"` + base64.StdEncoding.EncodeToString(hub.pub) + `"}}`,
		`{"node":"node-a","backend":"none","compose_roots":["/srv"],"hub_keys":{"hub-a":"` + base64.StdEncoding.EncodeToString(hub.pub) + `"}}`,
	} {
		os.WriteFile(p, []byte(bad), 0o644)
		if _, _, err := LoadConfig(p); err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
}

func TestSocket(t *testing.T) {
	hub := newHub(t, "hub-a")
	ex, _, _ := setup(t, hub)
	sock := filepath.Join(t.TempDir(), "x.sock")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go Serve(ctx, sock, 0, ex, slog.New(slog.NewTextHandler(io.Discard, nil)))
	for i := 0; i < 100; i++ {
		if _, err := os.Stat(sock); err == nil {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	fi, err := os.Stat(sock)
	if err != nil || fi.Mode().Perm() != 0o660 {
		t.Fatalf("socket: %v %v", fi, err)
	}
	env, _ := json.Marshal(seal(hub, payload(hub, CmdPreview, "app")))
	sctx, scancel := context.WithTimeout(ctx, 5*time.Second)
	defer scancel()
	raw, err := Send(sctx, sock, env)
	if err != nil {
		t.Fatal(err)
	}
	var res Result
	json.Unmarshal(raw, &res)
	if res.Status != "done" || res.Preview == "" {
		t.Fatalf("%+v", res)
	}
	// Garbage is refused, not fatal.
	raw, err = Send(sctx, sock, json.RawMessage(`"nope"`))
	if err != nil || !strings.Contains(string(raw), "refused") {
		t.Fatalf("%s %v", raw, err)
	}
}

func TestOMVErrorsKeepOnlyTheMessage(t *testing.T) {
	raw := `{"response":null,"error":{"code":0,"message":"Failed to open file (filename=\/tmp\/bgstatusX, mode=r).","trace":"OMV\\Exception: Failed ... #0 {main}"}}`
	if got := omvMessage([]byte(raw)); got != "Failed to open file (filename=/tmp/bgstatusX, mode=r)." {
		t.Fatalf("got %q", got)
	}
	if got := omvMessage([]byte("plain text error\n")); got != "plain text error" {
		t.Fatalf("got %q", got)
	}
}

func TestImageAlreadyRemovedMeansNoRollback(t *testing.T) {
	hub := newHub(t, "hub-a")
	ex, fb, auditPath := setup(t, hub)
	ctx := context.Background()
	// An older rollback point must not survive an update that kept nothing.
	if err := ex.State.SetRollback("app", RollbackPoint{ImageRef: "example/app:latest", ImageID: idNew}); err != nil {
		t.Fatal(err)
	}
	fb.gone = true

	res := ex.Handle(ctx, seal(hub, payload(hub, CmdPreview, "app")))
	if res.Status != "done" || !res.NoRollback || !strings.Contains(res.Note, "Rollback won't be possible") {
		t.Fatalf("preview should warn: %+v", res)
	}

	fb.pullTo = idNew
	res = ex.Handle(ctx, seal(hub, payload(hub, CmdPull, "app")))
	if res.Status != "done" || !res.NoRollback || res.ImageAfter != idNew {
		t.Fatalf("pull: %+v", res)
	}
	if len(fb.tagged) != 0 {
		t.Fatalf("nothing should be tagged: %v", fb.tagged)
	}
	if _, ok := ex.State.GetRollback("app"); ok {
		t.Fatal("the older rollback point should be forgotten")
	}
	if res := ex.Handle(ctx, seal(hub, payload(hub, CmdRollback, "app"))); res.Status != "refused" {
		t.Fatalf("rollback must be refused: %+v", res)
	}
	b, _ := os.ReadFile(auditPath)
	if !strings.Contains(string(b), "Rollback won") {
		t.Error("audit log lacks the note")
	}
}

func TestDockerHasImage(t *testing.T) {
	ctx := context.Background()
	for _, c := range []struct {
		errb string
		err  error
		want bool
		bad  bool
	}{
		{"", nil, true, false},
		{"Error response from daemon: No such image: sha256:1111", fmt.Errorf("exit 1"), false, false},
		{"Cannot connect to the Docker daemon", fmt.Errorf("exit 1"), false, true},
	} {
		r := &fakeRunner{answers: func([]string) (string, string, error) { return idOld, c.errb, c.err }}
		got, err := dockerHasImage(ctx, r, idOld)
		if got != c.want || (err != nil) != c.bad {
			t.Errorf("%q: got %v %v", c.errb, got, err)
		}
	}
	if _, err := dockerHasImage(ctx, &fakeRunner{}, "not-an-id"); err == nil {
		t.Error("a bad id must be refused")
	}
}

type reportRun struct{}

func (reportRun) Run(_ context.Context, name string, args ...string) ([]byte, error) {
	if name == "iptables" && len(args) == 2 && args[1] == "INPUT" {
		return []byte("-P INPUT ACCEPT\n"), nil
	}
	return nil, errors.New("exit status 1")
}

func TestHostReportIsReadOnlyAndAudited(t *testing.T) {
	hub := newHub(t, "hub-a")
	ex, fb, auditPath := setup(t, hub)
	ctx := context.Background()
	if res := ex.Handle(ctx, seal(hub, payload(hub, CmdHostReport, ""))); res.Status != "refused" {
		t.Fatalf("without a reader: %+v", res)
	}
	ex.Host = &hostreport.Reader{Run: reportRun{}, Root: t.TempDir(), Source: "executor", AsRoot: true,
		Now: func() time.Time { return now }}
	res := ex.Handle(ctx, seal(hub, payload(hub, CmdHostReport, "")))
	if res.Status != "done" || res.Report == nil || res.Report.Firewall == nil || res.Report.Firewall.InputPolicy != "ACCEPT" {
		t.Fatalf("%+v", res)
	}
	if len(fb.calls) != 0 {
		t.Fatalf("host_report touched the deploy backend: %v", fb.calls)
	}
	b, _ := os.ReadFile(auditPath)
	if !strings.Contains(string(b), `"command":"host_report","status":"done"`) {
		t.Fatalf("audit log: %s", b)
	}
}

func TestWakeSendsOnePacketAndIsAudited(t *testing.T) {
	hub := newHub(t, "hub-a")
	ex, fb, auditPath := setup(t, hub)
	var sent []string
	ex.Wake = func(mac, bc string) error { sent = append(sent, mac+" "+bc); return nil }
	res := ex.Handle(context.Background(), seal(hub, payload(hub, CmdWake, "", func(p *Payload) {
		p.Wake = &WakeTarget{MAC: "aa:bb:cc:00:11:22", Broadcast: "192.168.0.255"}
	})))
	if res.Status != "done" || len(sent) != 1 || sent[0] != "aa:bb:cc:00:11:22 192.168.0.255" {
		t.Fatalf("%+v %v", res, sent)
	}
	if len(fb.calls) != 0 {
		t.Fatalf("wake touched the deploy backend: %v", fb.calls)
	}
	ex.Wake = func(string, string) error { return errors.New("network is unreachable") }
	res = ex.Handle(context.Background(), seal(hub, payload(hub, CmdWake, "", func(p *Payload) {
		p.Wake = &WakeTarget{MAC: "aa:bb:cc:00:11:22", Broadcast: "192.168.0.255"}
	})))
	if res.Status != "failed" || !strings.Contains(res.Error, "unreachable") {
		t.Fatalf("%+v", res)
	}
	b, _ := os.ReadFile(auditPath)
	if !strings.Contains(string(b), `"command":"wake","status":"done"`) || !strings.Contains(string(b), `"command":"wake","status":"failed"`) {
		t.Fatalf("audit log: %s", b)
	}
}

func (f *fakeBackend) Control(_ context.Context, t Target, verb string) (string, error) {
	f.log("control " + verb + " " + t.Container)
	return verb + "ed", nil
}

func TestContainerControl(t *testing.T) {
	h := newHub(t, "hub-a")
	for _, c := range []struct {
		command string
		allow   bool
		image   string
		status  string
		call    string
	}{
		{CmdRestart, false, "example/app:1", "refused", ""},
		{CmdStart, true, "example/app:1", "done", "control start app"},
		{CmdStop, true, "example/app:1", "done", "control stop app"},
		{CmdRestart, true, "example/app:1", "done", "control restart app"},
		{CmdStop, true, "ghcr.io/example/ops-agent:0.10", "refused", ""},
		{CmdRestart, true, "ghcr.io/example/ops-agent:0.10", "done", "control restart app"},
	} {
		e, b, _ := setup(t, h)
		e.ContainerControl = c.allow
		b.target = Target{Container: "app", Stack: "app", Service: "app", ImageRef: c.image, ImageID: idOld}
		res := e.Handle(context.Background(), seal(h, payload(h, c.command, "app")))
		if res.Status != c.status {
			t.Fatalf("%s (allow %v, %s): status %s, error %q", c.command, c.allow, c.image, res.Status, res.Error)
		}
		got := ""
		for _, call := range b.calls {
			if strings.HasPrefix(call, "control ") {
				got = call
			}
		}
		if got != c.call {
			t.Fatalf("%s: backend call %q, want %q", c.command, got, c.call)
		}
	}
}

func TestDockerControlArgs(t *testing.T) {
	r := &fakeRunner{answers: func([]string) (string, string, error) { return "app", "", nil }}
	if _, err := dockerControl(context.Background(), r, "stop", "app"); err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(r.calls[0], " "); got != "docker container stop -- app" {
		t.Fatalf("ran %q", got)
	}
	if _, err := dockerControl(context.Background(), r, "rm", "app"); err == nil {
		t.Fatal("rm must be refused")
	}
	if _, err := dockerControl(context.Background(), r, "stop", "-f"); err == nil {
		t.Fatal("a name starting with - must be refused")
	}
}

func selfSetup(t *testing.T) (*Executor, *fakeBackend, string, hubKey) {
	hub := newHub(t, "hub-a")
	ex, fb, auditPath := setup(t, hub)
	fb.target.Container, fb.target.ImageRef = "ops-agent", "ghcr.io/example/ops-agent:latest"
	oldDelay, oldWait, oldPoll := SelfDelay, SelfWait, selfPoll
	SelfDelay, SelfWait, selfPoll = 0, 50*time.Millisecond, 5*time.Millisecond
	t.Cleanup(func() { SelfDelay, SelfWait, selfPoll = oldDelay, oldWait, oldPoll })
	return ex, fb, auditPath, hub
}

func TestSelfUpdateRecreates(t *testing.T) {
	ex, fb, auditPath, hub := selfSetup(t)
	fb.pullTo = idNew
	res := ex.Handle(context.Background(), seal(hub, payload(hub, CmdSelfUpdate, "ops-agent")))
	if res.Status != "done" || res.ImageAfter != idNew || !strings.Contains(res.Note, "recreates") {
		t.Fatalf("self_update: %+v", res)
	}
	ex.WaitSelf()
	if fb.target.ImageID != idNew {
		t.Fatalf("not recreated: %v", fb.calls)
	}
	b, _ := os.ReadFile(auditPath)
	if !strings.Contains(string(b), "recreated with the new image") {
		t.Fatalf("audit: %s", b)
	}
}

func TestSelfUpdateRollsBack(t *testing.T) {
	ex, fb, auditPath, hub := selfSetup(t)
	fb.pullTo, fb.badID = idNew, idNew
	res := ex.Handle(context.Background(), seal(hub, payload(hub, CmdSelfUpdate, "ops-agent")))
	if res.Status != "done" {
		t.Fatalf("self_update: %+v", res)
	}
	ex.WaitSelf()
	if fb.target.ImageID != idOld || fb.tagged["ghcr.io/example/ops-agent:latest"] != idOld {
		t.Fatalf("not rolled back: %+v %v", fb.target, fb.tagged)
	}
	b, _ := os.ReadFile(auditPath)
	if !strings.Contains(string(b), "rolled back to the previous image") {
		t.Fatalf("audit: %s", b)
	}
}

func TestSelfUpdateUnchangedAndRefused(t *testing.T) {
	ex, fb, _, hub := selfSetup(t)
	res := ex.Handle(context.Background(), seal(hub, payload(hub, CmdSelfUpdate, "ops-agent")))
	ex.WaitSelf()
	if res.Status != "done" || res.ImageAfter != idOld {
		t.Fatalf("unchanged: %+v", res)
	}
	for _, c := range fb.calls {
		if c == "up" {
			t.Fatal("nothing new, so nothing should be recreated")
		}
	}
	fb.target.ImageRef = "example/app:latest"
	if res := ex.Handle(context.Background(), seal(hub, payload(hub, CmdSelfUpdate, "ops-agent"))); res.Status != "refused" {
		t.Fatalf("not an Ops image: %+v", res)
	}
}

func TestPowerIsOptInAnswersFirstAndIsAudited(t *testing.T) {
	hub := newHub(t, "hub-a")
	ex, fb, auditPath := setup(t, hub)
	var asked []string
	var mu sync.Mutex
	ex.Power = func(cmd string) error { mu.Lock(); asked = append(asked, cmd); mu.Unlock(); return nil }
	ex.PowerWait = time.Millisecond

	res := ex.Handle(context.Background(), seal(hub, payload(hub, CmdReboot, "")))
	if res.Status != "refused" || !strings.Contains(res.Error, "power_control") {
		t.Fatalf("power without power_control: %+v", res)
	}
	ex.PowerControl = true
	res = ex.Handle(context.Background(), seal(hub, payload(hub, CmdReboot, "web")))
	if res.Status != "refused" || !strings.Contains(res.Error, "no container") {
		t.Fatalf("power with a container: %+v", res)
	}

	res = ex.Handle(context.Background(), seal(hub, payload(hub, CmdReboot, "")))
	if res.Status != "done" || !strings.Contains(res.Note, "rebooting in") {
		t.Fatalf("%+v", res)
	}
	// A second one, and any update, waits for the reboot.
	if r := ex.Handle(context.Background(), seal(hub, payload(hub, CmdShutdown, ""))); r.Status != "refused" || !strings.Contains(r.Error, "already") {
		t.Fatalf("second power command: %+v", r)
	}
	ex.WaitPower()
	mu.Lock()
	if len(asked) != 1 || asked[0] != CmdReboot {
		t.Fatalf("asked the system for %v", asked)
	}
	mu.Unlock()
	if len(fb.calls) != 0 {
		t.Fatalf("power touched the deploy backend: %v", fb.calls)
	}
	b, _ := os.ReadFile(auditPath)
	if !strings.Contains(string(b), `"command":"reboot","status":"done"`) || !strings.Contains(string(b), `"command":"reboot","status":"refused"`) {
		t.Fatalf("audit log: %s", b)
	}
}

func TestPowerFailureIsAuditedAndUnlocks(t *testing.T) {
	hub := newHub(t, "hub-a")
	ex, _, auditPath := setup(t, hub)
	ex.PowerControl, ex.PowerWait = true, time.Millisecond
	ex.Power = func(string) error { return errors.New("Access denied") }
	if r := ex.Handle(context.Background(), seal(hub, payload(hub, CmdShutdown, ""))); r.Status != "done" {
		t.Fatalf("%+v", r)
	}
	ex.WaitPower()
	b, _ := os.ReadFile(auditPath)
	if !strings.Contains(string(b), `"command":"shutdown","status":"failed"`) {
		t.Fatalf("audit log: %s", b)
	}
	ex.Power = func(string) error { return nil }
	if r := ex.Handle(context.Background(), seal(hub, payload(hub, CmdShutdown, ""))); r.Status != "done" {
		t.Fatalf("after a failed shutdown: %+v", r)
	}
	ex.WaitPower()
}

func TestPowerWaitsForAnUpdate(t *testing.T) {
	hub := newHub(t, "hub-a")
	ex, _, _ := setup(t, hub)
	ex.PowerControl, ex.PowerWait = true, time.Millisecond
	ex.Power = func(string) error { t.Error("powered off during an update"); return nil }
	ex.run.Lock() // an update is running
	r := ex.Handle(context.Background(), seal(hub, payload(hub, CmdShutdown, "")))
	ex.run.Unlock()
	if r.Status != "refused" || !strings.Contains(r.Error, "update is running") {
		t.Fatalf("%+v", r)
	}
}

func TestNoneBackendRefusesContainers(t *testing.T) {
	var b Backend = None{}
	if _, err := b.Resolve(context.Background(), "web"); err == nil {
		t.Fatal("none backend resolved a container")
	}
	cfg := &Config{Backend: "none"}
	if NewBackend(cfg, nil).Name() != "none" {
		t.Fatal("backend none not chosen")
	}
}

func TestContainersSharingTheNetworkFollow(t *testing.T) {
	h := newHub(t, "hub-a")
	ctx := context.Background()

	// The preview of the up step names them.
	e, b, _ := setup(t, h)
	b.followers = []string{"torrent"}
	res := e.Handle(ctx, seal(h, payload(h, CmdPreview, "app", func(p *Payload) { p.Action = "up" })))
	if res.Status != "done" || !strings.Contains(res.Preview, "then recreates torrent (sharing app's network)") ||
		len(res.Followers) != 1 {
		t.Fatalf("preview: %+v", res)
	}

	// A redeploy recreates them after the container itself.
	b.pullTo = idNew
	if res := e.Handle(ctx, seal(h, payload(h, CmdPull, "app"))); res.Status != "done" {
		t.Fatalf("pull: %+v", res)
	}
	b.calls = nil
	res = e.Handle(ctx, seal(h, payload(h, CmdRedeploy, "app")))
	if res.Status != "done" || res.ImageAfter != idNew || len(res.Followers) != 1 ||
		!strings.Contains(res.Note, "Also recreated torrent, which shares app's network.") ||
		!strings.Contains(res.Output, "recreated torrent") {
		t.Fatalf("redeploy: %+v", res)
	}
	order := strings.Join(b.calls, "|")
	if !strings.Contains(order, "followers app|up|") || !strings.HasSuffix(order, "recreate torrent") {
		t.Fatalf("order: %s", order)
	}

	// The rollback does the same.
	b.calls = nil
	res = e.Handle(ctx, seal(h, payload(h, CmdRollback, "app")))
	if res.Status != "done" || !strings.HasSuffix(strings.Join(b.calls, "|"), "recreate torrent") {
		t.Fatalf("rollback: %+v %v", res, b.calls)
	}

	// One that can't be recreated doesn't fail the update; the note says so.
	e2, b2, _ := setup(t, h)
	b2.followers, b2.failFollow = []string{"torrent", "other"}, "torrent"
	res = e2.Handle(ctx, seal(h, payload(h, CmdRedeploy, "app")))
	if res.Status != "done" || len(res.Followers) != 1 || res.Followers[0] != "other" ||
		!strings.Contains(res.Note, "torrent shares app's network but couldn't be recreated") {
		t.Fatalf("failed follower: %+v", res)
	}

	// Start and restart restart them; stop leaves them alone.
	for cmd, want := range map[string]bool{CmdStart: true, CmdRestart: true, CmdStop: false} {
		e3, b3, _ := setup(t, h)
		e3.ContainerControl = true
		b3.followers = []string{"torrent"}
		res := e3.Handle(ctx, seal(h, payload(h, cmd, "app")))
		got := strings.Contains(strings.Join(b3.calls, "|"), "control restart torrent")
		if res.Status != "done" || got != want {
			t.Fatalf("%s: %+v %v", cmd, res, b3.calls)
		}
	}
}

func TestDockerFollowers(t *testing.T) {
	lead := strings.Repeat("a", 64)
	other := strings.Repeat("b", 64)
	r := &fakeRunner{answers: func(a []string) (string, string, error) {
		switch {
		case a[2] == "inspect" && a[4] == "{{.Id}}":
			return lead + "\n", "", nil
		case a[2] == "ls":
			return lead + "\n" + other + "\n" + strings.Repeat("c", 64) + "\n", "", nil
		case a[2] == "inspect":
			return "/vpn default\n/torrent container:" + lead + "\n/elsewhere container:" + other + "\n", "", nil
		}
		return "", "unexpected", fmt.Errorf("unexpected %v", a)
	}}
	got, err := dockerFollowers(context.Background(), r, "vpn")
	if err != nil || len(got) != 1 || got[0] != "torrent" {
		t.Fatalf("followers: %v %v", got, err)
	}
	if _, err := dockerFollowers(context.Background(), r, "../x"); err == nil {
		t.Fatal("bad name accepted")
	}
	if a, _ := composeArgs("recreate"); strings.Join(a, " ") != "up -d --no-deps --force-recreate" {
		t.Fatalf("recreate args: %v", a)
	}
}
