//go:build !linux

package gateway

// Offline tests inject the clock and datagram sender on non-Linux hosts.
const readFlags = 0
