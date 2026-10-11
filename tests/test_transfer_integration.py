#!/usr/bin/env python3
"""tests/test_transfer_integration.py - Integration tests for file transfers and fair scheduling.

Tests:
1. Exact static body transfers across buffer growth boundaries (0, 3800, 4000, 4096, 4097, 64KB, 1MB).
2. Range requests (HEAD, bounded, suffix, open-ended, unsatisfiable).
3. Slow reader fairness (unblocking event loop while handling slow streaming clients).
4. Quiet-server header/body/keepalive deadlines, progress refresh, and competing deadlines.
"""

import http.client
from contextlib import ExitStack
import email.utils
import ctypes
import hashlib
import json
import platform
import resource
import os
from pathlib import Path
import socket
import selectors
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT_DIR = Path(__file__).resolve().parents[1]
BINARY = Path(os.environ.get("EDVIN_TEST_BINARY", ROOT_DIR / "edvin")).resolve()


def get_ephemeral_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for_server(port, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return True
        except OSError:
            time.sleep(0.02)
    return False


class TransferIntegrationServer:
    def __init__(self, public_dir, workers=1, extra_limits="", env=None, nofile=None):
        self.env = env
        self.nofile = nofile
        self.public_dir = str(Path(public_dir).resolve())
        self.workers = workers
        self.extra_limits = extra_limits
        self.port = get_ephemeral_port()
        self.td = None
        self.proc = None
        self.log_file = None

    def get_rss_kb(self):
        if not self.proc:
            return 0
        try:
            with open(f"/proc/{self.proc.pid}/status") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        return int(line.split()[1])
        except (OSError, ValueError):
            return 0
        return 0

    def get_open_fds(self):
        if not self.proc:
            return 0
        try:
            return len(os.listdir(f"/proc/{self.proc.pid}/fd"))
        except OSError:
            return 0

    def start(self):
        self.td = tempfile.TemporaryDirectory(prefix="edvin-test-")
        conf_path = Path(self.td.name) / "edvin.ccl"
        conf_content = f"""listen =
  address = 127.0.0.1
  port = {self.port}
limits =
  requests_per_connection = 100000
{self.extra_limits}sites =
  * =
    root = {self.public_dir}
    routes =
      plaintext =
        method = GET
        path = /plaintext
        handler = bench::plaintext
        mode = fast
      greeting =
        method = GET
        path = /hello/:name
        handler = app::greeting
        mode = fast
"""
        conf_path.write_text(conf_content)
        self.log_file = open(Path(self.td.name) / "server.log", "w")
        self.proc = subprocess.Popen(
            [str(BINARY), "-c", str(conf_path), "-w", str(self.workers)],
            stdout=self.log_file,
            stderr=subprocess.STDOUT,
            env=self.env,
            preexec_fn=(lambda: resource.setrlimit(resource.RLIMIT_NOFILE,
                                                  (self.nofile, self.nofile))) if self.nofile else None,
        )
        if not wait_for_server(self.port):
            code = self.proc.poll()
            self.log_file.flush()
            detail = (Path(self.td.name) / "server.log").read_text()
            self.stop()
            raise RuntimeError(f"Edvin failed to start (exit={code}): {detail}")

    def stop(self):
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc = None
        if self.log_file:
            self.log_file.close()
            self.log_file = None
        if self.td:
            self.td.cleanup()
            self.td = None


class TestTransferIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture_dir = tempfile.TemporaryDirectory(prefix="edvin-fixtures-")
        cls.fixtures = {}
        cls.test_sizes = [0, 3800, 4000, 4096, 4097, 65536, 1048576]
        for sz in cls.test_sizes:
            body = (bytes(range(256)) * ((sz + 255) // 256))[:sz]
            cls.fixtures[sz] = body
            (Path(cls.fixture_dir.name) / f"{sz}.bin").write_bytes(body)

        cls.large_size = 16 * 1024 * 1024
        (Path(cls.fixture_dir.name) / "large.bin").write_bytes(bytes(range(256)) * (cls.large_size // 256))

    @classmethod
    def tearDownClass(cls):
        cls.fixture_dir.cleanup()

    @staticmethod
    def worker_pids(parent):
        try:
            return [int(pid) for pid in Path(f"/proc/{parent}/task/{parent}/children").read_text().split()]
        except FileNotFoundError:
            return []

    def test_parallel_worker_distribution_and_progress(self):
        server = TransferIntegrationServer(self.fixture_dir.name, workers=4)
        clients = []
        stopped = None
        server.start()
        parent = server.proc
        try:
            deadline = time.monotonic() + 3
            children = []
            while time.monotonic() < deadline:
                children = self.worker_pids(parent.pid)
                if len(children) == 4:
                    break
                time.sleep(0.01)
            self.assertEqual(len(children), 4)
            for _ in range(96):
                client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=2)
                clients.append(client)
                client.request("GET", "/plaintext")
                response = client.getresponse()
                self.assertEqual((response.status, response.read()), (200, b"Hello, World!\n"))
            # Map server-side established sockets to their owning worker process.
            inode_owner = {}
            for pid in children:
                for fd in Path(f"/proc/{pid}/fd").iterdir():
                    try:
                        target = os.readlink(fd)
                    except FileNotFoundError:
                        continue
                    if target.startswith("socket:["):
                        inode_owner[target[8:-1]] = pid
            peer_owner = {}
            for line in Path(f"/proc/{parent.pid}/net/tcp").read_text().splitlines()[1:]:
                fields = line.split()
                if int(fields[1].split(":")[1], 16) == server.port and fields[3] == "01":
                    peer = int(fields[2].split(":")[1], 16)
                    if fields[9] in inode_owner:
                        peer_owner[peer] = inode_owner[fields[9]]
            self.assertEqual(set(peer_owner.values()), set(children), "every worker must serve connections")
            stopped = children[0]
            os.kill(stopped, signal.SIGSTOP)
            progressed = set()
            for client in clients:
                owner = peer_owner[client.sock.getsockname()[1]]
                if owner == stopped or owner in progressed:
                    continue
                client.request("GET", "/plaintext")
                response = client.getresponse()
                self.assertEqual(response.read(), b"Hello, World!\n")
                progressed.add(owner)
            self.assertEqual(len(progressed), 3, "other workers progress while one is stopped")
            os.kill(stopped, signal.SIGCONT)
            stopped = None
            parent.terminate()
            self.assertEqual(parent.wait(timeout=3), 0)
            self.assertTrue(all(not Path(f"/proc/{pid}").exists() for pid in children))
        finally:
            if stopped is not None:
                os.kill(stopped, signal.SIGCONT)
            for client in clients:
                client.close()
            server.stop()

    def test_worker_crash_stops_and_reaps_pool(self):
        server = TransferIntegrationServer(self.fixture_dir.name, workers=4)
        server.start()
        parent = server.proc
        try:
            client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=2)
            client.request("GET", "/plaintext")
            client.getresponse().read()
            children = self.worker_pids(parent.pid)
            self.assertEqual(len(children), 4)
            os.kill(children[0], signal.SIGKILL)
            self.assertNotEqual(parent.wait(timeout=3), 0)
            self.assertTrue(all(not Path(f"/proc/{pid}").exists() for pid in children))
            client.close()
        finally:
            server.stop()

    def test_supervisor_death_stops_workers(self):
        # Adopt orphaned workers so this test can reap them without relying on init.
        libc = ctypes.CDLL(None, use_errno=True)
        previous = ctypes.c_int()
        self.assertEqual(libc.prctl(37, ctypes.byref(previous), 0, 0, 0), 0)
        self.assertEqual(libc.prctl(36, 1, 0, 0, 0), 0)
        server = TransferIntegrationServer(self.fixture_dir.name, workers=3)
        pending = set()
        try:
            server.start()
            client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=2)
            client.request("GET", "/plaintext")
            client.getresponse().read()
            pending = set(self.worker_pids(server.proc.pid))
            self.assertEqual(len(pending), 3)
            os.kill(min(pending), signal.SIGSTOP)
            server.proc.kill()
            server.proc.wait(timeout=2)
            deadline = time.monotonic() + 3
            while pending and time.monotonic() < deadline:
                for pid in list(pending):
                    reaped, _ = os.waitpid(pid, os.WNOHANG)
                    if reaped:
                        pending.remove(pid)
                time.sleep(0.02)
            client.close()
            self.assertFalse(pending, "workers survived supervisor death")
        finally:
            server.stop()
            for pid in pending:
                try:
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
                except (ProcessLookupError, ChildProcessError):
                    pass
            libc.prctl(36, previous.value, 0, 0, 0)

    def test_parallel_startup_failure(self):
        with socket.socket() as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen(8)
            server = TransferIntegrationServer(self.fixture_dir.name, workers=4)
            server.port = occupied.getsockname()[1]
            server.start()
            try:
                self.assertNotEqual(server.proc.wait(timeout=3), 0)
                log = Path(server.td.name, "server.log").read_text()
                self.assertIn("initialization failed", log)
                self.assertNotIn("listening on", log)
            finally:
                server.stop()

    def test_invalid_worker_counts(self):
        for count in ["0", "-1", "257", "4x", "abc"]:
            with self.subTest(count=count):
                result = subprocess.run([str(BINARY), "-w", count], capture_output=True, timeout=3)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"workers must be", result.stderr)

    def test_large_request_headers_bodies_and_pipeline(self):
        server = TransferIntegrationServer(self.fixture_dir.name)
        server.start()
        try:
            client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
            client.request("GET", "/plaintext", headers={"X-Large": "a" * 9000})
            response = client.getresponse()
            self.assertEqual((response.status, response.read()), (200, b"Hello, World!\n"))
            client.request("GET", "/plaintext", body=b"a" * 1048576)
            response = client.getresponse()
            self.assertEqual((response.status, response.read()), (200, b"Hello, World!\n"))
            client.request("GET", "/plaintext", body=iter([b"a" * 9000] * 32), encode_chunked=True)
            response = client.getresponse()
            self.assertEqual((response.status, response.read()), (200, b"Hello, World!\n"))
            client.close()
            with socket.create_connection(("127.0.0.1", server.port), timeout=5) as sock:
                first = b"GET /plaintext HTTP/1.1\r\nHost: x\r\nContent-Length: 9000\r\n\r\n" + b"a" * 9000
                second = b"GET /plaintext HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"
                sock.sendall(first + second)
                response = b""
                while True:
                    part = sock.recv(65536)
                    if not part:
                        break
                    response += part
                self.assertEqual(response.count(b"HTTP/1.1 200 OK"), 2)
                self.assertEqual(response.count(b"Hello, World!\n"), 2)
        finally:
            server.stop()

    def test_conditional_requests_and_if_range(self):
        fixture = Path(self.fixture_dir.name) / "validators.txt"
        fixture.write_bytes(b"abcdef")
        modified = 784111777
        os.utime(fixture, (modified, modified))
        date = email.utils.formatdate(modified, usegmt=True)
        older = email.utils.formatdate(modified - 3600, usegmt=True)
        newer = email.utils.formatdate(modified + 3600, usegmt=True)
        server = TransferIntegrationServer(self.fixture_dir.name)
        server.start()
        client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        try:
            client.request("GET", "/validators.txt")
            response = client.getresponse()
            etag = response.getheader("ETag")
            self.assertEqual(response.read(), b"abcdef")
            cases = [
                ({"If-None-Match": '"different"', "If-Modified-Since": date}, 200, b"abcdef"),
                ({"If-None-Match": etag, "If-Modified-Since": older}, 304, b""),
                ({"If-None-Match": "W/" + etag}, 304, b""),
                ({"If-None-Match": '*'}, 304, b""),
                ({"If-None-Match": '"has,comma", W/' + etag}, 304, b""),
                ({"If-Modified-Since": date}, 304, b""),
                ({"If-Modified-Since": newer}, 304, b""),
                ({"If-Modified-Since": older}, 200, b"abcdef"),
                ({"If-Modified-Since": "invalid"}, 200, b"abcdef"),
                ({"If-Modified-Since": "Sun, 31 Feb 2094 08:49:37 GMT"}, 200, b"abcdef"),
                ({"If-Modified-Since": "Sunday, 06-Nov-94 08:49:37 GMT"}, 304, b""),
                ({"If-Modified-Since": "Sun Nov  6 08:49:37 1994"}, 304, b""),
                ({"Range": "bytes=0-1", "If-Range": etag}, 206, b"ab"),
                ({"Range": "bytes=0-1", "If-Range": "W/" + etag}, 200, b"abcdef"),
                ({"Range": "bytes=0-1", "If-Range": '"different"'}, 200, b"abcdef"),
                ({"Range": "bytes=99-", "If-Range": '"different"'}, 200, b"abcdef"),
                ({"Range": "bytes=0-1", "If-Range": date}, 206, b"ab"),
                ({"Range": "bytes=0-1", "If-Range": newer}, 200, b"abcdef"),
                ({"Range": "bytes=0-1", "If-Range": older}, 200, b"abcdef"),
                ({"Range": "bytes=0-1", "If-Range": "invalid"}, 200, b"abcdef"),
            ]
            for headers, status, body in cases:
                with self.subTest(headers=headers):
                    client.request("GET", "/validators.txt", headers=headers)
                    response = client.getresponse()
                    received = response.read()
                    self.assertEqual(response.status, status)
                    self.assertEqual(received, body)
                    self.assertEqual(response.getheader("ETag"), etag)
            client.request("HEAD", "/validators.txt", headers={"If-None-Match": '"different"', "If-Modified-Since": date})
            response = client.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read(), b"")
            fixture.write_bytes(b"UVWXYZ")
            os.utime(fixture, (modified, modified))
            client.request("GET", "/validators.txt", headers={"Range": "bytes=0-1", "If-Range": etag})
            response = client.getresponse()
            self.assertEqual(response.status, 200)
            self.assertNotEqual(response.getheader("ETag"), etag)
            self.assertEqual(response.read(), b"UVWXYZ")
        finally:
            client.close()
            server.stop()

    def test_bad_framing_and_bounded_trailers(self):
        server = TransferIntegrationServer(self.fixture_dir.name)
        server.start()
        try:
            cases = [
                (b"Content-Length: 0\r\nContent-Length: 5\r\n", b"hello", 400),
                (b"Content-Length: 18446744073709551616\r\n", b"", 400),
                (b"Transfer-Encoding: chunked\r\n", b"10000000000000000\r\n\r\n", 400),
                (b"Transfer-Encoding: chunked\r\n", b"1\r\naJUNK\r\n0\r\n\r\n", 400),
                (b"Content-Length@: 0\r\n", b"", 400),
                (b"Transfer-Encoding: chunked\r\n", b"0\r\n" + b"X: a\r\n" * 101 + b"\r\n", 431),
                (b"Content-Length: 16777217\r\n", b"", 413),
            ]
            for headers, body, expected in cases:
                with self.subTest(headers=headers, status=expected):
                    with socket.create_connection(("127.0.0.1", server.port), timeout=2) as sock:
                        sock.sendall(b"GET /plaintext HTTP/1.1\r\nHost: x\r\n" + headers + b"\r\n" + body)
                        response = http.client.HTTPResponse(sock)
                        response.begin()
                        self.assertEqual(response.status, expected)
                        response.read()
        finally:
            server.stop()

    def test_fifo_does_not_block_other_workers(self):
        fifo = Path(self.fixture_dir.name) / "blocked.fifo"
        os.mkfifo(fifo)
        server = TransferIntegrationServer(self.fixture_dir.name, workers=4)
        server.start()
        try:
            client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=2)
            client.request("GET", "/blocked.fifo")
            response = client.getresponse()
            self.assertGreaterEqual(response.status, 400)
            response.read()
            client.request("GET", "/plaintext")
            response = client.getresponse()
            self.assertEqual((response.status, response.read()), (200, b"Hello, World!\n"))
            client.close()
        finally:
            server.stop()
            fifo.unlink()

    def test_header_drips_do_not_extend_deadline(self):
        server = TransferIntegrationServer(self.fixture_dir.name,
            extra_limits="  time_to_complete_headers = 2\n")
        server.start()
        try:
            with socket.create_connection(("127.0.0.1", server.port), timeout=0.05) as sock:
                start = time.monotonic()
                sock.sendall(b"GET /plaintext HTTP/1.1\r\nHost: x\r\nX: ")
                closed = False
                while time.monotonic() - start < 4:
                    try:
                        sock.sendall(b"a")
                        if sock.recv(1) == b"":
                            closed = True
                            break
                    except socket.timeout:
                        pass
                    except (BrokenPipeError, ConnectionResetError):
                        closed = True
                        break
                    time.sleep(0.2)
                self.assertTrue(closed, "header progress extended absolute deadline")
        finally:
            server.stop()

    def test_directory_resolution_and_disconnects(self):
        with tempfile.TemporaryDirectory(prefix="edvin-async-files-") as root:
            directory = Path(root) / "sub"
            directory.mkdir()
            (directory / "index.html").write_bytes(b"directory index")
            (Path(root) / "escape").symlink_to("/etc/passwd")
            server = TransferIntegrationServer(root)
            server.start()
            try:
                client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
                for method, path, status, expected in [
                    ("GET", "/sub", 200, b"directory index"),
                    ("HEAD", "/sub/", 200, b""),
                    ("GET", "/escape", 404, None),
                    ("GET", "/plaintext", 200, b"Hello, World!\n"),
                ]:
                    client.request(method, path)
                    response = client.getresponse()
                    self.assertEqual(response.status, status)
                    body = response.read()
                    if expected is not None:
                        self.assertEqual(body, expected)
                client.close()
                time.sleep(0.05)
                descriptors = server.get_open_fds()
                # Disconnect while asynchronous open/stat/read can still be in flight.
                for _ in range(100):
                    with socket.create_connection(("127.0.0.1", server.port), timeout=3) as sock:
                        sock.sendall(b"GET /sub HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
                deadline = time.monotonic() + 3
                while server.get_open_fds() > descriptors and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertLessEqual(server.get_open_fds(), descriptors)
            finally:
                server.stop()

    def test_strict_ranges_and_pre_epoch_dates(self):
        with tempfile.TemporaryDirectory(prefix="edvin-p2-files-") as root:
            path = Path(root) / "old.txt"
            body = b"0123456789ab"
            path.write_bytes(body)
            os.utime(path, ns=(-1_000_000_000, -1_000_000_000))
            server = TransferIntegrationServer(root)
            server.start()
            try:
                client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
                date = "Wed, 31 Dec 1969 23:59:59 GMT"
                cases = [
                    ({}, 200, body),
                    ({"If-Modified-Since": date}, 304, b""),
                    ({"Range": "bytes=2-4", "If-Range": date}, 206, b"234"),
                    ({"Range": "bytes=0-4junk"}, 200, body),
                    ({"Range": "bytes=0-1,3-4"}, 200, body),
                    ({"Range": "bytes=2-18446744073709551616"}, 206, body[2:]),
                    ({"Range": "bytes=-18446744073709551616"}, 206, body),
                    ({"Range": "bytes=18446744073709551616-"}, 416, b""),
                ]
                for headers, status, expected in cases:
                    client.request("GET", "/old.txt", headers=headers)
                    response = client.getresponse()
                    self.assertEqual(response.status, status, headers)
                    self.assertEqual(response.read(), expected, headers)
                    if status != 416:
                        self.assertEqual(response.getheader("Last-Modified"), date)
                client.close()
            finally:
                server.stop()

    def test_exact_body_transfers(self):
        """Verify exact byte transfers across small/large buffer growth boundaries."""
        server = TransferIntegrationServer(self.fixture_dir.name, workers=1)
        server.start()
        try:
            for size in self.test_sizes:
                expected = self.fixtures[size]
                client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
                try:
                    client.request("GET", f"/{size}.bin")
                    resp = client.getresponse()
                    body = resp.read()
                    self.assertEqual(resp.status, 200, f"Failed for size {size}: status {resp.status}")
                    self.assertEqual(resp.getheader("Content-Length"), str(size))
                    self.assertEqual(len(body), size, f"Mismatch in length for size {size}")
                    self.assertEqual(body, expected, f"Mismatch in content for size {size}")
                finally:
                    client.close()
                self.assertIsNone(server.proc.poll(), f"Server crashed on size {size}")
        finally:
            server.stop()

    def test_large_dynamic_bodies_and_pipelining(self):
        """Dynamic responses above 64 KiB keep exact bodies across keep-alive and pipelining."""
        server = TransferIntegrationServer(self.fixture_dir.name, workers=1,
                                           extra_limits="  max_req_line = 262144\n")
        server.start()
        try:
            def read_response(stream):
                status = stream.readline()
                self.assertTrue(status.startswith(b"HTTP/1.1 200 OK"), status)
                length = None
                while True:
                    line = stream.readline()
                    if line in (b"\r\n", b""):
                        break
                    if line.lower().startswith(b"content-length:"):
                        length = int(line.split(b":", 1)[1])
                self.assertIsNotNone(length, "missing Content-Length")
                return stream.read(length)

            def greeting(name):
                return b"Hello, " + name + b"!\n"

            with socket.create_connection(("127.0.0.1", server.port), timeout=10) as sock:
                stream = sock.makefile("rb")
                # Sequential keep-alive requests with sizes straddling 64 KiB.
                for size in (4000, 65000, 65536, 70000, 200000):
                    name = b"a" * size
                    sock.sendall(b"GET /hello/" + name + b" HTTP/1.1\r\nHost: localhost\r\n\r\n")
                    self.assertEqual(read_response(stream), greeting(name), f"dynamic body {size}")
                # One write containing large dynamic and static requests in order.
                batch_names = [b"b" * 70000, b"c" * 3000, b"d" * 131072]
                payload = b"".join(b"GET /hello/" + n + b" HTTP/1.1\r\nHost: localhost\r\n\r\n"
                                   for n in batch_names)
                payload += b"GET /plaintext HTTP/1.1\r\nHost: localhost\r\n\r\n"
                sock.sendall(payload)
                for name in batch_names:
                    self.assertEqual(read_response(stream), greeting(name), f"pipelined {len(name)}")
                self.assertEqual(read_response(stream), b"Hello, World!\n", "pipelined plaintext")
            self.assertIsNone(server.proc.poll(), "Server crashed during dynamic bodies")
        finally:
            server.stop()

    def test_file_descriptors_released_on_truncation_and_disconnect(self):
        """Truncated files and mid-transfer disconnects end cleanly and release descriptors."""
        with tempfile.TemporaryDirectory(prefix="edvin-fd-") as root:
            Path(root, "big.bin").write_bytes(b"\x5a" * (4 * 1024 * 1024))
            server = TransferIntegrationServer(root, workers=1)
            server.start()
            try:
                baseline = server.get_open_fds()

                # 1. The file is truncated while its body is being sent.
                with socket.create_connection(("127.0.0.1", server.port), timeout=10) as sock:
                    sock.sendall(b"GET /big.bin HTTP/1.1\r\nHost: localhost\r\n\r\n")
                    received = sock.recv(16384)
                    self.assertIn(b"Content-Length: 4194304", received)
                    os.truncate(Path(root, "big.bin"), 0)
                    total = len(received)
                    sock.settimeout(10)
                    while True:
                        chunk = sock.recv(65536)
                        if not chunk:
                            break
                        total += len(chunk)
                self.assertLess(total, 4194304 + 512, "truncated transfer must not claim a complete body")
                self.assertIsNone(server.proc.poll(), "Server exited after truncation")

                # 2. The peer disconnects midway through a fresh transfer.
                Path(root, "big.bin").write_bytes(b"\x5a" * (4 * 1024 * 1024))
                with socket.create_connection(("127.0.0.1", server.port), timeout=10) as sock:
                    sock.sendall(b"GET /big.bin HTTP/1.1\r\nHost: localhost\r\n\r\n")
                    sock.recv(4096)
                time.sleep(0.2)

                # Every descriptor the file responses opened must be released.
                deadline = time.monotonic() + 5
                while server.get_open_fds() > baseline and time.monotonic() < deadline:
                    time.sleep(0.1)
                self.assertLessEqual(server.get_open_fds(), baseline, "file descriptors leaked")

                client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
                client.request("GET", "/plaintext")
                response = client.getresponse()
                self.assertEqual(response.read(), b"Hello, World!\n")
                client.close()
            finally:
                server.stop()

    def test_range_requests(self):
        """Verify byte-range requests and HEAD method on static files."""
        server = TransferIntegrationServer(self.fixture_dir.name, workers=1)
        server.start()
        try:
            full_64k = self.fixtures[65536]

            # 1. HEAD request
            client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
            client.request("HEAD", "/65536.bin")
            resp = client.getresponse()
            body = resp.read()
            client.close()
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.getheader("Content-Length"), "65536")
            self.assertEqual(body, b"")

            # 2. Sub-range spanning 100-10100 (10001 bytes, above 4KB threshold)
            client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
            client.request("GET", "/65536.bin", headers={"Range": "bytes=100-10100"})
            resp = client.getresponse()
            body = resp.read()
            client.close()
            self.assertEqual(resp.status, 206)
            self.assertEqual(resp.getheader("Content-Length"), "10001")
            self.assertEqual(resp.getheader("Content-Range"), "bytes 100-10100/65536")
            self.assertEqual(body, full_64k[100:10101])

            # 3. Sub-range spanning 100-4099 (4000 bytes, below 4KB threshold)
            client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
            client.request("GET", "/65536.bin", headers={"Range": "bytes=100-4099"})
            resp = client.getresponse()
            body = resp.read()
            client.close()
            self.assertEqual(resp.status, 206)
            self.assertEqual(resp.getheader("Content-Length"), "4000")
            self.assertEqual(resp.getheader("Content-Range"), "bytes 100-4099/65536")
            self.assertEqual(body, full_64k[100:4100])

            # 4. Suffix range "-500"
            client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
            client.request("GET", "/65536.bin", headers={"Range": "bytes=-500"})
            resp = client.getresponse()
            body = resp.read()
            client.close()
            self.assertEqual(resp.status, 206)
            self.assertEqual(resp.getheader("Content-Length"), "500")
            self.assertEqual(resp.getheader("Content-Range"), "bytes 65036-65535/65536")
            self.assertEqual(body, full_64k[65036:])

            # 5. Open-ended range "65000-"
            client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
            client.request("GET", "/65536.bin", headers={"Range": "bytes=65000-"})
            resp = client.getresponse()
            body = resp.read()
            client.close()
            self.assertEqual(resp.status, 206)
            self.assertEqual(resp.getheader("Content-Length"), "536")
            self.assertEqual(resp.getheader("Content-Range"), "bytes 65000-65535/65536")
            self.assertEqual(body, full_64k[65000:])

            # 6. Unsatisfiable range
            client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
            client.request("GET", "/65536.bin", headers={"Range": "bytes=999999-"})
            resp = client.getresponse()
            body = resp.read()
            client.close()
            self.assertEqual(resp.status, 416)
            self.assertEqual(resp.getheader("Content-Range"), "bytes */65536")
            self.assertEqual(body, b"")

        finally:
            server.stop()

    def test_slow_reader_fairness(self):
        """Verify that a slow or paused client streaming a large file does not starve other requests."""
        server = TransferIntegrationServer(self.fixture_dir.name, workers=1)
        server.start()
        slow = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
        slow.settimeout(2.0)
        try:
            slow.connect(("127.0.0.1", server.port))
            slow.sendall(b"GET /large.bin HTTP/1.1\r\nHost: localhost\r\n\r\n")

            # Give server a moment to begin sending headers
            time.sleep(0.1)

            # Concurrent client should succeed within 1.0 second on a 1-worker server
            client = http.client.HTTPConnection("127.0.0.1", server.port, timeout=1.0)
            start = time.monotonic()
            client.request("GET", "/plaintext")
            resp = client.getresponse()
            body = resp.read()
            elapsed = time.monotonic() - start
            client.close()

            self.assertEqual(resp.status, 200)
            self.assertEqual(body, b"Hello, World!\n")
            self.assertLess(elapsed, 1.0, f"Request took {elapsed:.2f}s, expected < 1.0s (starvation detected)")
        finally:
            slow.close()
            server.stop()

    def test_bounded_memory_soak(self):
        """Verify that memory remains bounded under sustained keep-alive and connection churn."""
        server = TransferIntegrationServer(self.fixture_dir.name, workers=1)
        server.start()
        try:
            initial_rss = server.get_rss_kb()
            initial_fds = server.get_open_fds()

            # 1. Sustained keep-alive requests on 64KB file
            s = socket.create_connection(("127.0.0.1", server.port), timeout=5.0)
            req = b"GET /65536.bin HTTP/1.1\r\nHost: localhost\r\n\r\n"
            expected_body = self.fixtures[65536]
            expected_len = len(expected_body)

            rss_samples = []
            for i in range(1, 5001):
                s.sendall(req)
                buf = b""
                while b"\r\n\r\n" not in buf:
                    chunk = s.recv(1024)
                    if not chunk:
                        self.fail(f"Connection dropped prematurely at request {i}")
                    buf += chunk
                hdr_end = buf.index(b"\r\n\r\n") + 4
                body = buf[hdr_end:]
                while len(body) < expected_len:
                    chunk = s.recv(min(65536, expected_len - len(body)))
                    if not chunk:
                        self.fail(f"Truncated body at request {i}")
                    body += chunk
                if i % 1000 == 0:
                    rss_samples.append(server.get_rss_kb())
            s.close()

            # Verify exact body matching on last request
            self.assertEqual(body, expected_body)

            # RSS slope check: growth between sample 1 (1000 reqs) and sample 5 (5000 reqs) must be strictly flat (< 1.5MB)
            growth_1000_to_5000 = (rss_samples[-1] - rss_samples[0]) / 1024.0
            self.assertLess(growth_1000_to_5000, 1.5,
                            f"Unbounded RSS growth on keep-alive: {growth_1000_to_5000:.2f} MB")

            # 2. Connection churn: 100 connect-request-disconnect cycles
            for _ in range(100):
                conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3.0)
                conn.request("GET", "/plaintext")
                r = conn.getresponse()
                self.assertEqual(r.status, 200)
                self.assertEqual(r.read(), b"Hello, World!\n")
                conn.close()

            # Descriptors should be back to baseline
            time.sleep(0.1)
            final_fds = server.get_open_fds()
            self.assertLessEqual(final_fds, initial_fds + 5,
                                 f"Leaked descriptors: initial={initial_fds}, final={final_fds}")

            # Overall RSS ceiling check (< 35 MB)
            final_rss = server.get_rss_kb()
            self.assertLess(final_rss / 1024.0, 35.0,
                            f"RSS exceeded ceiling: {final_rss / 1024.0:.1f} MB")
        finally:
            server.stop()

    def memory_snapshot(self, server):
        """Sample all server processes; never substitute zero for a failed sample."""
        self.assertIsNone(server.proc.poll(), "Server exited during memory soak")
        pending = [server.proc.pid]
        processes = {}
        while pending:
            pid = pending.pop()
            status = Path(f"/proc/{pid}/status").read_text()
            fields = {line.split(":", 1)[0]: line.split(":", 1)[1].strip()
                      for line in status.splitlines() if ":" in line}
            rollup = Path(f"/proc/{pid}/smaps_rollup").read_text()
            memory = {line.split(":", 1)[0]: int(line.split()[1])
                      for line in rollup.splitlines() if ":" in line and line.endswith(" kB")}
            processes[str(pid)] = {
                "rss_kib": int(fields["VmRSS"].split()[0]),
                "pss_kib": memory["Pss"],
                "private_kib": memory["Private_Clean"] + memory["Private_Dirty"],
                "fds": len(os.listdir(f"/proc/{pid}/fd")),
            }
            pending.extend(self.worker_pids(pid))
        self.assertEqual(len(processes), server.workers + (server.workers > 1))
        return {"processes": processes, **{
            field: sum(item[field] for item in processes.values())
            for field in ("rss_kib", "pss_kib", "private_kib", "fds")}}

    def run_long_memory_soak(self, name, path, body, batch_requests, churn=False):
        """Fixed-capacity soak, with exact bodies and persistent clients between batches."""
        for workers in (1, 2):
            with self.subTest(workers=workers), ExitStack() as cleanup:
                server = TransferIntegrationServer(self.fixture_dir.name, workers=workers)
                cleanup.callback(server.stop)
                report = {
                    "workload": name, "workers": workers, "batch_requests": batch_requests,
                    "warmup_requests": 2000, "batches": 5,
                    "open_clients": 1 if churn else 16, "churn": churn,
                    "binary_sha256": hashlib.sha256(BINARY.read_bytes()).hexdigest(),
                    "revision": subprocess.check_output(
                        ["git", "rev-parse", "HEAD"], cwd=ROOT_DIR, text=True).strip(),
                    "platform": platform.platform(), "samples": [], "passed": False,
                }
                # These are regression budgets, not a claim of zero allocations:
                # 256 KiB/worker after warmup, with <=128 KiB variation in the last
                # three batches. This detects the historical multi-MiB growth per
                # 20k plaintext requests while allowing allocator page granularity.
                growth_limit = 256 * workers
                tail_limit = 128 * workers
                ceiling = 65536 * workers + 16384  # KiB; abort well before host pressure
                report["budgets_kib"] = {"growth": growth_limit, "tail_span": tail_limit,
                                          "absolute_rss": ceiling}
                started = time.monotonic()
                report_dir = os.environ.get("EDVIN_MEMORY_REPORT_DIR")
                try:
                    server.start()
                    before = self.memory_snapshot(server)
                    report["before_clients"] = before
                    request = (f"GET {path} HTTP/1.1\r\nHost: localhost\r\n"
                               f"Connection: {'close' if churn else 'keep-alive'}\r\n\r\n").encode()

                    def connect():
                        return socket.create_connection(("127.0.0.1", server.port), timeout=5)

                    def receive(sock):
                        with http.client.HTTPResponse(sock) as response:
                            response.begin()
                            self.assertEqual(response.status, 200)
                            self.assertEqual(response.getheader("Content-Length"), str(len(body)))
                            self.assertEqual(response.read(), body)
                        if churn:
                            self.assertEqual(sock.recv(1), b"", "Close response must retire connection")

                    def sample(completed):
                        snapshot = self.memory_snapshot(server)
                        snapshot["completed_requests"] = completed
                        snapshot["elapsed_seconds"] = time.monotonic() - started
                        report["samples"].append(snapshot)
                        print(f"\n{name} workers={workers} requests={completed}: "
                              f"RSS={snapshot['rss_kib']} KiB, private={snapshot['private_kib']} KiB, "
                              f"fds={snapshot['fds']}", flush=True)
                        self.assertLess(snapshot["rss_kib"], ceiling, "Memory abort ceiling exceeded")
                        return snapshot

                    with ExitStack() as clients:
                        sockets = [] if churn else [clients.enter_context(connect()) for _ in range(16)]

                        def batch(count):
                            width = 1 if churn else len(sockets)
                            for offset in range(0, count, width):
                                if churn:
                                    with connect() as sock:
                                        sock.sendall(request)
                                        receive(sock)
                                else:
                                    active = sockets[:min(width, count - offset)]
                                    for sock in active:
                                        sock.sendall(request)
                                    for sock in active:
                                        receive(sock)
                                # Check during batches as well, so runaway growth
                                # is bounded before the next recorded sample.
                                if offset % 1000 < width:
                                    self.assertLess(self.memory_snapshot(server)["rss_kib"], ceiling,
                                                    "Memory abort ceiling exceeded during batch")

                        batch(2000)
                        baseline = sample(0)
                        for number in range(1, 6):
                            batch(batch_requests)
                            current = sample(number * batch_requests)
                            self.assertEqual(set(current["processes"]), set(baseline["processes"]))
                            for field in ("rss_kib", "private_kib"):
                                self.assertLessEqual(current[field] - baseline[field], growth_limit,
                                                     f"{field} keeps growing after warmup")
                        tail = report["samples"][-3:]
                        for field in ("rss_kib", "private_kib"):
                            self.assertLessEqual(max(s[field] for s in tail) - min(s[field] for s in tail),
                                                 tail_limit, f"{field} did not reach a reusable plateau")
                    # Closing clients must release descriptors without another
                    # request. Retained reusable buffers need not return to startup RSS.
                    deadline = time.monotonic() + 2
                    after = self.memory_snapshot(server)
                    while after["fds"] > before["fds"] and time.monotonic() < deadline:
                        time.sleep(.02)
                        after = self.memory_snapshot(server)
                    report["after_disconnect"] = after
                    self.assertLessEqual(after["fds"], before["fds"], "Descriptors leaked after disconnect")
                    report["passed"] = True
                finally:
                    report["elapsed_seconds"] = time.monotonic() - started
                    if report_dir:
                        directory = Path(report_dir)
                        directory.mkdir(parents=True, exist_ok=True)
                        (directory / f"{name}-{workers}w.json").write_text(json.dumps(report, indent=2) + "\n")

    @unittest.skipUnless(os.environ.get("EDVIN_LONG_MEMORY") == "1", "opt-in long memory soak")
    def test_long_memory_plaintext(self):
        self.run_long_memory_soak("plaintext", "/plaintext", b"Hello, World!\n", 20000)

    @unittest.skipUnless(os.environ.get("EDVIN_LONG_MEMORY") == "1", "opt-in long memory soak")
    def test_long_memory_static(self):
        self.run_long_memory_soak("static-64k", "/65536.bin", self.fixtures[65536], 4000)

    @unittest.skipUnless(os.environ.get("EDVIN_LONG_MEMORY") == "1", "opt-in long memory soak")
    def test_long_memory_connection_churn(self):
        self.run_long_memory_soak("churn", "/plaintext", b"Hello, World!\n", 2000, churn=True)

    def observe_quiet_deadlines(self, connections):
        """Only observe EOF: no sends, new connections, or health checks while waiting.

        Each entry is (name, socket, last_progress, timeout_seconds). The server
        stores whole monotonic seconds and scans at most once per second, so
        allow one second of quantization plus scheduling tolerance on each side.
        Sockets remain open in the caller until *all* deadlines are observed.
        """
        observed = {}
        with selectors.DefaultSelector() as pending:
            for name, sock, started, limit in connections:
                pending.register(sock, selectors.EVENT_READ, (name, started, limit))
            while pending.get_map():
                next_bound = min(key.data[1] + key.data[2] + 1.5
                                 for key in pending.get_map().values())
                remaining = next_bound - time.monotonic()
                self.assertGreater(remaining, 0, "A quiet connection exceeded its deadline")
                events = pending.select(remaining)
                self.assertTrue(events, "No timeout EOF without external traffic: " +
                                ", ".join(key.data[0] for key in pending.get_map().values()))
                for key, _ in events:
                    name, started, limit = key.data
                    elapsed = time.monotonic() - started
                    self.assertEqual(key.fileobj.recv(1), b"",
                                     f"{name}: incomplete request must not be dispatched")
                    self.assertGreaterEqual(elapsed, limit - 1.25,
                                            f"{name}: closed too early after {elapsed:.2f}s")
                    self.assertLess(elapsed, limit + 1.5,
                                    f"{name}: closed too late after {elapsed:.2f}s")
                    observed[name] = started + elapsed
                    pending.unregister(key.fileobj)
        return observed

    def test_stalled_body_timeout_without_traffic(self):
        """Every incomplete body framing state must expire on an otherwise quiet server."""
        cases = {
            "fixed-empty": b"Content-Length: 8\r\n\r\n",
            "fixed-partial": b"Content-Length: 8\r\n\r\nabc",
            "chunk-size": b"Transfer-Encoding: chunked\r\n\r\n",
            "chunk-data": b"Transfer-Encoding: chunked\r\n\r\n8\r\nabc",
            "chunk-terminator": b"Transfer-Encoding: chunked\r\n\r\n3\r\nabc\r",
            "chunk-trailers": b"Transfer-Encoding: chunked\r\n\r\n0\r\nX-Trailer: unfinished",
        }
        for workers in (1, 2):
            with self.subTest(workers=workers), ExitStack() as cleanup:
                server = TransferIntegrationServer(
                    self.fixture_dir.name, workers=workers,
                    extra_limits="  body_no_progress_timeout = 3\n"
                                 "  time_to_complete_headers = 15\n")
                cleanup.callback(server.stop)
                server.start()
                connections = []
                for name, framing in cases.items():
                    sock = cleanup.enter_context(socket.create_connection(
                        ("127.0.0.1", server.port), timeout=5))
                    started = time.monotonic()
                    sock.sendall(b"GET /plaintext HTTP/1.1\r\nHost: localhost\r\n" + framing)
                    connections.append((name, sock, started, 3))
                self.observe_quiet_deadlines(connections)
                self.assertIsNone(server.proc.poll(), "Timeouts must not terminate the server")

    def test_body_progress_refreshes_idle_deadline(self):
        """A partial body receive refreshes the no-progress deadline, then quiet expiry works."""
        for workers in (1, 2):
            with self.subTest(workers=workers), ExitStack() as cleanup:
                server = TransferIntegrationServer(
                    self.fixture_dir.name, workers=workers,
                    extra_limits="  body_no_progress_timeout = 3\n"
                                 "  time_to_complete_headers = 15\n")
                cleanup.callback(server.stop)
                server.start()
                sockets = []
                for framing in (b"Content-Length: 8\r\n\r\na",
                                b"Transfer-Encoding: chunked\r\n\r\n8\r\na"):
                    sock = cleanup.enter_context(socket.create_connection(
                        ("127.0.0.1", server.port), timeout=5))
                    sock.sendall(b"GET /plaintext HTTP/1.1\r\nHost: localhost\r\n" + framing)
                    sockets.append(sock)
                with selectors.DefaultSelector() as waiting:
                    for sock in sockets:
                        waiting.register(sock, selectors.EVENT_READ)
                    self.assertFalse(waiting.select(1.5),
                                     "Incomplete bodies must stay open without a response")
                connections = []
                for name, sock in zip(("fixed-progress", "chunk-progress"), sockets):
                    progressed = time.monotonic()
                    sock.sendall(b"b")
                    connections.append((name, sock, progressed, 3))
                self.observe_quiet_deadlines(connections)
                self.assertIsNone(server.proc.poll())

    def test_competing_deadlines_without_traffic(self):
        """A later short deadline expires first without closing longer-lived peers."""
        for workers in (1, 2):
            with self.subTest(workers=workers), ExitStack() as cleanup:
                server = TransferIntegrationServer(
                    self.fixture_dir.name, workers=workers,
                    extra_limits="  time_to_complete_headers = 2\n"
                                 "  body_no_progress_timeout = 4\n"
                                 "  keep_alive_idle_timeout = 6\n")
                cleanup.callback(server.stop)
                server.start()
                # Establish the longest deadline first, then add shorter ones.
                idle = cleanup.enter_context(socket.create_connection(
                    ("127.0.0.1", server.port), timeout=5))
                idle.sendall(b"GET /plaintext HTTP/1.1\r\nHost: localhost\r\n\r\n")
                with http.client.HTTPResponse(idle) as response:
                    response.begin()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.read(), b"Hello, World!\n")
                connections = [("keepalive", idle, time.monotonic(), 6)]
                for name, request, limit in (
                    ("body", b"GET /plaintext HTTP/1.1\r\nHost: localhost\r\n"
                             b"Content-Length: 8\r\n\r\nabc", 4),
                    ("header", b"GET /plaintext HTTP/1.1\r\nHost: local", 2),
                ):
                    sock = cleanup.enter_context(socket.create_connection(
                        ("127.0.0.1", server.port), timeout=5))
                    started = time.monotonic()
                    sock.sendall(request)
                    connections.append((name, sock, started, limit))
                observed = self.observe_quiet_deadlines(connections)
                self.assertLess(observed["header"], observed["body"])
                self.assertLess(observed["body"], observed["keepalive"])
                self.assertIsNone(server.proc.poll())

    def test_idle_header_timeout_without_traffic(self):
        """Verify that an incomplete request is closed after time_to_complete_headers without external traffic."""
        server = TransferIntegrationServer(self.fixture_dir.name, workers=1,
                                           extra_limits="  time_to_complete_headers = 2\n")
        server.start()
        try:
            s = socket.create_connection(("127.0.0.1", server.port), timeout=10.0)
            s.sendall(b"GET / HTTP/1.1\r\n")
            start = time.monotonic()
            s.settimeout(6.0)
            data = s.recv(1024)
            elapsed = time.monotonic() - start
            self.assertEqual(data, b"", "Expected EOF on connection close")
            # Measured close at 2.00 s; a 1 s poll granularity would allow up to ~3 s.
            self.assertGreaterEqual(elapsed, 1.9, f"Timeout fired too early: {elapsed:.2f}s")
            self.assertLess(elapsed, 2.6, f"Timeout took too long: {elapsed:.2f}s")
            s.close()
        finally:
            server.stop()

    def test_keep_alive_idle_timeout_without_traffic(self):
        """Verify that an idle keep-alive connection is closed after keep_alive_idle_timeout without external traffic."""
        server = TransferIntegrationServer(self.fixture_dir.name, workers=1,
                                           extra_limits="  keep_alive_idle_timeout = 2\n")
        server.start()
        try:
            s = socket.create_connection(("127.0.0.1", server.port), timeout=10.0)
            s.sendall(b"GET /plaintext HTTP/1.1\r\nHost: localhost\r\n\r\n")
            resp = s.recv(1024)
            self.assertIn(b"200 OK", resp)
            self.assertIn(b"Hello, World!\n", resp)
            start = time.monotonic()
            s.settimeout(6.0)
            data = s.recv(1024)
            elapsed = time.monotonic() - start
            self.assertEqual(data, b"", "Expected EOF on keep-alive idle timeout")
            # Measured close at 2.00 s; a 1 s poll granularity would allow up to ~3 s.
            self.assertGreaterEqual(elapsed, 1.9, f"Timeout fired too early: {elapsed:.2f}s")
            self.assertLess(elapsed, 2.6, f"Timeout took too long: {elapsed:.2f}s")
            s.close()
        finally:
            server.stop()


if __name__ == "__main__":
    unittest.main()
