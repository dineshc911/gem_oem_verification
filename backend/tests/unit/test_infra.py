import pytest

from backend.app.config import Settings
from backend.app.mcp_server.services.cache_manager import CacheManager
from backend.app.mcp_server.services.citation_validator import check_public_url
from backend.app.mcp_server.services.usage_tracker import BudgetExceeded, UsageTracker
from backend.app.schemas.evidence import AccessStatus, Evidence, VerificationStatus
from backend.app.services import citation_validator as cv
from backend.app.services import evidence_aggregator as agg
from backend.app.services import report_service
from backend.app.services.storage_service import Storage
from backend.app.utils.exceptions import AppError
from backend.app.utils.identifiers import new_id


def test_storage_atomic_roundtrip_and_isolation(tmp_path):
    s = Storage(tmp_path)
    a, b = new_id(), new_id()
    s.write_json(s.app_dir(a, create=True) / "application.json", {"x": 1})
    assert s.read_json(s.app_dir(a) / "application.json") == {"x": 1}
    assert s.list_application_ids() == sorted([a])
    s.app_dir(b, create=True)
    s.append_jsonl(s.app_dir(a) / "audit.jsonl", {"n": 1})
    s.append_jsonl(s.app_dir(a) / "audit.jsonl", {"n": 2})
    assert [r["n"] for r in s.read_jsonl(s.app_dir(a) / "audit.jsonl")] == [1, 2]


def test_storage_rejects_path_traversal(tmp_path):
    s = Storage(tmp_path)
    for bad in ("../../etc", "..", "abc", "../" + new_id()):
        with pytest.raises(AppError):
            s.app_dir(bad)


def test_corrupt_file_is_quarantined(tmp_path):
    s = Storage(tmp_path)
    p = s.app_dir(new_id(), create=True) / "application.json"
    p.write_text("{not json", encoding="utf-8")
    assert s.read_json(p, default=None) is None
    assert p.with_suffix(".json.corrupt").exists()


def _ev(**kw):
    base = dict(field_name="applicant.country", submitted_value="India", observed_value="India", source_type="official_registry",
                source_url="https://example.org/record/1", access_status=AccessStatus.ACCESSIBLE)
    base.update(kw)
    return Evidence(**base)


def test_citation_validation():
    ok, _ = cv.validate(_ev(), {"https://example.org/record/1"})
    assert ok
    assert not cv.validate(_ev(source_url="https://example.org/record/1"), set())[0]  # not from any provider response
    assert not cv.validate(_ev(source_url="https://example.org/"), {"https://example.org/"})[0]  # homepage
    assert not cv.validate(_ev(source_url="javascript:alert(1)"), set())[0]
    cleaned = cv.apply([_ev(source_url="https://made-up.example/x")], set())[0]
    assert cleaned.source_url is None and cleaned.verification_status == VerificationStatus.UNVERIFIED and cleaned.manual_review_required


def test_failed_source_is_not_a_mismatch():
    rel = {"official_registry": 1.0}
    e = agg.aggregate([_ev(access_status=AccessStatus.CAPTCHA_REQUIRED, observed_value=None, source_url=None)], rel)[0]
    assert e.verification_status == VerificationStatus.UNVERIFIED and e.manual_review_required


def test_conflicting_reliable_sources():
    rel = {"official_registry": 1.0, "regulatory_filing": 0.9}
    ev = [_ev(observed_value="India"), _ev(observed_value="China", source_type="regulatory_filing", source_url="https://example.org/r/2")]
    out = agg.aggregate(ev, rel)
    assert all(e.verification_status == VerificationStatus.CONFLICTING for e in out)


def test_cache_ttl_and_keys(tmp_path):
    c = CacheManager(tmp_path, ttl_seconds=60)
    k = c.key("Tavily", "search", {"query": " Foo ", "application_id": "x"})
    assert k == c.key("tavily", "search", {"query": "foo", "application_id": "y"})  # normalised; app id not part of key
    assert c.get(k) is None
    c.set(k, {"a": 1})
    assert c.get(k) == {"a": 1} and c.hits == 1
    expired = CacheManager(tmp_path, ttl_seconds=-1)
    assert expired.get(k) is None


def test_usage_budgets(tmp_path):
    u = UsageTracker(tmp_path / "u.json", {"tavily": 2}, per_app_limit=2)
    u.reserve("tavily", 1, "app")
    u.reserve("tavily", 1, "app")
    with pytest.raises(BudgetExceeded):
        u.reserve("tavily", 1, "other")  # monthly budget
    u2 = UsageTracker(tmp_path / "u2.json", {}, per_app_limit=1)
    u2.reserve("exa", 1, "a")
    with pytest.raises(BudgetExceeded):
        u2.reserve("exa", 1, "a")  # per-application budget


def test_ssrf_blocking():
    for bad in ("http://127.0.0.1/", "http://169.254.169.254/latest/meta-data", "http://localhost:8000", "http://10.0.0.5/x",
                "file:///etc/passwd", "ftp://example.com", "http://metadata.google.internal/", "http://[::1]/"):
        assert not check_public_url(bad, resolve=False)[0], bad


def test_nat64_addresses_judged_by_embedded_ipv4():
    from backend.app.mcp_server.services.citation_validator import _blocked_ip
    assert not _blocked_ip("64:ff9b::a2f1:5591")  # 162.241.85.145: a public site reached through DNS64
    assert _blocked_ip("64:ff9b::7f00:1")  # 127.0.0.1 behind the translation prefix is still blocked
    assert _blocked_ip("64:ff9b::a9fe:a9fe")  # 169.254.169.254


def test_excel_formula_injection():
    assert report_service.safe("=HYPERLINK(\"http://evil\")").startswith("'")
    assert report_service.safe("+1+1").startswith("'") and report_service.safe("@SUM(A1)").startswith("'")
    assert report_service.safe("normal") == "normal"


def test_settings_replay_needs_no_keys_live_does():
    assert Settings(_env_file=None, execution_mode="replay").missing_live_credentials() == []
    live = Settings(_env_file=None, execution_mode="live", llm_provider="gemini")
    assert "TAVILY_API_KEY" in live.missing_live_credentials() and "GOOGLE_API_KEY" in live.missing_live_credentials()
    with pytest.raises(ValueError):
        Settings(_env_file=None, execution_mode="bogus")


def test_bare_addresses_get_https_but_unsafe_ones_stay_blocked():
    from backend.app.mcp_server.services.citation_validator import normalize_url
    assert normalize_url("goldenstarsurgical.com") == "https://goldenstarsurgical.com"
    assert normalize_url("linkedin.com/company/x") == "https://linkedin.com/company/x"
    assert normalize_url("https://example.com/a") == "https://example.com/a"
    assert not check_public_url(normalize_url("localhost:8000"), resolve=False)[0]
    assert not check_public_url(normalize_url("ftp://example.com"), resolve=False)[0]
    assert not check_public_url(normalize_url("file:///etc/passwd"), resolve=False)[0]
