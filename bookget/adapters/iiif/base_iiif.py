# Base IIIF Adapter - Handles IIIF-compatible digital libraries

import asyncio
import json
import os
from pathlib import Path
from typing import List, Optional, Any
from urllib.parse import urlparse
import aiohttp

from ..base import BaseSiteAdapter
from ..registry import AdapterRegistry
from ...models.book import BookMetadata, Resource, ResourceType, Creator
from ...models.manifest import ManifestNode, NodeStatus
from ...logger import logger
from ...exceptions import MetadataExtractionError, SiteChallengeError


class BaseIIIFAdapter(BaseSiteAdapter):
    """
    Base adapter for IIIF-compatible digital libraries.
    
    This adapter can be subclassed for specific IIIF sites that require
    custom manifest URL construction or metadata extraction.
    
    IIIF Presentation API 2.0 reference:
    https://iiif.io/api/presentation/2.1/
    """

    supports_iiif = True
    supports_images = True
    supports_text = False  # Most IIIF sites don't provide text

    # Subclasses should override these
    manifest_url_template: str = ""  # e.g., "https://example.com/iiif/{book_id}/manifest.json"

    # IIIF Image API "size" parameter used when constructing download URLs.
    # Defaults to "full" (IIIF 2.x); IIIF 3 sites may override to "max".
    # Common values: "full" / "max" / "1600," / "2400," / ",1600".
    DEFAULT_IIIF_SIZE: str = "full"

    def __init__(self, config=None):
        super().__init__(config)
        self._session: Optional[aiohttp.ClientSession] = None

    @property
    def iiif_size(self) -> str:
        """
        Resolve IIIF Image API size parameter for downloads.

        Priority:
            1. BOOKGET_<SITE>_IIIF_SIZE environment variable
            2. BOOKGET_IIIF_SIZE environment variable (global)
            3. self.DEFAULT_IIIF_SIZE
        """
        site_var = f"BOOKGET_{(self.site_id or '').upper()}_IIIF_SIZE"
        return (
            os.environ.get(site_var)
            or os.environ.get("BOOKGET_IIIF_SIZE")
            or self.DEFAULT_IIIF_SIZE
        )

    async def get_session(self) -> aiohttp.ClientSession:
        """Get or create HTTP session."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    def get_manifest_url(self, book_id: str) -> str:
        """
        Construct IIIF manifest URL from book ID.
        Override in subclasses for site-specific URL patterns.
        """
        if self.manifest_url_template:
            return self.manifest_url_template.format(book_id=book_id)
        raise NotImplementedError("Subclass must implement get_manifest_url or set manifest_url_template")

    @staticmethod
    def _challenge_signal(status: int, headers, body: bytes) -> str:
        """Name the bot challenge in a response, or "" if it looks like content.

        AWS WAF answers non-browser clients with HTTP 202 and an empty body
        (the real page carries a JS challenge), and marks it with
        `x-amzn-waf-action`. Berkeley's digicoll serves its whole site that
        way, so the manifest fetch used to fail as "not valid JSON" — which
        reads like a wrong URL and sends you looking for a better template
        that does not exist.
        """
        waf_action = headers.get("x-amzn-waf-action", "")
        if waf_action:
            return f"HTTP {status}, x-amzn-waf-action: {waf_action}"
        if status == 202 and not body.strip():
            return f"HTTP {status}, 空响应体"
        return ""

    async def get_iiif_manifest(self, book_id: str) -> Optional[dict]:
        """Fetch and parse IIIF manifest."""
        url = self.get_manifest_url(book_id)
        session = await self.get_session()
        headers = self.get_headers(url)

        try:
            async with session.get(url, headers=headers) as response:
                body = await response.read()
                signal = self._challenge_signal(
                    response.status, response.headers, body)
                if signal:
                    raise SiteChallengeError(self.site_id, url, signal)

                response.raise_for_status()
                # Parse the bytes ourselves: some servers send manifests as
                # text/html or text/plain, and aiohttp's strict mimetype check
                # would reject those.
                try:
                    return json.loads(body)
                except (json.JSONDecodeError, UnicodeDecodeError) as e:
                    raise MetadataExtractionError(
                        f"[{self.site_id}] IIIF manifest 不是有效的 JSON"
                        f"（HTTP {response.status}）：{url}\n"
                        f"（站点可能改了 manifest 地址，或该条目需要登录）"
                    ) from e
        except MetadataExtractionError:
            raise
        except Exception as e:
            logger.error(f"Failed to fetch manifest: {e}")
            raise MetadataExtractionError(f"Failed to fetch IIIF manifest: {e}")

    async def get_metadata(self, book_id: str, index_id: str = "") -> BookMetadata:
        """Extract metadata from IIIF manifest."""
        manifest = await self.get_iiif_manifest(book_id)
        return self._parse_manifest_metadata(manifest, book_id)

    def _parse_manifest_metadata(self, manifest: dict, book_id: str) -> BookMetadata:
        """
        Parse metadata from IIIF manifest.
        Override in subclasses for site-specific parsing.
        """
        # A non-JSON response (e.g. an HTML holding page, or HTTP 202) makes
        # .json() return None, and every access below then blew up with a bare
        # "AttributeError: 'NoneType' object has no attribute 'get'" — which
        # tells the user nothing about which site or URL was at fault.
        if not isinstance(manifest, dict):
            raise MetadataExtractionError(
                f"[{self.site_id}] IIIF manifest 不是有效的 JSON："
                f"{self.get_manifest_url(book_id)}\n"
                f"（站点可能改了 manifest 地址，或该条目需要登录）"
            )

        metadata = BookMetadata(
            source_id=book_id,
            iiif_manifest_url=self.get_manifest_url(book_id),
        )

        # Parse label (title)
        metadata.title = self._extract_label(manifest.get("label", ""))

        # Parse metadata array
        for item in manifest.get("metadata", []):
            label = self._extract_label(item.get("label", ""))
            value = self._extract_label(item.get("value", ""))

            label_lower = label.lower()

            if "title" in label_lower:
                if not metadata.title:
                    metadata.title = value
            elif "creator" in label_lower or "author" in label_lower or "著" in label:
                metadata.creators.append(Creator(name=value))
            elif "date" in label_lower or "年" in label:
                metadata.date = value
            elif "publisher" in label_lower:
                metadata.publisher = value
            elif "language" in label_lower:
                metadata.language = value
            elif "rights" in label_lower or "license" in label_lower:
                metadata.rights = value
            elif "description" in label_lower:
                metadata.notes.append(value)

        # Store raw metadata
        metadata.raw_metadata = manifest

        return metadata

    def _extract_label(self, value: Any) -> str:
        """
        Extract string from IIIF label/value which can be:
        - Simple string
        - Array of strings
        - Object with language keys
        """
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            # Take first non-empty value
            for v in value:
                if isinstance(v, str) and v:
                    return v
                if isinstance(v, dict):
                    # Language map like {"@value": "text", "@language": "en"}
                    if "@value" in v:
                        return v["@value"]
            return str(value[0]) if value else ""
        if isinstance(value, dict):
            # Language map
            if "@value" in value:
                return value["@value"]
            # IIIF v3 language map: values are lists, e.g. {"none": ["text"]}.
            # IIIF v2 language map: values are strings, e.g. {"en": "text"}.
            for lang in ["zh", "zh-Hant", "zh-Hans", "en", "ja",
                         "none", "und", "de"]:
                if lang in value:
                    v = value[lang]
                    if isinstance(v, list):
                        return v[0] if v else ""
                    return v
            # Fallback: first value (may be a string or a v3 list)
            first = next(iter(value.values()), "")
            if isinstance(first, list):
                return first[0] if first else ""
            return str(first) if first else ""
        return str(value) if value else ""

    async def get_image_list(self, book_id: str) -> List[Resource]:
        """Extract image resources from IIIF manifest."""
        manifest = await self.get_iiif_manifest(book_id)
        return self._parse_manifest_images(manifest)

    def _parse_manifest_images(self, manifest: dict) -> List[Resource]:
        """
        Parse image resources from IIIF manifest.
        
        Follows IIIF Presentation API 2.0 structure:
        manifest -> sequences[0] -> canvases[] -> images[0] -> resource
        """
        resources = []

        sequences = manifest.get("sequences", [])
        if not sequences:
            # IIIF Presentation v3: canvases live in manifest.items[]
            if manifest.get("items"):
                return self._parse_manifest_images_v3(manifest)
            logger.warning("No sequences found in manifest")
            return resources

        canvases = sequences[0].get("canvases", [])

        for idx, canvas in enumerate(canvases):
            # Get canvas label for page info
            page_label = self._extract_label(canvas.get("label", ""))

            # Get image from canvas
            images = canvas.get("images", [])
            if not images:
                continue

            image_annotation = images[0]
            resource_data = image_annotation.get("resource", {})

            # Get image URL
            image_url = resource_data.get("@id", "")

            # Get IIIF Image API service ID for full quality
            service = resource_data.get("service", {})
            if isinstance(service, list):
                service = service[0] if service else {}

            service_id = service.get("@id", "")

            # Get dimensions
            width = resource_data.get("width", canvas.get("width", 0))
            height = resource_data.get("height", canvas.get("height", 0))

            # Construct image URL at the configured size if we have a service ID
            if service_id:
                # IIIF Image API: {service_id}/full/{size}/0/default.jpg
                image_url = f"{service_id}/full/{self.iiif_size}/0/default.jpg"

            resource = Resource(
                url=image_url,
                resource_type=ResourceType.IMAGE,
                order=idx + 1,
                page=page_label or str(idx + 1),
                iiif_service_id=service_id,
                width=width,
                height=height,
            )
            resources.append(resource)

        return resources

    def _parse_manifest_images_v3(self, manifest: dict) -> List[Resource]:
        """Parse images from a IIIF Presentation v3 manifest.

        Structure: manifest.items[] (Canvas) → items[] (AnnotationPage)
        → items[] (Annotation) → body (Image, with an ImageService3 service).
        """
        resources: List[Resource] = []
        size = self.iiif_size
        if size == "full":
            size = "max"  # v3 image API uses "max", not "full"

        for idx, canvas in enumerate(manifest.get("items", [])):
            page_label = self._extract_label(canvas.get("label", ""))
            anno_pages = canvas.get("items", [])
            if not anno_pages:
                continue
            annos = anno_pages[0].get("items", [])
            if not annos:
                continue
            body = annos[0].get("body", {})
            if isinstance(body, list):
                body = body[0] if body else {}

            service = body.get("service", [])
            if isinstance(service, dict):
                service = [service]
            # A v3 canvas may list several image services (e.g. the British
            # Library lists ImageService2 first, then ImageService3). Prefer
            # v3; an Image API 2 service gets "full" rather than "max".
            chosen = None
            for svc in service:
                if not isinstance(svc, dict):
                    continue
                svc_type = svc.get("type") or svc.get("@type") or ""
                if "ImageService3" in svc_type:
                    chosen = svc
                    break
                if chosen is None:
                    chosen = svc
            service_id = ""
            svc_size = size
            if chosen:
                service_id = chosen.get("id") or chosen.get("@id", "")
                svc_type = chosen.get("type") or chosen.get("@type") or ""
                if "ImageService2" in svc_type and size == "max":
                    svc_size = "full"

            if service_id:
                image_url = f"{service_id}/full/{svc_size}/0/default.jpg"
            else:
                image_url = body.get("id", "")
            if not image_url:
                continue

            resources.append(Resource(
                url=image_url,
                resource_type=ResourceType.IMAGE,
                order=idx + 1,
                page=page_label or str(idx + 1),
                iiif_service_id=service_id,
                width=canvas.get("width", 0),
                height=canvas.get("height", 0),
            ))

        return resources

    async def download_node(
        self,
        book_id: str,
        node: ManifestNode,
        output_dir: Path,
        progress_callback=None,
    ) -> ManifestNode:
        """
        Download all images for a manifest volume node.

        Reads ``node.source_data["images"]`` (list of {url, filename, page,
        volume} dicts) populated by ``_discover_from_legacy``, and writes
        each image into ``output_dir`` using its filename. Falls back to
        ``image_urls`` for backward compatibility.

        Concurrency is controlled by the adapter's config
        (``config.download.concurrent_downloads``, default 4).
        """
        images = node.source_data.get("images")
        if not images:
            urls = node.source_data.get("image_urls", [])
            images = [
                {"url": u, "filename": f"{i + 1:04d}.jpg"}
                for i, u in enumerate(urls)
            ]

        if not images:
            logger.warning(f"Node {node.id} has no images")
            node.status = NodeStatus.FAILED
            return node

        node.status = NodeStatus.DOWNLOADING
        node.total_items = len(images)
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        session = await self.get_session()
        headers = self.get_headers()

        # Concurrency from config; fallback to 4
        concurrency = 4
        min_size = 1024
        if self.config and hasattr(self.config, "download"):
            concurrency = max(1, self.config.download.concurrent_downloads)
            min_size = self.config.download.min_image_size

        semaphore = asyncio.Semaphore(concurrency)
        downloaded = 0
        failed = 0

        async def fetch_one(item: dict) -> bool:
            nonlocal downloaded, failed
            url = item["url"]
            filename = item.get("filename") or url.rsplit("/", 1)[-1]
            out_path = output_dir / filename

            if out_path.exists() and out_path.stat().st_size >= min_size:
                downloaded += 1
                if progress_callback:
                    progress_callback(downloaded, len(images))
                return True

            async with semaphore:
                try:
                    async with session.get(url, headers=headers) as resp:
                        resp.raise_for_status()
                        content = await resp.read()
                    if len(content) < min_size:
                        logger.warning(f"Image too small: {filename}")
                        failed += 1
                        return False
                    out_path.write_bytes(content)
                    downloaded += 1
                    if progress_callback:
                        progress_callback(downloaded, len(images))
                    return True
                except Exception as e:
                    logger.warning(f"Failed {url}: {e}")
                    failed += 1
                    return False

        await asyncio.gather(*[fetch_one(it) for it in images])

        node.downloaded_items = downloaded
        node.failed_items = failed
        if downloaded == len(images):
            node.status = NodeStatus.COMPLETED
        elif downloaded > 0:
            # Partial — keep DISCOVERED so it gets retried next run
            node.status = NodeStatus.DISCOVERED
        else:
            node.status = NodeStatus.FAILED

        return node

    async def close(self):
        """Close HTTP session."""
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None


# Example: Generic IIIF adapter that can handle any IIIF manifest URL
@AdapterRegistry.register
class GenericIIIFAdapter(BaseIIIFAdapter):
    """
    Generic adapter for any IIIF manifest URL.
    
    Handles URLs that directly point to IIIF manifests.
    """

    site_name = "Generic IIIF"
    site_id = "generic_iiif"
    site_domains = []  # Will be matched via can_handle

    _manifest_url: str = ""

    @classmethod
    def can_handle(cls, url: str) -> bool:
        """Check if URL is a IIIF manifest."""
        return "manifest" in url.lower() and url.endswith(".json")

    def extract_book_id(self, url: str) -> str:
        """For generic IIIF, the URL itself is the identifier."""
        self._manifest_url = url
        # Extract a reasonable ID from URL path
        parsed = urlparse(url)
        path_parts = parsed.path.strip("/").split("/")
        # Find part that looks like an ID (before 'manifest')
        for i, part in enumerate(path_parts):
            if "manifest" in part.lower() and i > 0:
                return path_parts[i - 1]
        return path_parts[-2] if len(path_parts) > 1 else "unknown"

    def get_manifest_url(self, book_id: str) -> str:
        """Return the stored manifest URL."""
        return self._manifest_url
