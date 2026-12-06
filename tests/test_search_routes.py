# /api/search and /api/match back the web UI's 搜索 panel.

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from bookget.adapters.registry import AdapterRegistry
from bookget.server.routes import setup_routes


class FakeTaskManager:
    def __init__(self):
        self.calls = []

    async def search(self, site, q, limit, offset):
        self.calls.append(("search", site, q, limit, offset))
        return {"query": q, "total_hits": 1, "has_more": False,
                "continuation": None,
                "results": [{"title": "周易", "url": "https://ctext.org/book-of-changes"}]}

    async def match_book(self, site, title, authors):
        self.calls.append(("match", site, title, authors))
        return {"title": title, "authors": authors,
                "results": [{"id": site, "name": "x", "url": "https://u", "type": "text"}]}


async def _client(tm):
    app = web.Application()
    app["task_manager"] = tm
    setup_routes(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


@pytest.mark.asyncio
async def test_search_route():
    tm = FakeTaskManager()
    client = await _client(tm)
    try:
        r = await client.get("/api/search", params={"site": "ctext", "q": "周易", "limit": "5"})
        assert r.status == 200
        data = await r.json()
        assert data["results"][0]["title"] == "周易"
        assert tm.calls == [("search", "ctext", "周易", 5, 0)]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_match_route_splits_authors():
    tm = FakeTaskManager()
    client = await _client(tm)
    try:
        r = await client.get("/api/match", params={
            "site": "wikisource", "title": "周易", "authors": "王弼，孔颖达, "})
        assert r.status == 200
        assert tm.calls == [("match", "wikisource", "周易", ["王弼", "孔颖达"])]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_match_route_requires_title():
    client = await _client(FakeTaskManager())
    try:
        r = await client.get("/api/match", params={"site": "wikisource"})
        assert r.status == 400
    finally:
        await client.close()


def test_sites_list_reports_search_and_match():
    sites = {a["id"]: a for a in AdapterRegistry.list_adapters()}
    assert sites["ctext"]["search"] and sites["ctext"]["match"]
    assert sites["npm_taipei"]["search"] and not sites["npm_taipei"]["match"]
    assert not sites["bodleian"]["search"]
