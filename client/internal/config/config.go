package config

import (
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"unicode"
	"unicode/utf8"
)

const Path = "/etc/adb-stream-gateway/config.json"
const Native = "/usr/bin/adb"

func File() string {
	if p := os.Getenv("ASG_CONFIG"); p != "" {
		return p
	}
	return Path
}

type Runtime struct {
	Root  string `json:"runtime_root"`
	Cache string `json:"cache_root"`
}
type Client struct {
	Wait      int `json:"cold_wait_ms"`
	Poll      int `json:"poll_interval_ms"`
	Heartbeat int `json:"heartbeat_timeout_ms"`
}

type Device struct {
	Serial  string `json:"serial"`
	Enabled bool   `json:"enabled"`
}
type Config struct {
	Version int `json:"schema_version"`
	ADB     struct {
		Binary string `json:"binary"`
		Server string `json:"server_socket"`
	} `json:"adb"`
	Routing struct {
		Mode     string `json:"mode"`
		Unlisted bool   `json:"allow_unlisted_devices"`
	} `json:"routing"`
	Runtime Runtime  `json:"runtime"`
	Client  Client   `json:"client"`
	Devices []Device `json:"devices"`
}

func Load(path string) (Config, error) {
	if info, err := os.Stat(path); err != nil {
		return Config{}, err
	} else if !info.Mode().IsRegular() {
		return Config{}, errors.New("expected regular configuration file")
	}
	f, err := os.Open(path)
	if err != nil {
		return Config{}, err
	}
	defer f.Close()
	const limit = 1 << 20
	b, err := io.ReadAll(io.LimitReader(f, limit+1))
	if err != nil {
		return Config{}, err
	}
	if len(b) > limit {
		return Config{}, errors.New("oversized configuration")
	}
	return parse(b)
}

func parse(b []byte) (Config, error) {
	c := Config{Runtime: Runtime{Root: "/run/adb-stream-gateway", Cache: "/dev/shm/adb-stream-gateway"}, Client: Client{Wait: 250, Poll: 10, Heartbeat: 3000}}
	if err := json.Unmarshal(b, &c); err != nil {
		return Config{}, err
	}
	if c.Version != 1 || c.Routing.Mode != "allowlist" || c.Routing.Unlisted || c.ADB.Binary != Native || c.ADB.Server == "" {
		return Config{}, errors.New("unsupported gateway configuration")
	}
	for _, p := range []string{c.Runtime.Root, c.Runtime.Cache} {
		if !(strings.HasPrefix(p, "/") || filepath.IsAbs(p)) || strings.ContainsRune(p, 0) {
			return Config{}, errors.New("expected absolute runtime paths")
		}
	}
	if c.Client.Wait < 0 || c.Client.Wait > 10000 || c.Client.Poll < 1 || c.Client.Poll > 10000 || c.Client.Heartbeat < 1 || c.Client.Heartbeat > 60000 {
		return Config{}, errors.New("invalid client timings")
	}
	seen := map[string]bool{}
	for _, dev := range c.Devices {
		s := dev.Serial
		if s == "" || strings.HasPrefix(s, "-") || utf8.RuneCountInString(s) > 512 || strings.IndexFunc(s, unicode.IsSpace) >= 0 || strings.IndexFunc(s, unicode.IsControl) >= 0 || seen[s] {
			return Config{}, errors.New("invalid or duplicate device serial")
		}
		seen[s] = true
	}
	return c, nil
}

func (c Config) Allows(serial, server string) bool {
	if c.ADB.Server != "inherit" && c.ADB.Server != server {
		return false
	}
	for _, dev := range c.Devices {
		if dev.Serial == serial {
			return dev.Enabled
		}
	}
	return false
}
