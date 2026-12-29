import asyncio
import socket
import unittest

from aniflix_userbot.health_server import start_health_server


class HealthServerTests(unittest.TestCase):
    def test_health_endpoint_returns_200(self):
        async def run_test():
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            server = await start_health_server(str(port))
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(b"GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n")
                await writer.drain()
                response = await reader.read()
                writer.close()
                await writer.wait_closed()
                self.assertIn(b"HTTP/1.1 200 OK", response)
                self.assertIn(b'"status":"ok"', response)
            finally:
                server.close()
                await server.wait_closed()

        asyncio.run(run_test())

    def test_missing_port_disables_local_http_server(self):
        self.assertIsNone(asyncio.run(start_health_server(None)))


if __name__ == "__main__":
    unittest.main()
