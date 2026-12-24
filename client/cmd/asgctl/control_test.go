package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"testing"
)

func TestControl(t *testing.T) {
	root := t.TempDir()
	path := filepath.Join(root, "config.json")
	cfg := fmt.Sprintf(`{"schema_version":1,"adb":{"binary":"/usr/bin/adb","server_socket":"inherit"},"routing":{"mode":"allowlist"},"runtime":{"runtime_root":%q},"devices":[{"serial":"A","enabled":true},{"serial":"B","enabled":false}]}`, root)
	if err := os.WriteFile(path, []byte(cfg), 0600); err != nil {
		t.Fatal(err)
	}
	status := `{"devices":{},"metrics":{"requests":3}}`
	if err := os.WriteFile(filepath.Join(root, "status.json"), []byte(status), 0600); err != nil {
		t.Fatal(err)
	}
	env := func(k string) string {
		if k == "ADB_SERVER_SOCKET" {
			return "tcp:host:5037"
		}
		return ""
	}
	for _, tc := range []struct {
		args           []string
		socket, output string
		fail           bool
	}{
		{[]string{"wake", "-s", "A"}, "control.sock", "", false},
		{[]string{"restart", "--all"}, "admin.sock", "", false},
		{[]string{"sleep", "-s", "A"}, "admin.sock", "", false},
		{[]string{"wake", "-s", "B"}, "", "", true},
		{[]string{"sleep"}, "", "", true},
		{[]string{"status"}, "", status + "\n", false},
		{[]string{"metrics"}, "", "{\"requests\":3}\n", false},
	} {
		count := 0
		send := func(sock string, b []byte) error {
			count++
			var m struct{ Op, Device string }
			if sock != filepath.Join(root, tc.socket) || json.Unmarshal(b, &m) != nil || m.Op != tc.args[0] || m.Device != "bb74e19654870a82070dc0308edd4bbfc036c31b08c7365223460a51d2234ff5" {
				t.Fatal(sock, string(b))
			}
			return nil
		}
		var out bytes.Buffer
		err := run(tc.args, path, env, &out, send)
		if (err != nil) != tc.fail || out.String() != tc.output || (count == 1) != (tc.socket != "") || count > 1 {
			t.Fatal(tc, err, out.String(), count)
		}
	}
}
