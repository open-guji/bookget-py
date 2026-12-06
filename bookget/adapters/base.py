# Base Site Adapter - Abstract base class for all site adapters

from abc import ABC, abstractmethod
from typing import List, Optional, Dict, Any, Callable
from urllib.parse import urlparse

from ..models.book import BookMetadata, Resource
from ..models.manifest import (
    DownloadManifest, ManifestNode, NodeStatus, NodeType, ResourceKind,
)
from ..models.search import SearchResponse
from ..text_parsers.base import StructuredText


class BaseSiteAdapter(ABC):
    """
    Abstract base class for site adapters.
    
    Each site adapter handles a specific digital library website,
    implementing metadata extraction and resource listing.
    """

    # Class attributes for adapter registration
    site_name: str = ""                 # Human-readable name
    site_id: str = ""                   # Internal identifier
    site_domains: List[str] = []        # Domains this adapter handles

    # Capability flags
    supports_iiif: bool = False
    supports_text: bool = False
    supports_images: bool = True
    supports_pdf: bool = False
    supports_search: bool = False
    # Write raw_metadata to raw.<site_id>.json beside metadata.json on download
    persist_raw_metadata: bool = False

    # HTTP configuration
    default_headers: Dict[str, str] = {}
    requires_auth: bool = False

    def __init__(self, config: Any = None):
        """Initialize the adapter with optional configuration."""
        self.config = config
        self._session = None

    @classmethod
    def can_handle(cls, url: str) -> bool:
        """
        Check if this adapter can handle the given URL.
        
        Default implementation checks if URL domain matches site_domains.
        Override for more complex URL matching.
        """
        if not cls.site_domains:
            return False

        try:
            parsed = urlparse(url)
            domain = parsed.netloc.lower()

            for site_domain in cls.site_domains:
                if site_domain.lower() in domain:
                    return True
        except Exception:
            pass

        return False

    @abstractmethod
    def extract_book_id(self, url: str) -> str:
        """
        Extract the book ID from a URL.
        
        Args:
            url: The URL to extract ID from
            
        Returns:
            The extracted book ID string
        """
        pass

    @abstractmethod
    async def get_metadata(self, book_id: str, index_id: str = "") -> BookMetadata:
        """
        Fetch complete metadata for a book.
        
        Args:
            book_id: The book identifier
            
        Returns:
            BookMetadata object with all available information
        """
        pass

    @abstractmethod
    async def get_image_list(self, book_id: str) -> List[Resource]:
        """
        Get list of image resources for the book.
        
        Args:
            book_id: The book identifier
            
        Returns:
            List of Resource objects for images
        """
        pass

    async def get_structured_text(
        self, book_id: str, index_id: str = "",
        progress_callback: Callable[[int, int], None] = None,
    ) -> Optional[StructuredText]:
        """
        Get structured text content if available.

        Returns a StructuredText object preserving chapter/paragraph hierarchy.
        Override in subclasses that support text resources.

        Args:
            book_id: The book identifier
            progress_callback: Optional callback (downloaded, total)

        Returns:
            StructuredText object or None if not available
        """
        return None

    async def get_text_content(self, book_id: str, index_id: str = "") -> Optional[str]:
        """
        Get text content as plain string.

        Default implementation converts from structured text if available.
        Override in subclasses for custom behavior.

        Args:
            book_id: The book identifier

        Returns:
            Text content string or None if not available
        """
        structured = await self.get_structured_text(book_id, index_id=index_id)
        if structured:
            from ..text_converters import PlainTextConverter
            return PlainTextConverter().convert(structured.to_dict())
        return None

    async def get_iiif_manifest(self, book_id: str) -> Optional[dict]:
        """
        Get IIIF manifest if available.
        
        Override in subclasses that support IIIF.
        
        Args:
            book_id: The book identifier
            
        Returns:
            IIIF manifest as dict or None if not available
        """
        return None

    async def get_pdf_url(self, book_id: str) -> Optional[str]:
        """
        Get PDF download URL if available.
        
        Override in subclasses that support PDF downloads.
        
        Args:
            book_id: The book identifier
            
        Returns:
            PDF URL string or None if not available
        """
        return None

    # ------------------------------------------------------------------
    # Search (optional capability)
    # ------------------------------------------------------------------

    async def search(
        self,
        query: str,
        limit: int = 20,
        offset: int = 0,
    ) -> SearchResponse:
        """Search for books on this site.

        Override in adapters that support search (set supports_search = True).

        Args:
            query: Search keywords
            limit: Maximum number of results
            offset: Pagination offset

        Returns:
            SearchResponse with results
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support search"
        )

    # ------------------------------------------------------------------
    # Incremental discovery & download (new API)
    # ------------------------------------------------------------------

    async def discover_structure(
        self,
        book_id: str,
        index_id: str = "",
        depth: int = 1,
        progress_callback: Callable[[str, str], None] = None,
    ) -> DownloadManifest:
        """Discover the book's structure as a manifest tree.

        Override in adapters that support progressive/lazy discovery.
        Default implementation builds a flat manifest from the existing
        get_image_list() / get_metadata() methods.

        Args:
            book_id: The book identifier
            index_id: Optional global index ID
            depth: How deep to expand (-1 = full, 1 = top level only)
            progress_callback: callback(event_type, message)
        """
        return await self._discover_from_legacy(book_id, index_id)

    async def expand_node(
        self,
        book_id: str,
        manifest: DownloadManifest,
        node_id: str,
        depth: int = 1,
        progress_callback: Callable[[str, str], None] = None,
    ) -> Optional[ManifestNode]:
        """Expand a specific node in an existing manifest.

        Override for adapters with lazy tree expansion (e.g. Hanchi).
        Default: no-op, returns the node unchanged.
        """
        node = manifest.find_node(node_id)
        if node:
            node.expandable = False
        return node

    async def download_node(
        self,
        book_id: str,
        node: ManifestNode,
        output_dir: "Path",
        progress_callback: Callable[[int, int], None] = None,
    ) -> ManifestNode:
        """Download content for a single manifest node.

        Override in adapters that need custom per-node download logic.

        The default handles the flat manifest that _discover_from_legacy()
        builds, so adapters that only implement the legacy API
        (get_image_list / get_structured_text) still work in interactive
        mode, the UI and ``download --incremental``. It used to raise
        NotImplementedError, which made those paths fail outright for
        识典 / ctext / archive.org / NLC 古籍 / 故宫 (issue #10) while
        plain ``download`` worked fine.

        Files land where plain ``download`` puts them (images/, text/), so
        both modes can resume each other's partial downloads.
        """
        from pathlib import Path

        output_dir = Path(output_dir)
        if node.resource_kind == ResourceKind.IMAGE or node.source_data.get("images") \
                or node.source_data.get("image_urls"):
            return await self._download_image_node(
                book_id, node, output_dir / "images", progress_callback)
        if node.resource_kind == ResourceKind.TEXT and self.supports_text:
            return await self._download_text_node(
                book_id, node, output_dir / "text", progress_callback)
        if node.node_type == NodeType.ROOT and not node.children:
            # Discovery found nothing (e.g. the metadata request failed);
            # say that instead of blaming download_node.
            raise RuntimeError(
                f"{self.site_name or self.site_id}: no images or text were "
                f"discovered for {book_id}; check the URL or network")
        raise NotImplementedError(
            f"{self.__class__.__name__} does not implement download_node "
            f"for node {node.id!r}")

    async def _refresh_image_urls(self, book_id: str) -> Dict[str, str]:
        """Re-list images and map filename -> fresh URL.

        Manifests persist image URLs, but some sites sign them with a short
        expiry (识典's byteimg x-signature), so a manifest reused later (or a
        slow download) holds dead links. Fetched at most once per book per
        adapter instance, and only after a download actually failed.
        """
        cache = self.__dict__.setdefault("_fresh_image_urls", {})
        if book_id not in cache:
            try:
                resources = await self.get_image_list(book_id)
            except Exception as e:
                from ..logger import logger
                logger.warning(f"Could not refresh image URLs for {book_id}: {e}")
                resources = []
            cache[book_id] = {r.get_filename(): r.url for r in resources}
        return cache[book_id]

    async def _download_image_node(
        self,
        book_id: str,
        node: ManifestNode,
        img_dir: "Path",
        progress_callback: Callable[[int, int], None] = None,
    ) -> ManifestNode:
        """Download the images recorded in a legacy volume node."""
        import asyncio
        from ..downloaders.base import ImageDownloader
        from ..logger import logger
        from ..models.book import Resource, ResourceType

        images = node.source_data.get("images")
        if not images:
            urls = node.source_data.get("image_urls", [])
            images = [{"url": u, "filename": f"{i + 1:04d}.jpg"}
                      for i, u in enumerate(urls)]
        if not images:
            logger.warning(f"[{self.site_id}] node {node.id} has no images")
            node.status = NodeStatus.FAILED
            return node

        dl_config = getattr(self.config, "download", None)
        min_size = getattr(dl_config, "min_image_size", 1024)
        request_delay = getattr(dl_config, "request_delay", 0) or 0
        downloader = ImageDownloader(dl_config)
        headers = self.get_headers()
        # TNM-style adapters expose a per-resource fetcher (tile stitching)
        # instead of plainly fetchable URLs; mirror ResourceManager here.
        fetch_one = None
        if hasattr(type(self), "fetch_resource"):
            candidate = getattr(self, "fetch_resource", None)
            if callable(candidate):
                fetch_one = candidate

        node.status = NodeStatus.DOWNLOADING
        node.total_items = len(images)
        img_dir.mkdir(parents=True, exist_ok=True)
        total = len(images)
        done = 0

        def make_resource(item: dict, i: int, url: str) -> Resource:
            return Resource(
                url=url,
                resource_type=ResourceType.IMAGE,
                order=i + 1,
                page=item.get("page") or "",
                volume=item.get("volume") or "",
                filename=item.get("filename") or f"{i + 1:04d}.jpg",
            )

        async def fetch(resource: Resource, path) -> bool:
            if request_delay > 0:
                await asyncio.sleep(request_delay)
            try:
                if fetch_one is not None:
                    return bool(await fetch_one(resource, path))
                return await downloader.download_with_retry(resource, path, headers)
            except Exception as e:
                logger.warning(f"[{self.site_id}] failed {resource.url}: {e}")
                return False

        async def download_one(i: int, item: dict) -> bool:
            nonlocal done
            resource = make_resource(item, i, item.get("url", ""))
            path = img_dir / resource.get_filename()
            ok = path.exists() and path.stat().st_size >= min_size
            if not ok and resource.url:
                ok = await fetch(resource, path)
            if not ok:
                # Signed URLs expire: re-list once and retry with a fresh one.
                fresh = (await self._refresh_image_urls(book_id)).get(
                    resource.get_filename())
                if fresh and fresh != resource.url:
                    resource.url = fresh
                    item["url"] = fresh
                    ok = await fetch(resource, path)
            if ok:
                done += 1
                if progress_callback:
                    progress_callback(done, total)
            return ok

        try:
            # Concurrency is bounded by the downloader's own semaphore.
            await asyncio.gather(*[download_one(i, it) for i, it in enumerate(images)])
        finally:
            await downloader.close()

        node.downloaded_items = done
        node.failed_items = total - done
        node.local_path = str(img_dir)
        node.status = (NodeStatus.COMPLETED if done == total
                       else NodeStatus.FAILED)
        return node

    async def _download_text_node(
        self,
        book_id: str,
        node: ManifestNode,
        text_dir: "Path",
        progress_callback: Callable[[int, int], None] = None,
    ) -> ManifestNode:
        """Fetch the full text for a legacy text node, saved like plain download."""
        import inspect
        import json

        node.status = NodeStatus.DOWNLOADING
        raw_path = text_dir / f"raw.{self.site_id}.json"
        legacy_json = text_dir / "structured.json"
        if (raw_path.exists() and raw_path.stat().st_size > 0) or \
                (legacy_json.exists() and legacy_json.stat().st_size > 0):
            node.status = NodeStatus.COMPLETED
            node.downloaded_items = node.total_items = 1
            node.local_path = str(text_dir)
            return node

        index_id = node.source_data.get("index_id", "")
        kwargs: Dict[str, Any] = {"index_id": index_id}
        if "progress_callback" in inspect.signature(
                self.get_structured_text).parameters:
            kwargs["progress_callback"] = None
        structured = await self.get_structured_text(book_id, **kwargs)

        text_dir.mkdir(parents=True, exist_ok=True)
        if structured:
            raw_path.write_text(
                json.dumps(structured.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        else:
            text = await self.get_text_content(book_id)
            if not text:
                node.status = NodeStatus.FAILED
                node.failed_items = 1
                return node
            (text_dir / "content.txt").write_text(text, encoding="utf-8")

        node.downloaded_items = node.total_items = 1
        node.failed_items = 0
        node.local_path = str(text_dir)
        node.status = NodeStatus.COMPLETED
        if progress_callback:
            progress_callback(1, 1)
        return node

    async def _discover_from_legacy(
        self, book_id: str, index_id: str = "",
    ) -> DownloadManifest:
        """Build a flat manifest from legacy get_image_list() + get_metadata().

        Used as fallback for adapters that haven't overridden
        discover_structure().
        """

        metadata = await self.get_metadata(book_id, index_id=index_id)
        manifest = DownloadManifest(
            book_id=book_id,
            source_url=metadata.source_url or "",
            source_site=self.site_id,
            title=metadata.title,
            metadata={
                k: v for k, v in metadata.to_dict().items()
                if k in ("title", "creators", "dynasty", "category",
                         "volumes", "pages", "collection_unit")
                and v
            },
        )

        root = ManifestNode(
            id=book_id,
            title=metadata.title,
            node_type=NodeType.ROOT,
            status=NodeStatus.DISCOVERED,
        )

        # Group images by volume.
        # get_image_list() is also what PDF-only sites return their files from
        # (nlc_read, taiwan_ebook), so gating on supports_images alone made
        # those sites discover an empty manifest.
        if self.supports_images or self.supports_pdf:
            images = await self.get_image_list(book_id)
            if images:
                volumes: dict[str, list] = {}
                for img in images:
                    vol = img.volume or "default"
                    volumes.setdefault(vol, []).append(img)

                for vol_id, vol_images in sorted(volumes.items()):
                    vol_node = ManifestNode(
                        id=f"vol_{vol_id}",
                        title=f"Volume {vol_id}" if vol_id != "default" else "Images",
                        node_type=NodeType.VOLUME,
                        status=NodeStatus.DISCOVERED,
                        resource_kind=ResourceKind.IMAGE,
                        image_count=len(vol_images),
                        total_items=len(vol_images),
                        source_data={
                            "image_urls": [img.url for img in vol_images],
                            "images": [
                                {
                                    "url": img.url,
                                    "filename": img.get_filename(),
                                    "page": img.page,
                                    "volume": img.volume,
                                }
                                for img in vol_images
                            ],
                        },
                    )
                    root.children.append(vol_node)
                root.image_count = len(images)

        # Text as a single node
        if self.supports_text:
            text_node = ManifestNode(
                id=f"{book_id}_text",
                title="Full Text",
                node_type=NodeType.CHAPTER,
                status=NodeStatus.DISCOVERED,
                resource_kind=ResourceKind.TEXT,
                text_count=1,
                total_items=1,
                # download_node() needs it: 识典 looks text up by index_id.
                source_data={"index_id": index_id} if index_id else {},
            )
            root.children.append(text_node)
            root.text_count = 1

        root.children_count = len(root.children)
        manifest.root = root
        manifest.discovery_complete = True
        return manifest

    def get_headers(self, url: str = None) -> Dict[str, str]:
        """
        Get HTTP headers for requests to this site.
        
        Override to customize headers per-request.
        """
        headers = dict(self.default_headers)

        # Add default User-Agent if not already set
        if "User-Agent" not in headers:
            headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

        if self.config and hasattr(self.config, 'download'):
            headers["User-Agent"] = self.config.download.user_agent
        return headers

    async def close(self):
        """Clean up resources (e.g., close HTTP session)."""
        if self._session:
            await self._session.close()
            self._session = None

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} site='{self.site_name}'>"
