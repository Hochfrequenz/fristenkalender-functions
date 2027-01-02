"""
Tests for the read-only MCP server that wraps the REST API (see app.mcp_server).

These assert the *contract* we care about: the MCP is mounted, only the allowlisted
(non-mutating) endpoints are exposed, the tool names are the clean remapped ones, auth
is off in the test environment (no MCP_AUTH0_* configured) but wires up correctly when
enabled, and a wrapped tool actually works end-to-end over an MCP session.
"""

import asyncio
import json
from datetime import date, timedelta

import pytest  # type: ignore[import]
from fastapi.testclient import TestClient
from fristenkalender_generator.bdew_calendar_generator import FristenkalenderGenerator

from app.main import _mcp_app, app
from app.mcp_server import _MCP_NAMES, build_mcp
from app.mcp_server.settings import McpSettings
from app.routers.calendar import add_working_days_endpoint


def _build_test_mcp(fastapi_app):  # type: ignore[no-untyped-def]
    """build an MCP from the app with the very builder attach_mcp uses"""
    return build_mcp(fastapi_app)


# the exact read-only tool set we expect (the JSON data endpoints; the two ICS-export
# endpoints are intentionally excluded -- see app.mcp_server._MCP_NAMES)
EXPECTED_TOOL_NAMES = {
    "is_working_day",
    "next_working_day",
    "previous_working_day",
    "add_working_days",
    "add_calendar_days",
    "generate_all_fristen",
    "generate_fristen_for_type",
}


def _tool_names(fastapi_app) -> set[str]:
    """build an MCP from the app the same way attach_mcp does and return its tool names"""
    tools = asyncio.run(_build_test_mcp(fastapi_app)._list_tools())  # pylint: disable=protected-access
    return {t.name for t in tools}


def test_mcp_is_served_at_mcp_path() -> None:
    """the MCP endpoint is served at /mcp on the main app (root-level, not mounted)"""
    assert _mcp_app is not None, "MCP should be available (fastmcp installed)"
    assert any(getattr(route, "path", "") == "/mcp" for route in app.routes)


def test_only_expected_readonly_tools_are_exposed() -> None:
    """exactly the allowlisted endpoints become tools; nothing more, nothing less"""
    assert _tool_names(app) == EXPECTED_TOOL_NAMES


def test_ics_export_endpoints_are_not_exposed_as_tools() -> None:
    """
    the two ICS-export endpoints return binary file downloads and are deliberately NOT
    allowlisted -- they must never appear as MCP tools.
    """
    names = _tool_names(app)
    assert not any("export" in n.lower() for n in names)
    assert "generate_and_export_whole_calendar" not in names
    assert "generate_and_export_fristen_for_type" not in names


def test_only_allowlisted_operations_become_tools() -> None:
    """
    read-only is enforced structurally: an endpoint that is not in the allowlist is
    excluded regardless of verb -- a new GET *or* a new write POST both stay out until
    deliberately added to _MCP_NAMES.
    """
    from fastapi import FastAPI

    throwaway = FastAPI()

    @throwaway.post("/CreateFoo")  # a future write endpoint
    async def create_foo() -> dict:  # pragma: no cover - never called
        return {}

    @throwaway.get("/NewReadThing")  # a future read endpoint, not yet allowlisted
    async def new_read_thing() -> dict:  # pragma: no cover - never called
        return {}

    assert _tool_names(throwaway) == set(), "nothing outside the allowlist may become a tool"


def test_mcp_names_keys_match_real_operation_ids() -> None:
    """
    guard for the fragile part: every _MCP_NAMES key must be a real operationId on the app,
    otherwise the remap silently no-ops.
    """
    operation_ids = {op["operationId"] for methods in app.openapi()["paths"].values() for op in methods.values()}
    unknown = set(_MCP_NAMES) - operation_ids
    assert not unknown, f"_MCP_NAMES has keys that are not operationIds on the app: {unknown}"


def test_all_tools_are_annotated_read_only() -> None:
    """every exposed tool must carry readOnlyHint=True (this API is strictly read-only)"""
    tools = asyncio.run(_build_test_mcp(app)._list_tools())  # pylint: disable=protected-access
    assert tools, "expected some tools"
    for tool in tools:
        assert tool.annotations is not None and tool.annotations.read_only_hint is True, tool.name


def test_server_identity_and_instructions() -> None:
    """name, version, website, icon and the instructions incl. the two ``Not here:`` clauses"""
    mcp = _build_test_mcp(app)
    assert mcp.name == "fristenkalender"
    assert mcp.version == app.version
    assert not mcp.version.startswith("4.")
    assert mcp.website_url == "https://fristenkalender.hochfrequenz.app"
    assert mcp.icons is not None and len(mcp.icons) == 1
    assert mcp.icons[0].mime_type == "image/png"
    assert mcp.icons[0].src.endswith("/favicon/android-chrome-512x512.png")
    instructions = mcp.instructions
    assert instructions is not None and len(instructions) <= 2000
    assert instructions.splitlines()[-1].startswith("Not here: ")
    assert (
        "content of a Prüfidentifikator (segments, codes) → AHB-Tabellen "
        "(get_ahb, https://ahb-tabellen.hochfrequenz.app/mcp)" in instructions
    )
    assert (
        "which process step has which deadline, who sends what to whom → MaKo-Prozesse "
        "(search_processes, https://mako-prozesse.hochfrequenz.app/mcp)" in instructions
    )
    assert "fristenkalender-api" not in instructions  # no clause for the own server


def test_tools_have_annotations_descriptions_and_enum() -> None:
    """every tool: readOnlyHint, openWorldHint=False, an English description; fristen_type is an enum"""
    tools = {t.name: t for t in asyncio.run(_build_test_mcp(app)._list_tools())}  # pylint: disable=protected-access
    assert set(tools) == EXPECTED_TOOL_NAMES
    for name, tool in tools.items():
        assert tool.annotations is not None, name
        assert tool.annotations.read_only_hint is True, name
        assert tool.annotations.open_world_hint is False, name
        assert tool.description, name
        for parameter in tool.parameters["properties"].values():
            assert parameter.get("description"), name
    assert tools["generate_fristen_for_type"].parameters["properties"]["fristen_type"]["enum"] == [
        "MABIS",
        "GPKE",
        "GELI",
        "KOV",
    ]


def test_generate_fristen_for_type_description_names_the_last_gpke_frist() -> None:
    """the empty GPKE result for later years is announced in the description, and GPKE is no example"""
    tools = {t.name: t for t in asyncio.run(_build_test_mcp(app)._list_tools())}  # pylint: disable=protected-access
    tool = tools["generate_fristen_for_type"]
    assert "2025-05-27" in (tool.description or "")
    assert "empty list" in (tool.description or "")
    assert "e.g. MABIS" in tool.parameters["properties"]["fristen_type"]["description"]
    for name, other in tools.items():
        texts = [other.description or ""] + [p.get("description", "") for p in other.parameters["properties"].values()]
        assert not any("e.g., GPKE" in text for text in texts), name


def test_gpkes_empty_result_is_unchanged_on_rest_and_mabis_2026_is_not_empty(tester_client: TestClient) -> None:
    """REST still answers 200 with [] for GPKE 2026; MABIS 2026 is non-empty"""
    gpke = tester_client.get("/api/GenerateFristenForType/2026/GPKE")
    assert gpke.status_code == 200
    assert gpke.json() == []
    mabis = tester_client.get("/api/GenerateFristenForType/2026/MABIS")
    assert mabis.status_code == 200
    assert len(mabis.json()) > 0


def test_invalid_fristen_type_is_still_400_on_rest(tester_client: TestClient) -> None:
    """the enum is MCP only: REST keeps answering 400 for invalid and accepts lower case"""
    assert tester_client.get("/api/GenerateFristenForType/2023/hhhhhh").status_code == 400
    assert tester_client.get("/api/GenerateFristenForType/2023/gpke").status_code == 200


def test_tool_names_are_the_clean_remapped_ones() -> None:
    """every remapped name is present and the clunky auto-generated ones are gone"""
    names = _tool_names(app)
    assert set(_MCP_NAMES.values()) <= names
    # none of the raw operationIds leaked through
    assert not any(raw in names for raw in _MCP_NAMES)


def _clear_auth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("MCP_AUTH0_ISSUER_BASE_URL", "MCP_AUTH0_AUDIENCE", "MCP_RESOURCE"):
        monkeypatch.delenv(var, raising=False)


def test_auth_disabled_without_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """with no MCP_AUTH0_* env vars, auth is disabled (the dev bypass)"""
    _clear_auth_env(monkeypatch)
    assert McpSettings().auth_enabled is False


def test_auth_enabled_when_issuer_and_audience_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """issuer + audience present -> auth is enabled, with derived jwks/base_url"""
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv("MCP_AUTH0_ISSUER_BASE_URL", "https://auth.hochfrequenz.de/")
    monkeypatch.setenv("MCP_AUTH0_AUDIENCE", "https://fristenkalender-api.example/mcp")
    settings = McpSettings()
    assert settings.auth_enabled is True
    assert settings.jwks_uri == "https://auth.hochfrequenz.de/.well-known/jwks.json"
    # base_url is the host root so the RFC 9728 PRM lands at the correct path
    assert settings.base_url == "https://fristenkalender-api.example"
    assert settings.resource_uri == "https://fristenkalender-api.example/mcp"


def test_partial_auth_config_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """exactly one of issuer/audience is a misconfig and must fail loudly, not silently open"""
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv("MCP_AUTH0_AUDIENCE", "https://fristenkalender-api.example/mcp")
    with pytest.raises(ValueError, match="partially configured"):
        McpSettings()


def test_attach_mcp_propagates_partial_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    a half-configured deployment must abort startup, not be swallowed: attach_mcp lets the
    partial-config error propagate (main.py calls it directly, with no error guard), so /mcp
    is never left silently unmounted when auth was meant to be on.
    """
    from fastapi import FastAPI

    from app.mcp_server import attach_mcp

    _clear_auth_env(monkeypatch)
    monkeypatch.setenv("MCP_AUTH0_ISSUER_BASE_URL", "https://auth.hochfrequenz.de/")  # audience missing
    with pytest.raises(ValueError, match="partially configured"):
        attach_mcp(FastAPI())


def test_audience_must_end_in_mcp(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    the advertised resource is always <host>/mcp, so an audience with a different/trailing
    path would silently make every real token 401 -- it must fail loudly at config time.
    """
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv("MCP_AUTH0_ISSUER_BASE_URL", "https://auth.hochfrequenz.de/")
    monkeypatch.setenv("MCP_AUTH0_AUDIENCE", "https://fristenkalender-api.example/mcp/")  # trailing slash
    with pytest.raises(ValueError, match="ending in exactly '/mcp'"):
        McpSettings()


def test_rest_api_still_works_alongside_mcp(tester_client: TestClient) -> None:
    """serving the MCP must not break the underlying REST endpoints"""
    response = tester_client.get("/api/IsWorkingDay/2024-01-02")
    assert response.status_code == 200
    assert response.json()["is_working_day"] is True


def _middleware_class_names(asgi_app: object) -> set[str]:
    """unwrap a chain of ASGI middleware (each holds its inner app in `.app`) into class names"""
    names: set[str] = set()
    current = asgi_app
    for _ in range(20):  # bounded; the real chain is short
        names.add(type(current).__name__)
        current = getattr(current, "app", None)
        if current is None:
            break
    return names


def test_auth_is_scoped_to_mcp_route_not_the_whole_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    The REST API must stay unauthenticated: auth middleware may wrap ONLY the /mcp route,
    never the parent app. Regression for copying routes without the auth middleware (which
    would 401 valid tokens) AND for accidentally authenticating the whole HTTP API.
    """
    from fastapi import FastAPI
    from starlette.routing import Route

    from app.mcp_server import attach_mcp

    _clear_auth_env(monkeypatch)
    monkeypatch.setenv("MCP_AUTH0_ISSUER_BASE_URL", "https://auth.hochfrequenz.de/")
    monkeypatch.setenv("MCP_AUTH0_AUDIENCE", "http://testserver/mcp")

    host_app = FastAPI()
    attach_mcp(host_app)

    # nothing auth-related on the parent app -> REST is untouched
    app_level = {getattr(m.cls, "__name__", "") for m in host_app.user_middleware}
    assert "AuthenticationMiddleware" not in app_level
    assert "AuthContextMiddleware" not in app_level

    # ...but the /mcp route itself is wrapped with the token-validation middleware
    mcp_route = next(r for r in host_app.routes if isinstance(r, Route) and r.path == "/mcp")
    on_route = _middleware_class_names(mcp_route.app)
    assert "HostOriginGuardMiddleware" in on_route
    assert "AuthenticationMiddleware" in on_route
    assert "RequireAuthMiddleware" in on_route
    assert "RequestContextMiddleware" in on_route


def test_no_auth_middleware_when_auth_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """with auth off, the /mcp route carries no auth middleware (nothing to validate)"""
    from fastapi import FastAPI
    from starlette.routing import Route

    from app.mcp_server import attach_mcp

    _clear_auth_env(monkeypatch)
    host_app = FastAPI()
    attach_mcp(host_app)
    mcp_route = next(r for r in host_app.routes if isinstance(r, Route) and r.path == "/mcp")
    assert "AuthenticationMiddleware" not in _middleware_class_names(mcp_route.app)


def test_valid_bearer_token_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    End-to-end proof that the *real* ``attach_mcp`` wiring lets a valid token through (the case
    the unauthenticated-401 test cannot see): Host guard -> token middleware -> RequireAuth ->
    session manager, in the exact order ``attach_mcp`` rebuilds from FastMCP internals.

    Only the token verifier is swapped for an HS256 one (by patching ``_build_auth``) so the test
    can mint a token; everything else is production code. A valid token must complete an MCP
    session and a ``tools/call``, a missing token must get 401.
    """
    import time
    from contextlib import AsyncExitStack, asynccontextmanager
    from typing import Any, AsyncGenerator

    import jwt
    from fastapi import FastAPI
    from fastmcp.server.auth import JWTVerifier, RemoteAuthProvider
    from pydantic import AnyHttpUrl

    from app import mcp_server
    from app.routers import calendar

    secret = "unit-test-secret-that-is-long-enough-for-hs256"  # >=32 bytes
    issuer, audience = "https://auth.hochfrequenz.de/", "http://testserver/mcp"
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv("MCP_AUTH0_ISSUER_BASE_URL", issuer)
    monkeypatch.setenv("MCP_AUTH0_AUDIENCE", audience)  # also drives the Host guard (testserver)
    monkeypatch.setattr(
        mcp_server,
        "_build_auth",
        lambda _settings: RemoteAuthProvider(
            token_verifier=JWTVerifier(public_key=secret, algorithm="HS256", issuer=issuer, audience=audience),
            authorization_servers=[AnyHttpUrl(issuer)],
            base_url="http://testserver",
        ),
    )

    mcp_app = None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, Any]:
        async with AsyncExitStack() as stack:
            assert mcp_app is not None
            await stack.enter_async_context(mcp_app.lifespan(app))
            yield

    host_app = FastAPI(lifespan=lifespan)
    host_app.include_router(calendar.router)
    mcp_app = mcp_server.attach_mcp(host_app)
    assert mcp_app is not None

    token = jwt.encode(
        {"iss": issuer, "aud": audience, "sub": "tester", "iat": int(time.time()), "exp": int(time.time()) + 3600},
        secret,
        algorithm="HS256",
    )
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    with TestClient(host_app) as client:
        assert client.post("/mcp", headers=_MCP_HEADERS, json=body).status_code == 401  # no token
        auth_headers = {"Authorization": f"Bearer {token}"}
        session_id = _mcp_session(client, extra_headers=auth_headers)
        result = _mcp_call(
            client,
            session_id,
            call_id=2,
            tool="is_working_day",
            arguments={"check_date": "2024-01-01"},
            extra_headers=auth_headers,
        )
    assert result["result"].get("isError") is not True, f"tool call errored: {result}"
    assert result["result"]["structuredContent"]["is_working_day"] is False


def test_resource_server_prm_and_401(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    with auth enabled, serve RFC 9728 Protected Resource Metadata at the host-root path
    and return 401 + WWW-Authenticate on /mcp.
    """
    from fastapi import FastAPI

    from app.mcp_server import attach_mcp

    _clear_auth_env(monkeypatch)
    monkeypatch.setenv("MCP_AUTH0_ISSUER_BASE_URL", "https://auth.hochfrequenz.de/")
    # audience host must line up with the TestClient host so resource == audience
    monkeypatch.setenv("MCP_AUTH0_AUDIENCE", "http://testserver/mcp")

    host_app = FastAPI()
    attach_mcp(host_app)  # adds /mcp + the .well-known PRM route at root
    client = TestClient(host_app)  # no lifespan needed: PRM + auth reject happen before the session manager

    prm = client.get("/.well-known/oauth-protected-resource/mcp")
    assert prm.status_code == 200
    body = prm.json()
    assert body["resource"] == "http://testserver/mcp"
    assert body["authorization_servers"] == ["https://auth.hochfrequenz.de/"]

    unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert unauth.status_code == 401
    assert "resource_metadata=" in unauth.headers.get("www-authenticate", "")

    # a cross-origin client must not be blocked by the Host/Origin guard: it should reach
    # auth (401 for the missing token), NOT be rejected 403 on Origin. Guards the allowed_origins fix.
    cross_origin = client.post(
        "/mcp", headers={"origin": "https://claude.ai"}, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    )
    assert cross_origin.status_code == 401


# ---------------------------------------------------------------------------
# End-to-end: exercise a wrapped tool over a real MCP session
# ---------------------------------------------------------------------------

_MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


def _mcp_session(client: TestClient, extra_headers: dict[str, str] | None = None) -> str:
    """Open a new MCP session and return its session ID."""
    headers = {**_MCP_HEADERS, **(extra_headers or {})}
    resp = client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0"},
            },
        },
    )
    assert resp.status_code == 200, f"MCP initialize failed: {resp.text}"
    session_id: str = resp.headers["mcp-session-id"]
    # Send the required `notifications/initialized` handshake
    client.post(
        "/mcp",
        headers={**headers, "mcp-session-id": session_id},
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    return session_id


def _mcp_rpc(  # pylint: disable=too-many-arguments
    client: TestClient,
    session_id: str,
    call_id: int,
    method: str,
    params: dict,
    extra_headers: dict[str, str] | None = None,
) -> dict:
    """Send a JSON-RPC request over an MCP session and return the parsed JSON-RPC response."""
    resp = client.post(
        "/mcp",
        headers={**_MCP_HEADERS, **(extra_headers or {}), "mcp-session-id": session_id},
        json={"jsonrpc": "2.0", "id": call_id, "method": method, "params": params},
    )
    assert resp.status_code == 200, f"MCP {method} HTTP error: {resp.status_code} {resp.text}"
    for line in resp.text.splitlines():
        if line.startswith("data: "):
            return json.loads(line[6:])  # type: ignore[no-any-return]
    raise AssertionError(f"No SSE data line found in response: {resp.text!r}")


def _mcp_call(  # pylint: disable=too-many-arguments
    client: TestClient,
    session_id: str,
    call_id: int,
    tool: str,
    arguments: dict,
    extra_headers: dict[str, str] | None = None,
) -> dict:
    """Invoke an MCP tool and return the parsed JSON-RPC result dict."""
    return _mcp_rpc(
        client, session_id, call_id, "tools/call", {"name": tool, "arguments": arguments}, extra_headers=extra_headers
    )


def test_read_only_hint_is_on_the_wire(tester_client: TestClient) -> None:
    """
    Every tool in a real ``tools/list`` response must carry ``annotations.readOnlyHint == true``
    (camelCase JSON). Complements test_all_tools_are_annotated_read_only, which only checks the
    in-memory model: this catches the hint being lost during serialization (e.g. MCP SDK
    field/alias changes such as the snake_case rename in SDK v2).
    """
    session_id = _mcp_session(tester_client)
    result = _mcp_rpc(tester_client, session_id, call_id=2, method="tools/list", params={})
    tools = result["result"]["tools"]
    assert {tool["name"] for tool in tools} == set(_MCP_NAMES.values())
    for tool in tools:
        assert tool.get("annotations", {}).get("readOnlyHint") is True, tool["name"]


def test_is_working_day_tool_works_over_mcp_session(tester_client: TestClient) -> None:
    """
    A wrapped tool must be callable end-to-end over an MCP session and return the same
    answer as the REST endpoint. 2024-01-01 (New Year) is not a BDEW working day.
    """
    session_id = _mcp_session(tester_client)
    result = _mcp_call(
        tester_client,
        session_id,
        call_id=2,
        tool="is_working_day",
        arguments={"check_date": "2024-01-01"},
    )
    assert result["result"].get("isError") is not True, f"tool call errored: {result}"
    structured = result["result"]["structuredContent"]
    assert structured["is_working_day"] is False


def test_initialize_reports_server_identity_on_the_wire(tester_client: TestClient) -> None:
    """``initialize`` reports name, the app's own version and the instructions"""
    resp = tester_client.post(
        "/mcp",
        headers=_MCP_HEADERS,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0"},
            },
        },
    )
    assert resp.status_code == 200, resp.text
    data = next(json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data: "))["result"]
    assert data["serverInfo"]["name"] == "fristenkalender"
    assert data["serverInfo"]["version"] == app.version
    assert data["instructions"].splitlines()[-1].startswith("Not here: ")


@pytest.mark.parametrize(
    ("tool", "end_date_type", "expected"),
    [
        ("add_calendar_days", "inclusive", "2025-03-08"),
        ("add_calendar_days", "exclusive", "2025-03-09"),
        ("add_working_days", "inclusive", "2025-03-10"),
        ("add_working_days", "exclusive", "2025-03-11"),
    ],
)
def test_end_date_type_semantics_match_the_tool_descriptions(
    tester_client: TestClient, tool: str, end_date_type: str, expected: str
) -> None:
    """pins the worked example in the ``end_date_type`` descriptions (start 2025-03-03, 5 days) to the real result"""
    session_id = _mcp_session(tester_client)
    result = _mcp_call(
        tester_client,
        session_id,
        call_id=2,
        tool=tool,
        arguments={"start_date": "2025-03-03", "number_of_days": 5, "end_date_type": end_date_type},
    )
    assert result["result"]["structuredContent"]["result_date"] == expected
    tools = {t.name: t for t in asyncio.run(_build_test_mcp(app)._list_tools())}  # pylint: disable=protected-access
    description = tools[tool].parameters["properties"]["end_date_type"]["description"]
    assert f"2025-03-03, 5 {'calendar' if 'calendar' in tool else 'working'} days" in description
    assert expected in description


@pytest.mark.parametrize(
    ("tool", "expected"),
    [("add_working_days", "2025-02-28"), ("add_calendar_days", "2025-03-03")],
)
def test_minus_one_inclusive_counts_backwards_over_mcp(tester_client: TestClient, tool: str, expected: str) -> None:
    """the tools are derived from the REST routes, so they must not return a date after the start either"""
    session_id = _mcp_session(tester_client)
    result = _mcp_call(
        tester_client,
        session_id,
        call_id=2,
        tool=tool,
        arguments={"start_date": "2025-03-03", "number_of_days": -1, "end_date_type": "inclusive"},
    )
    assert result["result"]["structuredContent"]["result_date"] == expected


def test_generate_fristen_for_type_mabis_2026_is_not_empty_over_mcp(tester_client: TestClient) -> None:
    """MABIS 2026 returns Fristen over an MCP session (GPKE 2026 is the empty one)"""
    session_id = _mcp_session(tester_client)
    result = _mcp_call(
        tester_client,
        session_id,
        call_id=2,
        tool="generate_fristen_for_type",
        arguments={"year": 2026, "fristen_type": "MABIS"},
    )
    assert result["result"].get("isError") is not True, f"tool call errored: {result}"
    assert len(result["result"]["structuredContent"]["result"]) > 0


def test_end_date_type_inclusive_matches_the_generated_nwt_fristen() -> None:
    """
    the nWT Fristen equal add_working_days(last day of the previous month, n, inclusive); 'exclusive' differs;
    the description says exactly that (months starting on a weekend or holiday are included)
    """
    generator = FristenkalenderGenerator()
    checked = 0
    anchors_seen: set[date] = set()
    for year in range(2022, 2028):
        for frist in generator.generate_all_fristen(year):
            if frist.label.endswith("LWT"):
                continue
            n = int(frist.label.removesuffix("WT"))
            # the Frist counts from the first day of its own month or of one of the months before (e.g. 42WT)
            candidates = [date(frist.date.year, frist.date.month, 1)]
            for _ in range(3):
                candidates.append((candidates[-1] - timedelta(days=1)).replace(day=1))
            matching = [
                first
                for first in candidates
                if add_working_days_endpoint(first - timedelta(days=1), n, "inclusive").result_date == frist.date
            ]
            assert matching, f"{frist.label} {frist.date}: no anchor month reproduces it with 'inclusive'"
            anchors_seen.add(matching[0])
            checked += 1
            assert add_working_days_endpoint(matching[0] - timedelta(days=1), n, "exclusive").result_date > frist.date
    assert checked > 500
    assert date(2025, 3, 1) in anchors_seen  # 2025-03-01 is a Saturday
    assert date(2026, 1, 1) in anchors_seen  # public holiday
    tools = {t.name: t for t in asyncio.run(_build_test_mcp(app)._list_tools())}  # pylint: disable=protected-access
    description = tools["add_working_days"].parameters["properties"]["end_date_type"]["description"]
    assert "The nWT Fristen (5WT, 10WT, ... 42WT, counted from the start of a month) correspond to 'inclusive'" in (
        description
    )
    assert "when start is the last day of the previous month" in description
    assert "5WT Frist of March 2025 is 2025-03-07, the result for start 2025-02-28" in description
    assert "LWT and 3LWT are counted back from the month end and cannot be reproduced with this tool." in description
