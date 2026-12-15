import asyncio

from backend.app.schemas.evidence import AccessStatus, Evidence
from backend.app.services import link_check


def _ev(url):
    return Evidence(application_id="a", verification_run_id="r", agent_name="media", field_name="news.coverage", observed_value="x", source_name=url,
                    source_url=url, source_type="news", source_reliability=0.7, access_status=AccessStatus.SEARCH_SNIPPET_ONLY)


def test_a_cited_website_that_does_not_exist_is_dropped_not_cited():
    out, dead = asyncio.run(link_check.drop_dead_citations([_ev("https://no-such-site-for-gem-tests.invalid/blog/owners")], timeout=4))
    assert list(dead) == ["https://no-such-site-for-gem-tests.invalid/blog/owners"]
    assert out[0].access_status == AccessStatus.NOT_FOUND and "DNS" in out[0].reason
