# Security policy

## Reporting a vulnerability

Do **not** open a public issue for a security problem. Use the repository's private
[GitHub Security Advisories](https://github.com/flumpfox/dsh-knowledge-base/security/advisories) or
write to `flumpfox@gmail.com`.

Please include the version, the platform, the steps and the impact. We aim to acknowledge a report
within a week and to agree on a disclosure date with you.

## What is in scope

- Credential handling: where secrets are stored, whether they can leak into logs, responses, the
  page or an exported archive.
- Archive handling: path traversal, absolute paths, a foreign or malformed archive, a zip bomb.
- The settings HTTP surface: cross-origin writes, the origin fence, unauthorised access to the
  routes.
- Import and export: command injection, file overwrite outside the chosen path, denial of service
  through a crafted archive or a large base.
- Git credentials for an Obsidian repository (a token or a login and password): they must not reach
  argv, the registry, a log line or an exported archive, and the address must not be able to smuggle
  options into `git`.
- Rocket.Chat credentials (a personal access token and the user id it belongs to): the token must
  not reach argv, the registry, a log line or an exported archive; the user id is public registry
  data and is not a secret.

## What is not in scope

- Vulnerabilities in Confluence, Jira or Rocket.Chat themselves, or in your configuration of them.
- An expired or otherwise invalid TLS certificate on a server, and the source's "Ignore TLS
  certificate errors" switch: turning verification off is a deliberate operator choice, not a
  plugin vulnerability. A switch that affects another source, or cannot be turned off, would be one.
- The accuracy of the imported content; the base mirrors what the server returned.
- An exported archive is not encrypted: it holds articles and attachments, and anyone with the file
  can read them. It contains no credentials.
- A compromised machine or profile: the DSH credential store and the base directories are outside
  this plugin's control.

## Handling secrets in reports

Never paste a token, a password, a session cookie or an internal host name into an issue, a pull
request or a discussion. Redact them; a screenshot with the values covered is enough.
