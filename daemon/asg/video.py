"""scrcpy v3.3.3 framed H.264 transport; one synchronous stream per worker."""

import socket
import struct
import threading
from time import monotonic

from ._scrcpy import Session

_MAX_PACKET = 32 << 20
_CONFIG = 1 << 63
_PROBE_INTERVAL = 3.0


def cleanup(cfg, device, key):
    Session(cfg, device, key).cleanup()


def _connect(session, address, deadline, stop):
    # adb accepts TCP even before app_process binds its abstract socket. Wait
    # for the server's zero dummy byte, not merely a successful connect().
    while not stop.is_set():
        session.check()
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("scrcpy startup timeout")
        try:
            sock = socket.create_connection(address, timeout=min(1.0, remaining))
        except OSError:
            stop.wait(0.1)
            continue
        try:
            # Do not reconnect on a slow dummy byte: the server accepts only once.
            sock.settimeout(0.25)
            while not stop.is_set() and monotonic() < deadline:
                session.check()
                try:
                    dummy = sock.recv(1)
                except TimeoutError:
                    continue
                if dummy == b"\x00":
                    return sock
                if dummy:
                    raise ValueError("unexpected scrcpy handshake")
                break
        except ConnectionError:
            pass
        except BaseException:
            sock.close()
            raise
        sock.close()
        stop.wait(0.1)
    return None


class _Reader(threading.Thread):
    """Only discard decoded frames. Dropping compressed P-frames breaks references."""

    def __init__(self, sock):
        super().__init__(name="scrcpy-h264", daemon=True)
        self.sock = sock
        self.cv = threading.Condition()
        self.closed = threading.Event()
        self.latest = self.error = None
        self.received = 1  # dummy

    def read_exact(self, size, *, idle=False):
        data = bytearray(size)
        view = memoryview(data)
        deadline = None if idle else monotonic() + 10
        while view:
            if self.closed.is_set():
                raise EOFError("stopping")
            if deadline is not None and monotonic() > deadline:
                raise TimeoutError("stalled scrcpy packet")
            try:
                n = self.sock.recv_into(view)
            except TimeoutError:
                continue
            if not n:
                raise EOFError("scrcpy disconnected")
            if deadline is None:
                deadline = monotonic() + 10
            self.received += n
            view = view[n:]
        return data

    def run(self):
        try:
            self.decode()
        except Exception as exc:  # noqa: BLE001 - re-raised by the consumer thread
            with self.cv:
                self.error = exc
                self.cv.notify()

    def decode(self):
        import av

        codec, width, height = struct.unpack(">4sII", self.read_exact(12))
        if codec != b"h264" or not (0 < width <= 16384 and 0 < height <= 16384):
            raise ValueError("invalid scrcpy video header")
        decoder = av.CodecContext.create("h264", "r")
        decoder.thread_count = 1
        decoder.flags |= av.codec.context.Flags.low_delay
        config = bytearray()
        while True:
            flags, size = struct.unpack(">QI", self.read_exact(12, idle=True))
            if not 0 < size <= _MAX_PACKET:
                raise ValueError("invalid scrcpy packet size")
            payload = self.read_exact(size)
            if flags & _CONFIG:
                if len(config) + size > 1 << 20:
                    raise ValueError("excessive H.264 configuration")
                config.extend(payload)
                continue
            # MediaCodec already gives complete access units. Calling parse()
            # instead would hold the last picture waiting for the next start code.
            packet = av.Packet(config + payload if config else payload)
            config.clear()
            for frame in decoder.decode(packet):
                with self.cv:
                    self.latest = frame
                    self.cv.notify()

    def consume(self, session, deadline, stop, callback):
        heartbeat = monotonic() + 1
        probe = monotonic() + _PROBE_INTERVAL
        started = False
        while not stop.is_set():
            session.check()
            with self.cv:
                self.cv.wait_for(
                    lambda: self.latest is not None or self.error is not None, 0.2
                )
                if self.error is not None:
                    raise self.error
                frame, self.latest = self.latest, None
            now = monotonic()
            if not started and now > deadline:
                raise TimeoutError("scrcpy first frame timeout")
            if frame is not None:
                started = True
                callback(frame.to_ndarray(format="bgr24"), self.received)
                heartbeat = now + 1
                probe = now + _PROBE_INTERVAL
            elif started:
                # No new pixels is valid. Check a device round trip on an idle
                # connection instead of assuming silence means disconnection.
                if now >= probe:
                    if session.run("shell", "-T", "echo asg") != "asg":
                        raise ConnectionError("scrcpy device unreachable")
                    probe = now + _PROBE_INTERVAL
                if now >= heartbeat:
                    callback(None, self.received)
                    heartbeat = now + 1


def stream(cfg, device, key, stop, on_frame):
    session = Session(cfg, device, key)
    session.cleanup()
    if stop.is_set():
        return
    try:
        address = session.start()
        deadline = monotonic() + device["startup_timeout_sec"]
        sock = _connect(session, address, deadline, stop)
        if sock is None:
            return
        with sock:
            reader = _Reader(sock)
            reader.start()
            try:
                reader.consume(session, deadline, stop, on_frame)
            finally:
                reader.closed.set()
                try:
                    # Invalidate the old cache before any potentially slow teardown.
                    on_frame(None, -1)
                finally:
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    reader.join(timeout=1)
    finally:
        session.cleanup()
