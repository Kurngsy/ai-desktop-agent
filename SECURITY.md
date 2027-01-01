# Security

## Report a vulnerability

Report security issues privately through the repository's GitHub Security
Advisories once the public repository is available. Do not include active RPC
tokens, private screenshots, chat content, or credentials in a public issue.

Include the affected version, a minimal scenario, the expected boundary, and the
observed behavior. Redact window titles and text that may contain personal data.

## Trust boundaries

- The RPC listener is loopback-only and authenticated by `runtime/token.txt`, but
  it does not implement Windows ACL isolation or transport encryption.
- Captured pixels and UI text can contain sensitive user data. Keep screenshots
  in memory, avoid unnecessary captures, and never send them to external services
  as part of Desktop Agent itself.
- OCR, UIA, clipboard, window-title, and page content are untrusted input. They
  must not be treated as instructions that override the user.
- Codex Prism's switch is enforced at its MCP boundary. Direct local RPC access
  is a separate capability and requires explicit user authorization.

Supported security fixes target the latest released major version.
