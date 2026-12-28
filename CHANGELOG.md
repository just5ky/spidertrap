# Changelog

All notable changes to this project will be documented here.

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## [3.1.0] — 2026-12-28

First release since 2.0.0; it includes everything in 3.0.0 below, **including its breaking changes**.

### Added
- Optional GeoIP enrichment from the [P3TERX GeoLite2 mirror](https://github.com/P3TERX/GeoLite.mmdb), read by a built-in stdlib `.mmdb` reader (`SPIDERTRAP_GEOIP_DIR` / `--geoip-dir`, default `/geoip`; missing files = off)
- `--geoip-update` downloads `GeoLite2-City/ASN/Country.mmdb` into the GeoIP dir and exits
- Log fields `country`, `city`, `asn`, `asn_org`; metrics `spidertrap_requests_by_country_total` and `spidertrap_requests_by_asn_total` (first 200 labels, the rest folded into `other`)

## [3.0.0] — 2026-12-28

Repositioned as a low-cost tarpit for AI crawlers, scanners and recon tools.

### Breaking changes
- **Default port 80 → 8080.** Update `-p 80:80` to `-p 80:8080`; bare-metal users must pass `--port 80` (and have the privilege to bind it).
- **Log format:** Apache Combined Log Format → JSON Lines. Any parser of `spidertrap.log` must be updated.
- **Python 3.10+ required** (stdlib only, asyncio); Python < 3.10 no longer works.
- **Container runs as non-root (uid 10001).** A bind-mounted `/log` must be writable by that uid.
- **Page content changed:** pages are realistic HTML seeded by HMAC of `(secret, path)`, so URLs map to different pages than before.
- **Configuration:** hardcoded constants are gone; use `SPIDERTRAP_*` env vars or CLI flags. The positional `FILE` argument still works.
- **Default delay model:** responses are drip-fed (body sent 32 bytes / 250 ms), so pages take many seconds to complete.

### Added
- asyncio server with drip-fed responses (known `Content-Length`, body sent in small chunks) and HTTP keep-alive
- Every setting as an `SPIDERTRAP_*` env var and a `--kebab-case` CLI flag; `--healthcheck`
- `/robots.txt`, infinite `/sitemap.xml` + `/sitemap-N.xml`, and `/llms.txt`
- Lure paths (`/.env`, `/.git/config`, `/wp-login.php`, `/phpmyadmin/`, ...) and endless decoy downloads (`.sql`, `.zip`, `.tar.gz`, `.bak`, ...)
- Realistic HTML pages (title, meta, nav, breadcrumb, word-salad body, footer) and JSON `links` responses for `/api/` and `Accept: application/json`
- Structured JSONL logging with client classification (`ai`, `scanner`, `search`, `tool`, `unknown`, `rejected`) and lure tagging
- Prometheus `/metrics` on an optional loopback-only listener
- Global and per-IP connection caps, header/path size limits, read and idle timeouts
- Dockerfile `HEALTHCHECK`, hardened `docker-compose.yml`, `.dockerignore`
- CI workflow: unit tests on Python 3.10–3.13 and a Docker build smoke test

### Changed
- Python 3.10+ required; stdlib only
- Default port is now 8080 (Docker maps 80 to 8080); the image runs as a non-root user and stops on SIGTERM
- Logs are JSONL instead of Apache Combined Log Format; default log path remains `/log/spidertrap.log`
- Pages are seeded by a local `random.Random` from HMAC/hash of `(secret, path)` instead of the global `random.seed`
- URL list file: blank lines are skipped; values are HTML-escaped and URL-quoted
- README rewritten

### Security
- No longer runs as root
- Request data is never reflected unescaped
- `Server:` header is configurable; no response header identifies spidertrap

## [2.0.0] — 2026-06-18

### Changed
- Merged `log.py` into `spidertrap.py` — eliminated subprocess wrapper and its file-handle race condition
- Integrated Python `logging` module: writes to stdout and `/log/spidertrap.log` with graceful fallback
- Access logs now use Apache Combined Log Format (adds `Referer` and `User-Agent` fields)
- Renamed `dockerfile` → `Dockerfile` (standard casing)
- Fixed `actions/checkout` action version in CI
- Fixed invalid Docker Compose YAML in README
- Modernised README

### Fixed
- Race condition: both log threads previously opened the same file with `"w"`, truncating each other
- Bare `except:` now catches `Exception as e` and exits with code 1
- File read uses context manager (`with open(...)`)
- Unused loop variables changed to `_`

### Removed
- `log.py` (logic absorbed into `spidertrap.py`)

## [1.0.0] — 2022-05-21

### Added
- Initial fork of [ADHDproject/spidertrap](https://github.com/adhdproject/spidertrap)
- Ported to Python 3
- Added `log.py` subprocess wrapper for file logging
- Dockerfile with Alpine base and multi-arch CI
- Docker Hub + GHCR publishing
