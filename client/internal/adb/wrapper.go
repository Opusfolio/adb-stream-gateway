package adb

import (
	"crypto/sha256"
	"encoding/hex"
	"strings"

	"adb-stream-gateway/client/internal/config"
)

type Target struct{ Serial, Server string }

func (t Target) Key() string {
	digest := sha256.Sum256([]byte(t.Server + "\x00" + t.Serial))
	return hex.EncodeToString(digest[:])
}

// Only recognize unambiguous requests. Never rewrite argv for native adb.
func Screenshot(args []string, getenv func(string) string) (Target, bool) {
	var serial string
	switch {
	case len(args) == 5 && args[0] == "-s":
		serial = args[1]
		args = args[2:]
	case len(args) == 3:
		serial = getenv("ANDROID_SERIAL")
	default:
		return Target{}, false
	}
	if args[0] != "exec-out" || args[1] != "screencap" || args[2] != "-p" || serial == "" || strings.ContainsAny(serial, "\x00\r\n\t ") || strings.HasPrefix(serial, "-") {
		return Target{}, false
	}
	// Legacy host/port overrides require native resolution.
	if getenv("ANDROID_ADB_SERVER_ADDRESS") != "" || getenv("ANDROID_ADB_SERVER_PORT") != "" {
		return Target{}, false
	}
	return Target{serial, getenv("ADB_SERVER_SOCKET")}, true
}

// A hit must supply the complete PNG before the caller writes any bytes.
type Source func(config.Config, string) ([]byte, bool)

func Lookup(args []string, getenv func(string) string, path string, source Source) ([]byte, bool) {
	t, ok := Screenshot(args, getenv)
	if !ok || source == nil {
		return nil, false
	}
	c, err := config.Load(path)
	if err != nil || !c.Allows(t.Serial, t.Server) {
		return nil, false
	}
	data, ok := source(c, t.Key())
	if !ok || len(data) == 0 {
		return nil, false
	}
	return data, true
}
