package main

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func TestNativeExec(t *testing.T) {
	if os.Getenv("ASG_TEST_CHILD") == "1" {
		os.Args = os.Args[3:]
		run(os.Args[0])
		return
	}
	fake := filepath.Join(t.TempDir(), "fake adb")
	if err := os.WriteFile(fake, []byte(`#!/bin/sh
printf '%s\000' "$@"
cat
printf '%s' "$ADB_SERVER_SOCKET" >&2
exit 37
`), 0700); err != nil {
		t.Fatal(err)
	}
	for _, args := range [][]string{{"devices", "-l"}, {"-s", "A", "exec-out", "screencap", "-p"}, {"shell", "a b", "", "*", "$HOME", ";"}, {"forward", "tcp:0", "localabstract:minitouch"}} {
		cmd := exec.Command(os.Args[0], append([]string{"-test.run=^TestNativeExec$", "--", fake}, args...)...)
		cmd.Env = append(os.Environ(), "ASG_TEST_CHILD=1", "ASG_CONFIG="+fake+".missing", "ADB_SERVER_SOCKET=localfilesystem:test")
		input := []byte{0, 255, 10, 13}
		cmd.Stdin = bytes.NewReader(input)
		var out, stderr bytes.Buffer
		cmd.Stdout = &out
		cmd.Stderr = &stderr
		var want bytes.Buffer
		for _, a := range args {
			want.WriteString(a)
			want.WriteByte(0)
		}
		want.Write(input)
		err := cmd.Run()
		if err == nil || cmd.ProcessState == nil || cmd.ProcessState.ExitCode() != 37 || !bytes.Equal(out.Bytes(), want.Bytes()) || stderr.String() != "localfilesystem:test" {
			t.Fatalf("native mismatch: %v %q %q", err, out.Bytes(), stderr.String())
		}
	}
}
