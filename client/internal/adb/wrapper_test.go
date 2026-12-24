package adb

import (
	"os"
	"path/filepath"
	"reflect"
	"testing"

	"adb-stream-gateway/client/internal/config"
)

func TestScreenshot(t *testing.T) {
	env := map[string]string{"ANDROID_SERIAL": "B", "ADB_SERVER_SOCKET": "localfilesystem:test"}
	get := func(k string) string { return env[k] }
	for _, tc := range []struct {
		args []string
		want string
	}{
		{[]string{"-s", "A", "exec-out", "screencap", "-p"}, "A"},
		{[]string{"exec-out", "screencap", "-p"}, "B"},
		{nil, ""}, {[]string{"devices", "-l"}, ""},
		{[]string{"shell", "screencap", "-p"}, ""},
		{[]string{"exec-out", "screencap", "-p", "-d", "0"}, ""},
		{[]string{"-s", "", "exec-out", "screencap", "-p"}, ""},
		{[]string{"-H", "remote", "exec-out", "screencap", "-p"}, ""},
		{[]string{"-t", "1", "exec-out", "screencap", "-p"}, ""},
		{[]string{"-s", "A", "shell", "am", "start"}, ""},
		{[]string{"forward", "tcp:0", "localabstract:minitouch"}, ""},
		{[]string{"exec-out", "screencap -p"}, ""},
	} {
		orig := append([]string(nil), tc.args...)
		target, ok := Screenshot(tc.args, get)
		if ok != (tc.want != "") || target.Serial != tc.want || (ok && target.Server != env["ADB_SERVER_SOCKET"]) || !reflect.DeepEqual(orig, tc.args) {
			t.Errorf("%q -> %+v %v", tc.args, target, ok)
		}
	}
	args := []string{"exec-out", "screencap", "-p"}
	delete(env, "ANDROID_SERIAL")
	if _, ok := Screenshot(args, get); ok {
		t.Fatal("ambiguous target")
	}
	env["ANDROID_SERIAL"] = "A"
	env["ANDROID_ADB_SERVER_PORT"] = "1234"
	if _, ok := Screenshot(args, get); ok {
		t.Fatal("ambiguous server")
	}
}

func TestFallback(t *testing.T) {
	cfg := filepath.Join("..", "..", "..", "config", "gateway.example.json")
	bad := filepath.Join(t.TempDir(), "bad.json")
	if err := os.WriteFile(bad, []byte("{"), 0600); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		serial, path string
		call, hit    bool
	}{
		{"<CLOUD_SERIAL>", cfg, true, true}, {"<LOCAL_SERIAL>", cfg, false, false}, {"other", cfg, false, false}, {"<CLOUD_SERIAL>", bad, false, false}, {"<CLOUD_SERIAL>", bad + ".missing", false, false}, {"<CLOUD_SERIAL>", cfg, true, false},
	} {
		called := false
		src := func(_ config.Config, key string) ([]byte, bool) { called = true; return []byte("fixture"), tc.hit }
		data, ok := Lookup([]string{"-s", tc.serial, "exec-out", "screencap", "-p"}, func(string) string { return "" }, tc.path, src)
		if called != tc.call || ok != tc.hit || (ok && string(data) != "fixture") || (!ok && data != nil) {
			t.Errorf("unexpected lookup: %+v", tc)
		}
	}
}
