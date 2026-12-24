package main

import (
	"fmt"
	"os"
	"syscall"

	"adb-stream-gateway/client/internal/adb"
	"adb-stream-gateway/client/internal/config"
	"adb-stream-gateway/client/internal/gateway"
)

func main() {
	run(config.Native)
}

func run(binary string) {
	if data, ok := adb.Lookup(os.Args[1:], os.Getenv, config.File(), gateway.Capture); ok {
		if _, err := os.Stdout.Write(data); err != nil {
			os.Exit(1)
		}
		return
	}
	native, err := os.Stat(binary)
	if err == nil {
		if self, e := os.Stat("/proc/self/exe"); e == nil && os.SameFile(self, native) {
			fmt.Fprintln(os.Stderr, "adb-stream: native adb points to wrapper")
			os.Exit(126)
		}
		os.Args[0] = binary
		err = syscall.Exec(binary, os.Args, os.Environ())
	}
	fmt.Fprintln(os.Stderr, "adb-stream: cannot execute native adb:", err)
	if os.IsNotExist(err) {
		os.Exit(127)
	}
	os.Exit(126)
}
