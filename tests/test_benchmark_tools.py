"""Failure-accounting and body-validation checks for the benchmark harness."""
import http.server
import importlib.util
from pathlib import Path
import threading
import unittest

spec = importlib.util.spec_from_file_location("comparison", Path(__file__).resolve().parents[1] / "bench/nginx_comparison.py")
comparison = importlib.util.module_from_spec(spec)
spec.loader.exec_module(comparison)

SAMPLE = """Running 1s test @ http://127.0.0.1:1234
  Latency Distribution
     50% 100.00us
     99% 1.00ms
  1000 requests in 1.00s, 1.00MB read
Requests/sec: 1000.00
Transfer/sec: 1.00MB
"""


class BenchmarkTests(unittest.TestCase):
    def test_http_errors_are_counted(self):
        result = comparison.parse_wrk_output(SAMPLE + "Non-2xx or 3xx responses: 1000\n")
        self.assertEqual(result["http_errors"], 1000)

    def test_socket_errors_are_counted(self):
        result = comparison.parse_wrk_output(SAMPLE + "Socket errors: connect 2, read 3, write 4, timeout 5\n")
        self.assertEqual(result["socket_errors"], 14)

    def test_missing_measurements_are_rejected(self):
        for output in ["", "unable to connect", SAMPLE.replace("Requests/sec:", "no-rate:"),
                       SAMPLE.replace("99%", "98%")]:
            with self.subTest(output=output), self.assertRaises(ValueError):
                comparison.parse_wrk_output(output)

    def test_valid_measurement(self):
        result = comparison.parse_wrk_output(SAMPLE)
        self.assertEqual(result["requests"], 1000)
        self.assertEqual(result["rps"], 1000)
        self.assertEqual(result["http_errors"] + result["socket_errors"], 0)

    def test_body_mismatch_even_with_correct_length(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "3")
                self.end_headers()
                self.wfile.write(b"bad")

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            with self.assertRaises(ValueError):
                comparison.validate_response(server.server_port, "/", b"yes")
            comparison.validate_response(server.server_port, "/", b"bad")
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
