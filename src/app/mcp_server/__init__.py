"""
Read-only MCP server that wraps the existing FastAPI REST API.

The whole point of this package is to add **no logic**: it re-exposes the very
same endpoints as MCP tools via ``FastMCP.from_fastapi``, so the OpenAPI spec
(and therefore the tool set) always stays in sync with the REST API.

Design decisions (mirroring ``Hochfrequenz/ahbicht-functions`` and
``Hochfrequenz/ahb-tabellen``):
  * same image / same process -- the MCP is served on the existing app at ``/mcp``
  * read-only -- only the explicitly allowlisted operationIds become tools
    (:data:`_MCP_NAMES`); everything else is excluded, so a future write endpoint
    can never silently become a callable tool
  * auth -- Auth0 OAuth 2.1 *resource server* (validate bearer JWTs; advertise the
    tenant via RFC 9728); optional in dev (see :mod:`app.mcp_server.settings`)
"""

import logging
from typing import Any, Callable
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastmcp import FastMCP
from fastmcp.server.auth import AuthProvider, JWTVerifier, RemoteAuthProvider
from fastmcp.server.http import HostOriginGuardMiddleware, RequestContextMiddleware, StarletteWithLifespan
from fastmcp.server.providers.openapi import MCPType
from fastmcp.tools import Tool
from mcp.types import Icon, ToolAnnotations
from pydantic import AnyHttpUrl
from starlette.routing import Route

from .family import FAMILY, NOT_HERE_TOPICS, OWN_SLUG
from .settings import McpSettings

_logger = logging.getLogger(__name__)

# key = the operationId FastAPI generates for a route; value = the MCP tool name we expose.
#
# We remap here (MCP only) rather than setting ``operation_id=`` on the routes to give the
# LLM-facing tools clean, stable names without churning the REST operationIds (which feed the
# OpenAPI spec / any generated clients). Keys must match app.openapi()["paths"][...]["operationId"]
# (a test guards this); unmapped operations keep their auto-generated name, so a rename here is
# cosmetic, never fatal.
#
# Allowlist = the JSON data endpoints only. The two ICS-export endpoints
# (GenerateAndExport*) are intentionally left out: they return binary text/calendar file
# downloads, which are not useful as MCP tools. They stay REST-only.
_MCP_NAMES = {
    "check_is_working_day_api_IsWorkingDay__check_date__get": "is_working_day",
    "get_next_working_day_endpoint_api_NextWorkingDay__start_date__get": "next_working_day",
    "get_previous_working_day_endpoint_api_PreviousWorkingDay__start_date__get": "previous_working_day",
    "add_working_days_endpoint_api_AddWorkingDays__start_date___number_of_days__get": "add_working_days",
    "add_calendar_days_endpoint_api_AddCalendarDays__start_date___number_of_days__get": "add_calendar_days",
    "generate_all_fristen_api_GenerateAllFristen__year__get": "generate_all_fristen",
    "generate_fristen_for_type_api_GenerateFristenForType__year___fristen_type__get": "generate_fristen_for_type",
}


MCP_NAME = "fristenkalender"
MCP_WEBSITE_URL = "https://fristenkalender.hochfrequenz.app"
MCP_ICON_URL = "https://fristenkalender.hochfrequenz.app/favicon/android-chrome-512x512.png"


def build_instructions() -> str:
    """
    The server ``instructions`` (English, at most 2000 characters): what the server answers, which tool to
    start with, and the ``Not here:`` paragraph built from :data:`app.mcp_server.family.FAMILY`.
    """
    clauses = [
        f"{NOT_HERE_TOPICS[member.slug]} → {member.display_name} ({member.signature_tool}, {member.mcp_url})"
        for member in FAMILY
        if member.slug != OWN_SLUG and member.slug in NOT_HERE_TOPICS
    ]
    return (
        "This server answers questions about BDEW working days (Werktage) and the Fristen of the "
        "Fristenkalender (GPKE, MaBiS, GeLi, KoV).\n\n"
        'Start with `add_working_days` for "N Werktage nach einem Datum" (`end_date_type=inclusive` '
        "returns the last day of the Frist, `exclusive`, the default, the day after it). "
        "Use `is_working_day`, `next_working_day`, `previous_working_day` and "
        "`add_calendar_days` for single-date questions. For the Fristen of a year use `generate_all_fristen` "
        "(all types) or `generate_fristen_for_type` (one of MABIS, GPKE, GELI, KOV). "
        "GPKE has no Fristen from 2025-06-06 on (24h Lieferantenwechsel); an empty list for GPKE is correct. "
        "Dates are ISO `YYYY-MM-DD`.\n\n"
        f"Not here: {'; '.join(clauses)}."
    )


_DATE_NOTE = "Dates are ISO YYYY-MM-DD."


def _end_date_type_text(days: str, unit: str, inclusive: str, exclusive: str, note: str = "") -> str:
    """description of ``end_date_type`` with one worked example (pinned to the real behaviour by a test)"""
    return (
        "Which end of the Frist is returned. 'inclusive': the last day of the Frist; 'exclusive' (default): "
        f"the day after it, i.e. one {unit} later (a negative number_of_days counts backwards, there it is one "
        f"{unit} earlier; with 0 both give the same date). Example: start 2025-03-03, 5 {days}: "
        f"inclusive gives {inclusive}, exclusive gives {exclusive}.{note}"
    )


# tool name -> (description, {parameter name -> description}); applied in _annotate_read_only.
# The FastAPI docstrings are not touched: they feed Swagger.
_TOOL_TEXTS: dict[str, tuple[str, dict[str, str]]] = {
    "is_working_day": (
        (
            "Check whether a date is a BDEW working day (Werktag), i.e. not a weekend day, not a public holiday "
            f"and not 24 or 31 December. {_DATE_NOTE}"
        ),
        {"check_date": "The date to check, ISO YYYY-MM-DD."},
    ),
    "next_working_day": (
        f"Get the first BDEW working day (Werktag) after the given date. {_DATE_NOTE}",
        {"start_date": "The date after which to look, ISO YYYY-MM-DD."},
    ),
    "previous_working_day": (
        f"Get the last BDEW working day (Werktag) before the given date. {_DATE_NOTE}",
        {"start_date": "The date before which to look, ISO YYYY-MM-DD."},
    ),
    "add_working_days": (
        (
            "Add a number of BDEW working days (Werktage) to a date, e.g. for a Frist of N Werktage after an event "
            f"(GPKE, MaBiS, KoV). {_DATE_NOTE}"
        ),
        {
            "start_date": "The date to start from, ISO YYYY-MM-DD.",
            "number_of_days": "Number of working days (Werktage) to add.",
            "end_date_type": _end_date_type_text(
                "working days",
                "working day",
                "2025-03-10",
                "2025-03-11",
                note=(
                    " The nWT Fristen (5WT, 10WT, ... 42WT, counted from the start of a month) correspond to "
                    "'inclusive' when start is the last day of the previous month; the 5WT Frist of March 2025 is "
                    "2025-03-07, the result for start 2025-02-28, 5 working days, inclusive. "
                    "LWT and 3LWT are counted back from the month end and cannot be reproduced with this tool."
                ),
            ),
        },
    ),
    "add_calendar_days": (
        f"Add a number of calendar days to a date. {_DATE_NOTE}",
        {
            "start_date": "The date to start from, ISO YYYY-MM-DD.",
            "number_of_days": "Number of calendar days to add.",
            "end_date_type": _end_date_type_text("calendar days", "calendar day", "2025-03-08", "2025-03-09"),
        },
    ),
    "generate_all_fristen": (
        (
            "Generate all Fristen of the Fristenkalender (types MABIS, GPKE, GELI, KOV) for a year. "
            "Each entry has a date, a label (e.g. 20WT) and a description."
        ),
        {"year": "The calendar year, e.g. 2025."},
    ),
    "generate_fristen_for_type": (
        (
            "Generate the Fristen of the Fristenkalender of one type for a year. "
            "GPKE: the last Frist is 2025-05-27 (2025 returns 6 Fristen, 2026 and 2027 return an empty list); "
            "an empty list for GPKE in a later year is correct, not an error. "
            "MABIS, GELI and KOV return Fristen for 2024 to 2027."
        ),
        {
            "year": "The calendar year, e.g. 2025.",
            "fristen_type": (
                "The Frist type: MABIS, GPKE, GELI or KOV, e.g. MABIS. GPKE has no Fristen after 2025-05-27."
            ),
        },
    ),
}
_FRISTEN_TYPES = ["MABIS", "GPKE", "GELI", "KOV"]


def _build_route_map_fn() -> Callable[[Any, Any], MCPType]:
    """
    Return a route filter that enforces the read-only invariant *structurally*:
    an operation becomes a TOOL only if its operationId is in the allowlist
    (:data:`_MCP_NAMES`); anything else is EXCLUDED.

    This does not rely on HTTP-verb heuristics, so a future ``POST /CreateFoo`` (or
    any other write endpoint) can never silently turn into a callable tool -- it is
    excluded until someone deliberately adds it to the allowlist.
    """

    def route_map_fn(route: Any, _route_type: Any) -> MCPType:  # (HTTPRoute, MCPType) -> MCPType
        if route.operation_id in _MCP_NAMES:
            return MCPType.TOOL
        return MCPType.EXCLUDE

    return route_map_fn


def _annotate_read_only(_route: Any, component: Any) -> None:
    """
    Tag every exposed operation as a read-only MCP tool (``readOnlyHint`` on the wire).

    All our endpoints are non-mutating, and clients/LLMs use this hint to know a tool is
    safe to call without side effects. FastMCP does not set it automatically for
    OpenAPI-derived tools, so we set it here (called once per created component).
    """
    if isinstance(component, Tool):
        base = component.annotations or ToolAnnotations()
        # MCP SDK v2 (fastmcp>=4) uses snake_case field names; the wire format stays camelCase
        # (``readOnlyHint``). Do not pass the camelCase alias to model_copy(update=...): pydantic
        # does not validate/alias there, so the hint would be silently dropped.
        component.annotations = base.model_copy(update={"read_only_hint": True, "open_world_hint": False})
        _apply_texts(component)


def build_mcp(app: FastAPI, auth: AuthProvider | None = None) -> FastMCP:
    """build the MCP server from ``app``; the single builder used by :func:`attach_mcp` and the tests"""
    return FastMCP.from_fastapi(
        app=app,
        name=MCP_NAME,
        version=app.version,  # the app's own release version, not FastMCP's
        website_url=MCP_WEBSITE_URL,
        icons=[Icon(src=MCP_ICON_URL, mime_type="image/png", sizes=["512x512"])],
        instructions=build_instructions(),
        route_map_fn=_build_route_map_fn(),
        mcp_component_fn=_annotate_read_only,  # every tool is annotated read-only
        mcp_names=_MCP_NAMES,
        auth=auth,  # forwarded to FastMCP.__init__; None means unauthenticated (dev)
    )


def _apply_texts(component: Tool) -> None:
    """set the agent-facing description and parameter descriptions (and the ``fristen_type`` enum)"""
    texts = _TOOL_TEXTS.get(component.name)
    if texts is None:
        return
    component.description = texts[0]
    properties = component.parameters.get("properties", {})
    for parameter, description in texts[1].items():
        if parameter in properties:
            properties[parameter]["description"] = description
    # MCP only: the REST signature stays a plain str (REST answers 400 for invalid values, accepts lower case)
    if component.name == "generate_fristen_for_type" and "fristen_type" in properties:
        properties["fristen_type"]["enum"] = list(_FRISTEN_TYPES)


def _build_auth(settings: McpSettings) -> AuthProvider | None:
    """
    Build an OAuth 2.1 resource-server auth provider, or ``None`` when auth is off.

    We only *validate* Auth0-issued bearer JWTs (JWKS/RS256, ``iss``/``aud``/``exp``)
    and advertise the tenant as the authorization server (RFC 9728). Clients identify themselves
    via CIMD (Auth0 DCR is disabled) and do PKCE themselves -- no confidential client /
    client_secret on our side.
    """
    if not settings.auth_enabled:
        _logger.warning("MCP auth is DISABLED (MCP_AUTH0_* not configured) -- do not do this in prod")
        return None

    verifier = JWTVerifier(
        jwks_uri=settings.jwks_uri,
        issuer=settings.issuer,
        audience=settings.mcp_auth0_audience,
    )
    return RemoteAuthProvider(
        token_verifier=verifier,
        authorization_servers=[AnyHttpUrl(settings.issuer)],
        # host root so the PRM lands at <root>/.well-known/oauth-protected-resource/mcp
        base_url=settings.base_url,
    )


def attach_mcp(app: FastAPI) -> StarletteWithLifespan | None:
    """
    Build the MCP server from ``app`` and serve it at ``/mcp`` on the same app.

    Returns the MCP ASGI sub-app (whose ``.lifespan`` the caller MUST chain into the
    parent app's lifespan, or the MCP session manager never initialises), or ``None``
    if the MCP is disabled.

    We add the MCP routes to the parent app's router at **root level** rather than
    ``app.mount("/mcp", ...)`` on purpose: RemoteAuthProvider serves the RFC 9728
    Protected Resource Metadata at ``/.well-known/oauth-protected-resource/mcp`` (host
    root, per RFC 9728 §3.1 path insertion). Mounting under ``/mcp`` would push that to
    ``/mcp/.well-known/...`` and break MCP client discovery. ``http_app(path="/mcp")``
    already serves the MCP endpoint at ``/mcp`` and the metadata at the correct root path.

    Copying *routes* (not the sub-app) drops the sub-app's app-level middleware -- the part
    that populates ``scope["user"]`` from the bearer token, the Host guard, and the request
    context. So we re-attach that stack, but **only around the ``/mcp`` route**, never onto
    the parent app. This is deliberate: the REST API must stay completely unauthenticated, so
    no auth middleware may run for its requests. Without the auth middleware the ``/mcp``
    route's ``RequireAuthMiddleware`` would reject even valid tokens with 401.

    Host/Origin note: we keep FastMCP's Host guard (allow the canonical MCP host) as
    defense-in-depth, but pass ``allowed_origins=["*"]`` -- the bearer token, not the Origin
    header, is the security boundary here, and a strict Origin allow-list would 403 legitimate
    cross-origin MCP clients (the failure would not show up in ``verify-mcp.sh``).
    """
    settings = McpSettings()
    if not settings.mcp_enable:
        _logger.info("MCP server disabled via MCP_ENABLE=false")
        return None

    auth = _build_auth(settings)
    mcp = build_mcp(app, auth)

    mcp_app = mcp.http_app(path="/mcp")
    # re-attach FastMCP's app-level middleware around ONLY the /mcp route so the REST API
    # remains untouched (see docstring). Order inner->outer: RequireAuth (already on route.app)
    # -> auth middleware -> Host guard -> request context (matches FastMCP's native stack).
    for route in mcp_app.routes:
        if isinstance(route, Route) and route.path == "/mcp":
            wrapped = route.app
            if auth is not None:
                for middleware in reversed(auth.get_middleware()):
                    wrapped = middleware.cls(wrapped, *middleware.args, **middleware.kwargs)
                wrapped = HostOriginGuardMiddleware(
                    wrapped,
                    allowed_hosts=[urlsplit(settings.resource_uri).netloc],
                    allowed_origins=["*"],
                )
            # populate get_http_request() for /mcp (fastmcp's own __init__ is untyped)
            wrapped = RequestContextMiddleware(wrapped)  # type: ignore[no-untyped-call]
            route.app = wrapped
    # add /mcp and the /.well-known metadata route to the parent app at root (see docstring)
    app.router.routes.extend(mcp_app.routes)
    _logger.info("MCP server available at /mcp (auth=%s)", "on" if settings.auth_enabled else "OFF")
    return mcp_app
