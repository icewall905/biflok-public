# Security

Please report a vulnerability privately through **Security → Report a vulnerability** on GitHub, not in an issue.
Say which version you run (`/healthz` or Settings → Status), what an attacker needs, and what they get.

Biflok reads mail, calendars and health data and can switch devices, so run it on your own network or behind a proxy
with TLS and its own sign-in.

- Every route needs a session, an API token or a hook secret, except `/healthz`, `/readyz`, sign-in and invitations.
- Stored passwords and tokens are encrypted with `BIFLOK_SECRET_KEY`. Keep that key outside the database backup.
- Only the newest release gets fixes.
