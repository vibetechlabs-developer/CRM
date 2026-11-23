"""
Lightweight Mock WhatsApp Meta Cloud API Server for Staging and Load Testing.
Implements:
  - POST /v{version}/{phone_id}/messages (Outbound message capture)
  - GET /webhook (Meta verification handshake)
  - POST /webhook (Inbound message webhook receiver)
  - GET /health (Health probe)
  - GET /messages (Inspect captured messages for test assertions)
  - DELETE /messages (Clear captured message log)

Zero external dependencies - runs on Python stdlib http.server.
"""
import json
import re
import sys
import uuid
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

CAPTURED_MESSAGES = []

MESSAGES_PATH_REGEX = re.compile(r"^/v[\d\.]+/([^/]+)/messages$")


class MockWhatsAppHandler(BaseHTTPRequestHandler):
    server_version = "MockWhatsApp/1.0"

    def _set_headers(self, status=200, content_type="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    def do_OPTIONS(self):
        self._set_headers(200)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/health":
            self._set_headers(200)
            self.wfile.write(json.dumps({"status": "healthy", "service": "mock-whatsapp"}).encode("utf-8"))
            return

        if path == "/messages":
            self._set_headers(200)
            self.wfile.write(json.dumps({"count": len(CAPTURED_MESSAGES), "messages": CAPTURED_MESSAGES}).encode("utf-8"))
            return

        # Meta Webhook Verification Handshake
        if path == "/webhook" or path.endswith("/webhook"):
            mode = query.get("hub.mode", [""])[0]
            token = query.get("hub.verify_token", [""])[0]
            challenge = query.get("hub.challenge", [""])[0]

            if mode == "subscribe" and challenge:
                self._set_headers(200, content_type="text/plain")
                self.wfile.write(challenge.encode("utf-8"))
                return
            else:
                self._set_headers(403, content_type="text/plain")
                self.wfile.write(b"Verification failed")
                return

        self._set_headers(404)
        self.wfile.write(json.dumps({"error": "Not Found", "path": path}).encode("utf-8"))

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        content_length = int(self.headers.get("Content-Length", 0))
        raw_body = self.rfile.read(content_length) if content_length > 0 else b""

        try:
            body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except Exception:
            body = {"raw": raw_body.decode("utf-8", errors="replace")}

        # Outbound Messages Endpoint: /v{version}/{phone_id}/messages
        match = MESSAGES_PATH_REGEX.match(path)
        if match:
            phone_id = match.group(1)
            msg_id = f"wamid.{uuid.uuid4().hex}"
            recipient = body.get("to", "unknown")

            record = {
                "id": msg_id,
                "phone_id": phone_id,
                "recipient": recipient,
                "type": body.get("type", "text"),
                "payload": body,
                "headers": dict(self.headers),
            }
            CAPTURED_MESSAGES.append(record)

            response_data = {
                "messaging_product": "whatsapp",
                "contacts": [
                    {
                        "input": recipient,
                        "wa_id": recipient,
                    }
                ],
                "messages": [
                    {
                        "id": msg_id,
                    }
                ],
            }
            self._set_headers(200)
            self.wfile.write(json.dumps(response_data).encode("utf-8"))
            return

        # Inbound Webhook Endpoint
        if path == "/webhook" or path.endswith("/webhook"):
            self._set_headers(200)
            self.wfile.write(json.dumps({"status": "EVENT_RECEIVED"}).encode("utf-8"))
            return

        self._set_headers(404)
        self.wfile.write(json.dumps({"error": "Not Found", "path": path}).encode("utf-8"))

    def do_DELETE(self):
        parsed = urlparse(self.path)
        if parsed.path == "/messages":
            CAPTURED_MESSAGES.clear()
            self._set_headers(200)
            self.wfile.write(json.dumps({"status": "cleared"}).encode("utf-8"))
            return

        self._set_headers(404)
        self.wfile.write(json.dumps({"error": "Not Found"}).encode("utf-8"))

    def log_message(self, format, *args):
        # Override to suppress default stderr noise during high-throughput tests
        pass


def run_server(port=8080, host="0.0.0.0"):
    server_address = (host, port)
    httpd = HTTPServer(server_address, MockWhatsAppHandler)
    print(f"[*] Mock WhatsApp Server listening on http://{host}:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[*] Shutting down Mock WhatsApp Server...")
        httpd.server_close()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    run_server(port=port)
