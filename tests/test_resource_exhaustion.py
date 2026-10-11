"""Descriptor-pressure recovery and targeted native allocation failures on Linux."""
from contextlib import ExitStack
import http.client
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import unittest

from tests.test_transfer_integration import TransferIntegrationServer


class ResourceExhaustion(unittest.TestCase):
    @staticmethod
    def request(sock):
        sock.sendall(b"GET /plaintext HTTP/1.1\r\nHost: localhost\r\n\r\n")
        with http.client.HTTPResponse(sock) as response:
            response.begin()
            if response.status != 200 or response.read() != b"Hello, World!\n":
                raise AssertionError("Expected intact plaintext response")

    def test_descriptor_exhaustion_preserves_clients_and_recovers(self):
        with tempfile.TemporaryDirectory() as root, ExitStack() as cleanup:
            server = TransferIntegrationServer(root, nofile=32,
                extra_limits="  time_to_complete_headers = 30\n  keep_alive_idle_timeout = 30\n")
            cleanup.callback(server.stop)
            server.start()
            baseline = server.get_open_fds()
            healthy = cleanup.enter_context(socket.create_connection(("127.0.0.1", server.port), timeout=5))
            self.request(healthy)
            with ExitStack() as pressure:
                for _ in range(40):
                    pressure.enter_context(socket.create_connection(("127.0.0.1", server.port), timeout=5))
                deadline = time.monotonic() + 3
                while server.get_open_fds() < 32 and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertEqual(server.get_open_fds(), 32, "Actually reach the descriptor limit")
                def cpu_seconds():
                    fields = Path(f"/proc/{server.proc.pid}/stat").read_text().rsplit(")", 1)[1].split()
                    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
                before = cpu_seconds()
                time.sleep(1.5)
                self.assertLess(cpu_seconds() - before, .35, "EMFILE must not spin on accept")
                self.assertIsNone(server.proc.poll())
                self.request(healthy)
            deadline = time.monotonic() + 5
            while server.get_open_fds() > baseline + 1 and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertLessEqual(server.get_open_fds(), baseline + 1)
            with socket.create_connection(("127.0.0.1", server.port), timeout=5) as resumed:
                self.request(resumed)

    @classmethod
    def setUpClass(cls):
        cls.scratch = tempfile.TemporaryDirectory(prefix="edvin-faults-")
        cls.addClassCleanup(cls.scratch.cleanup)
        cls.directory = Path(cls.scratch.name)
        source = cls.directory / "fail_alloc.c"
        # __libc_* avoids recursive dlsym allocation inside malloc/calloc hooks.
        # Only exact sizes named by these tests fail, while the marker exists.
        source.write_text(r'''
#include <errno.h>
#include <stdlib.h>
#include <unistd.h>
extern void *__libc_malloc(size_t);
extern void *__libc_calloc(size_t, size_t);
static int fail(const char *kind, size_t bytes) {
    const char *size = getenv(kind);
    const char *marker = getenv("EDVIN_FAILURE_MARKER");
    return size && marker && bytes == strtoul(size, 0, 10) && access(marker, F_OK) == 0;
}
void *malloc(size_t bytes) {
    if (fail("EDVIN_FAIL_MALLOC", bytes)) { errno = ENOMEM; return 0; }
    return __libc_malloc(bytes);
}
void *calloc(size_t count, size_t bytes) {
    if (count && bytes <= (size_t)-1 / count && fail("EDVIN_FAIL_CALLOC", count * bytes)) {
        errno = ENOMEM; return 0;
    }
    return __libc_calloc(count, bytes);
}
''')
        compiler = shutil.which("cc")
        if compiler is None:
            raise RuntimeError("cc is required for native allocation-failure tests")
        cls.library = cls.directory / "fail_alloc.so"
        subprocess.run([compiler, "-shared", "-fPIC", "-O2", str(source), "-o", str(cls.library)], check=True)

    def environment(self, marker, **faults):
        return {**os.environ, "LD_PRELOAD": str(self.library),
                "EDVIN_FAILURE_MARKER": str(marker), **faults}

    def test_connection_arena_failure_rejects_and_recovers(self):
        self.assert_connection_failure_recovers(EDVIN_FAIL_CALLOC="131104")

    def test_socket_option_allocation_failure_rejects_and_recovers(self):
        self.assert_connection_failure_recovers(EDVIN_FAIL_MALLOC="4")

    def assert_connection_failure_recovers(self, **faults):
        with tempfile.TemporaryDirectory() as root, ExitStack() as cleanup:
            marker = Path(root) / "fail"
            marker.touch()
            server = TransferIntegrationServer(root, env=self.environment(marker, **faults))
            cleanup.callback(server.stop)
            server.start()
            with socket.create_connection(("127.0.0.1", server.port), timeout=5) as rejected:
                try:
                    rejected.sendall(b"GET /plaintext HTTP/1.1\r\nHost: localhost\r\n\r\n")
                    self.assertEqual(rejected.recv(1), b"")
                except ConnectionResetError:
                    pass
            self.assertIsNone(server.proc.poll(), "Failed connection allocation must not crash worker")
            marker.unlink()
            with socket.create_connection(("127.0.0.1", server.port), timeout=5) as resumed:
                self.request(resumed)

    def test_poll_storage_failure_exits_cleanly(self):
        with tempfile.TemporaryDirectory() as root:
            marker = Path(root) / "fail"
            marker.touch()
            server = TransferIntegrationServer(root, env=self.environment(marker, EDVIN_FAIL_MALLOC="8"))
            try:
                with self.assertRaisesRegex(RuntimeError, r"exit=1.*Failed to allocate server poll storage"):
                    server.start()
            finally:
                server.stop()


if __name__ == "__main__":
    unittest.main()
