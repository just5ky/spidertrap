import asyncio
import io
import json
import os
import re
import socket
import sys
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import spidertrap  # noqa: E402


class Base(unittest.IsolatedAsyncioTestCase):
    args = ()

    async def asyncSetUp(self):
        self.out = io.StringIO()
        patcher = mock.patch("sys.stdout", self.out)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cfg = spidertrap.parse_args([
            "--host", "127.0.0.1", "--port", "0", "--delay-ms", "0", "--drip-bytes", "0",
            "--log-file", os.path.join(self.tmp.name, "st.log"), *self.args])
        self.trap = spidertrap.Trap(cfg)
        await self.trap.start()
        self.addAsyncCleanup(self.trap.close)

    def logs(self):
        return [json.loads(x) for x in self.out.getvalue().splitlines()]

    async def raw(self, data):
        r, w = await asyncio.open_connection("127.0.0.1", self.trap.port)
        w.write(data)
        try:
            return await asyncio.wait_for(r.read(), 10)
        except ConnectionResetError:  # server closed with unread input; response may be lost
            return b""
        finally:
            w.close()
            await w.wait_closed()

    async def get(self, path, method="GET", **headers):
        headers = {"Host": "example.test:1234", "Connection": "close", **{k.replace("_", "-"): v for k, v in headers.items()}}
        req = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n"
        data = await self.raw(req.encode())
        head, _, body = data.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        hdrs = dict(x.split(": ", 1) for x in lines[1:])
        return int(lines[0].split()[1]), hdrs, body


class TestContent(Base):
    async def test_deterministic_per_path(self):
        a = (await self.get("/foo"))[2]
        self.assertEqual(a, (await self.get("/foo"))[2])
        self.assertNotEqual(a, (await self.get("/bar"))[2])
        self.assertNotEqual(spidertrap.seeded("a", "/foo").random(), spidertrap.seeded("b", "/foo").random())

    async def test_html_page_shape(self):
        status, hdrs, body = await self.get("/some/path")
        text = body.decode()
        self.assertEqual(status, 200)
        self.assertEqual(hdrs["Server"], "nginx")
        self.assertEqual(int(hdrs["Content-Length"]), len(body))
        for tag in ("<title>", 'name="description"', "<nav>", 'class="breadcrumb"', "<p>", "<footer>"):
            self.assertIn(tag, text)
        self.assertGreaterEqual(text.count('<li><a href="'), 5)
        self.assertNotIn("spidertrap", text.lower() + "".join(hdrs.values()).lower())

    async def test_request_path_is_escaped(self):
        _, _, body = await self.get("/%22%3E%3Cscript%3Ealert(1)%3C/script%3E?x=<b>")
        text = body.decode()
        self.assertNotIn("<script", text)
        self.assertIn("&lt;script&gt;", text)

    async def test_json_for_api_and_accept(self):
        for path, hdrs in (("/api/x", {}), ("/plain", {"Accept": "application/json"})):
            status, h, body = await self.get(path, **hdrs)
            doc = json.loads(body)
            self.assertEqual(h["Content-Type"], "application/json")
            self.assertTrue(5 <= len(doc["links"]) <= 50)
        self.assertTrue(all(x.startswith("/api/v1/") for x in json.loads((await self.get("/api/x"))[2])["links"]))

    async def test_robots_sitemap_llms(self):
        robots = (await self.get("/robots.txt"))[2].decode()
        self.assertIn("User-agent: *\nAllow: /\n", robots)
        for lure in spidertrap.LURE_PATHS:
            self.assertIn(f"Disallow: {lure}\n", robots)
        self.assertIn("Sitemap: http://example.test:1234/sitemap.xml", robots)
        evil = (await self.get("/robots.txt", Host="<evil>"))[2].decode()
        self.assertIn("Sitemap: http://localhost/sitemap.xml", evil)

        index = (await self.get("/sitemap.xml"))[2].decode()
        self.assertIn("<sitemapindex", index)
        self.assertIn("http://example.test:1234/sitemap-1.xml", index)
        sm = (await self.get("/sitemap-987654.xml"))[2].decode()
        self.assertEqual(sm.count("<loc>http://example.test:1234/"), 500)

        llms = (await self.get("/llms.txt"))[2].decode()
        self.assertTrue(llms.startswith("# "))
        self.assertRegex(llms, r"\n- \[[^\]]+\]\(http://example\.test:1234/\S+\): ")


class TestUrlFile(Base):
    async def asyncSetUp(self):
        self.urlfile = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
        self.addCleanup(os.unlink, self.urlfile.name)
        self.urlfile.write('\n"><script>alert(1)</script>\n\n  a&b/c d.html  \n')
        self.urlfile.close()
        self.args = ("--file", self.urlfile.name)
        await super().asyncSetUp()

    async def test_lines_quoted_and_escaped_blank_skipped(self):
        self.assertEqual(len(self.trap.urls), 2)
        for path in ("/x", "/api/x"):
            body = (await self.get(path))[2].decode()
            self.assertNotIn("<script", body)
        page = (await self.get("/x"))[2].decode()
        self.assertTrue(re.search(r'href="(%22%3E%3Cscript%3E[^"]*|a&amp;b/c%20d\.html)"', page))


class TestLures(Base):
    args = ("--max-body", "5000")

    async def test_lure_tagged_and_classified(self):
        status, h, body = await self.get("/.env")
        self.assertIn(b"DB_PASSWORD=not-a-real-password", body)
        await self.get("/wp-admin")  # no trailing slash still hits
        self.assertEqual([x["lure"] for x in self.logs()], ["/.env", "/wp-admin/"])
        self.assertEqual({x["class"] for x in self.logs()}, {"scanner"})

    async def test_endless_decoy_download(self):
        status, h, body = await self.get("/backup.sql")
        self.assertEqual(h["Content-Type"], "application/sql")
        self.assertEqual(int(h["Content-Length"]), 5000)
        self.assertEqual(len(body), 5000)
        self.assertEqual(body, (await self.get("/backup.sql"))[2])  # seeded
        s2, h2, b2 = await self.get("/x/dump.tar.gz")
        self.assertEqual((h2["Content-Type"], len(b2)), ("application/gzip", 5000))
        self.assertEqual([x["lure"] for x in self.logs()], ["/backup.sql", "/backup.sql", "decoy"])
        self.assertEqual(self.logs()[0]["bytes"], 5000)

    async def test_head_has_length_but_no_body(self):
        status, h, body = await self.get("/backup.zip", method="HEAD")
        self.assertEqual((int(h["Content-Length"]), body), (5000, b""))


class TestLogging(Base):
    async def test_schema_and_classes(self):
        cases = {"GPTBot/1.0": "ai", "sqlmap/1.7": "scanner", "curl/8.0": "tool",
                 "Mozilla/5.0 (compatible; Googlebot/2.1)": "search", "Mozilla/5.0": "unknown"}
        for ua, cls in cases.items():
            await self.get("/p?q=1", User_Agent=ua, Referer="http://r.test/")
        logs = self.logs()
        self.assertEqual([x["class"] for x in logs], list(cases.values()))
        x = logs[0]
        self.assertEqual(tuple(x), spidertrap.FIELDS)
        self.assertEqual((x["ip"], x["method"], x["path"], x["http_version"], x["host"], x["ua"], x["referer"],
                          x["status"], x["lure"]),
                         ("127.0.0.1", "GET", "/p?q=1", "HTTP/1.1", "example.test:1234", "GPTBot/1.0",
                          "http://r.test/", 200, None))
        self.assertGreater(x["bytes"], 1000)
        self.assertIsInstance(x["held_ms"], int)
        self.assertEqual(datetime.fromisoformat(x["ts"].replace("Z", "+00:00")).utcoffset().total_seconds(), 0)
        with open(self.trap.cfg.log_file) as f:  # also in the log file
            self.assertEqual(len(f.read().splitlines()), 5)

    async def test_ai_beats_lure_scanner_rule(self):
        await self.get("/.env", User_Agent="ClaudeBot/1.0")
        self.assertEqual(self.logs()[0]["class"], "ai")
        self.assertEqual(self.logs()[0]["lure"], "/.env")

    async def test_metrics_text(self):
        await self.get("/.env")
        await self.get("/x", User_Agent="curl/8")
        m = self.trap.metrics_text()
        for line in ('spidertrap_requests_total{class="scanner"} 1', 'spidertrap_requests_total{class="tool"} 1',
                     "spidertrap_lure_hits_total 1", "spidertrap_unique_ips 1", "spidertrap_rejected_total 0",
                     "spidertrap_active_connections 0"):
            self.assertIn(line, m)

    def test_missing_log_dir_is_skipped(self):
        cfg = spidertrap.parse_args(["--log-file", "/nonexistent-dir/x.log"])
        self.assertIsNone(spidertrap.Trap(cfg).logf)


class TestProtocol(Base):
    async def test_keep_alive_and_http10(self):
        r, w = await asyncio.open_connection("127.0.0.1", self.trap.port)
        for _ in range(2):
            w.write(b"GET /robots.txt HTTP/1.1\r\nHost: a\r\n\r\n")
            head = await r.readuntil(b"\r\n\r\n")
            self.assertIn(b"Connection: keep-alive", head)
            n = int(re.search(rb"Content-Length: (\d+)", head).group(1))
            await r.readexactly(n)
        w.close()
        data = await self.raw(b"GET /x HTTP/1.0\r\n\r\n")
        self.assertIn(b"Connection: close", data)

    async def test_post_body_is_consumed_keeping_connection_in_sync(self):
        r, w = await asyncio.open_connection("127.0.0.1", self.trap.port)
        w.write(b"POST /wp-login.php HTTP/1.1\r\nContent-Length: 12\r\n\r\nlog=a&pwd=bb" b"GET /xmlrpc.php HTTP/1.1\r\n\r\n")
        for want in (b"Log In", b"XML-RPC"):
            head = await r.readuntil(b"\r\n\r\n")
            body = await r.readexactly(int(re.search(rb"Content-Length: (\d+)", head).group(1)))
            self.assertIn(want, body)
        w.close()

    async def test_uri_too_long_and_headers_too_large_and_bad_request(self):
        for raw, status in ((b"GET /" + b"a" * 3000 + b" HTTP/1.1\r\n\r\n", b" 414 "),
                            (b"GET / HTTP/1.1\r\nX: " + b"a" * 9000 + b"\r\n\r\n", b" 431 "),
                            (b"GET / HTTP/1.1\r\n" + b"X: a\r\n" * 2000 + b"\r\n", b" 431 "),
                            (b"garbage\r\n\r\n", b" 400 ")):
            data = await self.raw(raw)
            self.assertIn(status, data.split(b"\r\n")[0] + b" ", raw[:20])
        self.assertEqual([x["status"] for x in self.logs()], [414, 431, 431, 400])

    async def test_idle_connection_times_out_without_leak(self):
        with mock.patch.object(spidertrap, "READ_TIMEOUT", 0.1):
            r, w = await asyncio.open_connection("127.0.0.1", self.trap.port)
            self.assertEqual(await asyncio.wait_for(r.read(), 5), b"")
            w.close()
        self.assertEqual((self.trap.active, len(self.trap.per_ip)), (0, 0))

    async def test_client_disconnect_mid_drip_is_clean(self):
        self.trap.cfg.drip_bytes, self.trap.cfg.drip_interval_ms = 4, 20
        r, w = await asyncio.open_connection("127.0.0.1", self.trap.port)
        w.write(b"GET /backup.zip HTTP/1.1\r\n\r\n")
        await r.readexactly(10)
        w.transport.abort()
        for _ in range(100):
            await asyncio.sleep(0.02)
            if not self.trap.active:
                break
        self.assertEqual(self.trap.active, 0)
        self.assertTrue(0 < self.logs()[0]["bytes"] < 10485760)


class TestDrip(Base):
    args = ("--drip-bytes", "10")

    async def test_drip_slows_delivery(self):
        self.trap.cfg.drip_interval_ms = 50
        t = time.monotonic()
        status, h, body = await self.get("/xmlrpc.php")  # 43 bytes -> 5 chunks -> >= 4 sleeps
        self.assertGreaterEqual(time.monotonic() - t, 0.18)
        self.assertEqual(body, b"XML-RPC server accepts POST requests only.")
        self.assertGreaterEqual(self.logs()[0]["held_ms"], 180)

    async def test_delay_before_first_byte(self):
        self.trap.cfg.delay_ms = 150
        t = time.monotonic()
        r, w = await asyncio.open_connection("127.0.0.1", self.trap.port)
        w.write(b"GET /xmlrpc.php HTTP/1.1\r\nConnection: close\r\n\r\n")
        await r.read(1)
        self.assertGreaterEqual(time.monotonic() - t, 0.14)
        w.close()


class TestCaps(Base):
    args = ("--max-conn-per-ip", "2", "--max-conn", "3")

    async def test_per_ip_cap_rejects_extra(self):
        held = [await asyncio.open_connection("127.0.0.1", self.trap.port) for _ in range(2)]
        await asyncio.sleep(0.05)
        r, w = await asyncio.open_connection("127.0.0.1", self.trap.port)
        self.assertEqual(await asyncio.wait_for(r.read(), 5), b"")
        w.close()
        rej = self.logs()[-1]
        self.assertEqual((rej["class"], rej["status"], rej["ip"]), ("rejected", 0, "127.0.0.1"))
        self.assertIn("spidertrap_rejected_total 1", self.trap.metrics_text())
        for _, hw in held:
            hw.close()

    async def test_global_cap_rejects_extra(self):
        self.trap.cfg.max_conn_per_ip = 100
        held = [await asyncio.open_connection("127.0.0.1", self.trap.port) for _ in range(3)]
        await asyncio.sleep(0.05)
        r, w = await asyncio.open_connection("127.0.0.1", self.trap.port)
        self.assertEqual(await asyncio.wait_for(r.read(), 5), b"")
        w.close()
        self.assertEqual(self.logs()[-1]["class"], "rejected")
        for _, hw in held:
            hw.close()


class TestTrustProxy(Base):
    args = ("--trust-proxy",)

    async def test_xff_first_hop_used_when_valid(self):
        await self.get("/a", X_Forwarded_For="203.0.113.9, 10.0.0.1")
        await self.get("/b", X_Forwarded_For="<script>")
        self.assertEqual([x["ip"] for x in self.logs()], ["203.0.113.9", "127.0.0.1"])


class TestCli(unittest.TestCase):
    def test_env_default_flag_override_and_positional_file(self):
        with mock.patch.dict(os.environ, {"SPIDERTRAP_PORT": "9999", "SPIDERTRAP_TRUST_PROXY": "true",
                                          "SPIDERTRAP_FILE": "env.txt"}):
            a = spidertrap.parse_args([])
            self.assertEqual((a.port, a.trust_proxy, a.file, a.delay_ms), (9999, True, "env.txt", 350))
            a = spidertrap.parse_args(["--port", "1", "pos.txt"])
            self.assertEqual((a.port, a.file), (1, "pos.txt"))
        self.assertEqual(spidertrap.parse_args([]).port, 8080)

    def test_healthcheck_exit_codes(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            port = str(s.getsockname()[1])
            with self.assertRaises(SystemExit) as cm:
                spidertrap.main(["--healthcheck", "--port", port])
            self.assertEqual(cm.exception.code, 0)
        with self.assertRaises(SystemExit) as cm:  # listener closed -> refused
            spidertrap.main(["--healthcheck", "--port", port])
        self.assertEqual(cm.exception.code, 1)


def write_mmdb(path, nets):
    """Tiny v4 MaxMind DB (24-bit records) from {"a.b.c.d/len": {str: str|int | nested dict}}."""
    def enc(v):
        if isinstance(v, str):
            n = len(v.encode())
            return (bytes([2 << 5 | n]) if n < 29 else bytes([2 << 5 | 29, n - 29])) + v.encode()
        if isinstance(v, int):
            return bytes([6 << 5 | 4]) + v.to_bytes(4, "big")
        return bytes([7 << 5 | len(v)]) + b"".join(enc(k) + enc(x) for k, x in v.items())
    data, nodes = b"", [[None, None]]
    for net, rec in nets.items():
        addr, plen = net.split("/")
        bits = bin(int.from_bytes(socket.inet_aton(addr), "big"))[2:].zfill(32)[:int(plen)]
        n = 0
        for b in bits[:-1]:
            if not isinstance(nodes[n][int(b)], int):
                nodes.append([None, None])
                nodes[n][int(b)] = len(nodes) - 1
            n = nodes[n][int(b)]
        nodes[n][int(bits[-1])] = ("d", len(data))
        data += enc(rec)
    count = len(nodes)
    val = lambda x: count if x is None else count + 16 + x[1] if isinstance(x, tuple) else x
    tree = b"".join(val(x).to_bytes(3, "big") for node in nodes for x in node)
    meta = enc({"node_count": count, "record_size": 24, "ip_version": 4})
    with open(path, "wb") as f:
        f.write(tree + bytes(16) + data + spidertrap.MMDB_MARKER + meta)


class TestGeoIP(Base):
    @classmethod
    def setUpClass(cls):
        cls.geo = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.geo.cleanup)
        cls.args = ("--geoip-dir", cls.geo.name)
        write_mmdb(os.path.join(cls.geo.name, "GeoLite2-City.mmdb"), {
            "127.0.0.0/8": {"country": {"iso_code": "ZZ"}, "city": {"names": {"en": "Testville"}}}})
        write_mmdb(os.path.join(cls.geo.name, "GeoLite2-ASN.mmdb"), {
            "127.0.0.0/8": {"autonomous_system_number": 64500, "autonomous_system_organization": "Test Org"}})

    def test_lookup_hit_and_miss(self):
        db = spidertrap.MMDB(os.path.join(self.geo.name, "GeoLite2-City.mmdb"))
        self.assertEqual(db.get("127.0.0.1")["country"]["iso_code"], "ZZ")
        self.assertIsNone(db.get("1.2.3.4"))
        self.assertIsNone(db.get("::1"))
        self.assertIsNone(db.get("garbage"))

    def test_corrupt_file_is_ignored(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = os.path.join(d.name, "GeoLite2-City.mmdb")
        for junk in (b"", os.urandom(4096), spidertrap.MMDB_MARKER + b"\xff" * 64):
            with open(p, "wb") as f:
                f.write(junk)
            with self.assertRaises(Exception):
                spidertrap.MMDB(p)
            self.assertIsNone(spidertrap.GeoIP(d.name).loc)

    async def test_log_fields_and_metrics(self):
        await self.get("/")
        rec = self.logs()[-1]
        self.assertEqual((rec["country"], rec["city"], rec["asn"], rec["asn_org"]), ("ZZ", "Testville", 64500, "Test Org"))
        self.assertIn('spidertrap_requests_by_country_total{country="ZZ"} 1', self.trap.metrics_text())
        self.assertIn('spidertrap_requests_by_asn_total{asn="64500"} 1', self.trap.metrics_text())


if __name__ == "__main__":
    unittest.main()
