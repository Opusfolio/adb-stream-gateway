package config

import (
	"strings"
	"testing"
)

func TestConfig(t *testing.T) {
	const valid = `{"schema_version":1,"adb":{"binary":"/usr/bin/adb","server_socket":"server-a"},"routing":{"mode":"allowlist"},"devices":[{"serial":"a","enabled":true},{"serial":"b"}]}`
	c, err := parse([]byte(valid))
	if err != nil || !c.Allows("a", "server-a") || c.Allows("a", "server-b") || c.Allows("b", "server-a") || c.Allows("c", "server-a") {
		t.Fatal("routing", err)
	}
	for _, pair := range [][2]string{{`"b"`, `"a"`}, {`"b"`, `""`}, {`"b"`, `"a b"`}, {`/usr/bin/adb`, `/tmp/adb`}, {`allowlist`, `dynamic`}, {`:1`, `:2`}, {`}]}`, ` }]} {}`}} {
		if _, err := parse([]byte(strings.Replace(valid, pair[0], pair[1], 1))); err == nil {
			t.Errorf("accepted %v", pair)
		}
	}
	if c, err := parse([]byte(strings.Replace(valid, `"enabled"`, `"enable"`, 1))); err != nil || c.Allows("a", "server-a") {
		t.Fatal("unknown flag must not enable device")
	}
	for _, extra := range []string{`"client":{"cold_wait_ms":10001}`, `"client":{"poll_interval_ms":0}`, `"client":{"heartbeat_timeout_ms":-1}`, `"runtime":{"cache_root":"relative"}`} {
		if _, err := parse([]byte("{" + extra + "," + valid[1:])); err == nil {
			t.Error("accepted", extra)
		}
	}
}
