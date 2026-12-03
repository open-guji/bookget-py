# HathiTrust Digital Library Adapter
# https://www.hathitrust.org/
#
# 2026-12 实测结论（见 PR 说明）：
#   - 目录 Bibliographic API 可直接访问，无需 cookie：
#       https://catalog.hathitrust.org/api/volumes/{brief|full}/htid/{htid}.json
#       https://catalog.hathitrust.org/api/volumes/{brief|full}/recordnumber/{rec}.json
#     返回 items[]（各册 htid / enumcron / rightsCode / usRightsString）
#     和 records{}（titles / publishDates / marc-xml，880 字段含汉字题名）。
#   - babel.hathitrust.org 下所有页面/图片/PDF/IIIF 接口对脚本一律 403
#     （Cloudflare 托管质询，imgsrv 直接给 "Blocked from HathiTrust" 封禁页），
#     pdus（仅美国开放）书同样被拦；Data API 已于 2024-07-17 退役。
#   - HathiTrust 明确禁止自动化批量下载，本适配器不绕过 Cloudflare / 反爬机制，
#     只取元数据；图片请在浏览器里手动下载，批量需求走 HathiTrust Research Datasets。

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import List, Optional
from urllib.parse import parse_qs, urlparse

import aiohttp

from ..base import BaseSiteAdapter
from ..registry import AdapterRegistry
from ...exceptions import DownloadError, MetadataExtractionError
from ...logger import logger
from ...models.book import BookMetadata, Creator, Resource

CATALOG_API = "https://catalog.hathitrust.org/api/volumes/full"
BABEL_PT = "https://babel.hathitrust.org/cgi/pt?id={htid}"

# HathiTrust 版权代码 → 说明。pd 全球公开；pdus 仅美国 IP 可看全文。
RIGHTS_DESC = {
    "pd": "Public domain (worldwide full view)",
    "pdus": "Public domain in the US only (full view for US IPs)",
    "ic": "In copyright (search only)",
    "und": "Undetermined (search only)",
    "icus": "In copyright in the US (full view outside the US)",
}

# htid 形如 "uc1.a0010354801" / "mdp.39015066980734" / "hvd.32044..."，
# 也有含 $ / : / / 的（如 "uc2.ark:/13960/t0000"）。
_HTID_RE = re.compile(r"^[a-z0-9]{2,6}\.\S+$")

_MARC_NS = {"marc": "http://www.loc.gov/MARC21/slim"}


@AdapterRegistry.register
class HathiTrustAdapter(BaseSiteAdapter):
    """HathiTrust: metadata via the catalog Bibliographic API.

    Page images are NOT downloaded: every babel.hathitrust.org endpoint is
    behind a Cloudflare challenge / HathiTrust block for scripted clients, and
    HathiTrust's terms forbid automated bulk download. get_image_list() raises
    a DownloadError that tells the user how to get the images manually.
    """

    site_name = "HathiTrust 数字图书馆"
    site_id = "hathitrust"
    site_domains = ["hathitrust.org", "hdl.handle.net/2027"]

    supports_iiif = False
    # True so that `download` / discover reach get_image_list() and fail
    # loudly with guidance, instead of silently discovering nothing.
    supports_images = True
    supports_text = False
    persist_raw_metadata = True

    def __init__(self, config=None):
        super().__init__(config)
        self._session: Optional[aiohttp.ClientSession] = None

    @classmethod
    def can_handle(cls, url: str) -> bool:
        u = url.lower()
        return "hathitrust.org" in u or "hdl.handle.net/2027/" in u

    async def get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers=self.get_headers(),
                timeout=aiohttp.ClientTimeout(total=30),
            )
        return self._session

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    # ------------------------------------------------------------------
    # ID extraction
    # ------------------------------------------------------------------

    def extract_book_id(self, url: str) -> str:
        """Return an htid, or ``record:<num>`` for a catalog record URL.

        Accepted forms:
          https://babel.hathitrust.org/cgi/pt?id=uc1.a0010354801&seq=7
          https://babel.hathitrust.org/cgi/pt/search?q1=x;id=uc1.xxx
          https://hdl.handle.net/2027/uc1.a0010354801
          https://catalog.hathitrust.org/Record/001234567
          uc1.a0010354801   (bare htid)
        """
        url = url.strip()
        parsed = urlparse(url)
        host = parsed.netloc.lower()

        if not host:
            if _HTID_RE.match(url):
                return url
            raise MetadataExtractionError(f"Not a HathiTrust URL or htid: {url}")

        if "catalog.hathitrust.org" in host:
            m = re.search(r"/Record/(\d+)", parsed.path)
            if m:
                return f"record:{m.group(1)}"

        if "hdl.handle.net" in host:
            m = re.match(r"/2027/(.+)", parsed.path)
            if m:
                return m.group(1)

        if "babel.hathitrust.org" in host:
            # Old-style pt URLs use ';' as the query separator.
            query = parsed.query.replace(";", "&")
            ids = parse_qs(query).get("id")
            if ids and ids[0]:
                return ids[0]

        raise MetadataExtractionError(
            f"Could not extract HathiTrust id from URL: {url}")

    # ------------------------------------------------------------------
    # Metadata
    # ------------------------------------------------------------------

    def _api_url(self, book_id: str) -> str:
        if book_id.startswith("record:"):
            return f"{CATALOG_API}/recordnumber/{book_id.split(':', 1)[1]}.json"
        return f"{CATALOG_API}/htid/{book_id}.json"

    async def _fetch_volume_json(self, book_id: str) -> dict:
        session = await self.get_session()
        url = self._api_url(book_id)
        try:
            async with session.get(url) as r:
                if r.status != 200:
                    raise MetadataExtractionError(
                        f"HathiTrust catalog API returned HTTP {r.status} for {book_id}")
                data = await r.json(content_type=None)
        except aiohttp.ClientError as e:
            raise MetadataExtractionError(
                f"HathiTrust catalog API request failed for {book_id}: {e}") from e
        if not data or not data.get("records"):
            raise MetadataExtractionError(
                f"HathiTrust catalog has no record for {book_id}")
        return data

    async def get_metadata(self, book_id: str, index_id: str = "") -> BookMetadata:
        data = await self._fetch_volume_json(book_id)
        return self.parse_volume_json(book_id, data, index_id=index_id)

    @classmethod
    def parse_volume_json(cls, book_id: str, data: dict, index_id: str = "") -> BookMetadata:
        """Build BookMetadata from a Bibliographic API ``full`` response."""
        records = data.get("records") or {}
        items = data.get("items") or []

        item = None
        if not book_id.startswith("record:"):
            item = next((i for i in items if i.get("htid") == book_id), None)
        if item is None and items:
            item = items[0]

        rec_id = (item or {}).get("fromRecord") or next(iter(records), "")
        record = records.get(rec_id) or next(iter(records.values()), {})

        htid = (item or {}).get("htid", "")
        source_url = BABEL_PT.format(htid=htid) if htid else record.get("recordURL", "")

        meta = BookMetadata(
            source_id=book_id,
            source_url=source_url,
            source_site=cls.site_id,
            index_id=index_id,
            collection_unit="HathiTrust",
            raw_metadata=data,
        )

        titles = [t.strip(" /:;,.") for t in record.get("titles") or [] if t]
        if titles:
            meta.title = titles[0]
            meta.alt_titles = titles[1:]

        dates = record.get("publishDates") or []
        if dates:
            meta.date = dates[0]
            m = re.search(r"\d{4}", dates[0])
            if m:
                meta.date_normalized = m.group(0)

        marc = record.get("marc-xml")
        if marc:
            cls._apply_marc(meta, marc)

        if item:
            rights = item.get("rightsCode", "")
            desc = RIGHTS_DESC.get(rights) or item.get("usRightsString", "")
            meta.rights = f"{rights}: {desc}" if desc else rights
            meta.license = rights
            if item.get("orig"):
                meta.notes.append(f"Original from: {item['orig']}")
            if item.get("enumcron"):
                meta.volume_info = item["enumcron"]

        # 同一 record 下的各册（如 v.1-4 分成多个 htid），列出来方便用户逐册处理
        siblings = [i for i in items if i.get("fromRecord") == rec_id] if rec_id else items
        meta.volumes = len(siblings)
        for i in siblings:
            label = i.get("enumcron") or ""
            meta.notes.append(
                f"Volume {i.get('htid', '')} {label} [{i.get('rightsCode', '')}]".strip())

        return meta

    @staticmethod
    def _apply_marc(meta: BookMetadata, marc_xml: str) -> None:
        """Pull CJK (880) titles, creators, publisher and language from MARC-XML."""
        try:
            root = ET.fromstring(marc_xml)
        except ET.ParseError as e:
            logger.debug(f"[hathitrust] MARC parse failed: {e}")
            return

        def subfields(df, codes: str) -> str:
            parts = [sf.text or "" for sf in df.findall("marc:subfield", _MARC_NS)
                     if sf.get("code") in codes]
            return " ".join(p.strip() for p in parts if p.strip()).strip(" /:;,.")

        def linked_tag(df) -> str:
            # 880 $6 like "245-01/$1" → original tag "245"
            for sf in df.findall("marc:subfield", _MARC_NS):
                if sf.get("code") == "6" and sf.text:
                    return sf.text[:3]
            return ""

        for cf in root.iter("{http://www.loc.gov/MARC21/slim}controlfield"):
            if cf.get("tag") == "008" and cf.text and len(cf.text) >= 38:
                meta.language = cf.text[35:38]

        creators: List[Creator] = []
        for df in root.iter("{http://www.loc.gov/MARC21/slim}datafield"):
            tag = df.get("tag")
            orig = linked_tag(df) if tag == "880" else tag
            if orig == "245":
                t = subfields(df, "abnp")
                if tag == "880" and t:
                    # 汉字题名优先作为主标题
                    if meta.title and meta.title != t:
                        meta.alt_titles.insert(0, meta.title)
                    meta.title = t
            elif orig in ("100", "700"):
                name = subfields(df, "abcq")
                if name:
                    role = subfields(df, "e")
                    c = Creator(name=name, role=role)
                    if tag == "880":
                        creators.insert(0, c)
                    else:
                        creators.append(c)
            elif orig in ("260", "264"):
                pub = subfields(df, "b")
                place = subfields(df, "a")
                if pub and (tag == "880" or not meta.publisher):
                    meta.publisher = pub
                if place and (tag == "880" or not meta.place):
                    meta.place = place
            elif orig == "300":
                if not meta.volume_info:
                    meta.volume_info = subfields(df, "abc")
            elif orig in ("650", "651", "600"):
                s = subfields(df, "abcdvxyz")
                if s and s not in meta.subjects:
                    meta.subjects.append(s)

        if creators and not meta.creators:
            meta.creators = creators

    # ------------------------------------------------------------------
    # Images — deliberately not supported
    # ------------------------------------------------------------------

    async def get_image_list(self, book_id: str) -> List[Resource]:
        page = BABEL_PT.format(htid=book_id) if not book_id.startswith("record:") else ""
        raise DownloadError(
            "HathiTrust 不支持自动下载图片：babel.hathitrust.org 对脚本访问一律拦截"
            "（Cloudflare 质询 / Blocked from HathiTrust），且其使用条款禁止自动化批量下载。"
            "请用 `bookget metadata` 获取元数据，在浏览器中打开阅读器手动下载"
            + (f"（{page}）" if page else "")
            + "；合作机构用户可登录后整本下载，批量研究需求请申请 HathiTrust Research Datasets。"
        )
