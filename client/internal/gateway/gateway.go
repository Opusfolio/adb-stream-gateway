package gateway

import (
	"encoding/json"
	"path/filepath"
	"time"

	"adb-stream-gateway/client/internal/config"
)

type Sender func(string, []byte) error

type message struct {
	Version int     `json:"v"`
	Op      string  `json:"op"`
	Device  string  `json:"device"`
	Reason  string  `json:"reason"`
	Elapsed float64 `json:"elapsed_ms"`
}

func Notify(send Sender, root, op, key, reason string, elapsed time.Duration) error {
	socket := "control.sock"
	if op == "sleep" || op == "restart" {
		socket = "admin.sock"
	}
	b, err := json.Marshal(message{1, op, key, reason, float64(elapsed) / float64(time.Millisecond)})
	if err != nil {
		return err
	}
	return send(filepath.Join(root, socket), b)
}

func capture(c config.Config, key string, send Sender, now func() int64) ([]byte, bool) {
	start := time.Now()
	if Notify(send, c.Runtime.Root, "wake", key, "screenshot", 0) != nil {
		return nil, false
	}
	dir := filepath.Join(c.Runtime.Cache, key)
	timeout := time.Duration(c.Client.Heartbeat) * time.Millisecond
	deadline := start.Add(time.Duration(c.Client.Wait) * time.Millisecond)
	poll := time.Duration(c.Client.Poll) * time.Millisecond
	data, reason := readFrame(dir, now, timeout)
	for reason == "cold_timeout" && time.Now().Before(deadline) {
		time.Sleep(min(poll, time.Until(deadline)))
		data, reason = readFrame(dir, now, timeout)
	}
	// Telemetry is best effort; never discard a good frame on metric loss.
	_ = Notify(send, c.Runtime.Root, "metric", key, reason, time.Since(start))
	return data, reason == "hit"
}
