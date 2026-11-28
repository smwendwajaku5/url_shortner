import html
import json
import os
import re
import secrets
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


HOST = os.environ.get("SHORTENER_HOST", "127.0.0.1")
PORT = int(os.environ.get("SHORTENER_PORT", "8000"))
DATABASE_PATH = Path(
    os.environ.get("SHORTENER_DB_PATH", Path(__file__).with_name("urls.db"))
)
MAX_REQUEST_SIZE = 16_384


def initialize_database():
    with sqlite3.connect(DATABASE_PATH) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS urls (
                code TEXT PRIMARY KEY,
                destination TEXT NOT NULL
            )
            """
        )


def valid_url(value):
    if not value or any(character.isspace() for character in value):
        return False

    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme.lower() in {"http", "https"}
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and (parsed.port is None or 1 <= parsed.port <= 65535)
        )
    except ValueError:
        return False


def save_url(destination):
    with sqlite3.connect(DATABASE_PATH) as connection:
        while True:
            code = secrets.token_urlsafe(6)
            try:
                connection.execute(
                    "INSERT INTO urls (code, destination) VALUES (?, ?)",
                    (code, destination),
                )
                return code
            except sqlite3.IntegrityError:
                continue


def find_url(code):
    with sqlite3.connect(DATABASE_PATH) as connection:
        row = connection.execute(
            "SELECT destination FROM urls WHERE code = ?", (code,)
        ).fetchone()
    return row[0] if row else None


def page(content, status=200):
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>URL Shortener</title>
  <style>
    body {{ font: 16px system-ui, sans-serif; max-width: 640px; margin: 10vh auto; padding: 0 1rem; color: #172033; }}
    h1 {{ margin-bottom: .35rem; }}
    p {{ color: #536078; }}
    form {{ display: flex; gap: .6rem; margin: 1.5rem 0; }}
    input {{ flex: 1; min-width: 0; padding: .8rem; border: 1px solid #aeb8c8; border-radius: 6px; }}
    button {{ padding: .8rem 1rem; border: 0; border-radius: 6px; background: #2457d6; color: white; cursor: pointer; }}
    a {{ color: #2457d6; overflow-wrap: anywhere; }}
    .result {{ padding: 1rem; border-radius: 6px; background: #f0f5ff; }}
    @media (max-width: 480px) {{ form {{ flex-direction: column; }} }}
  </style>
</head>
<body>
  <h1>URL Shortener</h1>
  <p>Turn a long link into a short, shareable URL.</p>
  {content}
</body>
</html>"""


class ShortenerHandler(BaseHTTPRequestHandler):
    def send_text(self, body, content_type, status=200, headers=None):
        encoded = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if headers:
            for name, value in headers.items():
                self.send_header(name, value)
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/":
            content = """
  <form action="/shorten" method="post">
    <input type="url" name="url" placeholder="https://example.com/your/long/link" required>
    <button type="submit">Shorten URL</button>
  </form>
"""
            self.send_text(page(content), "text/html; charset=utf-8")
            return

        code = path.lstrip("/")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", code):
            self.send_text("Not found", "text/plain; charset=utf-8", 404)
            return

        destination = find_url(code)
        if destination is None:
            self.send_text("Not found", "text/plain; charset=utf-8", 404)
            return

        self.send_response(302)
        self.send_header("Location", destination)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        if self.path != "/shorten":
            self.send_text("Not found", "text/plain; charset=utf-8", 404)
            return

        try:
            request_size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_text("Invalid request", "text/plain; charset=utf-8", 400)
            return

        if request_size < 0 or request_size > MAX_REQUEST_SIZE:
            self.send_text("Request too large", "text/plain; charset=utf-8", 413)
            return

        content_type = self.headers.get_content_type()
        body = self.rfile.read(request_size)
        if content_type == "application/json":
            try:
                payload = json.loads(body)
            except (UnicodeDecodeError, json.JSONDecodeError):
                self.send_text("Invalid JSON", "text/plain; charset=utf-8", 400)
                return
            destination = payload.get("url") if isinstance(payload, dict) else None
        elif content_type == "application/x-www-form-urlencoded":
            form = parse_qs(body.decode("utf-8", errors="replace"))
            destination = form.get("url", [""])[0]
        else:
            self.send_text("Unsupported content type", "text/plain; charset=utf-8", 415)
            return

        if not isinstance(destination, str) or not valid_url(destination):
            message = "Enter a valid HTTP or HTTPS URL."
            content = f'<p role="alert">{message}</p><a href="/">Try again</a>'
            self.send_text(page(content, 400), "text/html; charset=utf-8", 400)
            return

        code = save_url(destination)
        short_url = f"http://{self.headers.get('Host', f'{HOST}:{PORT}')}/{code}"

        if content_type == "application/json":
            response = json.dumps({"code": code, "short_url": short_url})
            self.send_text(response, "application/json; charset=utf-8", 201)
            return

        escaped_url = html.escape(short_url, quote=True)
        escaped_destination = html.escape(destination)
        content = f"""
  <div class="result">
    <p>Your short URL:</p>
    <a href="{escaped_url}">{escaped_url}</a>
    <p>Redirects to: {escaped_destination}</p>
  </div>
  <p><a href="/">Shorten another URL</a></p>
"""
        self.send_text(page(content), "text/html; charset=utf-8")

    def log_message(self, format_string, *args):
        print(f"{self.address_string()} - {format_string % args}")


def main():
    initialize_database()
    server = ThreadingHTTPServer((HOST, PORT), ShortenerHandler)
    print(f"URL shortener running at http://{HOST}:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()