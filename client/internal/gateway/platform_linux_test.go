package gateway

import (
	"fmt"
	"net"
	"path/filepath"
	"testing"
	"time"
)

func TestLinuxCapture(t *testing.T) {
	c, dir, _ := fixture(t)
	if _, ok := Capture(c, "key"); ok {
		t.Fatal("no daemon")
	}
	path := filepath.Join(c.Runtime.Root, "control.sock")
	conn, err := net.ListenUnixgram("unixgram", &net.UnixAddr{Name: path, Net: "unixgram"})
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	put(t, dir, "alive", []byte(fmt.Sprintf(`{"session_id":"abc123","monotonic_ns":%d}`, monotonic())))
	if _, ok := Capture(c, "key"); !ok {
		t.Fatal("miss")
	}
	conn.SetReadDeadline(time.Now().Add(time.Second))
	for i := 0; i < 2; i++ {
		if _, _, err := conn.ReadFromUnix(make([]byte, 1024)); err != nil {
			t.Fatal(err)
		}
	}
}
