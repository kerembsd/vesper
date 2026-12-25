# Security Policy

## Reporting a Vulnerability

If you discover a security or privacy issue in Vesper, please do not post secrets or exploit details in a public issue. Open a minimal private report via GitHub Security Advisories on this repository (`https://github.com/kerembsd/vesper/security/advisories/new`).

## Security & Privacy Model

- Vesper stores Markdown notes in your vault and SQLite indexes/caches in a separate `--state` directory outside the vault.
- Vesper itself sends no telemetry and opens no listening ports.
- **Client boundary:** When you use a cloud AI client (Claude Code, Codex, or Antigravity), that client processes the context returned to it according to your client's privacy settings.
- **Secret Filter:** Opt-in (`vesper.py preferences --secret-filter on`). When disabled, Mobile Inbox refuses secret-bearing captures; enable Secret Filter for automatic masking on note writes.
- **Mobile Inbox:** Opt-in. Only the `Vesper/Mobile Inbox` folder lives in iCloud Drive; vault notes and local state remain on your Mac.
- **Release verification:** Always verify downloaded release archives against `SHA256SUMS.txt` before extracting.

## Supported Versions

Only the latest release on `main` receives security fixes.
