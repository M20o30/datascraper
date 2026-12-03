"""Per-job egress control for HTTP clients and Chromium."""

import asyncio
import base64
import hmac
import ipaddress
import os
import re
import secrets
import socket
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from urllib.parse import unquote, urldefrag, urlsplit, urlunsplit

MAX_HEADERS = 32 * 1024
MAX_TRANSFER = 24 * 1024 * 1024
MAX_REQUEST_BODY = 256 * 1024
USER_AGENT = "DataScraper/0.1"
DOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class DestinationDenied(ValueError):
    pass


@dataclass(frozen=True)
class UpstreamProxy:
    host: str
    port: int
    tls: bool
    authorization: bytes | None = field(default=None, repr=False)

    @classmethod
    def from_environment(cls) -> "UpstreamProxy | None":
        configured = os.environ.get("DATASCRAPER_UPSTREAM_PROXY")
        if not configured:
            return None
        try:
            parts = urlsplit(configured)
            scheme = parts.scheme
            port = parts.port or (443 if scheme == "https" else 80)
        except ValueError:
            raise DestinationDenied("Invalid upstream proxy URL") from None
        if scheme not in {"http", "https"} or not parts.hostname or parts.path not in {"", "/"} or parts.query or parts.fragment:
            raise DestinationDenied("Expected an HTTP or HTTPS proxy URL")
        auth = None
        if parts.username is not None:
            if scheme != "https":
                raise DestinationDenied("Proxy credentials require an HTTPS upstream proxy")
            credential = f"{unquote(parts.username)}:{unquote(parts.password or '')}"
            auth = b"Basic " + base64.b64encode(credential.encode())
        return cls(parts.hostname, port, scheme == "https", auth)

    async def connect(self, address: str, port: int):
        target = f"[{address}]:{port}" if ":" in address else f"{address}:{port}"
        reader, writer = await asyncio.open_connection(self.host, self.port, ssl=True if self.tls else None, limit=MAX_HEADERS)
        try:
            writer.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n".encode())
            if self.authorization:
                writer.write(b"Proxy-Authorization: " + self.authorization + b"\r\n")
            writer.write(b"\r\n")
            await writer.drain()
            status = (await reader.readuntil(b"\r\n\r\n")).split(b"\r\n", 1)[0].split(b" ", 2)
            if len(status) < 2 or status[0] not in {b"HTTP/1.0", b"HTTP/1.1"} or status[1] != b"200":
                raise OSError("Upstream proxy refused the destination tunnel")
        except BaseException:
            writer.close()
            raise
        return reader, writer


def canonical_host(host: str) -> str:
    host = host.lower().rstrip(".").encode("idna").decode("ascii")
    try:
        return ipaddress.ip_address(host).compressed
    except ValueError:
        if len(host) > 253 or not all(DOMAIN.fullmatch(label) for label in host.split(".")):
            raise DestinationDenied("Invalid destination hostname") from None
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            raise DestinationDenied("Local destination hostname")
        return host


def normalize_url(url: str) -> str:
    if len(url) > 4096 or any(char.isspace() or ord(char) < 32 or char == "\\" for char in url):
        raise DestinationDenied("Invalid destination URL")
    try:
        parts = urlsplit(urldefrag(url)[0])
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
            raise DestinationDenied("Expected an HTTP(S) URL without credentials")
        host = canonical_host(parts.hostname)
        authority = f"[{host}]" if ":" in host else host
        if parts.port is not None and parts.port != (443 if parts.scheme == "https" else 80):
            authority = f"{authority}:{parts.port}"
        return urlunsplit((parts.scheme, authority, parts.path or "/", parts.query, ""))
    except (UnicodeError, ValueError) as exc:
        if isinstance(exc, DestinationDenied):
            raise
        raise DestinationDenied("Invalid destination URL") from None


def public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif not ip in ipaddress.ip_network("2000::/3") or ip.teredo or ip.sixtofour:
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_loopback)


@dataclass(frozen=True)
class DestinationPolicy:
    hosts: frozenset[str]
    fixture_origin: tuple[str, str, int] | None = None
    upstream: UpstreamProxy | None = None
    https_only_hosts: frozenset[str] = frozenset()
    searxng_port: int | None = None

    def validate(self, url: str) -> str:
        url = normalize_url(url)
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
        if host not in self.hosts:
            raise DestinationDenied("Destination hostname is outside the Actor allowlist")
        if self.searxng_port is not None:
            if (parts.scheme, host, port) == ("http", "127.0.0.1", self.searxng_port) and (
                (parts.path == "/search" and re.fullmatch(r"pageno=[1-9][0-9]{0,4}", parts.query))
                or (parts.path == "/robots.txt" and not parts.query)
            ):
                return url
            raise DestinationDenied("Destination is outside the configured local SearXNG API")
        if host in self.https_only_hosts and parts.scheme != "https":
            raise DestinationDenied("Image CDN destinations require HTTPS")
        if self.fixture_origin == (parts.scheme, host, port):
            return url
        if port != (443 if parts.scheme == "https" else 80):
            raise DestinationDenied("Destination port is outside the allowed HTTP(S) ports")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if "." not in host or host.rsplit(".", 1)[-1].isdigit():
                raise DestinationDenied("Expected a public DNS hostname") from None
        else:
            if not public_address(host):
                raise DestinationDenied("Destination IP is private or reserved")
        return url

    async def connect(self, url: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        parts = urlsplit(self.validate(url))
        port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
        if self.searxng_port is not None:
            return await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), timeout=5)
        fixture = self.fixture_origin == (parts.scheme, parts.hostname, port)
        loop = asyncio.get_running_loop()
        info = await loop.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
        if not info or (not fixture and any(not public_address(entry[4][0]) for entry in info)):
            raise DestinationDenied("DNS returned a private or reserved destination")
        for family, kind, protocol, _, address in info:
            if self.upstream:
                try:
                    return await asyncio.wait_for(self.upstream.connect(address[0], port), timeout=5)
                except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                    continue
            sock = socket.socket(family, kind, protocol)
            sock.setblocking(False)
            try:
                await asyncio.wait_for(loop.sock_connect(sock, address), timeout=5)
                return await asyncio.open_connection(sock=sock)
            except OSError:
                sock.close()
            except BaseException:
                sock.close()
                raise
        raise OSError("Connection to the source failed")


async def relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    remaining = MAX_TRANSFER
    while data := await asyncio.wait_for(reader.read(65536), timeout=30):
        remaining -= len(data)
        if remaining < 0:
            raise OSError("Transfer exceeded the connection limit")
        writer.write(data)
        await writer.drain()


def parse_proxy_request(raw: bytes, allow_post: bool = False) -> tuple[str, str, dict[bytes, bytes]]:
    request, *lines = raw[:-4].split(b"\r\n")
    method, target, version = request.decode("ascii").split(" ")
    methods = {"GET", "HEAD", "CONNECT", "POST"} if allow_post else {"GET", "HEAD", "CONNECT"}
    if method not in methods or version not in {"HTTP/1.0", "HTTP/1.1"}:
        raise DestinationDenied("Only read requests and HTTPS tunnels are supported")
    headers = {}
    for line in lines:
        name, value = line.split(b":", 1)
        if not re.fullmatch(rb"[!#$%&'*+.^_`|~0-9a-zA-Z-]+", name):
            raise DestinationDenied("Invalid proxy request header")
        value = value.strip(b" \t")
        if any(byte < 32 and byte != 9 or byte == 127 for byte in value):
            raise DestinationDenied("Invalid proxy request header value")
        name = name.lower()
        headers[name] = headers[name] + b", " + value if name in headers else value
    length = headers.get(b"content-length", b"0")
    if b"transfer-encoding" in headers or not re.fullmatch(rb"[0-9]{1,6}", length):
        raise DestinationDenied("Invalid request body length")
    if int(length) > (MAX_REQUEST_BODY if method == "POST" else 0):
        raise DestinationDenied("Request body exceeds the permitted limit")
    return method, target, headers


@asynccontextmanager
async def egress_proxy(policy: DestinationPolicy, *, allow_post: bool = False):
    token = secrets.token_urlsafe(24)
    auth = b"Basic " + base64.b64encode(f"datascraper:{token}".encode())
    connections: set[asyncio.Task] = set()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        connections.add(task)
        upstream = None
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=8)
            method, target, headers = parse_proxy_request(raw, allow_post)
            if not hmac.compare_digest(headers.pop(b"proxy-authorization", b""), auth):
                writer.write(b'HTTP/1.1 407 Proxy Authentication Required\r\n'
                             b'Proxy-Authenticate: Basic realm="DataScraper"\r\n'
                             b'Content-Length: 0\r\nConnection: close\r\n\r\n')
                await writer.drain()
                return
            if method == "CONNECT":
                if not re.fullmatch(r"(?:\[[0-9a-fA-F:]+\]|[a-zA-Z0-9.-]+):[0-9]+", target):
                    raise DestinationDenied("Invalid HTTPS tunnel destination")
                url = policy.validate(f"https://{target}/")
            else:
                url = policy.validate(target)
                if urlsplit(url).scheme != "http":
                    raise DestinationDenied("HTTPS requires a tunnel")
                if policy.searxng_port is not None:
                    expected = "POST" if urlsplit(url).path == "/search" else "GET"
                    if method != expected:
                        raise DestinationDenied("Unexpected method for the local SearXNG API")
            incoming, upstream = await asyncio.wait_for(policy.connect(url), timeout=12)
            if method == "CONNECT":
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                pipes = [asyncio.create_task(relay(reader, upstream)), asyncio.create_task(relay(incoming, writer))]
                try:
                    await asyncio.wait(pipes, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for pipe in pipes:
                        pipe.cancel()
                    await asyncio.gather(*pipes, return_exceptions=True)
            else:
                parts = urlsplit(url)
                path = urlunsplit(("", "", parts.path, parts.query, ""))
                body = await asyncio.wait_for(reader.readexactly(int(headers.get(b"content-length", b"0"))), timeout=8)
                excluded = {b"host", b"connection", b"proxy-connection", b"upgrade", b"content-length", b"te",
                            b"trailer", b"keep-alive"}
                excluded.update(name.strip().lower() for name in headers.get(b"connection", b"").split(b","))
                upstream.write(f"{method} {path} HTTP/1.1\r\nHost: {parts.netloc}\r\nConnection: close\r\n".encode("ascii"))
                if method == "POST":
                    upstream.write(f"Content-Length: {len(body)}\r\n".encode())
                for name, value in headers.items():
                    if name not in excluded:
                        upstream.write(name + b": " + value + b"\r\n")
                upstream.write(b"\r\n" + body)
                await upstream.drain()
                await relay(incoming, writer)
        except (ValueError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
            if upstream is None and not writer.is_closing():
                status = "470 Destination Denied" if isinstance(exc, ValueError) else "502 Source Unavailable"
                writer.write(f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
                with suppress(OSError):
                    await writer.drain()
        finally:
            if upstream is not None:
                upstream.close()
            writer.close()
            connections.discard(task)

    server = await asyncio.start_server(handle, "127.0.0.1", 0, limit=MAX_HEADERS)
    port = server.sockets[0].getsockname()[1]
    async with server:
        try:
            yield f"http://datascraper:{token}@127.0.0.1:{port}", {
                "server": f"http://127.0.0.1:{port}", "username": "datascraper", "password": token,
                "bypass": "<-loopback>",
            }
        finally:
            for task in tuple(connections):
                task.cancel()
            await asyncio.gather(*connections, return_exceptions=True)
