# Security Policy

## Supported versions

| Version | Supported |
|---------|----------|
| latest  | ✓        |
| older   | ✗        |

## Reporting a vulnerability

**Do not open a public issue for security vulnerabilities.**

Report privately via [GitHub Security Advisories](https://github.com/just5ky/spidertrap/security/advisories/new) or email the maintainer directly.

Include:
- Description of the vulnerability
- Steps to reproduce
- Potential impact
- Suggested fix if known

You will receive a response within 7 days. If the issue is confirmed, a patch will be released as soon as possible and credit given in the changelog.

## Scope

Spidertrap is intentionally an open HTTP server that attracts hostile clients and handles hostile input by design: odd requests, scanner payloads and slow clients are expected, not vulnerabilities. Run it isolated from sensitive networks, preferably with the hardened settings in `docker-compose.yml`. Fake credentials in lure content are bogus on purpose.

In scope:
- A client escaping the connection, header, path or body limits (global/per-IP caps, 431/414 limits, timeouts, keep-alive cap)
- Input that crashes, hangs or leaks memory or tasks in the server
- Reflection of unescaped request data in responses or logs
- Path traversal or any information disclosure from the host
- Log injection (client-controlled data breaking out of the JSONL structure)

Out of scope: bots being able to recognise the trap, or spoofing their User-Agent or `X-Forwarded-For` (when `--trust-proxy` is used behind a proxy that does not overwrite it).
