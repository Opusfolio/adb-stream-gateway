package main

import (
	"fmt"
	"os"

	"adb-stream-gateway/client/internal/config"
	"adb-stream-gateway/client/internal/gateway"
)

func main() {
	if err := run(os.Args[1:], config.File(), os.Getenv, os.Stdout, gateway.Send); err != nil {
		fmt.Fprintln(os.Stderr, "asgctl:", err)
		os.Exit(1)
	}
}
