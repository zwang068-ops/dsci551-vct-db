"""
Reference data for the two small fixed tables.

Agents and maps are seeded rather than scraped. Both lists change when Riot
ships new content, so the loader treats them as a starting point and adds any
unseen name it meets in the match data (role 'Duelist' as a placeholder for a
new agent), instead of failing a load over a missing lookup row. The build
prints any name it had to add, so the list can be brought up to date.

Ids follow list order: the original agents alphabetically, then LATER_AGENTS
in release order, so adding an agent never renumbers the ones before it.
"""

AGENT_ROLES: dict[str, str] = {
    # Duelists
    "Jett": "Duelist", "Phoenix": "Duelist", "Reyna": "Duelist",
    "Raze": "Duelist", "Yoru": "Duelist", "Neon": "Duelist",
    "Iso": "Duelist", "Waylay": "Duelist",
    # Initiators
    "Sova": "Initiator", "Breach": "Initiator", "Skye": "Initiator",
    "KAY/O": "Initiator", "Kayo": "Initiator", "Fade": "Initiator",
    "Gekko": "Initiator", "Tejo": "Initiator",
    # Controllers
    "Brimstone": "Controller", "Viper": "Controller", "Omen": "Controller",
    "Astra": "Controller", "Harbor": "Controller", "Clove": "Controller",
    # Sentinels
    "Sage": "Sentinel", "Cypher": "Sentinel", "Killjoy": "Sentinel",
    "Chamber": "Sentinel", "Deadlock": "Sentinel", "Vyse": "Sentinel",
}

# Released after the list above was written, in release order.
LATER_AGENTS: dict[str, str] = {
    "Veto": "Sentinel",     # October 2025
    "Miks": "Controller",   # March 2026
}

MAPS: list[str] = [
    "Ascent", "Bind", "Breeze", "Fracture", "Haven", "Icebox",
    "Lotus", "Pearl", "Split", "Sunset", "Abyss", "Corrode", "Summit",
]

DEFAULT_ROLE = "Duelist"


def normalise_agent(name: str) -> str:
    """vlr.gg writes KAY/O as 'Kayo' in some places; fold the variants."""
    n = (name or "").strip()
    if n.lower().replace("/", "") == "kayo":
        return "KAY/O"
    return n
