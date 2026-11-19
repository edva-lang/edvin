"""Descriptor-pressure recovery and targeted native allocation failures on Linux."""
from contextlib import ExitStack
import http.client
import os
from pathlib import Path
import shutil
import signal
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
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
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
/* Counters start from the environment on first use, then count down per call. */
static long take(const char *name, long *counter) {
    if (*counter < 0) {
        const char *value = getenv(name);
        *counter = value ? strtol(value, 0, 10) : 0;
    }
    if (*counter > 0) { (*counter)--; return 1; }
    return 0;
}
/* Process faults are armed with a marker and recorded so tests prove the
   intended failing call happened, rather than merely observing a healthy server. */
static int armed(void) {
    const char *marker = getenv("EDVIN_FAILURE_MARKER");
    return marker && access(marker, F_OK) == 0;
}
static void record(char kind) {
    const char *path = getenv("EDVIN_FAULT_LOG");
    if (path) {
        int fd = open(path, O_WRONLY | O_CREAT | O_APPEND, 0600);
        if (fd >= 0) { write(fd, &kind, 1); close(fd); }
    }
}
static void record_child(pid_t pid) {
    const char *path = getenv("EDVIN_CHILD_LOG");
    if (path && pid > 0) {
        char text[64];
        int length = snprintf(text, sizeof(text), "%ld\n", (long)pid);
        int fd = open(path, O_WRONLY | O_CREAT | O_APPEND, 0600);
        if (fd >= 0) { write(fd, text, length); close(fd); }
    }
}
static long fork_failures = -1, socketpair_failures = -1, waitpid_failures = -1;
static long fork_skips = -1, socketpair_skips = -1;
pid_t fork(void) {
    static pid_t (*real)(void);
    if (!real) real = (pid_t (*)(void))dlsym(RTLD_NEXT, "fork");
    if (armed() && !take("EDVIN_SKIP_FORK", &fork_skips) && take("EDVIN_FAIL_FORK", &fork_failures)) {
        record('f'); errno = EAGAIN; return -1;
    }
    pid_t pid = real();
    record_child(pid);
    return pid;
}
int socketpair(int domain, int type, int protocol, int pair[2]) {
    static int (*real)(int, int, int, int *);
    if (!real) real = (int (*)(int, int, int, int *))dlsym(RTLD_NEXT, "socketpair");
    if (armed() && !take("EDVIN_SKIP_SOCKETPAIR", &socketpair_skips) && take("EDVIN_FAIL_SOCKETPAIR", &socketpair_failures)) {
        record('s'); errno = EMFILE; return -1;
    }
    return real(domain, type, protocol, pair);
}
pid_t waitpid(pid_t pid, int *status, int options) {
    static pid_t (*real)(pid_t, int *, int);
    if (!real) real = (pid_t (*)(pid_t, int *, int))dlsym(RTLD_NEXT, "waitpid");
    if (armed() && take("EDVIN_FAIL_WAITPID", &waitpid_failures)) {
        record('w'); errno = EINTR; return -1;
    }
    return real(pid, status, options);
}
static long enter_failures = -1;
static long nodelay_failures = -1;
/* Fails the first EDVIN_FAIL_ENTER io_uring_enter calls (syscall 426) with
   EDVIN_FAIL_ENTER_ERRNO (default EAGAIN). */
long syscall(long number, ...) {
    va_list ap;
    long a[6];
    static long (*real)(long, ...);
    int i;
    va_start(ap, number);
    for (i = 0; i < 6; i++) a[i] = va_arg(ap, long);
    va_end(ap);
    if (!real) real = (long (*)(long, ...))dlsym(RTLD_NEXT, "syscall");
    if (number == 426 && take("EDVIN_FAIL_ENTER", &enter_failures)) {
        const char *code = getenv("EDVIN_FAIL_ENTER_ERRNO");
        errno = code ? atoi(code) : EAGAIN;
        return -1;
    }
    return real(number, a[0], a[1], a[2], a[3], a[4], a[5]);
}
/* While the failure marker exists, fails the next EDVIN_FAIL_FSTAT fstat calls. */
static long fstat_failures = -1;
int fstat(int fd, struct stat *buf) {
    static int (*real)(int, struct stat *);
    const char *marker = getenv("EDVIN_FAILURE_MARKER");
    if (!real) real = (int (*)(int, struct stat *))dlsym(RTLD_NEXT, "fstat");
    if (marker && access(marker, F_OK) == 0 && take("EDVIN_FAIL_FSTAT", &fstat_failures)) {
        errno = EIO;
        return -1;
    }
    return real(fd, buf);
}
/* While the failure marker exists, fails the next EDVIN_FAIL_NODELAY TCP_NODELAY
   settings with ECONNRESET. The marker lets tests arm the fault after startup,
   so the listener and readiness probes do not consume it. */
int setsockopt(int fd, int level, int name, const void *value, socklen_t length) {
    static int (*real)(int, int, int, const void *, socklen_t);
    if (!real) real = (int (*)(int, int, int, const void *, socklen_t))dlsym(RTLD_NEXT, "setsockopt");
    const char *marker = getenv("EDVIN_FAILURE_MARKER");
    if (level == IPPROTO_TCP && name == TCP_NODELAY && marker && access(marker, F_OK) == 0
            && take("EDVIN_FAIL_NODELAY", &nodelay_failures)) {
        errno = ECONNRESET;
        return -1;
    }
    return real(fd, level, name, value, length);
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
        self.assert_connection_failure_recovers(EDVIN_FAIL_MALLOC="131632")

    def test_socket_option_failure_rejects_and_recovers(self):
        self.assert_connection_failure_recovers(EDVIN_FAIL_NODELAY="1")

    def assert_connection_failure_recovers(self, **faults):
        with tempfile.TemporaryDirectory() as root, ExitStack() as cleanup:
            marker = Path(root) / "fail"
            server = TransferIntegrationServer(root, env=self.environment(marker, **faults))
            cleanup.callback(server.stop)
            server.start()
            # Keep one warm connection open so the readiness probe is drained and
            # the next client must allocate a fresh connection slot while armed.
            warm = cleanup.enter_context(socket.create_connection(("127.0.0.1", server.port), timeout=5))
            self.request(warm)
            marker.touch()
            with socket.create_connection(("127.0.0.1", server.port), timeout=5) as rejected:
                try:
                    rejected.sendall(b"GET /plaintext HTTP/1.1\r\nHost: localhost\r\n\r\n")
                    self.assertEqual(rejected.recv(1), b"")
                except ConnectionResetError:
                    pass
            self.assertIsNone(server.proc.poll(), "Failed connection setup/allocation must not crash worker")
            marker.unlink()
            with socket.create_connection(("127.0.0.1", server.port), timeout=5) as resumed:
                self.request(resumed)

    def test_supervisor_process_creation_failures_exit_cleanly(self):
        for setting, skip_setting, event in (("EDVIN_FAIL_FORK", "EDVIN_SKIP_FORK", "f"),
                                             ("EDVIN_FAIL_SOCKETPAIR", "EDVIN_SKIP_SOCKETPAIR", "s")):
            for skip in (0, 1):
                with self.subTest(fault=setting, successful_workers=skip), tempfile.TemporaryDirectory() as root:
                    marker = Path(root) / "arm"
                    marker.touch()
                    events = Path(root) / "events"
                    children = Path(root) / "children"
                    server = TransferIntegrationServer(root, workers=2, env=self.environment(
                        marker, EDVIN_FAULT_LOG=str(events), EDVIN_CHILD_LOG=str(children),
                        **{setting: "1", skip_setting: str(skip)}))
                    try:
                        with self.assertRaisesRegex(RuntimeError, r"exit=1.*worker pool failed"):
                            server.start()
                        self.assertEqual(events.read_text(), event)
                        pids = children.read_text().split() if children.exists() else []
                        self.assertEqual(len(pids), skip, "Actually start workers before the injected failure")
                        self.assertTrue(all(not Path(f"/proc/{pid}").exists() for pid in pids),
                                        "Partially started workers must be reaped")
                    finally:
                        server.stop()

    def test_interrupted_waitpid_still_reaps_failed_worker_pool(self):
        with tempfile.TemporaryDirectory() as root, ExitStack() as cleanup:
            marker = Path(root) / "arm"
            events = Path(root) / "events"
            server = TransferIntegrationServer(root, workers=2, env=self.environment(
                marker, EDVIN_FAULT_LOG=str(events), EDVIN_FAIL_WAITPID="2"))
            cleanup.callback(server.stop)
            server.start()
            with socket.create_connection(("127.0.0.1", server.port), timeout=5) as warm:
                self.request(warm)
            pid = server.proc.pid
            children = [int(p) for p in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]
            self.assertEqual(len(children), 2)
            marker.touch()
            os.kill(children[0], signal.SIGKILL)
            self.assertEqual(server.proc.wait(timeout=6), 1)
            self.assertEqual(events.read_text(), "ww")
            self.assertTrue(all(not Path(f"/proc/{child}").exists() for child in children),
                            "All workers must be reaped despite interrupted waits")

    def test_transient_submission_failures_are_retried(self):
        with tempfile.TemporaryDirectory() as root, ExitStack() as cleanup:
            server = TransferIntegrationServer(root, env=self.environment(Path(root) / "unused", EDVIN_FAIL_ENTER="200"))
            cleanup.callback(server.stop)
            server.start()
            with socket.create_connection(("127.0.0.1", server.port), timeout=5) as sock:
                self.request(sock)
            self.assertIsNone(server.proc.poll(), "EAGAIN/EBUSY submissions must not stop the worker")

    def test_persistent_submission_failure_exits_with_status_one(self):
        with tempfile.TemporaryDirectory() as root:
            server = TransferIntegrationServer(root, workers=2,
                env=self.environment(Path(root) / "unused", EDVIN_FAIL_ENTER="1000000000"))
            try:
                # The TCP handshake completes in the kernel backlog, so start() can succeed
                # before the worker has submitted anything; wait for the worker to give up.
                server.start()
                deadline = time.monotonic() + 15
                while server.proc.poll() is None and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertEqual(server.proc.poll(), 1, "persistent submission failure must exit 1")
                log = (Path(server.td.name) / "server.log").read_text()
                self.assertIn("io_uring submission failed; stopping worker", log)
                self.assertIn("worker pool failed; stopping all workers", log)
            finally:
                server.stop()

    def test_failed_client_setup_does_not_delay_next_accept(self):
        for trial in range(5):
            with tempfile.TemporaryDirectory() as root, ExitStack() as cleanup:
                marker = Path(root) / "arm"
                server = TransferIntegrationServer(root, env=self.environment(marker, EDVIN_FAIL_NODELAY="1"))
                cleanup.callback(server.stop)
                server.start()
                # The readiness probe sits in the accept backlog ahead of any later
                # client. A completed warm-up request therefore proves the probe was
                # accepted before the fault is armed.
                with socket.create_connection(("127.0.0.1", server.port), timeout=5) as warm:
                    self.request(warm)
                marker.touch()
                with socket.create_connection(("127.0.0.1", server.port), timeout=5) as rejected:
                    try:
                        rejected.sendall(b"GET /plaintext HTTP/1.1\r\nHost: localhost\r\n\r\n")
                        self.assertEqual(rejected.recv(1), b"")
                    except ConnectionResetError:
                        pass
                started = time.monotonic()
                with socket.create_connection(("127.0.0.1", server.port), timeout=5) as accepted:
                    self.request(accepted)
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, 0.3, f"trial {trial}: next client waited {elapsed:.2f}s after a setup failure")
                self.assertIsNone(server.proc.poll())

    def test_busy_submission_failures_are_retried(self):
        with tempfile.TemporaryDirectory() as root, ExitStack() as cleanup:
            server = TransferIntegrationServer(root, env=self.environment(
                Path(root) / "unused", EDVIN_FAIL_ENTER="300", EDVIN_FAIL_ENTER_ERRNO="16"))
            cleanup.callback(server.stop)
            server.start()
            for _ in range(3):
                with socket.create_connection(("127.0.0.1", server.port), timeout=5) as sock:
                    self.request(sock)
            self.assertIsNone(server.proc.poll(), "EBUSY submissions must not stop the worker")

    def test_static_file_stat_failure_returns_error_and_recovers(self):
        with tempfile.TemporaryDirectory() as root, ExitStack() as cleanup:
            Path(root, "note.txt").write_text("hello\n")
            marker = Path(root) / "arm"
            server = TransferIntegrationServer(root, env=self.environment(marker, EDVIN_FAIL_FSTAT="1"))
            cleanup.callback(server.stop)
            server.start()
            with socket.create_connection(("127.0.0.1", server.port), timeout=5) as warm:
                self.request(warm)
            marker.touch()
            with socket.create_connection(("127.0.0.1", server.port), timeout=5) as failed:
                failed.sendall(b"GET /note.txt HTTP/1.1\r\nHost: localhost\r\n\r\n")
                with http.client.HTTPResponse(failed) as response:
                    response.begin()
                    self.assertEqual(response.status, 500)
                    response.read()
            marker.unlink()
            with socket.create_connection(("127.0.0.1", server.port), timeout=5) as ok:
                ok.sendall(b"GET /note.txt HTTP/1.1\r\nHost: localhost\r\n\r\n")
                with http.client.HTTPResponse(ok) as response:
                    response.begin()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.read(), b"hello\n")
            self.assertIsNone(server.proc.poll())

    def test_metadata_cache_allocation_failure_degrades_cleanly(self):
        with tempfile.TemporaryDirectory() as root, ExitStack() as cleanup:
            Path(root, "note.txt").write_text("uncached-ok\n")
            marker = Path(root) / "fail"
            marker.touch()
            # 256 slots * 4640 bytes = 1187840 bytes in fs::meta_cache_new(256).
            server = TransferIntegrationServer(root, env=self.environment(marker, EDVIN_FAIL_CALLOC="1187840"))
            cleanup.callback(server.stop)
            server.start()
            with socket.create_connection(("127.0.0.1", server.port), timeout=5) as sock:
                sock.sendall(b"GET /note.txt HTTP/1.1\r\nHost: localhost\r\n\r\n")
                with http.client.HTTPResponse(sock) as response:
                    response.begin()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.read(), b"uncached-ok\n")
            self.assertIsNone(server.proc.poll())


if __name__ == "__main__":
    unittest.main()
