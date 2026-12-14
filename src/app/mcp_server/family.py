"""
The Hochfrequenz MCP server family: the one place in Python code that holds these URLs.

Every server of the family tells its agent in its ``instructions`` where to go for questions
it cannot answer itself (the ``Not here:`` paragraph, see :func:`app.mcp_server.build_instructions`).
"""

from typing import NamedTuple


class FamilyMember(NamedTuple):
    """one MCP server of the family"""

    slug: str
    display_name: str
    mcp_url: str
    signature_tool: str


FAMILY: tuple[FamilyMember, ...] = (
    FamilyMember("ahb-tabellen", "AHB-Tabellen", "https://ahb-tabellen.hochfrequenz.app/mcp", "get_ahb"),
    FamilyMember(
        "fristenkalender",
        "Fristenkalender",
        "https://fristenkalender-api.happyfield-64ecc075.westeurope.azurecontainerapps.io/mcp",
        "add_working_days",
    ),
    FamilyMember("bedingungsbaum", "Bedingungsbaum", "https://ahbicht.hochfrequenz.app/mcp", "parse_expression"),
    FamilyMember("ebd", "Entscheidungsbaumdiagramme", "https://ebd.hochfrequenz.app/mcp", "get_ebd"),
    FamilyMember("mako-prozesse", "MaKo-Prozesse", "https://mako-prozesse.hochfrequenz.app/mcp", "search_processes"),
)

OWN_SLUG = "fristenkalender"

# what an agent should ask the other servers instead (only the topics this server points away to)
NOT_HERE_TOPICS: dict[str, str] = {
    "ahb-tabellen": "content of a Prüfidentifikator (segments, codes)",
    "mako-prozesse": "which process step has which deadline, who sends what to whom",
}
