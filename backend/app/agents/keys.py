"""The research agents, in display order. Shared by the orchestrator, replay, progress tracking and the UI.

Kept free of ADK imports so services can use it without loading the agent stack.
"""
AGENT_KEYS = ["government", "ownership", "digital_presence", "media", "public_intelligence"]

AGENT_LABELS = {
    "government": "Registry Agent",
    "ownership": "Director & Ownership Agent",
    "digital_presence": "Web & Marketplace Agent",
    "media": "Social & News Agent",
    "public_intelligence": "Ownership-change News Agent",
}
