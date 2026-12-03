// SPDX-License-Identifier: AGPL-3.0-or-later

package executor

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"os"
	"path/filepath"
	"time"
)

// Serve accepts commands from the local agent on a Unix socket: one JSON
// envelope per connection, answered with one JSON result. The socket is a
// file, not a network port: only root and the group named in the config
// (the agent's) can open it. The agent only carries envelopes; the
// executor checks every signature itself.
func Serve(ctx context.Context, path string, gid int, ex *Executor, log *slog.Logger) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
		return err
	}
	if gid > 0 {
		_ = os.Chown(filepath.Dir(path), 0, gid)
	}
	_ = os.Remove(path) // a socket left by an earlier run
	ln, err := net.Listen("unix", path)
	if err != nil {
		return err
	}
	defer ln.Close()
	if err := os.Chmod(path, 0o660); err != nil {
		return err
	}
	if gid > 0 {
		if err := os.Chown(path, 0, gid); err != nil {
			return fmt.Errorf("can't give the socket to group %d: %w", gid, err)
		}
	}
	go func() {
		<-ctx.Done()
		ln.Close()
	}()
	log.Info("waiting for commands", "socket", path)
	for {
		conn, err := ln.Accept()
		if err != nil {
			if ctx.Err() != nil {
				return nil
			}
			if errors.Is(err, net.ErrClosed) {
				return err
			}
			log.Warn("accept failed", "error", err)
			time.Sleep(time.Second)
			continue
		}
		go handleConn(ctx, conn, ex, log)
	}
}

func handleConn(ctx context.Context, conn net.Conn, ex *Executor, log *slog.Logger) {
	defer conn.Close()
	_ = conn.SetReadDeadline(time.Now().Add(10 * time.Second))
	line, err := bufio.NewReader(io.LimitReader(conn, 64*1024)).ReadBytes('\n')
	if err != nil && !errors.Is(err, io.EOF) {
		return
	}
	var env Envelope
	var res Result
	if err := json.Unmarshal(line, &env); err != nil {
		res = Result{Status: "refused", Error: "request is not a JSON envelope"}
	} else {
		res = ex.Handle(ctx, env)
	}
	log.Info("command", "id", res.ID, "command", res.Command, "status", res.Status, "error", res.Error)
	_ = conn.SetWriteDeadline(time.Now().Add(10 * time.Second))
	b, _ := json.Marshal(res)
	_, _ = conn.Write(append(b, '\n'))
}

// Send delivers one envelope to the executor's socket and waits for the
// result. The agent uses it.
func Send(ctx context.Context, path string, env json.RawMessage) (json.RawMessage, error) {
	var d net.Dialer
	conn, err := d.DialContext(ctx, "unix", path)
	if err != nil {
		return nil, err
	}
	defer conn.Close()
	if dl, ok := ctx.Deadline(); ok {
		_ = conn.SetDeadline(dl)
	}
	if _, err := conn.Write(append(append([]byte{}, env...), '\n')); err != nil {
		return nil, err
	}
	line, err := bufio.NewReader(io.LimitReader(conn, 1<<20)).ReadBytes('\n')
	if err != nil && len(line) == 0 {
		return nil, err
	}
	if !json.Valid(line) {
		return nil, errors.New("executor sent an invalid answer")
	}
	return json.RawMessage(line), nil
}
