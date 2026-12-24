package gateway

import (
	"encoding/json"
	"errors"
	"path/filepath"
)

// Read one atomically published snapshot; status queries never wake devices.
func Status(root string, metricsOnly bool) ([]byte, error) {
	data, err := readFile(filepath.Join(root, "status.json"), 4<<20)
	if err != nil {
		return nil, err
	}
	var s struct {
		Devices json.RawMessage `json:"devices"`
		Metrics json.RawMessage `json:"metrics"`
	}
	if err = json.Unmarshal(data, &s); err != nil || len(s.Metrics) == 0 || s.Metrics[0] != '{' || len(s.Devices) == 0 || s.Devices[0] != '{' {
		return nil, errors.New("invalid status snapshot")
	}
	if metricsOnly {
		return s.Metrics, nil
	}
	return data, nil
}
