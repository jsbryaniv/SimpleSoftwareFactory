# Documentation
"""
Web Pages

A small web server for the pages the platform hosts itself (its chat, its board), built on Python's own HTTP server.
Each page is a route: a function that is handed a request and returns a reply, or None when the request is not its
own. The server tries its routes in order, asks for a password first when it has one, and answers 404 when no route
takes the request.

Whoever can open a page acts as the owner, so a server other machines can reach should have a password. The browser
sends it with every request (HTTP Basic), unencrypted unless something in front adds HTTPS.
"""

# Annotation imports
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Mapping, Sequence

    # A page: takes a request, returns its reply or None when the request is not for it
    Route = Callable[["PageRequest"], "PageReply | None"]

# Regular imports
import hmac
import json
import base64
import threading
import socketserver
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


# ------------------------------------
# --- Constants
# ------------------------------------

# The request methods
METHOD_GET  = "GET"
METHOD_POST = "POST"

# The content types replies are sent as
TYPE_HTML = "text/html; charset=utf-8"
TYPE_JSON = "application/json"
TYPE_TEXT = "text/plain; charset=utf-8"

# The largest request body read, in bytes
BODY_LIMIT = 200_000

# The name the browser shows when it asks for the password
REALM = "SimpleSoftwareFactory"

# Where the page the owner starts from is, so every other page can link back to it
HOME_PATH = "/home"

# The options that say where the pages are: config.toml's [web] table
OPTION_URL  = "url"    # The address the pages are reached at, for links
OPTION_HOST = "host"   # The address the pages listen on, used for links when no url is set
OPTION_PORT = "port"   # The port the pages listen on

# Where the pages listen unless told otherwise: this machine only
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


# ------------------------------------
# --- Classes
# ------------------------------------

# One request to a page
@dataclass(frozen=True, kw_only=True)
class PageRequest:
    """
    What a route is told about a request.

    --- Attributes ---
    method
        METHOD_GET or METHOD_POST.
    path
        The address's path, such as "/api/messages".
    query
        The address's query, each name with its first value.
    document
        The JSON object sent as the body, or None when there was none or it was not a JSON object.
    is_local
        True when the request comes from this machine itself (a loopback address). Actions that change things
        on the machine are refused otherwise, so a phone reading the pages cannot start them.
    """

    method   : str
    path     : str
    query    : Dict[str, str]
    document : Dict[str, object] | None = None
    is_local : bool = False


# The addresses that mean this machine itself
LOCAL_ADDRESSES = ("127.0.0.1", "::1", "::ffff:127.0.0.1")

# Headers a reverse proxy or a tunnel adds to a request it passes on (Tailscale serve adds Tailscale-* ones). A request
# carrying any of them came in through something else, so it is not treated as this machine's own
PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded")
PROXY_HEADER_PREFIXES = ("tailscale-",)


# Tell whether a client address is this machine
def is_local_address(address: str) -> bool:
    """Return True for a loopback client address (IPv4 127.x, IPv6 ::1, or the IPv4-mapped form)."""
    return address in LOCAL_ADDRESSES or address.startswith("127.")


# Tell whether a request came straight from this machine
def is_local_request(address: str, header_names: Iterable[str]) -> bool:
    """
    Return True only for a request that reached the pages directly from this machine: a loopback client address and
    none of the proxy or forwarding headers (any Tailscale-* one included). Header names are compared in lower case.
    """
    names = [name.lower() for name in header_names]
    if any(name in PROXY_HEADERS or name.startswith(PROXY_HEADER_PREFIXES) for name in names):
        return False
    return is_local_address(address)


# One reply from a page
@dataclass(frozen=True, kw_only=True)
class PageReply:
    """
    What a route answers.

    --- Attributes ---
    body
        The bytes to send.
    content_type
        What they are.
    status
        The HTTP status.
    """

    body         : bytes
    content_type : str = TYPE_HTML
    status       : int = 200


# The server itself
class PageServer(ThreadingHTTPServer):
    """A threaded HTTP server that starts at once: it skips the lookup of this machine's own name, which the
    standard server makes when it binds and which can take many seconds."""

    # Handler threads end with the process
    daemon_threads = True

    # Bind without looking up the machine's name
    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name = str(self.server_address[0])
        self.server_port = int(self.server_address[1])


# ------------------------------------
# --- Functions
# ------------------------------------

# Build a JSON reply
def reply_json(document: Dict[str, object], *, status: int = 200) -> PageReply:
    """Return a reply that carries a JSON object."""
    reply = PageReply(body=json.dumps(document).encode(), content_type=TYPE_JSON, status=status)
    return reply


# Build a reply that says what was wrong
def reply_error(text: str, *, status: int = 400) -> PageReply:
    """Return a JSON reply with an `error` line, for a request that could not be done."""
    reply = reply_json({"error": text}, status=status)
    return reply


# Find the address the pages are reached at
def get_pages_url(options: Mapping[str, Any]) -> str:
    """Return the address links to the pages start with: the `url` option, or the host and port the pages listen on."""
    host = options.get(OPTION_HOST, DEFAULT_HOST)
    port = options.get(OPTION_PORT, DEFAULT_PORT)
    url = str(options.get(OPTION_URL, f"http://{host}:{port}")).rstrip("/")
    return url


# Check a request's password
def is_password_right(header: str, password: str) -> bool:
    """
    Say whether a request may be served.

    --- Arguments ---
    header
        The request's Authorization header, or "" when it has none.
    password
        The password to match, under any user name. Empty lets every request through.
    --- Returns ---
        True when there is no password, or the header carries it.
    """

    # No password: open
    if password == "":
        return True

    # Read the password the browser sent
    given = ""
    if header.startswith("Basic "):
        try:
            given = base64.b64decode(header[6:]).decode().partition(":")[2]
        except ValueError:
            given = ""
    is_right = hmac.compare_digest(given.encode(), password.encode())

    # Return output
    return is_right


# Answer one request from the routes
def answer(request: PageRequest, routes: Sequence[Route]) -> PageReply:
    """
    Return the first route's reply to a request, or a 404 when none takes it.

    --- Arguments ---
    request
        The request.
    routes
        The pages, tried in order.
    --- Returns ---
        The reply to send.
    """

    # Try each route
    for route in routes:
        reply = route(request)
        if reply is not None:
            return reply
    missing = PageReply(body=b"Not found.", content_type=TYPE_TEXT, status=404)

    # Return output
    return missing


# Start serving pages
def start_pages(routes: Sequence[Route], *, host: str, port: int, password: str = "") -> PageServer:
    """
    Start a server for some pages, in a thread of its own.

    --- Arguments ---
    routes
        The pages, tried in order for each request.
    host
        The address to listen on.
    port
        The port to listen on; 0 picks a free one.
    password
        The password the browser must give. Empty leaves the pages open.
    --- Returns ---
        The running server: `server_address[1]` is its port, and `shutdown()` then `server_close()` stop it.
    """

    # The handler, closed over these pages
    class PageHandler(BaseHTTPRequestHandler):
        """Answers one request."""

        # Stay quiet: the log is for whoever started the server
        def log_message(self, format: str, *arguments: object) -> None:  # noqa: A002
            return

        # Send a reply
        def send(self, reply: PageReply) -> None:
            self.send_response(reply.status)
            self.send_header("Content-Type", reply.content_type)
            self.send_header("Content-Length", str(len(reply.body)))
            self.send_header("Cache-Control", "no-store")
            if reply.status == 401:
                self.send_header("WWW-Authenticate", f'Basic realm="{REALM}"')
            self.end_headers()
            self.wfile.write(reply.body)

        # Read the request, check its password, and answer it
        def handle_method(self, method: str) -> None:
            length_text = self.headers.get("Content-Length", "0")
            length = min(int(length_text) if length_text.isdigit() else 0, BODY_LIMIT)
            body = self.rfile.read(length) if length > 0 else b""
            if not is_password_right(self.headers.get("Authorization", ""), password):
                self.send(PageReply(body=b"Password needed.", content_type=TYPE_TEXT, status=401))
                return
            try:
                document = json.loads(body) if body else None
            except ValueError:
                document = None
            address = urlparse(self.path)
            request = PageRequest(
                method=method,
                path=address.path,
                query={name: values[0] for name, values in parse_qs(address.query).items()},
                document=document if isinstance(document, dict) else None,
                is_local=is_local_request(self.client_address[0], self.headers.keys()),
            )
            self.send(answer(request, routes))

        # The two methods pages use
        def do_GET(self) -> None:  # noqa: N802
            self.handle_method(METHOD_GET)
        def do_POST(self) -> None:  # noqa: N802
            self.handle_method(METHOD_POST)

    # Start it
    server = PageServer((host, port), PageHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    # Return output
    return server


# ------------------------------------
# --- Test
# ------------------------------------

# Define test
def test_file() -> None:
    """Module-level smoke test. Serves two pages on a free local port, for the length of the test."""

    # Import test tools
    import urllib.error
    import urllib.request
    from typing import Tuple

    # Two pages: one greets, one echoes what it is sent
    def greet(request: PageRequest) -> PageReply | None:
        if request.method != METHOD_GET or request.path != "/":
            return None
        return PageReply(body=f"Hello, {request.query.get('name', 'you')}.".encode())
    def echo(request: PageRequest) -> PageReply | None:
        if request.method != METHOD_POST or request.path != "/api/echo":
            return None
        if request.document is None:
            return reply_error("Send a JSON object.")
        return reply_json({"got": request.document})
    def local(request: PageRequest) -> PageReply | None:
        if request.path != "/api/local":
            return None
        return reply_json({"local": request.is_local})
    routes = [greet, echo, local]

    # Routes are tried in order, and a request nobody takes is a 404
    assert answer(PageRequest(method=METHOD_GET, path="/", query={}), routes).body == b"Hello, you."
    assert answer(PageRequest(method=METHOD_GET, path="/nothing", query={}), routes).status == 404

    # A client on this machine is local; a phone on the network is not
    assert is_local_address("127.0.0.1") and is_local_address("::1") and is_local_address("::ffff:127.0.0.1")
    assert not is_local_address("192.168.1.20") and not is_local_address("10.0.0.5")

    # A request is local only when it comes straight from loopback with no proxy or forwarding header: each one, any
    # Tailscale-* header, and a request from another address are all refused
    assert is_local_request("127.0.0.1", ["Host", "Content-Length"])
    for header in ["X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded", "Tailscale-User-Login",
                   "tailscale-funnel", "TAILSCALE-USER-NAME"]:
        assert not is_local_request("127.0.0.1", ["Host", header]), header
    assert not is_local_request("192.168.1.20", ["Host"]) and not is_local_request("100.64.0.9", ["Host"])

    # Links start with the address the owner reaches the pages at, or else with where they listen
    assert get_pages_url({}) == "http://127.0.0.1:8765" and get_pages_url({OPTION_PORT: 9000}) == "http://127.0.0.1:9000"
    assert get_pages_url({OPTION_URL: "https://pages.example/"}) == "https://pages.example"

    # A password is matched under any user name; none lets everything through
    def make_header(password: str) -> str:
        return "Basic " + base64.b64encode(f"ada:{password}".encode()).decode()
    assert is_password_right("", "") and is_password_right(make_header("tulips"), "tulips")
    assert not is_password_right("", "tulips") and not is_password_right(make_header("roses"), "tulips")
    assert not is_password_right("Basic not-base64!", "tulips")

    # Over HTTP: the pages answer, with their query and their JSON
    def call(port: int, address: str, data: bytes | None = None, *, password: str | None = None,
             headers: Dict[str, str] | None = None) -> Tuple[int, bytes]:
        request = urllib.request.Request(f"http://127.0.0.1:{port}{address}", data=data)
        if password is not None:
            request.add_header("Authorization", make_header(password))
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()
    server = start_pages(routes, host="127.0.0.1", port=0)
    port = int(server.server_address[1])
    assert call(port, "/?name=Ada") == (200, b"Hello, Ada.")
    assert call(port, "/api/echo", b'{"n": 1}') == (200, b'{"got": {"n": 1}}')
    assert call(port, "/api/echo", b"not json")[0] == 400 and call(port, "/api/echo", b"[1]")[0] == 400
    assert call(port, "/nothing")[0] == 404

    # A request straight from this machine is local; one that a proxy passed on is not, whatever its address
    assert call(port, "/api/local", b"{}") == (200, b'{"local": true}')
    for proxied in [{"X-Forwarded-For": "100.64.0.9"}, {"Tailscale-User-Login": "owner"}, {"Forwarded": "for=1.2.3.4"}]:
        assert call(port, "/api/local", b"{}", headers=proxied) == (200, b'{"local": false}'), proxied
    server.shutdown()
    server.server_close()

    # With a password, nothing is served without it
    locked = start_pages(routes, host="127.0.0.1", port=0, password="tulips")
    port = int(locked.server_address[1])
    assert call(port, "/")[0] == 401 and call(port, "/", password="roses")[0] == 401
    assert call(port, "/api/echo", b'{"n": 1}')[0] == 401
    assert call(port, "/", password="tulips") == (200, b"Hello, you.")
    locked.shutdown()
    locked.server_close()

    # Done
    print(f"All tests passed for {__file__}")
    return

# Run test when executed directly
if __name__ == "__main__":
    test_file()
