# Regression tests for issue #10: adapters that only implement the legacy API
# (get_image_list / get_structured_text) must still work in the manifest path
# (interactive mode, UI, `download --incremental`), which calls download_node().
# BaseSiteAdapter.download_node used to raise NotImplementedError, so 识典 /
# ctext / archive.org / NLC 古籍 / 故宫 failed with
# "ShidianGujiAdapter does not implement download_node".

import json

import pytest

from bookget.adapters.base import BaseSiteAdapter
from bookget.config import Config
from bookget.core.resource_manager import ResourceManager
from bookget.downloaders.base import ImageDownloader
from bookget.models.book import BookMetadata, Resource, ResourceType
from bookget.models.manifest import NodeStatus, ResourceKind
from bookget.text_parsers.base import StructuredText

pytestmark = pytest.mark.asyncio(loop_scope="function")

JPEG = b"\xff\xd8\xff" + b"x" * 2000


class LegacyAdapter(BaseSiteAdapter):
    """Minimal adapter using only the legacy API, like ShidianGujiAdapter."""

    site_name = "Legacy test site"
    site_id = "legacytest"
    site_domains = []
    supports_text = True

    def __init__(self, config=None, urls=None):
        super().__init__(config)
        self.urls = urls or ["https://img.example/1?sig=old",
                             "https://img.example/2?sig=old"]
        self.image_list_calls = 0
        self.text_calls = []

    def extract_book_id(self, url):
        return "book1"

    async def get_metadata(self, book_id, index_id=""):
        return BookMetadata(id=book_id, title="测试书")

    async def get_image_list(self, book_id):
        self.image_list_calls += 1
        return [Resource(url=u, resource_type=ResourceType.IMAGE, order=i + 1)
                for i, u in enumerate(self.urls)]

    async def get_structured_text(self, book_id, index_id="",
                                  progress_callback=None):
        self.text_calls.append(index_id)
        return StructuredText(title="测试书")


@pytest.fixture
def config():
    cfg = Config()
    cfg.download.retry_attempts = 1
    cfg.download.request_delay = 0
    cfg.download.min_image_size = 10
    return cfg


def fake_http(monkeypatch, good=lambda url: True):
    """Replace the network: write a JPEG for URLs `good` accepts."""
    fetched = []

    async def download_with_retry(self, resource, output_path, headers=None):
        fetched.append(resource.url)
        if not good(resource.url):
            return False
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(JPEG)
        return True

    monkeypatch.setattr(ImageDownloader, "download_with_retry",
                        download_with_retry)
    return fetched


def node_of(manifest, kind):
    return next(n for n in manifest.root.children if n.resource_kind == kind)


async def test_image_node_downloads_into_images_dir(config, tmp_path, monkeypatch):
    fetched = fake_http(monkeypatch)
    adapter = LegacyAdapter(config)
    manifest = await adapter.discover_structure("book1")
    node = node_of(manifest, ResourceKind.IMAGE)

    progress = []
    await adapter.download_node("book1", node, tmp_path,
                                progress_callback=lambda d, t: progress.append((d, t)))

    assert node.status == NodeStatus.COMPLETED
    assert node.downloaded_items == 2
    assert sorted(p.name for p in (tmp_path / "images").iterdir()) == \
        ["0001.jpg", "0002.jpg"]
    assert len(fetched) == 2
    assert progress[-1] == (2, 2)


async def test_existing_images_are_skipped(config, tmp_path, monkeypatch):
    fetched = fake_http(monkeypatch)
    adapter = LegacyAdapter(config)
    manifest = await adapter.discover_structure("book1")
    node = node_of(manifest, ResourceKind.IMAGE)
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "0001.jpg").write_bytes(JPEG)

    await adapter.download_node("book1", node, tmp_path)

    assert node.status == NodeStatus.COMPLETED
    assert fetched == ["https://img.example/2?sig=old"]


async def test_expired_signed_urls_are_refreshed_once(config, tmp_path, monkeypatch):
    # 识典's image URLs carry an expiring signature; a manifest reused later
    # holds dead links. The adapter should re-list once and retry.
    fetched = fake_http(monkeypatch, good=lambda u: "sig=new" in u)
    adapter = LegacyAdapter(config)
    manifest = await adapter.discover_structure("book1")
    node = node_of(manifest, ResourceKind.IMAGE)
    adapter.urls = ["https://img.example/1?sig=new",
                    "https://img.example/2?sig=new"]

    await adapter.download_node("book1", node, tmp_path)

    assert node.status == NodeStatus.COMPLETED
    assert adapter.image_list_calls == 2  # discover + a single refresh
    assert sorted(fetched) == sorted([
        "https://img.example/1?sig=old", "https://img.example/2?sig=old",
        "https://img.example/1?sig=new", "https://img.example/2?sig=new",
    ])
    # The manifest now records the working URLs.
    assert all("sig=new" in im["url"] for im in node.source_data["images"])


async def test_failed_images_mark_node_failed(config, tmp_path, monkeypatch):
    fake_http(monkeypatch, good=lambda u: u.endswith("/1?sig=old"))
    adapter = LegacyAdapter(config)
    manifest = await adapter.discover_structure("book1")
    node = node_of(manifest, ResourceKind.IMAGE)

    await adapter.download_node("book1", node, tmp_path)

    assert node.status == NodeStatus.FAILED
    assert node.downloaded_items == 1
    assert node.failed_items == 1


async def test_text_node_saved_like_plain_download(config, tmp_path):
    adapter = LegacyAdapter(config)
    manifest = await adapter.discover_structure("book1", index_id="IDX")
    node = node_of(manifest, ResourceKind.TEXT)

    await adapter.download_node("book1", node, tmp_path)

    assert node.status == NodeStatus.COMPLETED
    raw = tmp_path / "text" / "raw.legacytest.json"
    assert json.loads(raw.read_text(encoding="utf-8"))["title"] == "测试书"
    assert adapter.text_calls == ["IDX"]


async def test_incremental_download_end_to_end(config, tmp_path, monkeypatch):
    fake_http(monkeypatch)
    adapter = LegacyAdapter(config)
    monkeypatch.setattr("bookget.core.resource_manager.get_adapter",
                        lambda url, cfg=None: adapter)
    manager = ResourceManager(config)
    try:
        manifest = await manager.download_incremental(
            "https://legacy.example/book1", output_dir=tmp_path)
    finally:
        await manager.close()

    statuses = {n.id: n.status for n in manifest.root.children}
    assert all(s == NodeStatus.COMPLETED for s in statuses.values()), statuses
    assert (tmp_path / "images" / "0001.jpg").exists()
    assert (tmp_path / "text" / "raw.legacytest.json").exists()
