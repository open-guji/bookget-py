# European Digital Library Adapters

import re
from urllib.parse import unquote

from ..iiif.base_iiif import BaseIIIFAdapter
from ..registry import AdapterRegistry
from ...exceptions import MetadataExtractionError


@AdapterRegistry.register
class BnFGallicaAdapter(BaseIIIFAdapter):
    """
    Adapter for Bibliothèque nationale de France - Gallica.
    
    Gallica is one of the largest digital libraries in the world,
    holding significant Chinese manuscript collections.
    
    URL patterns:
    - Detail: https://gallica.bnf.fr/ark:/12148/{ark_id}
    - IIIF Manifest: https://gallica.bnf.fr/iiif/ark:/12148/{ark_id}/manifest.json
    """

    site_name = "法国国家图书馆 (BnF Gallica)"
    site_id = "bnf_gallica"
    site_domains = ["gallica.bnf.fr"]

    supports_iiif = True

    def extract_book_id(self, url: str) -> str:
        """Extract ARK identifier from BnF URL."""
        match = re.search(r'ark:/12148/([a-z0-9]+)', url)
        if match:
            return match.group(1)
        raise ValueError(f"Could not extract ARK ID from URL: {url}")

    def get_headers(self, url: str = None) -> dict:
        """Add Referer to Gallica requests."""
        headers = super().get_headers(url)
        headers["Referer"] = "https://gallica.bnf.fr/"
        return headers

    def get_manifest_url(self, book_id: str) -> str:
        return f"https://gallica.bnf.fr/iiif/ark:/12148/{book_id}/manifest.json"


@AdapterRegistry.register
class BritishLibraryAdapter(BaseIIIFAdapter):
    """
    Adapter for the British Library.

    After the 2023 cyber-attack the BL rebuilt its manuscript viewer. The old
    api.bl.uk host is gone (NXDOMAIN) and /manuscripts/Viewer.aspx now lands
    on a generic page. Digitised items are served as IIIF Presentation 3
    manifests from bl.digirati.io and shown in a Universal Viewer at
    iiif.bl.uk (checked 2026-12-06):

    - Viewer:   https://iiif.bl.uk/uv/#?manifest=https://bl.digirati.io/iiif/ark:/81055/vdc_100104060212.0x000001
    - Manifest: https://bl.digirati.io/iiif/ark:/81055/vdc_100104060212.0x000001
    - Some items: https://bl.digirati.io/manifests/ark:/81055/man_10000006.0x000001

    The book id is the ARK name (``vdc_…`` / ``man_…``); its prefix decides
    which manifest path to use. Old ``Viewer.aspx?ref=`` shelfmarks cannot be
    mapped to an ARK offline, so they get an actionable error.
    """

    site_name = "大英图书馆 (British Library)"
    site_id = "british_library"
    site_domains = ["bl.uk", "www.bl.uk", "iiif.bl.uk", "bl.digirati.io"]

    supports_iiif = True

    MANIFEST_BASE = "https://bl.digirati.io"
    _ARK_RE = re.compile(r'ark:/81055/((?:vdc|man)_[0-9A-Za-z.]+)')

    def extract_book_id(self, url: str) -> str:
        """Extract the ARK name, or the legacy shelfmark for old URLs."""
        url = unquote(url)
        match = self._ARK_RE.search(url)
        if match:
            return match.group(1)

        # Legacy entry points (kept so old links give a clear error).
        match = re.search(r'ref=([^&#]+)', url)
        if match:
            return match.group(1)
        match = re.search(r'/items/([^/?#]+)', url)
        if match:
            return match.group(1)

        raise ValueError(f"Could not extract BL ARK id from URL: {url}")

    def get_manifest_url(self, book_id: str) -> str:
        if book_id.startswith("man_"):
            return f"{self.MANIFEST_BASE}/manifests/ark:/81055/{book_id}"
        return f"{self.MANIFEST_BASE}/iiif/ark:/81055/{book_id}"

    async def get_iiif_manifest(self, book_id: str):
        if not book_id.startswith(("vdc_", "man_")):
            raise MetadataExtractionError(
                f"[{self.site_id}] 「{book_id}」是旧版阅览器（Viewer.aspx / items）的编号。"
                f"大英图书馆遭网络攻击后重建了阅览器，旧编号无法直接换算成新的 ARK。\n"
                f"请在 https://searcharchives.bl.uk 找到该件，打开数字化影像，"
                f"把浏览器地址栏里的 iiif.bl.uk/uv/#?manifest=… 链接"
                f"（或其中 bl.digirati.io 的 manifest 链接）交给 bookget。"
            )
        return await super().get_iiif_manifest(book_id)


@AdapterRegistry.register
class BayerischeStaatsbibliothekAdapter(BaseIIIFAdapter):
    """
    Adapter for Bayerische Staatsbibliothek (BSB) - Munich.
    
    One of the most important collections of Chinese rare books in Europe.
    
    URL patterns:
    - Detail: https://www.digitale-sammlungen.de/de/view/{bsb_id}
    - IIIF: https://api.digitale-sammlungen.de/iiif/presentation/v2/{bsb_id}/manifest
    """

    site_name = "巴伐利亚州立图书馆 (BSB)"
    site_id = "bsb"
    site_domains = ["digitale-sammlungen.de", "www.digitale-sammlungen.de"]

    supports_iiif = True

    def extract_book_id(self, url: str) -> str:
        """Extract BSB ID from URL."""
        match = re.search(r'/(bsb\d+)', url)
        if match:
            return match.group(1)

        match = re.search(r'/view/([^/?]+)', url)
        if match:
            return match.group(1)

        raise ValueError(f"Could not extract BSB ID from URL: {url}")

    def get_manifest_url(self, book_id: str) -> str:
        return f"https://api.digitale-sammlungen.de/iiif/presentation/v2/{book_id}/manifest"
