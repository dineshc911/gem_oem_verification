"""The research agents, in display order. Shared by the orchestrator, replay, progress tracking, the token log and the UI config.

Each agent answers a group of the 28 tests (config/test_list.json); the group is the only place that says which agent owns which test:
registry (1, 13-18), directors (22, which feeds 9 and 11), gst (19-21), ownership (2, 5-8, 10-12), control (3, 4, 9), digital (23-25), media (26-28).
Tests 13 and 14 are first decided in Python (CIN decode, GLEIF, public registry pages); the ownership and control agents run after the registry and directors agents.
Kept free of SDK imports so services can use it without loading the agent stack.
"""
AGENT_KEYS = ["registry", "directors", "gst", "ownership", "control", "digital", "media"]

AGENT_LABELS = {
    "registry": "Registry Agent",
    "directors": "Directors Agent",
    "gst": "GST & PAN Agent",
    "ownership": "Ownership Agent",
    "control": "Control & Business Agent",
    "digital": "Web & Marketplace Agent",
    "media": "Social & News Agent",
}

# test numbers each agent answers. 13/14 are Python-first; the registry agent only adds what the pages say.
AGENT_TESTS = {
    "registry": [1, 14, 15, 16, 17, 18],
    "directors": [22],
    "gst": [20, 19, 21],
    "ownership": [2, 8, 10, 11, 12, 5, 6, 7],
    "control": [3, 4, 9],
    "digital": [23, 24, 25],
    "media": [28, 26, 27],
}
LATE = ("ownership", "control")  # run after the registry and directors agents, using their findings and the GLEIF parent; each has its own search/fetch budget
