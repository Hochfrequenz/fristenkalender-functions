# fristenkalender-functions

This repository provides an HTTP API that exposes the features of [fristenkalender_generator](https://github.com/Hochfrequenz/fristenkalender_generator) and [bdew-datetimes](https://github.com/mj0nez/bdew-datetimes) as a REST API.
It's used by the [fristenkalender-frontend](https://github.com/Hochfrequenz/fristenkalender-frontend) which is deployed to [fristenkalender.hochfrequenz.app](https://fristenkalender.hochfrequenz.app/).

The actual business logic for BDEW calendar calculations (working days, holidays, deadlines) is implemented in the upstream packages: [fristenkalender_generator](https://github.com/Hochfrequenz/fristenkalender_generator) by [Hochfrequenz](https://github.com/Hochfrequenz) and [bdew-datetimes](https://github.com/mj0nez/bdew-datetimes) by [mj0nez](https://github.com/mj0nez).

## Docker Image

A pre-built Docker image is publicly available on the [GitHub Container Registry](https://github.com/Hochfrequenz/fristenkalender-functions/pkgs/container/fristenkalender-functions):

```bash
docker pull ghcr.io/hochfrequenz/fristenkalender-functions:latest
docker run -p 8000:80 ghcr.io/hochfrequenz/fristenkalender-functions:latest
```

## API Documentation

The API documentation is available at the [`/docs` endpoint (OpenAPI/Swagger UI)](https://fristenkalender-api.hochfrequenz.app/docs) (stage: [https://fristenkalender-api-stage.hochfrequenz.app/docs](https://fristenkalender-api-stage.hochfrequenz.app/docs)).

## MCP Server

The same app also exposes a **read-only [MCP](https://modelcontextprotocol.io/) server** at
`/mcp`, so agents (Claude, opencode, …) can call the Fristenkalender calculations as tools.
It wraps the REST API 1:1 via `FastMCP.from_fastapi`, so the tool set always matches the
OpenAPI spec. Only an explicit allowlist of the non-mutating JSON endpoints becomes tools
(the two ICS-export endpoints are excluded); every tool is annotated `readOnlyHint`.

Mirroring the sibling repos [`ahbicht-functions`](https://github.com/Hochfrequenz/ahbicht-functions)
and [`ahb-tabellen`](https://github.com/Hochfrequenz/ahb-tabellen), `/mcp` is protected by
**Auth0 as an OAuth 2.1 resource server**: it validates Auth0-issued bearer JWTs (RS256/JWKS)
and advertises the tenant via [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728) Protected
Resource Metadata. There is no client secret — MCP clients identify themselves with an OAuth
**Client ID Metadata Document** (CIMD, a public URL hosted by the client vendor) and do PKCE
against `auth.hochfrequenz.de`. Dynamic Client Registration is disabled on the tenant, so only the
CIMD clients set up on the tenant can connect: Claude (claude.ai / Desktop), Claude Code v2.1.81 or
newer, VS Code (GitHub Copilot) and opencode. The Codex CLI works as well (verified 2026-12-15 with
Codex 0.177.4): `codex mcp add fristenkalender --url https://fristenkalender-api.hochfrequenz.app/mcp`,
then `codex mcp login fristenkalender`. Use the URL exactly as shown, without a trailing slash,
because Codex derives its client identification from it. A CIMD client that is not set up fails with
`Unknown client`; a client without CIMD fails with "does not support dynamic client registration".
Both need a Hochfrequenz admin to register them; how the tenant is set up (and why)
is documented in the private repo ahbicht-functions, `docs/auth0-mcp-client-registration.md`.

### Configuration

Auth is controlled by two environment variables (see [`.env.example`](.env.example)); set
**both** to enable it, or **neither** to run `/mcp` unauthenticated (local dev). Setting
exactly one fails startup on purpose.

| Variable | Value |
| --- | --- |
| `MCP_AUTH0_ISSUER_BASE_URL` | `https://auth.hochfrequenz.de/` |
| `MCP_AUTH0_AUDIENCE` | the canonical `/mcp` URL of the deployment (prod: `https://fristenkalender-api.hochfrequenz.app/mcp`, stage: `https://fristenkalender-api-stage.hochfrequenz.app/mcp`) |

In production they are set in the `.env` of the `fristenkalender` / `fristenkalender-stage` stacks
in [hf-apps-collection](https://github.com/Hochfrequenz/hf-apps-collection) (see their
`.env.example`). The matching Auth0 API (resource server) must be created once per environment by
hand; its identifier is immutable.

### Verifying a deployment

```bash
EXPECT_AUTH=1 scripts/verify-mcp.sh https://fristenkalender-api.hochfrequenz.app
```

`EXPECT_AUTH=1` makes the script *require* auth to be on: it expects a `401` plus the RFC 9728
metadata pointing at the Hochfrequenz Auth0 tenant, and fails if `/mcp` answers unauthenticated.
Omit it for a local dev server running without auth.

## Local Setup

Install the dependencies and run the application with [uv](https://docs.astral.sh/uv/):

```bash
uv sync --locked --group dev
uv run fastapi dev src/app/main.py
```

Then open [http://localhost:8000/docs](http://localhost:8000/docs) to view the API documentation.

## Deployment

The API runs on the HF-Apps platform ([hf-apps-collection](https://github.com/Hochfrequenz/hf-apps-collection)),
as a second container in the Fristenkalender stacks, next to the [frontend](https://github.com/Hochfrequenz/fristenkalender-frontend)
([ADR-0028](https://github.com/Hochfrequenz/hf-apps-collection/blob/main/docs/adr/0028-fristenkalender-api-alongside-its-frontend.md)):

| Environment | URL |
| --- | --- |
| prod | <https://fristenkalender-api.hochfrequenz.app> |
| stage | <https://fristenkalender-api-stage.hochfrequenz.app> |

**A GitHub release is the deployment.** [`publish-ghcr.yml`](.github/workflows/publish-ghcr.yml)
builds the image, pushes `ghcr.io/hochfrequenz/fristenkalender-functions:<tag>` and asks
hf-apps-collection to pin it: a **pre-release** (`v2.7.0-rc1`) goes to stage only, a **release** to
stage and prod. How that works, and how to hold back or roll back a release, is described once for
all apps in [hf-apps-collection `docs/RELEASING.md`](https://github.com/Hochfrequenz/hf-apps-collection/blob/main/docs/RELEASING.md).
`:latest` moves only for a full release.

### Azure (being retired)

Until the cutover is complete, the old instance on Azure Container Apps
(`fristenkalender-api.happyfield-64ecc075.westeurope.azurecontainerapps.io`) keeps running and is
still updated by [`deploy-azure.yml`](.github/workflows/deploy-azure.yml) on every published
release, so a rollback to it stays possible. It, `infra/bicep/` and `azure.yaml` are removed once
both environments run on hf-apps-collection and MCP clients have moved to the new URL.
