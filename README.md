# Spidertrap

> A low-cost tarpit for AI crawlers, scanners and recon tools. Successor to [ADHDproject/spidertrap](https://github.com/adhdproject/spidertrap).

[![Docker Build](https://github.com/just5ky/spidertrap/workflows/Docker/badge.svg)](https://github.com/just5ky/spidertrap/actions)
[![Docker Pulls](https://img.shields.io/docker/pulls/justsky/spidertrap)](https://hub.docker.com/r/justsky/spidertrap)
[![Docker Image Size](https://img.shields.io/docker/image-size/justsky/spidertrap?color=orange)](https://hub.docker.com/r/justsky/spidertrap)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)

Spidertrap holds hostile or unwanted HTTP clients on the line as cheaply as it can, feeds them an endless supply of plausible-looking content, lures them toward fake-juicy paths, and logs structured data about who they are. It is a defensive honeypot. Stdlib-only Python (3.10+), one module (`spidertrap.py`), no runtime dependencies.

## How it works

- **Drip-fed responses.** Every response has a known `Content-Length`. After an initial delay the body is sent a few bytes at a time, so each connection stays open for many seconds. The server is a single asyncio loop, so an idle connection costs almost nothing.
- **Deterministic infinite pages.** Each page is generated from a local RNG seeded by HMAC/hash of `(secret, path)`: the same path always returns the same page, and there is no storage. Pages are HTML (title, meta description, nav, breadcrumb, word-salad paragraphs, footer, links), or JSON with a `links` array for `/api/` paths and `Accept: application/json` requests. Links come from the generator, or from your URL file.
- **Crawler bait.** `/robots.txt` says `Allow: /` and lists the lure paths under `Disallow:`. `/sitemap.xml` is an infinite sitemap index (`/sitemap-N.xml`, about 500 URLs each). `/llms.txt` is an llms.txt-format file linking into the maze, aimed at AI agents.
- **Lures.** `/.env`, `/.git/config`, `/wp-login.php`, `/wp-admin/`, `/xmlrpc.php`, `/phpmyadmin/`, `/admin/`, `/server-status`, `/actuator/env`, `/api/v1/users`, `/backup.sql`, `/backup.zip` and `/config.json` return fake content with clearly bogus credentials. Hitting one is tagged in the log and classes the client as a scanner.
- **Endless decoy downloads.** Any path ending in `.sql .zip .tar.gz .tgz .bak .7z .env .db` returns a download with the right content type, `Content-Length` set to `SPIDERTRAP_MAX_BODY`, and seeded junk bytes drip-fed.
- **Abuse limits.** Global and per-IP connection caps (excess connections are closed at once), 8 KiB header limit (431), 2 KiB path limit (414), read and idle timeouts, and a cap on requests per keep-alive connection. Request data is never reflected unescaped.

The `Server:` header is configurable and nothing identifies spidertrap in responses.

## Quick start

```sh
# Docker Hub
docker run --rm --name spidertrap -v ./log:/log -p 80:8080 justsky/spidertrap

# GitHub Container Registry
docker run --rm --name spidertrap -v ./log:/log -p 80:8080 ghcr.io/just5ky/spidertrap:latest

# Bare Python
python3 spidertrap.py --port 8080
```

The image runs as non-root (uid 10001) on port 8080; Docker maps 80 to 8080. `./log` must be writable by that uid. If the log directory does not exist the file log is skipped silently; stdout logging always works.

The bundled [`docker-compose.yml`](docker-compose.yml) runs it with a read-only root filesystem, all capabilities dropped, `no-new-privileges`, memory and pid limits.

```sh
docker compose up -d
```

Try it:

```sh
curl -i http://127.0.0.1:8080/
curl http://127.0.0.1:8080/robots.txt
curl http://127.0.0.1:8080/llms.txt
wget -m http://127.0.0.1:8080/   # runs until you kill it
```

## Configuration

Every setting is an environment variable and a CLI flag. A flag overrides the environment variable.

| Env var | Flag | Default | Meaning |
|---|---|---|---|
| `SPIDERTRAP_HOST` | `--host` | `0.0.0.0` | Bind address |
| `SPIDERTRAP_PORT` | `--port` | `8080` | Bind port |
| `SPIDERTRAP_DELAY_MS` | `--delay-ms` | `350` | Delay before the first response byte |
| `SPIDERTRAP_DRIP_BYTES` | `--drip-bytes` | `32` | Body bytes per drip chunk (`0` = send at once) |
| `SPIDERTRAP_DRIP_INTERVAL_MS` | `--drip-interval-ms` | `250` | Sleep between chunks |
| `SPIDERTRAP_LINKS_MIN` | `--links-min` | `5` | Minimum links per page |
| `SPIDERTRAP_LINKS_MAX` | `--links-max` | `50` | Maximum links per page |
| `SPIDERTRAP_FILE` | `--file` (or positional `FILE`) | unset | URL list file |
| `SPIDERTRAP_LOG_FILE` | `--log-file` | `/log/spidertrap.log` | JSONL log; skipped silently if its directory doesn't exist |
| `SPIDERTRAP_MAX_CONN` | `--max-conn` | `1000` | Global concurrent connection cap; excess are closed immediately |
| `SPIDERTRAP_MAX_CONN_PER_IP` | `--max-conn-per-ip` | `20` | Per-IP cap; excess are closed immediately |
| `SPIDERTRAP_SECRET` | `--secret` | `spidertrap` | Page-seed salt. Change it, or your pages match every other default install |
| `SPIDERTRAP_TRUST_PROXY` | `--trust-proxy` | `false` | Take the client IP from the first `X-Forwarded-For` hop |
| `SPIDERTRAP_METRICS_PORT` | `--metrics-port` | `0` (off) | Prometheus `/metrics` listener, bound to `127.0.0.1` only |
| `SPIDERTRAP_SERVER_HEADER` | `--server-header` | `nginx` | Value of the `Server:` header |
| `SPIDERTRAP_MAX_BODY` | `--max-body` | `10485760` | Max bytes of an endless decoy download |
| `SPIDERTRAP_KEEPALIVE_MAX` | `--keepalive-max` | `100` | Max requests per connection |
| `SPIDERTRAP_GEOIP_DIR` | `--geoip-dir` | `/geoip` | Directory with `GeoLite2-City/ASN/Country.mmdb`; missing = GeoIP off (City is preferred over Country) |
| n/a | `--geoip-update` | off | Download the three GeoLite2 files into `--geoip-dir` and exit (non-zero on failure) |

Also: `--healthcheck` (TCP-connect to `127.0.0.1:PORT`, exit 0 or 1; used by the Docker `HEALTHCHECK`) and `-h/--help`.

### Custom link file

A file with one path per line replaces the generated link targets. Blank lines are skipped; values are HTML-escaped and URL-quoted.

```sh
python3 spidertrap.py urls.txt            # positional, as before
python3 spidertrap.py --file urls.txt

docker run --rm -v ./log:/log -v ./urls.txt:/spidertrap/urls.txt \
  -e SPIDERTRAP_FILE=/spidertrap/urls.txt -p 80:8080 justsky/spidertrap
```

## Logging

One JSON object per request, written to stdout (`docker logs spidertrap`) and to `SPIDERTRAP_LOG_FILE`.

| Field | Meaning |
|---|---|
| `ts` | ISO-8601 UTC timestamp |
| `ip` | Client IP (first `X-Forwarded-For` hop with `--trust-proxy`) |
| `method`, `path`, `http_version` | Request line |
| `host`, `ua`, `referer` | Request headers |
| `status` | Response status (`0` for connections rejected by the caps) |
| `bytes` | Response bytes sent |
| `held_ms` | How long the client was held |
| `class` | `ai`, `scanner`, `search`, `tool`, `unknown`, or `rejected` |
| `lure` | Lure name, or `null` |
| `country`, `city` | ISO country code and English city name, or `null` (see [GeoIP](#geoip)) |
| `asn`, `asn_org` | Autonomous system number and organization, or `null` |

`class` comes from the User-Agent: `ai` (GPTBot, ClaudeBot, PerplexityBot, CCBot, Bytespider, ...), `scanner` (nikto, sqlmap, nmap, nuclei, ffuf, ... **or any lure-path hit**), `search` (Googlebot, bingbot, ...), `tool` (curl, wget, python-requests, ...). Anything else is `unknown`.

Example line (wrapped for readability):

```json
{"ts": "2026-12-28T10:15:02Z", "ip": "203.0.113.7", "method": "GET", "path": "/.env",
 "http_version": "HTTP/1.1", "host": "example.com", "ua": "Mozilla/5.0 zgrab/0.x",
 "referer": "", "status": 200, "bytes": 412, "held_ms": 3350, "class": "scanner", "lure": "/.env"}
```

Handy `jq` one-liners:

```sh
# top AI bots by hits
jq -r 'select(.class=="ai") | .ua' log/spidertrap.log | sort | uniq -c | sort -rn | head

# scanner IPs
jq -r 'select(.class=="scanner") | .ip' log/spidertrap.log | sort | uniq -c | sort -rn

# most-hit lures
jq -r 'select(.lure) | .lure' log/spidertrap.log | sort | uniq -c | sort -rn

# top countries / ASNs
jq -r '.country // empty' log/spidertrap.log | sort | uniq -c | sort -rn | head
jq -r 'select(.asn) | "\(.asn) \(.asn_org)"' log/spidertrap.log | sort | uniq -c | sort -rn | head

# total seconds held
jq -s '[.[].held_ms] | add / 1000' log/spidertrap.log
```

## Metrics

Set `SPIDERTRAP_METRICS_PORT` to serve Prometheus text format at `http://127.0.0.1:<port>/metrics` (separate listener, loopback only; scrape it from the host or a sidecar sharing the network namespace):

- `spidertrap_requests_total{class="..."}`
- `spidertrap_lure_hits_total`
- `spidertrap_active_connections`
- `spidertrap_unique_ips`
- `spidertrap_held_seconds_total`
- `spidertrap_rejected_total`
- `spidertrap_requests_by_country_total{country="..."}` and `spidertrap_requests_by_asn_total{asn="..."}` (GeoIP only; first 200 distinct values, the rest counted as `other`)

## GeoIP

Optional and off by default. Fetch the free [GeoLite2 databases](https://github.com/P3TERX/GeoLite.mmdb) and mount them read-only:

```sh
python3 spidertrap.py --geoip-update --geoip-dir ./geoip   # or: curl -LO https://github.com/P3TERX/GeoLite.mmdb/releases/latest/download/GeoLite2-City.mmdb  (also -ASN, -Country)
docker run -v $PWD/geoip:/geoip:ro ... justsky/spidertrap   # docker-compose.yml already has this volume
```

Files are read once at startup; restart after updating. A missing or corrupt file is skipped. Lookups happen once per client IP (cached), and private or unknown IPs log `null`. Behind `--trust-proxy` the forwarded IP is looked up. No database is baked into the image.

GeoLite2 data is created by MaxMind and licensed under the [GeoLite2 EULA](https://www.maxmind.com/en/geolite2/eula) (CC BY-SA 4.0 for the mirror's build): attribute MaxMind ("This product includes GeoLite2 data created by MaxMind, available from https://www.maxmind.com") if you publish results, and do not redistribute the files beyond the EULA's terms.

## Deployment

- **Isolate it.** Use a separate subdomain or port (for example `trap.example.com`), or route a path prefix to it from your reverse proxy. Do not run it on a host or IP address you cannot afford to get blocklisted: some scanner and reputation feeds will list a server that behaves like this.
- **Keep good bots out.** On your real site, add `Disallow:` for the trap path in your own `robots.txt` so well-behaved crawlers such as Googlebot never enter. The trap's own `robots.txt` deliberately invites everyone in.
- **`--trust-proxy`** only behind a reverse proxy you control that sets or overwrites `X-Forwarded-For`. Otherwise any client can forge its logged IP and evade the per-IP cap.
- **TLS** is not built in. Terminate it at the proxy.
- **Docker**: run non-root, read-only, with capabilities dropped, as in the bundled `docker-compose.yml`.
- **Legal and ethical.** Deploy it only against traffic that reaches infrastructure you own or are authorised to operate. Logs contain client IPs and User-Agents, so treat them as personal data under your local rules. Spidertrap is for defence, not for attacking anyone's systems.

## Limitations

- No TLS; terminate at a proxy.
- Sophisticated bots can detect word-salad text and abnormally slow responses, and may leave.
- Slow responses cost the client connections and time, not you, but bandwidth and a socket per held connection are not zero. The connection caps exist for this reason.
- Bot classification is User-Agent matching and lure-path hits only; User-Agents are trivially forged.

## Build locally

```sh
git clone https://github.com/just5ky/spidertrap
cd spidertrap
docker build -t spidertrap .
python3 -m unittest discover -s tests
```

Images are published for `linux/amd64`, `linux/arm64`, `linux/arm/v7`, `linux/arm/v6`, `linux/386`, `linux/ppc64le` and `linux/s390x`.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Security

See [SECURITY.md](SECURITY.md).

## License

[GNU General Public License v3.0](LICENSE)
