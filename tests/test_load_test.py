"""Response validation checks for the benchmark (no network required)."""
import asyncio
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
from load_test import read_response


class ResponseValidation(unittest.IsolatedAsyncioTestCase):
    async def response(self, data):
        reader = asyncio.StreamReader()
        reader.feed_data(data)
        reader.feed_eof()
        return await read_response(reader, 200, b"hello")

    async def test_valid_and_connection_close(self):
        self.assertTrue(await self.response(
            b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\nhello"))

    async def test_errors_are_not_successes(self):
        cases = [
            b"HTTP/1.1 404 Not Found\r\nContent-Length: 5\r\n\r\nhello",
            b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nwrong",
            b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\nhello!",
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n",
            b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nContent-Length: 5\r\n\r\nhello",
        ]
        for response in cases:
            with self.subTest(response=response), self.assertRaises(ValueError):
                await self.response(response)

    async def test_truncated_body(self):
        with self.assertRaises(asyncio.IncompleteReadError):
            await self.response(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nhe")


if __name__ == "__main__":
    unittest.main()
