package gateway

import (
	"bytes"
	"encoding/json"
	"fmt"
	"image/png"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"time"
)

type metadata struct {
	Session   string `json:"session_id"`
	Frame     *int64 `json:"frame_id"`
	Published int64  `json:"published_monotonic_ns"`
	Native    *bool  `json:"lossless_required"`
}
type heartbeat struct {
	Session   string `json:"session_id"`
	Timestamp int64  `json:"monotonic_ns"`
}

var sessionID = regexp.MustCompile(`^[0-9a-fA-F]{1,128}$`)

// Published files are immutable. Bound allocations before reading or decoding.
func readFile(path string, limit int64) ([]byte, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|readFlags, 0)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || info.Size() <= 0 || info.Size() > limit {
		return nil, os.ErrInvalid
	}
	b := make([]byte, info.Size())
	_, err = io.ReadFull(f, b)
	return b, err
}

func validPNG(data []byte) bool {
	cfg, err := png.DecodeConfig(bytes.NewReader(data))
	if err != nil || cfg.Width > 16384 || cfg.Height > 16384 || cfg.Width*cfg.Height > 1<<24 {
		return false
	}
	r := bytes.NewReader(data)
	_, err = png.Decode(r)
	return err == nil && r.Len() == 0
}

func healthy(dir string, m metadata, now func() int64, timeout time.Duration) bool {
	b, err := readFile(filepath.Join(dir, "alive"), 64<<10)
	var h heartbeat
	if err != nil || json.Unmarshal(b, &h) != nil || h.Session != m.Session {
		return false
	}
	n := now()
	// A static frame may be old. Only the session heartbeat must be recent.
	return h.Timestamp > 0 && h.Timestamp <= n && n-h.Timestamp <= int64(timeout) && m.Published <= n
}

func readFrame(dir string, now func() int64, timeout time.Duration) ([]byte, string) {
	b, err := readFile(filepath.Join(dir, "meta.json"), 64<<10)
	if os.IsNotExist(err) {
		return nil, "cold_timeout"
	}
	var m metadata
	if err != nil || json.Unmarshal(b, &m) != nil || !sessionID.MatchString(m.Session) || m.Frame == nil || *m.Frame < 0 || m.Published <= 0 || m.Native == nil {
		return nil, "invalid_frame"
	}
	if *m.Native {
		return nil, "native_policy"
	}
	if !healthy(dir, m, now, timeout) {
		return nil, "cold_timeout"
	}
	name := fmt.Sprintf("frame-%s-%d.png", m.Session, *m.Frame)
	data, err := readFile(filepath.Join(dir, name), 64<<20)
	if os.IsNotExist(err) {
		return nil, "cold_timeout"
	} // raced with frame retirement
	if err != nil || !validPNG(data) {
		return nil, "invalid_frame"
	}
	// A restart or disconnect during PNG decoding invalidates even a valid file.
	if !healthy(dir, m, now, timeout) {
		return nil, "cold_timeout"
	}
	return data, "hit"
}
