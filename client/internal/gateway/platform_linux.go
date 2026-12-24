package gateway

import (
	"syscall"
	"unsafe"

	"adb-stream-gateway/client/internal/config"
)

const readFlags = syscall.O_NONBLOCK | syscall.O_NOFOLLOW

func monotonic() int64 {
	var ts syscall.Timespec
	const clockMonotonic = 1
	if _, _, errno := syscall.Syscall(syscall.SYS_CLOCK_GETTIME, clockMonotonic, uintptr(unsafe.Pointer(&ts)), 0); errno != 0 {
		return 0
	}
	return ts.Nano()
}

// A blocking Unix datagram write can hang indefinitely on a full daemon queue.
func Send(path string, data []byte) error {
	fd, err := syscall.Socket(syscall.AF_UNIX, syscall.SOCK_DGRAM|syscall.SOCK_NONBLOCK|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return err
	}
	defer syscall.Close(fd)
	return syscall.Sendto(fd, data, syscall.MSG_DONTWAIT, &syscall.SockaddrUnix{Name: path})
}

func Capture(c config.Config, key string) ([]byte, bool) { return capture(c, key, Send, monotonic) }
