package gateway

import (
	"bytes"
	"encoding/json"
	"image"
	"image/png"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"adb-stream-gateway/client/internal/config"
)

const index = `{"session_id":"abc123","frame_id":7,"published_monotonic_ns":1,"lossless_required":false}`
const alive = `{"session_id":"abc123","monotonic_ns":9999000000}`
const file = "frame-abc123-7.png"

func clock() int64 { return 10000000000 }

func put(t *testing.T, dir, name string, b []byte) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(dir, name), b, 0600); err != nil {
		t.Fatal(err)
	}
}
func fixture(t *testing.T) (config.Config, string, []byte) {
	root := t.TempDir()
	dir := filepath.Join(root, "key")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	var buf bytes.Buffer
	if err := png.Encode(&buf, image.NewRGBA(image.Rect(0, 0, 4, 3))); err != nil {
		t.Fatal(err)
	}
	put(t, dir, "meta.json", []byte(index))
	put(t, dir, "alive", []byte(alive))
	put(t, dir, file, buf.Bytes())
	return config.Config{Runtime: config.Runtime{Root: root, Cache: root}, Client: config.Client{Heartbeat: 100, Wait: 0, Poll: 1}}, dir, buf.Bytes()
}

func TestFrame(t *testing.T) {
	for _, tc := range []struct{ name, path, data, reason string }{
		{"static", "", "", "hit"},
		{"session", "alive", strings.Replace(alive, "abc123", "dead", 1), "cold_timeout"},
		{"stale", "alive", strings.Replace(alive, "9999000000", "1", 1), "cold_timeout"},
		{"future", "alive", strings.Replace(alive, "9999000000", "10000000001", 1), "cold_timeout"},
		{"policy", "meta.json", strings.Replace(index, "false", "true", 1), "native_policy"},
		{"absent policy", "meta.json", strings.Replace(index, "false", "null", 1), "invalid_frame"},
		{"bad path", "meta.json", strings.Replace(index, "abc123", "../dead", 1), "invalid_frame"},
		{"missing frame", "meta.json", strings.Replace(index, ":7", ":8", 1), "cold_timeout"},
		{"bad png", file, "not a PNG", "invalid_frame"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			c, dir, want := fixture(t)
			if tc.path != "" {
				put(t, dir, tc.path, []byte(tc.data))
			}
			var events []message
			send := func(path string, b []byte) error {
				var m message
				if path != filepath.Join(c.Runtime.Root, "control.sock") || json.Unmarshal(b, &m) != nil || m.Device != "key" || m.Version != 1 || m.Elapsed < 0 {
					t.Fatalf("bad message %s %s", path, b)
				}
				events = append(events, m)
				if m.Op == "metric" {
					return os.ErrPermission
				}
				return nil
			}
			data, ok := capture(c, "key", send, clock)
			if ok != (tc.reason == "hit") || ok && !bytes.Equal(data, want) || !ok && data != nil || len(events) != 2 || events[0].Op != "wake" || events[1].Op != "metric" || events[1].Reason != tc.reason {
				t.Fatal(ok, events)
			}
		})
	}
}

func TestCorruptPNG(t *testing.T) {
	_, _, data := fixture(t)
	if validPNG(data[:len(data)-1]) || validPNG(append(data, 0)) {
		t.Fatal("accepted partial or trailing bytes")
	}
	data[len(data)-5] ^= 1
	if validPNG(data) {
		t.Fatal("accepted invalid CRC")
	}
}

func TestInvalidSnapshot(t *testing.T) {
	root := t.TempDir()
	for _, snapshot := range []string{`{`, `null`, `{"devices":{},"metrics":null}`, `{"metrics":{}}`} {
		put(t, root, "status.json", []byte(snapshot))
		if _, err := Status(root, true); err == nil {
			t.Errorf("accepted %s", snapshot)
		}
	}
}

func TestDisconnectAndTimeout(t *testing.T) {
	c, dir, _ := fixture(t)
	send := func(string, []byte) error { return os.ErrPermission }
	if b, ok := capture(c, "key", send, clock); ok || b != nil {
		t.Fatal("wake failure served cached image")
	}
	n := 0
	now := func() int64 {
		n++
		if n == 1 {
			put(t, dir, "alive", []byte("{}"))
		}
		return clock()
	}
	if _, reason := readFrame(dir, now, time.Second); reason == "hit" {
		t.Fatal("disconnected during read")
	}
	c.Client.Wait = 30
	start := time.Now()
	if b, ok := capture(c, "key", func(string, []byte) error { return nil }, clock); ok || b != nil {
		t.Fatal("missing heartbeat")
	}
	if elapsed := time.Since(start); elapsed < 20*time.Millisecond || elapsed > time.Second {
		t.Fatal("bad wait", elapsed)
	}
}
