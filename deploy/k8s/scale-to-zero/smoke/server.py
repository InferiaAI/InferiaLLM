"""CPU fixture for the disposable cluster. No model or live credentials."""
import json
import socket
import ssl
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/health":
            return self.send_error(404)
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self.send_error(404)
        if self.headers.get("Authorization") != "Bearer fixture":
            return self.send_error(401)
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 1024:
            return self.send_error(400)
        message = json.loads(self.rfile.read(size))["messages"][0]["content"]
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"echo": message, "pod": socket.gethostname()}).encode())


if __name__ == "__main__":
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/tls/tls.crt", "/tls/tls.key")
    time.sleep(4)  # A cold request must wait for an actual ready endpoint.
    with ThreadingHTTPServer(("0.0.0.0", 8000), Handler) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.serve_forever()
