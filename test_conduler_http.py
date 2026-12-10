"""Local HTTP regression with no production worker or outbound requests."""
import socket
import threading
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler

from main import CondulerHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *_):
        pass


class CondulerHTTPTests(unittest.TestCase):
    def test_parallel_request_with_idle_preconnection_and_exclusive_listener(self):
        with CondulerHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with self.assertRaises(OSError):
                    CondulerHTTPServer(server.server_address, Handler)
                with socket.create_connection(server.server_address, timeout=2):
                    conn = HTTPConnection(*server.server_address, timeout=2)
                    try:
                        conn.request("GET", "/")
                        response = conn.getresponse()
                        self.assertEqual((response.status, response.read()), (200, b"ok"))
                    finally:
                        conn.close()
            finally:
                server.shutdown()
                thread.join(timeout=2)
