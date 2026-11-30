# [ds-agent] The admin console login is checked in the browser only

**Repository:** EunomiaUPM/ds-agent · **Type:** security · **Seen at:** `1d131e0b`

> Check the repository's security policy first: this may be better sent privately (GitHub "Report a vulnerability") than as a public issue.

## What happens

The console's sign-in compares the form with constants in the front-end:

- `gui/admin/src/routes/__root.tsx:73-74`: `VALID_USER = "eunomia"`, `VALID_PASSWORD = "eunomia"`

The API the console calls (`/api/v1/...`: wallet, credentials, catalog, connectors, transfers) has no authentication of its own, so anyone who reaches the agent's URL can use it directly, sign-in or not. Behind a public domain that is the whole agent.

The authority's production compose puts Keycloak and oauth2-proxy in front of Heimdall; the agent's has nothing equivalent.

## Proposal

- Authentication on the API side (the same OIDC as the authority, or at least a token), or
- documenting that the agent's `/api` and `/admin` must sit behind an authenticating proxy, and shipping one in `deployment/prod` like the authority's.
