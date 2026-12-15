"""Integration fixtures: a real gem-research-mcp server (Streamable HTTP) with mocked Tavily/Exa/GLEIF HTTP transports."""
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from backend.app.mcp_server.config import McpSettings
from backend.app.mcp_server.context import Ctx
from backend.app.mcp_server.server import create_server

CALLS: list[str] = []


def provider_handler(request: httpx.Request) -> httpx.Response:
    host, path = request.url.host, request.url.path
    CALLS.append(f"{host}{path}")
    if host == "api.tavily.com" and path == "/search":
        return httpx.Response(200, json={"results": [{"title": "Sunrise Electronics - MCA", "url": "https://example.org/mca/sunrise",
                                                      "content": "Sunrise Electronics Private Limited, Active, India", "score": 0.9}]})
    if host == "api.tavily.com" and path == "/extract":
        return httpx.Response(200, json={"results": [{"url": "https://example.org/mca/sunrise", "raw_content": "Company: Sunrise"}], "failed_results": []})
    if host == "api.exa.ai" and path == "/search":
        return httpx.Response(200, json={"results": [{"title": "Exa hit", "url": "https://example.org/exa/1", "text": "exa text"}]})
    if host == "api.gleif.org" and path.endswith("/lei-records"):
        return httpx.Response(200, json={"data": [{"id": "5493001KJTIIGC8Y1R12", "attributes": {
            "lei": "5493001KJTIIGC8Y1R12", "entity": {"legalName": {"name": "Sunrise Electronics Private Limited"}, "jurisdiction": "IN",
                                                      "legalAddress": {"country": "IN"}, "status": "ACTIVE"}, "registration": {"status": "ISSUED"}},
            "links": {"self": "https://api.gleif.org/api/v1/lei-records/5493001KJTIIGC8Y1R12"}}]})
    if host == "api.gleif.org" and "parent" in path:
        return httpx.Response(404, json={"errors": [{"status": "404"}]})
    if host == "rdap.org" and path.startswith("/domain/"):
        return httpx.Response(200, json={"ldhName": "SUNTECH.EXAMPLE", "status": ["active"],
                                         "events": [{"eventAction": "registration", "eventDate": "2014-08-12T00:00:00Z"},
                                                    {"eventAction": "expiration", "eventDate": "2027-08-12T00:00:00Z"}],
                                         "entities": [{"roles": ["registrar"], "vcardArray": ["vcard", [["version", {}, "text", "4.0"],
                                                                                                         ["fn", {}, "text", "Example Registrar"]]]}],
                                         "links": [{"rel": "self", "href": "https://rdap.example/domain/suntech.example"}]})
    if host == "api.gdeltproject.org":
        return httpx.Response(200, json={"articles": [
            {"url": "https://news.example/a1", "title": "Sunrise Electronics expands LED plant", "seendate": "20261101T000000Z", "domain": "news.example"},
            {"url": "https://news.example/a2", "title": "Sunrise Electronics director arrested in GST fraud probe", "seendate": "20261020T000000Z",
             "domain": "news.example"}]})
    if host == "probe42.test":
        assert request.headers.get("x-api-key") == "p42-test"
        return httpx.Response(200, json={"data": {"company": {"legal_name": "SUNRISE ELECTRONICS PRIVATE LIMITED", "cin": path.split("/")[-2],
                                                              "efiling_status": "Active"}, "authorized_signatories": [{"name": "RAMESH IYER", "din": "01234567"}]}})
    return httpx.Response(500)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def mcp_env(tmp_path):
    CALLS.clear()
    s = McpSettings(_env_file=None, tavily_api_key="tvly-test", exa_api_key="exa-test", data_dir=tmp_path / "d", max_retries=1)
    client = httpx.AsyncClient(transport=httpx.MockTransport(provider_handler))
    ctx = Ctx(s, client)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(create_server(ctx).http_app(path="/mcp"), host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield {"url": f"http://127.0.0.1:{port}/mcp", "ctx": ctx, "calls": CALLS, "settings": s}
    server.should_exit = True
    th.join(timeout=5)
