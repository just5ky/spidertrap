#!/usr/bin/env python3
"""Spidertrap: a low-cost tarpit for AI crawlers, scanners and recon tools.

Holds connections open by drip-feeding endless, plausible, deterministic content,
lures scanners to fake-juicy paths and logs structured JSONL about every visitor.
Defensive honeypot use only. Every setting is also an env var, SPIDERTRAP_<NAME>.
"""

import argparse
import asyncio
import hashlib
import hmac
import html
import http
import ipaddress
import json
import os
import random
import re
import signal
import socket
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from email.utils import formatdate
from pathlib import Path
from urllib.parse import quote, unquote
from urllib.request import urlopen
import mmap
import shutil
import struct
import tempfile
from functools import lru_cache

OPTS = (  # (name, type, default): env SPIDERTRAP_<NAME>, flag --<name-with-dashes>
    ("host", str, "0.0.0.0"),
    ("port", int, 8080),
    ("delay_ms", int, 350),
    ("drip_bytes", int, 32),
    ("drip_interval_ms", int, 250),
    ("links_min", int, 5),
    ("links_max", int, 50),
    ("file", str, None),
    ("log_file", str, "/log/spidertrap.log"),
    ("max_conn", int, 1000),
    ("max_conn_per_ip", int, 20),
    ("secret", str, "spidertrap"),
    ("metrics_port", int, 0),
    ("server_header", str, "nginx"),
    ("max_body", int, 10485760),
    ("keepalive_max", int, 100),
    ("geoip_dir", str, "/geoip"),
)
MAX_HEAD, MAX_PATH = 8192, 2048  # request head bytes (431) / request target chars (414)
READ_TIMEOUT, WRITE_TIMEOUT, MAX_REQ_BODY = 15, 30, 65536
FIELDS = ("ts", "ip", "method", "path", "http_version", "host", "ua", "referer",
          "status", "bytes", "held_ms", "class", "lure", "country", "city", "asn", "asn_org")
CLASSES = ("ai", "scanner", "search", "tool", "unknown")
UA_CLASSES = (
    ("ai", ("gptbot", "chatgpt-user", "oai-searchbot", "claudebot", "claude-web", "claude-user",
            "anthropic-ai", "perplexitybot", "perplexity-user", "ccbot", "bytespider", "amazonbot",
            "google-extended", "applebot-extended", "meta-externalagent", "meta-externalfetcher",
            "cohere-ai", "diffbot", "imagesiftbot", "timpibot", "omgili")),
    ("scanner", ("nikto", "sqlmap", "nmap", "masscan", "zgrab", "nuclei", "gobuster", "dirbuster",
                 "dirb/", "ffuf", "wfuzz", "wpscan", "acunetix", "burp", "nessus", "openvas",
                 "arachni", "w3af", "whatweb")),
    ("search", ("googlebot", "bingbot", "msnbot", "duckduckbot", "baiduspider", "yandexbot",
                "slurp", "sogou", "applebot")),
    ("tool", ("curl", "wget", "python-requests", "python-urllib", "aiohttp", "go-http-client",
              "httpx", "libwww-perl", "okhttp", "node-fetch", "axios", "scrapy")),
)
WORDS = tuple("""account analytics archive article backup billing blog browser budget calendar career
catalog channel checkout cloud community company contact content course customer dashboard database
delivery design developer digital discount document download education engine enterprise event feature
feedback finance forum gallery growth guide hardware health history industry insight inventory journal
knowledge launch library market media member network news office order partner platform policy
portfolio premium press product project quality report research resource review security service
shipping software solution sports status storage strategy student support survey system team technology
template ticket training update video warehouse webinar workflow""".split())
PATTERNS = (
    lambda r: f"/blog/{r.randint(2015, 2025)}/{slug(r)}.html",
    lambda r: f"/products/{r.randbytes(2).hex()}",
    lambda r: f"/docs/{r.choice(WORDS)}/{slug(r)}",
    lambda r: f"/category/{r.choice(WORDS)}/page/{r.randint(1, 99)}",
    lambda r: f"/news/{r.randint(2015, 2025)}/{r.randint(1, 12):02d}/{slug(r)}",
    lambda r: f"/user/{r.randbytes(3).hex()}/{r.choice(WORDS)}",
)
LURE_PATHS = ("/.env", "/.git/config", "/wp-login.php", "/wp-admin/", "/xmlrpc.php", "/phpmyadmin/",
              "/admin/", "/server-status", "/actuator/env", "/api/v1/users", "/backup.sql",
              "/backup.zip", "/config.json")
LURE_KEYS = {p.rstrip("/"): p for p in LURE_PATHS}
HTML, TEXT, JSON = "text/html; charset=utf-8", "text/plain; charset=utf-8", "application/json"
FAKE_PW, FAKE_KEY = "not-a-real-password", "FAKE-not-a-real-key"  # lure content is bogus on purpose


def login(title):
    return (f'<!DOCTYPE html><html><head><title>{title}</title></head><body><h1>{title}</h1>'
            '<form method="post"><input name="user"><input name="pass" type="password">'
            '<button>Sign in</button></form></body></html>')


FAKE = {  # fixed-content lures keyed by path without trailing slash
    "/.env": (TEXT, f"APP_ENV=production\nDB_HOST=10.0.0.5\nDB_USER=admin\nDB_PASSWORD={FAKE_PW}\n"
                    f"AWS_SECRET_ACCESS_KEY={FAKE_KEY}\n"),
    "/.git/config": (TEXT, "[core]\n\trepositoryformatversion = 0\n\tbare = false\n[remote \"origin\"]\n"
                           f"\turl = https://deploy:{FAKE_PW}@git.example.invalid/app.git\n"),
    "/wp-login.php": (HTML, login("Log In")),
    "/wp-admin": (HTML, login("Log In")),
    "/xmlrpc.php": (TEXT, "XML-RPC server accepts POST requests only."),
    "/phpmyadmin": (HTML, login("phpMyAdmin")),
    "/admin": (HTML, login("Administration")),
    "/server-status": (HTML, "<html><head><title>Apache Status</title></head><body>"
                             "<h1>Apache Server Status for localhost</h1><p>Server Version: Apache/2.4.58 (Ubuntu)"
                             "</p><p>Current Time: Mon, 01 Jan 2024 00:00:00 GMT</p>"
                             "<p>4 requests currently being processed, 6 idle workers</p></body></html>"),
    "/actuator/env": (JSON, json.dumps({"activeProfiles": ["prod"], "propertySources": [{
        "name": "systemEnvironment", "properties": {"DB_PASSWORD": {"value": FAKE_PW}}}]})),
    "/api/v1/users": (JSON, json.dumps([
        {"id": 1, "email": "admin@example.invalid", "role": "admin", "api_key": FAKE_KEY},
        {"id": 2, "email": "user@example.invalid", "role": "user", "api_key": FAKE_KEY}])),
    "/config.json": (JSON, json.dumps({"db": {"host": "10.0.0.5", "user": "admin", "password": FAKE_PW},
                                       "api_key": FAKE_KEY})),
}
DECOYS = {".sql": "application/sql", ".zip": "application/zip", ".tar.gz": "application/gzip",
          ".tgz": "application/gzip", ".bak": "application/octet-stream",
          ".7z": "application/x-7z-compressed", ".env": TEXT, ".db": "application/vnd.sqlite3"}
HOST_RE = re.compile(r"(\[[0-9a-fA-F:.]+\]|[A-Za-z0-9.-]{1,253})(:\d{1,5})?")
SITEMAP_RE = re.compile(r"/sitemap-\d{1,9}\.xml")
URL_SAFE = "/?=&:#%@+~,;"
XML_NS = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'
esc = html.escape


def slug(r):
    return "-".join(r.choices(WORDS, k=r.randint(2, 4)))


def words(r, k):
    return " ".join(r.choices(WORDS, k=k))


def sentence(r):
    return words(r, r.randint(6, 14)).capitalize() + "."


def seeded(secret, path):
    """Local RNG, same path -> same stream."""
    return random.Random(hmac.new(secret.encode(), path.encode(), hashlib.sha256).digest())


def classify(ua, lure):
    ua = (ua or "").lower()
    for cls, names in UA_CLASSES:
        if (cls == "scanner" and lure) or any(n in ua for n in names):
            return cls
    return "unknown"


class Junk:
    """Lazy bytes-like of `n` seeded junk bytes; only sliced front to back."""

    def __init__(self, rng, n):
        self.rng, self.n = rng, n

    def __len__(self):
        return self.n

    def __getitem__(self, s):
        return self.rng.randbytes(min(s.stop, self.n) - s.start)


class Bad(Exception):
    def __init__(self, status, method=None, path=None):
        self.status, self.method, self.path = status, method, path


async def read_head(r):
    """Parse request line + headers; raises Bad(400/414/431)."""
    try:
        line = await r.readuntil(b"\n")
    except asyncio.LimitOverrunError:
        raise Bad(414)
    parts = line.decode("latin-1").split()
    if len(parts) != 3 or not parts[2].startswith("HTTP/"):
        raise Bad(400)
    method, target, ver = parts
    if len(target) > MAX_PATH:
        raise Bad(414, method, target[:MAX_PATH])
    total, h = len(line), {}
    while True:
        try:
            line = await r.readuntil(b"\n")
        except asyncio.LimitOverrunError:
            raise Bad(431, method, target)
        total += len(line)
        if total > MAX_HEAD:
            raise Bad(431, method, target)
        if not line.strip():
            return method, target, ver, h
        k, _, v = line.decode("latin-1").partition(":")
        h[k.strip().lower()] = v.strip()


GEO_URL = "https://github.com/P3TERX/GeoLite.mmdb/releases/latest/download/GeoLite2-%s.mmdb"
GEO_NAMES = ("City", "ASN", "Country")
GEO_LABELS = 200  # distinct country/asn metric labels before folding into "other"
MMDB_MARKER = b"\xab\xcd\xefMaxMind.com"


def mmdb_decode(buf, o, base, budget, depth=0):
    """Decode one MaxMind DB data-section value at `o`; returns (value, next_offset). Raises on corruption."""
    budget[0] -= 1
    if depth > 16 or budget[0] < 0:
        raise ValueError("too deep or too large")
    c = buf[o]
    o += 1
    t = c >> 5
    if t == 1:  # pointer
        ss = (c >> 3) & 3
        raw = buf[o:o + ss + 1]
        if len(raw) != ss + 1:
            raise ValueError("truncated")
        v = int.from_bytes(raw, "big") + (((c & 7) << (8 * (ss + 1))) if ss < 3 else 0) + (0, 2048, 526336, 0)[ss]
        return mmdb_decode(buf, base + v, base, budget, depth + 1)[0], o + ss + 1
    if t == 0:
        t = 7 + buf[o]
        o += 1
    n = c & 31
    if n >= 29:
        raw = buf[o:o + n - 28]
        if len(raw) != n - 28:
            raise ValueError("truncated")
        n = int.from_bytes(raw, "big") + (29, 285, 65821)[n - 29]
        o += len(raw)
    if t == 14:
        return n != 0, o
    if t in (7, 11):
        out = {} if t == 7 else []
        for _ in range(n):
            if t == 7:
                k, o = mmdb_decode(buf, o, base, budget, depth + 1)
                out[k], o = mmdb_decode(buf, o, base, budget, depth + 1)
            else:
                v, o = mmdb_decode(buf, o, base, budget, depth + 1)
                out.append(v)
        return out, o
    raw = buf[o:o + n]
    if len(raw) != n:
        raise ValueError("truncated")
    if t == 2:
        v = raw.decode("utf-8")
    elif t == 4:
        v = bytes(raw)
    elif t in (5, 6, 9, 10):
        v = int.from_bytes(raw, "big")
    elif t == 8:
        v = int.from_bytes(raw, "big", signed=n == 4)
    elif t in (3, 15) and n == (8 if t == 3 else 4):
        v = struct.unpack(">d" if t == 3 else ">f", raw)[0]
    else:
        raise ValueError("bad type")
    return v, o + n


class MMDB:
    """Minimal read-only MaxMind DB reader (mmap). Open raises on a bad file; get() returns None on any error."""

    def __init__(self, path):
        with open(path, "rb") as f:
            self.buf = buf = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            end = buf.rfind(MMDB_MARKER, max(0, len(buf) - 131072))
            if end < 0:
                raise ValueError("not an mmdb file")
            m = mmdb_decode(buf, end + len(MMDB_MARKER), end + len(MMDB_MARKER), [10000])[0]
            self.nodes, self.rs, self.ver = m["node_count"], m["record_size"], m["ip_version"]
            if self.rs not in (24, 28, 32) or self.ver not in (4, 6) or not isinstance(self.nodes, int):
                raise ValueError("unsupported mmdb")
            self.nb = self.rs // 4
            self.tree = self.nodes * self.nb
            self.end = end
            if self.tree + 16 > end:
                raise ValueError("truncated search tree")
            node = 0
            for _ in range(96 if self.ver == 6 else 0):  # IPv4 lives at ::/96
                if node >= self.nodes:
                    break
                node = self.record(node, 0)
            self.v4 = node
        except Exception:
            buf.close()
            raise

    def record(self, node, bit):
        b = self.buf[node * self.nb:(node + 1) * self.nb]
        if self.rs == 28:
            if bit:
                return ((b[3] & 15) << 24) | int.from_bytes(b[4:7], "big")
            return ((b[3] >> 4) << 24) | int.from_bytes(b[0:3], "big")
        n = self.rs // 8
        return int.from_bytes(b[bit * n:(bit + 1) * n], "big")

    def get(self, ip):
        try:
            a = ipaddress.ip_address(ip)
            a = getattr(a, "ipv4_mapped", None) or a
            p = a.packed
            if len(p) == 16 and self.ver == 4:
                return None
            node = self.v4 if len(p) == 4 else 0
            for i in range(len(p) * 8):
                if node >= self.nodes:
                    break
                node = self.record(node, (p[i >> 3] >> (7 - (i & 7))) & 1)
            if node <= self.nodes:
                return None
            off = self.tree + node - self.nodes
            if off >= self.end:
                return None
            return mmdb_decode(self.buf, off, self.tree + 16, [10000])[0]
        except Exception:  # hostile/corrupt file or bad IP: treat as unknown
            return None


def dig(d, *keys, typ):
    for k in keys:
        d = d.get(k) if isinstance(d, dict) else None
    return d if isinstance(d, typ) else None


class GeoIP:
    """Country/city (City preferred over Country) and ASN lookups from whichever GeoLite2 files exist."""

    def __init__(self, d):
        self.loc = self.asn = None
        for attr, names in (("loc", ("City", "Country")), ("asn", ("ASN",))):
            for n in names:
                p = os.path.join(d, f"GeoLite2-{n}.mmdb")
                if os.path.exists(p):
                    try:
                        setattr(self, attr, MMDB(p))
                        break
                    except Exception as e:
                        print(f"spidertrap: geoip: skipping {p}: {e}", file=sys.stderr)

    def lookup(self, ip):
        out = {}
        r = self.loc.get(ip) if self.loc else None
        out["country"] = dig(r, "country", "iso_code", typ=str) or dig(r, "registered_country", "iso_code", typ=str)
        out["city"] = dig(r, "city", "names", "en", typ=str)
        r = self.asn.get(ip) if self.asn else None
        out["asn"] = dig(r, "autonomous_system_number", typ=int)
        out["asn_org"] = dig(r, "autonomous_system_organization", typ=str)
        return out


def geoip_update(d):
    """Download the GeoLite2 files into `d`; returns an error string or None."""
    for n in GEO_NAMES:
        tmp = None
        try:
            os.makedirs(d, exist_ok=True)
            with urlopen(GEO_URL % n, timeout=60) as r, tempfile.NamedTemporaryFile(dir=d, prefix=".dl-", delete=False) as f:
                tmp = f.name
                shutil.copyfileobj(r, f)
            MMDB(tmp).buf.close()  # reject truncated/garbage downloads
            os.chmod(tmp, 0o644)
            os.replace(tmp, os.path.join(d, f"GeoLite2-{n}.mmdb"))
            print(f"spidertrap: geoip: updated GeoLite2-{n}.mmdb", file=sys.stderr)
        except Exception as e:
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)
            return f"spidertrap: geoip update failed for GeoLite2-{n}: {e}"


class Trap:
    def __init__(self, cfg):
        self.cfg = cfg
        self.urls = None
        if cfg.file:
            try:
                lines = [x.strip() for x in Path(cfg.file).read_text("utf-8", "replace").splitlines()]
                self.urls = tuple(x for x in lines if x) or None
            except OSError:
                pass
            if not self.urls:
                print("spidertrap: URL file unreadable or empty, generating links", file=sys.stderr)
        try:
            self.logf = open(cfg.log_file, "a", buffering=1, encoding="utf-8")
        except OSError:  # directory missing or unwritable: stdout only
            self.logf = None
        self.active, self.per_ip, self.tasks = 0, Counter(), set()
        self.req, self.lures, self.rejected, self.held = Counter(), 0, 0, 0.0
        self.by_country, self.by_asn = Counter(), Counter()
        geo = GeoIP(cfg.geoip_dir)
        self.geo = lru_cache(4096)(geo.lookup) if geo.loc or geo.asn else None  # per-IP cache: one lookup per client, not per request
        self.ips = set()  # shortcut: unbounded, fine unless flooded from millions of IPs
        self.server = self.mserver = None

    # ---- lifecycle ----
    async def start(self):
        c = self.cfg
        self.server = await asyncio.start_server(self.handle, c.host, c.port, limit=MAX_HEAD)
        self.port = self.server.sockets[0].getsockname()[1]
        if c.metrics_port:
            self.mserver = await asyncio.start_server(self.metrics, "127.0.0.1", c.metrics_port, limit=MAX_HEAD)

    async def close(self):
        for s in (self.server, self.mserver):
            if s:
                s.close()
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.logf:
            self.logf.close()

    # ---- logging / metrics ----
    def log(self, rec, t0=None):
        rec = {**dict.fromkeys(FIELDS), **rec, "ts": datetime.now(timezone.utc).isoformat(
            timespec="milliseconds").replace("+00:00", "Z"), "held_ms": int((time.monotonic() - t0) * 1000) if t0 else 0}
        self.ips.add(rec["ip"])
        self.held += rec["held_ms"] / 1000
        if rec["class"] == "rejected":
            self.rejected += 1
        else:
            self.req[rec["class"]] += 1
            self.lures += rec["lure"] is not None
            for c, v in ((self.by_country, rec["country"]), (self.by_asn, rec["asn"])):
                if v is not None:
                    c[v if v in c or len(c) < GEO_LABELS else "other"] += 1
        line = json.dumps(rec, separators=(",", ":"))
        print(line, flush=True)
        if self.logf:
            self.logf.write(line + "\n")

    def metrics_text(self):
        out = [f'spidertrap_requests_total{{class="{k}"}} {self.req[k]}' for k in CLASSES]
        out += [f"spidertrap_lure_hits_total {self.lures}", f"spidertrap_active_connections {self.active}",
                f"spidertrap_unique_ips {len(self.ips)}", f"spidertrap_held_seconds_total {self.held:.3f}",
                f"spidertrap_rejected_total {self.rejected}"]
        out += [f"spidertrap_requests_by_country_total{{country={json.dumps(k)}}} {v}" for k, v in self.by_country.items()]
        out += [f'spidertrap_requests_by_asn_total{{asn="{k}"}} {v}' for k, v in self.by_asn.items()]
        return "\n".join(out) + "\n"

    async def metrics(self, r, w):
        try:
            _, target, _, _ = await asyncio.wait_for(read_head(r), READ_TIMEOUT)
            ok = target.split("?")[0] == "/metrics"
            body = (self.metrics_text() if ok else "not found\n").encode()
            w.write(b"HTTP/1.0 %s\r\nContent-Type: text/plain; version=0.0.4\r\nContent-Length: %d\r\n\r\n%s"
                    % (b"200 OK" if ok else b"404 Not Found", len(body), body))
            await asyncio.wait_for(w.drain(), WRITE_TIMEOUT)
        except (Bad, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
            pass
        finally:
            w.close()

    # ---- connection handling ----
    async def handle(self, r, w):
        c, ip = self.cfg, w.get_extra_info("peername")[0]
        # shortcut: behind a proxy every peer is the proxy, so only the global cap applies
        if self.active >= c.max_conn or (not c.trust_proxy and self.per_ip[ip] >= c.max_conn_per_ip):
            self.log({"ip": ip, "class": "rejected", "status": 0, "bytes": 0})
            w.close()
            return
        self.active += 1
        self.per_ip[ip] += 1
        self.tasks.add(asyncio.current_task())
        try:
            for i in range(c.keepalive_max):
                if not await self.serve_one(r, w, ip, i == c.keepalive_max - 1):
                    break
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
            pass  # client gone, idle/read/write timeout
        finally:
            self.active -= 1
            self.per_ip[ip] -= 1
            if not self.per_ip[ip]:
                del self.per_ip[ip]
            self.tasks.discard(asyncio.current_task())
            w.close()

    async def serve_one(self, r, w, ip, last):
        t0 = time.monotonic()
        rec = {"ip": ip, "status": 0, "bytes": 0, "class": "unknown"}
        try:
            try:
                method, target, ver, h = await asyncio.wait_for(read_head(r), READ_TIMEOUT)
            except Bad as e:
                rec.update(method=e.method, path=e.path)
                await self.reply(w, rec, e.status, "text/plain", http.HTTPStatus(e.status).phrase.encode(), False, False)
                return False
            if self.cfg.trust_proxy:
                try:
                    rec["ip"] = str(ipaddress.ip_address(h.get("x-forwarded-for", "").split(",")[0].strip()))
                except ValueError:
                    pass
            conn = h.get("connection", "").lower()
            keep = ("close" not in conn) if ver == "HTTP/1.1" else ("keep-alive" in conn)
            keep = keep and not last
            try:  # drain the body so keep-alive stays in sync; chunked/oversized -> close
                n = int(h.get("content-length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > MAX_REQ_BODY or "transfer-encoding" in h:
                keep = False
            elif n:
                await asyncio.wait_for(r.readexactly(n), READ_TIMEOUT)
            ctype, body, lure = self.route(unquote(target.split("?", 1)[0]), h)
            rec.update(method=method, path=target, http_version=ver, host=h.get("host"),
                       ua=h.get("user-agent"), referer=h.get("referer"), lure=lure)
            if self.geo:
                rec.update(self.geo(rec["ip"]))
            rec["class"] = classify(rec["ua"], lure)
            await self.reply(w, rec, 200, ctype, body, keep, method == "HEAD")
            return keep
        finally:
            if rec["status"]:
                self.log(rec, t0)

    async def reply(self, w, rec, status, ctype, body, keep, head):
        """Delay, send headers, then drip the body; counts bytes actually sent."""
        c = self.cfg
        rec["status"] = status
        await asyncio.sleep(c.delay_ms / 1000)
        w.write((f"HTTP/1.1 {status} {http.HTTPStatus(status).phrase}\r\nServer: {c.server_header}\r\n"
                 f"Date: {formatdate(usegmt=True)}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
                 f"Connection: {'keep-alive' if keep else 'close'}\r\n\r\n").encode())
        await asyncio.wait_for(w.drain(), WRITE_TIMEOUT)
        step = c.drip_bytes or 65536
        for i in range(0, 0 if head else len(body), step):
            if i and c.drip_bytes:
                await asyncio.sleep(c.drip_interval_ms / 1000)
            chunk = body[i:i + step]
            w.write(chunk)
            await asyncio.wait_for(w.drain(), WRITE_TIMEOUT)
            rec["bytes"] += len(chunk)

    # ---- content ----
    def link(self, r):
        return quote(r.choice(self.urls) if self.urls else r.choice(PATTERNS)(r), safe=URL_SAFE)

    def route(self, path, h):
        c = self.cfg
        p = path.rstrip("/") or "/"
        lure = LURE_KEYS.get(p)
        host = h.get("host", "")
        site = "http://" + (host if HOST_RE.fullmatch(host) else "localhost")
        r = seeded(c.secret, path)
        if p in FAKE:
            ctype, body = FAKE[p]
        elif ext := next((e for e in DECOYS if p.lower().endswith(e)), None):
            lure, ctype, body = lure or "decoy", DECOYS[ext], Junk(r, c.max_body)
        elif p == "/robots.txt":
            ctype, body = TEXT, ("User-agent: *\nAllow: /\n" + "".join(f"Disallow: {x}\n" for x in LURE_PATHS)
                                 + f"Sitemap: {site}/sitemap.xml\n")
        elif p == "/sitemap.xml":
            ctype = "application/xml"
            body = (f'<?xml version="1.0" encoding="UTF-8"?>\n<sitemapindex {XML_NS}>\n' + "".join(
                f"<sitemap><loc>{site}/sitemap-{n}.xml</loc></sitemap>\n" for n in range(1, 11)) + "</sitemapindex>\n")
        elif SITEMAP_RE.fullmatch(p):
            ctype = "application/xml"
            body = (f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset {XML_NS}>\n' + "".join(
                f"<url><loc>{esc(site + '/' + self.link(r).lstrip('/'))}</loc></url>\n" for _ in range(500))
                + "</urlset>\n")
        elif p == "/llms.txt":
            ctype = TEXT
            body = f"# {words(r, 2).title()}\n\n> {sentence(r)}\n\n## Docs\n\n" + "".join(
                f"- [{words(r, 3).title()}]({site}/{self.link(r).lstrip('/')}): {sentence(r)}\n"
                for _ in range(r.randint(c.links_min, c.links_max)))
        elif path.startswith("/api/") or JSON in h.get("accept", "").lower():
            pre = "/api/v1/" if path.startswith("/api/") else ""
            ctype, body = JSON, json.dumps({
                "id": r.randbytes(8).hex(), "name": words(r, 2), "description": sentence(r),
                "links": [pre + self.link(r).lstrip("/") if pre else self.link(r)
                          for _ in range(r.randint(c.links_min, c.links_max))]})
        else:
            ctype, body = HTML, self.page(r, path)
        return ctype, (body.encode() if isinstance(body, str) else body), lure

    def page(self, r, path):
        c = self.cfg
        title = words(r, 3).title()
        nav = " ".join(f'<a href="/{w}/">{w.title()}</a>' for w in r.sample(WORDS, 5))
        segs = [s for s in path.split("/") if s][:6]
        crumb = '<a href="/">Home</a>' + "".join(
            f' &rsaquo; <a href="{esc(quote("/" + "/".join(segs[:i + 1])))}">{esc(s)}</a>' for i, s in enumerate(segs))
        paras = "".join(f"<p>{' '.join(sentence(r) for _ in range(r.randint(2, 5)))}</p>\n"
                        for _ in range(r.randint(3, 5)))
        items = "".join(f'<li><a href="{esc(self.link(r))}">{words(r, 3)}</a></li>\n'
                        for _ in range(r.randint(c.links_min, c.links_max)))
        return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><title>{title}</title>\n'
                f'<meta name="description" content="{sentence(r)}"></head>\n<body>\n<header><nav>{nav}</nav></header>\n'
                f'<main><div class="breadcrumb">{crumb}</div>\n<h1>{title}</h1>\n{paras}<ul>\n{items}</ul></main>\n'
                f'<footer><p>&copy; {r.randint(2015, 2025)} {words(r, 2).title()} Inc. All rights reserved. '
                '<a href="/privacy">Privacy</a> <a href="/terms">Terms</a></p></footer>\n</body></html>\n')


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for name, typ, default in OPTS:
        p.add_argument("--" + name.replace("_", "-"), type=typ,
                       default=os.environ.get("SPIDERTRAP_" + name.upper()) or default)
    p.add_argument("--trust-proxy", action="store_true",
                   default=os.environ.get("SPIDERTRAP_TRUST_PROXY", "").lower() in ("1", "true", "yes", "on"))
    p.add_argument("--geoip-update", action="store_true", help="download GeoLite2 City/ASN/Country into --geoip-dir, exit")
    p.add_argument("--healthcheck", action="store_true", help="connect to 127.0.0.1:PORT, exit 0/1")
    p.add_argument("pos_file", nargs="?", metavar="FILE", default=argparse.SUPPRESS, help="same as --file")
    a = p.parse_args(argv)
    a.file = vars(a).pop("pos_file", None) or a.file
    if a.links_min > a.links_max:
        p.error("--links-min must be <= --links-max")
    return a


async def run(cfg):
    trap = Trap(cfg)
    await trap.start()
    stop, loop = asyncio.Event(), asyncio.get_running_loop()
    for s in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(s, stop.set)
    print(f"spidertrap listening on {cfg.host}:{trap.port}", file=sys.stderr)
    await stop.wait()
    await trap.close()


def main(argv=None):
    a = parse_args(argv)
    if a.geoip_update:
        sys.exit(geoip_update(a.geoip_dir))
    if a.healthcheck:
        try:
            socket.create_connection(("127.0.0.1", a.port), 3).close()
        except OSError:
            sys.exit(1)
        sys.exit(0)
    try:
        asyncio.run(run(a))
    except OSError as e:
        sys.exit(f"spidertrap: cannot listen on {a.host}:{a.port}: {e}")


if __name__ == "__main__":
    main()
