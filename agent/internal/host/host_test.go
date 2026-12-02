// SPDX-License-Identifier: AGPL-3.0-or-later

package host

import (
	"os"
	"path/filepath"
	"runtime"
	"testing"
)

func write(t *testing.T, path, content string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestRead(t *testing.T) {
	root, proc := t.TempDir(), t.TempDir()
	write(t, filepath.Join(root, "etc", "hostname"), "node-a\n")
	write(t, filepath.Join(root, "etc", "os-release"), "NAME=Debian\nPRETTY_NAME=\"Debian GNU/Linux 13 (trixie)\"\n")
	write(t, filepath.Join(proc, "sys", "kernel", "osrelease"), "6.12.0\n")
	write(t, filepath.Join(proc, "uptime"), "12345.67 2345.00\n")
	got := Read(root, proc)
	want := Info{Hostname: "node-a", OS: "Debian GNU/Linux 13 (trixie)", Kernel: "6.12.0", Arch: runtime.GOARCH, Uptime: 12345.67}
	if got != want {
		t.Fatalf("got %+v, want %+v", got, want)
	}
}

func TestMissingFiles(t *testing.T) {
	got := Read(t.TempDir(), t.TempDir())
	if got.Arch != runtime.GOARCH || got.OS != "" {
		t.Fatalf("got %+v", got)
	}
}
