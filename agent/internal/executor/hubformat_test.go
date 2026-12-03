// SPDX-License-Identifier: AGPL-3.0-or-later

package executor

import (
	"crypto/ed25519"
	"encoding/json"
	"os"
	"testing"
)

// The hub (Python) signs envelopes; the executor (Go) checks them. This
// fixture was made by the hub's own code, so a change on either side that
// breaks the format fails here.
func TestAcceptsTheHubsEnvelopeFormat(t *testing.T) {
	b, err := os.ReadFile("testdata/hub-envelope.json")
	if err != nil {
		t.Fatal(err)
	}
	var f struct {
		Public   string   `json:"hub_public"`
		Envelope Envelope `json:"envelope"`
	}
	if err := json.Unmarshal(b, &f); err != nil {
		t.Fatal(err)
	}
	pub, err := ParseKey(f.Public)
	if err != nil {
		t.Fatal(err)
	}
	p, err := Open(f.Envelope, map[string]ed25519.PublicKey{"hub-a": pub})
	if err != nil {
		t.Fatal(err)
	}
	if err := p.validate(); err != nil {
		t.Fatal(err)
	}
	if p.Hub != "hub-a" || p.Node != "node-a" || p.Command != CmdPreview || p.Container != "app" ||
		p.Action != "pull" || p.Term != 4 || p.V != ProtocolVersion {
		t.Fatalf("payload %+v", p)
	}
	f.Envelope.Sig = f.Envelope.Sig[:len(f.Envelope.Sig)-4] + "AAA="
	if _, err := Open(f.Envelope, map[string]ed25519.PublicKey{"hub-a": pub}); err == nil {
		t.Fatal("a changed signature was accepted")
	}
}
