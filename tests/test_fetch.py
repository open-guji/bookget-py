"""统一下载层 bookget.fetch 的离线测试（本地 aiohttp 服务器，不连外网）。"""
import hashlib
import json

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

from bookget.fetch import Fetcher, FetchItem, commons_upload_url, load_items
from bookget.fetch.core import host_profile
from bookget.fetch.remote import chunk_items

DATA = bytes(range(256)) * 400  # 102400 B


def _app(hits):
    async def ok(request):
        hits["ok"] = hits.get("ok", 0) + 1
        rng = request.headers.get("Range")
        if rng:
            start = int(rng.split("=")[1].rstrip("-"))
            return web.Response(body=DATA[start:], status=206)
        return web.Response(body=DATA)

    async def limited(request):
        return web.Response(status=429, headers={"Retry-After": "600"})

    async def short_wait(request):
        hits["sw"] = hits.get("sw", 0) + 1
        if hits["sw"] == 1:
            return web.Response(status=429, headers={"Retry-After": "0"})
        return web.Response(body=DATA)

    async def forbidden(request):
        return web.Response(status=403)

    app = web.Application()
    app.add_routes([web.get("/ok", ok), web.get("/limited", limited), web.get("/sw", short_wait),
                    web.get("/forbidden", forbidden)])
    return app


@pytest_asyncio.fixture
async def server():
    hits = {}
    srv = TestServer(_app(hits))
    await srv.start_server()
    yield srv, hits
    await srv.close()


def test_commons_upload_url_matches_wikimedia_layout():
    assert commons_upload_url("File:Example.jpg") == \
        "https://upload.wikimedia.org/wikipedia/commons/a/a9/Example.jpg"
    # 空格→下划线，CJK 百分号编码
    u = commons_upload_url("A 书.djvu")
    h = hashlib.md5("A_书.djvu".encode()).hexdigest()
    assert u == f"https://upload.wikimedia.org/wikipedia/commons/{h[0]}/{h[:2]}/A_%E4%B9%A6.djvu"


def test_host_profile_wikimedia_is_polite():
    p = host_profile("https://upload.wikimedia.org/x")
    assert p.min_interval >= 2 and "bookget" in p.user_agent
    assert host_profile("https://example.com/").min_interval < 2


def test_load_items_formats(tmp_path):
    f = tmp_path / "l.txt"
    f.write_text("# c\nhttp://a/x.pdf\nhttp://a/y.pdf\tsub/y.pdf\n"
                 + json.dumps({"url": "http://a/z", "dest": "z.bin", "sha1": "ab", "size": 3}) + "\n",
                 encoding="utf-8")
    items = load_items(str(f))
    assert [i.dest for i in items] == ["x.pdf", "sub/y.pdf", "z.bin"]
    assert items[2].sha1 == "ab" and items[2].size == 3


def test_chunk_items_respects_count_and_size():
    items = [FetchItem(f"http://a/{i}", f"{i}.bin") for i in range(20)]
    assert [len(b) for b in chunk_items(items, 8)] == [8, 8, 4]
    big = [FetchItem("http://a/" + "x" * 30000, f"{i}") for i in range(4)]
    assert all(len(b) <= 1 for b in chunk_items(big, 8))


@pytest.mark.asyncio
async def test_fetch_ok_and_skip(server, tmp_path):
    srv, hits = server
    item = FetchItem(str(srv.make_url("/ok")), "a/b.bin", sha1=hashlib.sha1(DATA).hexdigest(), size=len(DATA))
    async with Fetcher(tmp_path) as f:
        r = await f.fetch(item)
        assert r.status == "ok" and (tmp_path / "a/b.bin").read_bytes() == DATA
        r2 = await f.fetch(item)
    assert r2.status == "skipped" and hits["ok"] == 1


@pytest.mark.asyncio
async def test_fetch_resumes_part_file(server, tmp_path):
    srv, _ = server
    (tmp_path / "r.bin.part").write_bytes(DATA[:5000])
    async with Fetcher(tmp_path) as f:
        r = await f.fetch(FetchItem(str(srv.make_url("/ok")), "r.bin", size=len(DATA)))
    assert r.status == "ok" and (tmp_path / "r.bin").read_bytes() == DATA


@pytest.mark.asyncio
async def test_fetch_bad_sha1_not_kept(server, tmp_path):
    srv, _ = server
    async with Fetcher(tmp_path, retries=2) as f:
        r = await f.fetch(FetchItem(str(srv.make_url("/ok")), "bad.bin", sha1="0" * 40))
    assert r.status == "failed" and not (tmp_path / "bad.bin").exists()


@pytest.mark.asyncio
async def test_long_retry_after_fails_fast_and_trips_host(server, tmp_path):
    srv, _ = server
    async with Fetcher(tmp_path, max_wait=5) as f:
        r1 = await f.fetch(FetchItem(str(srv.make_url("/limited")), "1"))
        r2 = await f.fetch(FetchItem(str(srv.make_url("/ok")), "2"))   # 同站后续文件直接跳过
    assert r1.status == "rate_limited" and r1.retry_after == 600
    assert r2.status == "rate_limited" and not (tmp_path / "2").exists()


@pytest.mark.asyncio
async def test_short_retry_after_waits_then_succeeds(server, tmp_path):
    srv, _ = server
    async with Fetcher(tmp_path, max_wait=5) as f:
        r = await f.fetch(FetchItem(str(srv.make_url("/sw")), "s.bin"))
    assert r.status == "ok"


@pytest.mark.asyncio
async def test_403_is_blocked_not_retried(server, tmp_path):
    srv, _ = server
    async with Fetcher(tmp_path) as f:
        r = await f.fetch(FetchItem(str(srv.make_url("/forbidden")), "f"))
    assert r.status == "blocked" and r.http_status == 403


def test_harvard_is_local_only_and_runner_defaults_local(monkeypatch):
    from bookget.fetch.cli import _default_via
    assert host_profile("https://mps.lib.harvard.edu/x").local_only
    assert not host_profile("https://upload.wikimedia.org/x").local_only
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert _default_via() == "local"
