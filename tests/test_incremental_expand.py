# Downloading "all nodes" must first expand PENDING sections of a shallow
# manifest (interactive mode discovers with depth=1).  Regression: a Hanchi
# book whose top level was 13 sections reported "No nodes to download".

import pytest

from bookget.adapters.base import BaseSiteAdapter
from bookget.config import Config
from bookget.core.resource_manager import ResourceManager
from bookget.models.manifest import (
    DownloadManifest, ManifestNode, NodeStatus, NodeType, ResourceKind,
)

pytestmark = pytest.mark.asyncio(loop_scope="function")


class SectionAdapter(BaseSiteAdapter):
    site_name = "Section test site"
    site_id = "sectiontest"
    site_domains = []
    supports_text = True

    def __init__(self, config=None):
        super().__init__(config)
        self.expanded = []
        self.downloaded = []

    def extract_book_id(self, url):
        return "book1"

    async def get_metadata(self, book_id, index_id=""):
        raise NotImplementedError

    async def get_image_list(self, book_id):
        return []

    async def discover_structure(self, book_id, index_id="", depth=1,
                                 progress_callback=None):
        root = ManifestNode(id="root", title="書", node_type=NodeType.ROOT,
                            status=NodeStatus.DISCOVERED,
                            resource_kind=ResourceKind.TEXT)
        for i in range(2):
            root.children.append(ManifestNode(
                id=f"s{i}", title=f"部{i}", node_type=NodeType.SECTION,
                status=NodeStatus.PENDING, expandable=True,
                resource_kind=ResourceKind.TEXT))
        m = DownloadManifest(book_id=book_id, source_url="x",
                             source_site=self.site_id, title="書")
        m.root = root
        return m

    async def expand_node(self, book_id, manifest, node_id, depth=1,
                          progress_callback=None):
        node = manifest.find_node(node_id)
        self.expanded.append(node_id)
        node.children = [ManifestNode(
            id=f"{node_id}c{j}", title=f"章{j}", node_type=NodeType.CHAPTER,
            status=NodeStatus.DISCOVERED, resource_kind=ResourceKind.TEXT)
            for j in range(2)]
        node.expandable = False
        node.status = NodeStatus.DISCOVERED
        return node

    async def download_node(self, book_id, node, output_dir,
                            progress_callback=None):
        self.downloaded.append(node.id)
        node.status = NodeStatus.COMPLETED
        return node


@pytest.mark.parametrize("concurrency", [1, 3])
async def test_download_all_expands_pending_sections(tmp_path, monkeypatch,
                                                     concurrency):
    config = Config()
    adapter = SectionAdapter(config)
    monkeypatch.setattr("bookget.core.resource_manager.get_adapter",
                        lambda url, cfg=None: adapter)
    manager = ResourceManager(config)
    try:
        # Shallow manifest on disk, as interactive mode leaves it.
        shallow = await adapter.discover_structure("book1")
        manager._save_hierarchical_manifests(shallow, tmp_path)
        await manager.download_incremental(
            "https://section.example/book1", output_dir=tmp_path,
            concurrency=concurrency)
    finally:
        await manager.close()

    assert sorted(adapter.expanded) == ["s0", "s1"]
    assert sorted(adapter.downloaded) == ["s0c0", "s0c1", "s1c0", "s1c1"]
