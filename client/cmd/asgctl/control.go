package main

import (
	"errors"
	"fmt"
	"io"

	"adb-stream-gateway/client/internal/adb"
	"adb-stream-gateway/client/internal/config"
	"adb-stream-gateway/client/internal/gateway"
)

var usage = errors.New("usage: asgctl status|metrics|doctor OR asgctl wake|sleep|restart (-s SERIAL | --all)")

func run(args []string, path string, getenv func(string) string, out io.Writer, send gateway.Sender) error {
	if len(args) == 0 {
		return usage
	}
	op := args[0]
	if len(args) == 1 && op == "doctor" {
		_, err := fmt.Fprintln(out, "Run scripts/doctor.sh from the deployment package for diagnostics.")
		return err
	}
	c, err := config.Load(path)
	if err != nil {
		return err
	}
	if len(args) == 1 && (op == "status" || op == "metrics") {
		data, err := gateway.Status(c.Runtime.Root, op == "metrics")
		if err != nil {
			return err
		}
		_, err = fmt.Fprintln(out, string(data))
		return err
	}
	all := len(args) == 2 && args[1] == "--all"
	if (op != "wake" && op != "sleep" && op != "restart") || (!all && (len(args) != 3 || args[1] != "-s")) {
		return usage
	}
	if getenv("ANDROID_ADB_SERVER_PORT") != "" || getenv("ANDROID_ADB_SERVER_ADDRESS") != "" {
		return errors.New("unsupported ADB endpoint override")
	}
	server := getenv("ADB_SERVER_SOCKET")
	if c.ADB.Server != "inherit" && server != c.ADB.Server {
		return errors.New("ADB_SERVER_SOCKET mismatch")
	}
	var failures []error
	matched := false
	for _, d := range c.Devices {
		if !d.Enabled || (!all && d.Serial != args[2]) {
			continue
		}
		matched = true
		key := adb.Target{Serial: d.Serial, Server: server}.Key()
		if err := gateway.Notify(send, c.Runtime.Root, op, key, "cli", 0); err != nil {
			failures = append(failures, fmt.Errorf("device %.8s: %w", key, err))
		}
	}
	if !matched {
		return errors.New("no enabled device matched")
	}
	return errors.Join(failures...)
}
