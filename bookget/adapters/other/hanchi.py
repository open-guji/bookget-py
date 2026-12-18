# Hanchi (漢籍全文資料庫) Adapter
# https://hanchi.ihp.sinica.edu.tw/
#
# Supports the TTS (Text Transfer System) CGI-based interface used by
# Academia Sinica's Institute of History and Philology for classical Chinese texts.

import asyncio
from contextlib import asynccontextmanager
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Dict, Callable
from urllib.parse import urljoin, urlparse

import aiohttp

from ..base import BaseSiteAdapter
from ..registry import AdapterRegistry
from ...models.book import BookMetadata, Resource
from ...models.manifest import (
    DownloadManifest, ManifestNode, NodeStatus, NodeType, ResourceKind,
)
from ...text_parsers.base import StructuredText
from ...text_parsers.hanchi_parser import HanchiParser
from ...logger import logger
from ...exceptions import MetadataExtractionError, AdapterError


@dataclass
class HanchiSession:
    """Holds the state for one Hanchi CGI session."""
    session_id: str
    cgi_path: str
    flag: str
    checksum: str
    # monotonic time of the last request on this session (for pacing)
    last_request: float = 0.0


# Known CGI reading programs and how to start a session for each.
#
# The TTS system has two kinds of CGI:
#   * a *launcher* (``ttsweb`` / ``ttswebquery``) — the site's entry
#     buttons point here, e.g. ``/ihpc/ttswebquery?@hanjiquery``.  Requesting
#     ``{launcher}?@0:0:1:{ini_name}@@{random}`` returns a Refresh redirect to
#     ``{program}?...:::@SPAWN`` (or a login form for licensed databases);
#   * the *reading program* (``hanjiquery`` / ``hanji`` / ``hanjishilu``)
#     — every in-session link (``{program}?@flag^sid^action^^^node@@cs``)
#     uses this path, so these are the URLs users copy and pass to bookget.
#
# Verified against the live site on 2026-12-18:
#   /ihpc/hanjiquery   免費版 — launcher /ihpc/ttswebquery, no login.
#   /ihpc/hanji        授權版 — launcher /ihpc/ttsweb returns a login form
#                      unless the account/IP is licensed.
#   /ihpc/hanjibooktp  launcher answers "TTSWEB_OpenDB:failed ... 3013"
#                      (server side) at the time of writing.
#   /mqlc/hanjishilu   明/清/朝鮮實錄 — launcher /mqlc/ttsweb, no login.
_CGI_CONFIGS: Dict[str, Dict[str, str]] = {
    "/mqlc/hanjishilu": {
        "ttsweb_path": "/mqlc/ttsweb",
        "ini_name": "hanjishilu",
    },
    "/ihpc/hanjiquery": {
        "ttsweb_path": "/ihpc/ttswebquery",
        "ini_name": "hanjiquery",
    },
    "/ihpc/hanji": {
        "ttsweb_path": "/ihpc/ttsweb",
        "ini_name": "hanji",
        "licensed": "1",
    },
    "/ihpc/hanjibooktp": {
        "ttsweb_path": "/ihpc/ttsweb",
        "ini_name": "hanjibooktp",
        "licensed": "1",
    },
}

# The server throttles per session: reading faster than about one page every
# 4 s returns 「流量控管中, 您暫時只能再讀取曾經瀏覽過的章節」 instead of the page
# (measured 2026-12-18: 4 s x 3 sessions = 30/30 ok, 2 s = intermittent).
_MIN_SESSION_INTERVAL = 4.0
_THROTTLE_MARK = "流量控管"
_THROTTLE_BACKOFF = (15, 30, 60, 120, 240)
# Markers of a dead session: re-spawn and retry.
# An expired sid can also come back as a tiny Refresh page titled
# "RefleshHtml" that bounces to the launcher (seen 2026-12-18).
_EXPIRED_MARKS = ("@SPAWN", "連線逾時", "Session closed", "RefleshHtml")


class HanchiThrottled(AdapterError):
    """Server kept answering 流量控管 after all back-off retries."""


# Launcher programs: entry points only, never carry a book node.
_LAUNCHERS = {"ttsweb", "ttswebquery"}

# Reverse lookup: slug (last component of CGI path) → full path
_SLUG_TO_CGI: Dict[str, str] = {
    path.rsplit("/", 1)[-1]: path for path in _CGI_CONFIGS
}

# Matches an in-session link / URL query:  @{flag}^{sid}^{action}^^^{node}...@@{cs}
_SESSION_QUERY_RE = re.compile(r'^@(\d+)\^(\d+)\^\d+\^\^\^[^@]*@@(\d+)')


@AdapterRegistry.register
class HanchiAdapter(BaseSiteAdapter):
    """
    Adapter for 漢籍全文資料庫 (Hanchi Electronic Texts).

    Handles the TTS CGI-based interface at hanchi.ihp.sinica.edu.tw.
    This is a full-text database — the primary downloadable content
    is text, not images.

    URL example:
        https://hanchi.ihp.sinica.edu.tw/mqlc/hanjishilu?@1^1440492097^802^^^30211001@@341159809
    """

    site_name = "漢籍全文資料庫 (Hanchi)"
    site_id = "hanchi"
    # Same TTS server is reachable under both host names.
    site_domains = ["hanchi.ihp.sinica.edu.tw", "hanji.ihp.sinica.edu.tw"]

    supports_iiif = False
    supports_images = False
    supports_text = True
    supports_pdf = False

    BASE_URL = "https://hanchi.ihp.sinica.edu.tw"

    def __init__(self, config=None):
        super().__init__(config)
        self._session: Optional[aiohttp.ClientSession] = None
        self._session_pools: dict[str, asyncio.Queue] = {}  # cgi_path -> session pool
        self._session_lock = asyncio.Lock()
        # Sessions taken from URLs the user passed in (cgi_path -> session).
        # Licensed programs (/ihpc/hanji) cannot be spawned without a login,
        # so the session already embedded in the user's URL is reused.
        self._seed_sessions: dict[str, HanchiSession] = {}
        # Licensed programs whose seed session is in circulation: callers
        # wait for it instead of trying (and failing) to spawn another.
        self._seed_only: set[str] = set()

    async def get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(
                total=60,        # 总超时 60 秒
                sock_read=30,    # 读取超时 30 秒（防止连接卡住）
                sock_connect=15, # 连接超时 15 秒
            )
            connector = aiohttp.TCPConnector(
                force_close=True,    # 每次请求后关闭连接，防止 CLOSE_WAIT 堆积
                limit=0,             # 不限制并发连接数
                enable_cleanup_closed=True,  # 自动清理已关闭的连接
            )
            self._session = aiohttp.ClientSession(
                headers=self.get_headers(), timeout=timeout,
                connector=connector)
        return self._session

    # ------------------------------------------------------------------
    # URL parsing
    # ------------------------------------------------------------------

    def extract_book_id(self, url: str) -> str:
        """Extract book identifier from a Hanchi URL.

        Returns ``"{cgi_slug}:{book_node_id}"``, e.g. ``"hanjishilu:30211001"``.

        For chapter-level URLs the node is mapped up to the book level
        automatically.
        """
        parsed = urlparse(url)
        cgi_slug = parsed.path.rsplit("/", 1)[-1]
        host = (parsed.hostname or "").lower()
        if host in self.site_domains:
            # Stay on the host the user came from: sessions in their URL
            # (and licensed-IP checks) belong to that host.
            self.BASE_URL = f"https://{host}"

        if cgi_slug in _LAUNCHERS:
            raise MetadataExtractionError(
                f"{url} 是漢籍全文資料庫的入口（launcher），不指向具體書籍。"
                "請從網站進入後打開某本書，複製地址欄裏 /ihpc/hanjiquery?@…、"
                "/ihpc/hanji?@… 或 /mqlc/hanjishilu?@… 形式的網址。")
        if cgi_slug not in _SLUG_TO_CGI:
            raise MetadataExtractionError(
                f"Unknown Hanchi CGI program: {cgi_slug} (from {url})")

        query = parsed.query
        self._remember_seed_session(_SLUG_TO_CGI[cgi_slug], query)

        # Normal URL: @{flag}^{sid}^{action}^^^{node_id}[^extra]@@{checksum}
        match = re.search(r'\^\^\^(\d+)', query)
        if match:
            node_id = match.group(1)
            if int(node_id[0]) < 3:
                raise MetadataExtractionError(
                    f"{url} 指向的是分類（部／類），不是具體的書。"
                    "請在書目樹裏打開要下載的書、篇或章後再複製網址。")
            # Keep the exact level the user opened: a 篇／卷／章 URL downloads
            # only that subtree, not the whole book.
            return f"{cgi_slug}:{node_id}"

        # SPAWN URL: {flag}:{sid}:{action}:{ini}:::@SPAWN — no node
        if "@SPAWN" in query:
            raise MetadataExtractionError(
                f"SPAWN URL does not identify a specific book: {url}")

        raise MetadataExtractionError(
            f"Could not extract node ID from Hanchi URL: {url}")

    def _remember_seed_session(self, cgi_path: str, query: str) -> None:
        """Keep the session embedded in a user-supplied URL for reuse."""
        m = _SESSION_QUERY_RE.match(query)
        if m:
            self._seed_sessions[cgi_path] = HanchiSession(
                session_id=m.group(2), cgi_path=cgi_path,
                flag=m.group(1), checksum=m.group(3),
            )

    @staticmethod
    def _is_licensed(cgi_path: str) -> bool:
        return bool(_CGI_CONFIGS.get(cgi_path, {}).get("licensed"))

    @staticmethod
    def _node_to_book_node(node_id: str) -> str:
        """Derive the book-level (prefix ``3``) node ID from any depth.

        Node IDs are hierarchically encoded::

            30211001                   book        (prefix 3, 7 core chars)
            402110010005               vol group   (prefix 4)
            5021100100050005           volume      (prefix 5)
            60211001000500050002       chapter     (prefix 6)

        The book portion is always ``3`` + the 7 characters after the
        leading depth digit.
        """
        if node_id.startswith("3"):
            return node_id
        core = node_id[1:8]
        return f"3{core}"

    def _parse_book_id(self, book_id: str) -> tuple[str, str]:
        """Split composite *book_id* into ``(cgi_slug, node_id)``."""
        if ":" in book_id:
            slug, node = book_id.split(":", 1)
            return slug, node
        raise MetadataExtractionError(
            f"Invalid Hanchi book ID format: {book_id}")

    @staticmethod
    def _slug_to_cgi_path(slug: str) -> str:
        path = _SLUG_TO_CGI.get(slug)
        if not path:
            raise MetadataExtractionError(
                f"Unknown Hanchi sub-database slug: {slug}")
        return path

    # ------------------------------------------------------------------
    # Session management
    # ------------------------------------------------------------------

    async def _acquire_session(self, cgi_path: str) -> HanchiSession:
        """Acquire a session from the pool, creating one if pool is empty."""
        if cgi_path not in self._session_pools:
            self._session_pools[cgi_path] = asyncio.Queue()
        pool = self._session_pools[cgi_path]
        if not pool.empty():
            return pool.get_nowait()
        seed = self._seed_sessions.pop(cgi_path, None)
        if seed is not None:
            logger.info(f"沿用網址中的漢籍 session (sid={seed.session_id})")
            if self._is_licensed(cgi_path):
                self._seed_only.add(cgi_path)
            return seed
        if cgi_path in self._seed_only:
            return await pool.get()
        return await self._spawn_session(cgi_path)

    @asynccontextmanager
    async def _borrow_session(self, cgi_path: str):
        """Acquire a session and return it to the pool afterwards."""
        hs = await self._acquire_session(cgi_path)
        try:
            yield hs
        finally:
            self._release_session(cgi_path, hs)

    def _release_session(self, cgi_path: str, hs: HanchiSession):
        """Return a session to the pool for reuse."""
        if cgi_path in self._session_pools:
            self._session_pools[cgi_path].put_nowait(hs)

    async def warm_up_sessions(self, book_id: str, count: int = 1):
        """Pre-spawn sessions sequentially to avoid server rate-limiting."""
        cgi_slug, _ = self._parse_book_id(book_id)
        cgi_path = self._slug_to_cgi_path(cgi_slug)
        if cgi_path not in self._session_pools:
            self._session_pools[cgi_path] = asyncio.Queue()
        pool = self._session_pools[cgi_path]
        seed = self._seed_sessions.pop(cgi_path, None)
        if seed is not None:
            pool.put_nowait(seed)
            if self._is_licensed(cgi_path):
                self._seed_only.add(cgi_path)
                logger.info("授權版漢籍只能沿用網址中的單一 session，改為逐節下載")
                return
        existing = pool.qsize()
        to_create = max(0, count - existing)
        for i in range(to_create):
            logger.debug(f"Pre-spawning session {i+1}/{to_create}…")
            try:
                hs = await self._spawn_session(cgi_path)
            except AdapterError as e:
                if pool.qsize() > 0:
                    # e.g. licensed /ihpc/hanji: only the user's own session
                    # is usable — fall back to fewer parallel sessions.
                    logger.warning(f"無法建立更多漢籍 session，改用 {pool.qsize()} 個: {e}")
                    return
                raise
            pool.put_nowait(hs)

    async def _spawn_session(self, cgi_path: str) -> HanchiSession:
        """Initialize a new CGI session.

        The Hanchi TTS system requires a two-step initialization:

        1. Request ``/mqlc/ttsweb?@0:0:1:hanjishilu@@{random}`` which
           returns an HTML redirect to a SPAWN URL containing a fresh
           session ID.
        2. Follow the SPAWN URL to load the actual page with valid
           session links.
        """
        import random as _random

        cfg = _CGI_CONFIGS.get(cgi_path, {})
        ttsweb_path = cfg.get("ttsweb_path", cgi_path)
        ini_name = cfg.get("ini_name", cgi_path.rsplit("/", 1)[-1])

        # Step 1: anti-proxy request → HTML with Refresh redirect
        rand = _random.random()
        init_url = f"{self.BASE_URL}{ttsweb_path}?@0:0:1:{ini_name}@@{rand}"

        session = await self.get_session()
        async with session.get(init_url) as response:
            init_html = await response.text()

        # Parse the Refresh redirect to extract the SPAWN URL
        # Pattern: URL=http://...hanjishilu?{flag}:{session_id}:{action}:{ini_path}:::@SPAWN
        spawn_match = re.search(
            r"URL='?([^'>\s]+@SPAWN)", init_html, re.IGNORECASE,
        )
        if not spawn_match:
            if "_TTS_USERID" in init_html or "請輸入帳號" in init_html:
                raise AdapterError(
                    f"漢籍全文資料庫 {cgi_path} 是授權版，需要帳號登入或授權 IP，"
                    "bookget 無法自行建立 session。請在瀏覽器登入後，直接把閱讀頁"
                    "網址（含 @…^…^802^^^節點@@… 的完整網址）交給 bookget；"
                    "若 session 已逾時，請重新登入後再複製一次。")
            err = re.search(r"TTSWEB_\w+:failed:[^<\n]*", init_html)
            if err:
                raise AdapterError(
                    f"漢籍全文資料庫伺服器無法開啟 {cgi_path}：{err.group(0)}")
            raise AdapterError(
                f"Failed to get SPAWN redirect from {init_url}")

        # The redirect may be relative or malformed (``https:/ihpc/...`` with a
        # single slash, seen on /ihpc/hanjiquery) — resolve against init_url,
        # then upgrade http to https.
        spawn_url = spawn_match.group(1)
        if re.match(r"^https?:/(?!/)", spawn_url):
            spawn_url = spawn_url.split(":", 1)[1]
        spawn_url = urljoin(init_url, spawn_url)
        spawn_url = spawn_url.replace("http://", "https://")

        # Step 2: follow the SPAWN URL to get the full page
        async with session.get(spawn_url) as response:
            html = await response.text()

        cgi_name = cgi_path.rsplit("/", 1)[-1]
        # Parse links embedded in the response to extract session params.
        # Links look like:  hanjishilu?@2^154692159^802^^^30211001@@546086581
        match = re.search(
            rf'{re.escape(cgi_name)}\?@(\d+)\^(\d+)\^\d+\^\^\^[^@]*@@(\d+)',
            html,
        )
        if not match:
            raise AdapterError(
                f"Failed to parse SPAWN response from {spawn_url}")

        return HanchiSession(
            session_id=match.group(2),
            cgi_path=cgi_path,
            flag=match.group(1),
            checksum=match.group(3),
        )

    def _build_url(self, hs: HanchiSession, action: int,
                   node_id: str = "", extra: str = "") -> str:
        """Build a CGI URL for the given action."""
        suffix = f"^{extra}" if extra else ""
        return (
            f"{self.BASE_URL}{hs.cgi_path}"
            f"?@{hs.flag}^{hs.session_id}"
            f"^{action}^^^{node_id}{suffix}@@{hs.checksum}"
        )

    def _update_checksum(self, hs: HanchiSession, html: str):
        """Refresh the session checksum from *html* response."""
        cgi_name = hs.cgi_path.rsplit("/", 1)[-1]
        checksums = re.findall(
            rf'{re.escape(cgi_name)}\?@\d+\^\d+\^\d+\^\^\^[^@]*@@(\d+)',
            html,
        )
        if checksums:
            hs.checksum = checksums[-1]

    @staticmethod
    async def _read_response(response: aiohttp.ClientResponse) -> str:
        """Read response body, tolerating encoding errors."""
        # The server declares utf-8 in <meta> but some pages contain
        # stray non-UTF-8 bytes in title attributes.  Fall back
        # gracefully rather than crashing.
        raw = await response.read()
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("utf-8", errors="replace")

    async def _pace(self, hs: HanchiSession) -> None:
        """Keep at least _MIN_SESSION_INTERVAL between requests on *hs*."""
        import time as _time
        wait = hs.last_request + _MIN_SESSION_INTERVAL - _time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        hs.last_request = _time.monotonic()

    async def _renew_session(self, hs: HanchiSession) -> None:
        """Replace a dead session in place (raises for licensed programs)."""
        logger.info("Hanchi session expired, re-initializing…")
        new = await self._spawn_session(hs.cgi_path)
        hs.session_id = new.session_id
        hs.checksum = new.checksum
        hs.flag = new.flag

    async def _request(self, hs: HanchiSession, action: int,
                       node_id: str = "", extra: str = "",
                       max_retries: int = 3) -> str:
        """Make a paced request with session-expiry and throttle recovery.

        * network errors: retried *max_retries* times;
        * dead session (SPAWN page / 連線逾時 / Session closed): re-spawned
          once per call;
        * 流量控管 (throttled): backs off per _THROTTLE_BACKOFF, then raises
          HanchiThrottled instead of returning the notice as if it were
          (empty) content.

        Returns the HTML response body.
        """
        import time as _time
        session = await self.get_session()
        net_errors = 0
        renewed = False
        throttles = 0

        while True:
            url = self._build_url(hs, action, node_id, extra)
            await self._pace(hs)
            try:
                t0 = _time.monotonic()
                async with session.get(url) as response:
                    html = await self._read_response(response)
                status = getattr(response, "status", 0)
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                net_errors += 1
                if net_errors >= max_retries:
                    logger.error(f"Request failed after {max_retries} attempts: {e}")
                    raise
                wait = net_errors * 5
                logger.warning(
                    f"Request failed (attempt {net_errors}/{max_retries}): {e}, "
                    f"retrying in {wait}s…")
                await asyncio.sleep(wait)
                continue

            logger.debug(
                f"[sid={hs.session_id[-6:]}] action={action} node={node_id} "
                f"status={status} {_time.monotonic() - t0:.2f}s {len(html)}bytes"
            )

            if any(m in html for m in _EXPIRED_MARKS):
                if renewed:
                    raise AdapterError(
                        f"漢籍 session 重建後仍無效 (action={action} node={node_id})")
                await self._renew_session(hs)
                renewed = True
                continue

            if _THROTTLE_MARK in html:
                if throttles >= len(_THROTTLE_BACKOFF):
                    raise HanchiThrottled(
                        f"漢籍伺服器持續流量控管 (node={node_id})，請稍後再試")
                wait = _THROTTLE_BACKOFF[throttles]
                throttles += 1
                logger.warning(
                    f"漢籍伺服器流量控管，{wait}s 後重試 "
                    f"({throttles}/{len(_THROTTLE_BACKOFF)}) node={node_id}")
                await asyncio.sleep(wait)
                continue

            self._update_checksum(hs, html)
            return html

    # ------------------------------------------------------------------
    # Tree traversal — discover all text-bearing nodes
    # ------------------------------------------------------------------

    async def _discover_chapters(
        self, hs: HanchiSession, book_node: str,
    ) -> list[dict]:
        """Expand the tree recursively to find all leaf chapter nodes.

        A *leaf* is any node that appears in the tree with an action-802
        link but does **not** itself have an expand (action-801) link that
        reveals further 802 children.

        Returns a list of ``{"node_id": str, "title": str}`` dicts in
        tree order.
        """
        chapters: list[dict] = []
        visited: set[str] = set()
        delay = self._get_request_delay()
        cgi_name = hs.cgi_path.rsplit("/", 1)[-1]
        # The depth prefix of the starting node.  Any node whose prefix
        # digit is <= this value is an ancestor/self and should be skipped.
        book_depth = int(book_node[0])

        async def _expand(node_id: str):
            if node_id in visited:
                return
            visited.add(node_id)

            if delay > 0:
                await asyncio.sleep(delay)

            html = await self._request(hs, action=801, node_id=node_id)

            # Collect all 802 links and 801 (expandable) links from this page.
            # 802 links:  hanjishilu?@1^sid^802^^^{nid}@@{cs} class=booktree
            content_links = re.findall(
                rf'{re.escape(cgi_name)}\?@\d+\^\d+\^802\^\^\^(\d+)@@\d+'
                r"[^>]*class=booktree[01][^>]*>"
                r"\s*<font\s+class=tree[^>]*>(?:<b>)?([^<]+)",
                html,
            )
            # 801 links:  hanjishilu?@1^sid^801^^^{nid}^...
            expandable_nodes = set(re.findall(
                rf'{re.escape(cgi_name)}\?@\d+\^\d+\^801\^\^\^(\d+)\^',
                html,
            ))

            for nid, title in content_links:
                title = title.strip()
                # Skip ancestor/self nodes that appear in the tree
                # breadcrumb (their depth prefix <= the starting node).
                if int(nid[0]) <= book_depth:
                    continue
                if nid in expandable_nodes:
                    # This node has children — recurse
                    await _expand(nid)
                else:
                    # Leaf node — collect it
                    if nid not in visited:
                        visited.add(nid)
                        chapters.append({"node_id": nid, "title": title})

        await _expand(book_node)
        return chapters

    # ------------------------------------------------------------------
    # Text fetching (friendly-print pages)
    # ------------------------------------------------------------------

    async def _fetch_chapter_text(
        self, hs: HanchiSession, node_id: str,
    ) -> Optional[dict]:
        """Fetch text for one chapter via the content page (action 802).

        Action 802 works without prior navigation context, unlike the
        friendly-print page (810) which requires the chapter to have
        been viewed first.
        """
        delay = self._get_request_delay()
        if delay > 0:
            await asyncio.sleep(delay)

        html = await self._request(hs, action=802, node_id=node_id)
        return self._parse_content_page(html, context=f"node_id={node_id}")

    # Known inline editorial-mark GIF icons.
    # These appear as <img src=.../qX.gif ...> in the text flow.
    _KNOWN_EDITORIAL_GIFS: dict[str, str] = {
        "qa.gif": "(補)",   # 据他本补入
        "qd.gif": "(贅)",   # 衍文（多余字）
        # qe.gif (校勘) and qn.gif (夾註) are annotation toggle icons,
        # handled by the <a onclick=...> stripping below — tolerate bare
        # occurrences by returning empty string.
    }

    @staticmethod
    def _extract_pages(content: str, context: str = "") -> list[dict]:
        """Parse fontstyle content into a list of page dicts.

        Each page dict has the structure::

            {
                "page_number": "1",          # display number from <a name=PX>
                "image": "https://...",       # viewpdf URL or "" if absent
                "paragraphs": ["text", ...]
            }

        The content is split on ``<table class=page>`` boundaries.  The
        first segment (before the first page marker) is treated as page 0
        when it contains text, otherwise discarded.
        """
        # --- Phase 1: Convert known inline editorial GIF icons to text ---
        # e.g. <img src=/mql/hanjishiluimg/qd.gif ...> → (贅)
        def _convert_editorial_img(m: re.Match) -> str:
            gif_name = m.group(1)
            marker = HanchiAdapter._KNOWN_EDITORIAL_GIFS.get(gif_name)
            if marker:
                return marker
            # qe.gif (校勘) and qn.gif (夾註) are annotation toggle icons
            # handled by the <a onclick> stripping below — tolerate bare
            # occurrences.
            if gif_name in ("qe.gif", "qn.gif"):
                return ''
            logger.warning(
                f"未知的 Hanchi 校勘图标: {gif_name}，"
                f"原始 HTML: {m.group(0)!r}"
                f"{f'，context: {context}' if context else ''}")
            return f"({gif_name})"

        content = re.sub(
            r'<img\s+[^>]*?(?:src=["\']?[^"\']*?|)(\bq[a-z]\.gif)\b[^>]*>',
            _convert_editorial_img,
            content, flags=re.IGNORECASE,
        )

        # --- Phase 2: Convert collation-note spans to 【…】 markers ---
        # Strip the preceding <a> icon link (qe.gif onclick trigger).
        content = re.sub(
            r'<a[^>]*onclick="q\d+[^"]*"[^>]*>.*?</a>\s*', '',
            content, flags=re.DOTALL,
        )

        def _convert_span(m: re.Match) -> str:
            inner_html = m.group(1)
            text = re.sub(r'<[^>]+>', '', inner_html).strip()
            # 纯图片占位符不转成内联标记（图片链接已记录在 image 字段）
            if text == '圖':
                return ''
            # 所有 <span id=q\d+> 都是校勘注释，直接转为内联标记
            if not text:
                return ''
            return '【' + text + '】'

        content = re.sub(
            r'<span\s+id=q\d+[^>]*>(.*?)</span>',
            _convert_span,
            content, flags=re.DOTALL,
        )

        # Strip viewpdf links entirely — the URL is extracted separately
        # via img_match; leaving the <a> tag would leak its inner text
        # (e.g. "圖") into the paragraph content.
        content = re.sub(
            r'<a\s+class=viewpdf[^>]*>.*?</a>',
            '', content, flags=re.DOTALL | re.IGNORECASE,
        )

        # --- Phase 2b: Convert small-font text ---
        # <font size=-2>xxx</font> → 〈xxx〉  (缩小字号的正文内容，一律转为尖角括号)
        def _convert_small_font(m: re.Match) -> str:
            text = re.sub(r'<[^>]+>', '', m.group(1)).strip()
            return '〈' + text + '〉'

        content = re.sub(
            r'<font\s+size\s*=\s*-?\d[^>]*>(.*?)</font>',
            _convert_small_font,
            content, flags=re.DOTALL | re.IGNORECASE,
        )

        # --- Phase 2c: Strip authority links (人名权威) ---
        # <a class=auth ...>Name</a> → Name (keep text, strip link)
        content = re.sub(
            r'<a\s[^>]*class=auth[^>]*>(.*?)</a>',
            r'\1', content, flags=re.DOTALL | re.IGNORECASE,
        )

        # --- Phase 3: Check for any remaining <img> tags ---
        # All known img patterns (editorial gifs, viewpdf icons) should be
        # handled above.  Any remaining <img> is unknown and must be flagged.
        remaining_img = re.search(r'<img\s[^>]*>', content, re.IGNORECASE)
        if remaining_img:
            raise AdapterError(
                f"未处理的 <img> 标签: {remaining_img.group(0)!r}")

        # --- Phase 4: Check for any remaining <span> with id ---
        # All q-spans should be converted above.  Flag unknown ones.
        remaining_span = re.search(
            r'<span\s+id=[^>]*>.*?</span>', content,
            re.DOTALL | re.IGNORECASE)
        if remaining_span:
            snippet = remaining_span.group(0)[:120]
            raise AdapterError(
                f"未处理的 <span> 标签: {snippet!r}")

        # Split on page-separator tables, keeping the table HTML so we can
        # extract the page number from each separator.
        parts = re.split(r'(<table\s+class=page>.*?</table>)', content,
                         flags=re.DOTALL | re.IGNORECASE)

        pages: list[dict] = []
        current_page_number = ""
        current_image = ""
        pending_html = parts[0]  # content before the first page marker

        def _strip_known_tags(text: str) -> str:
            """Strip only known-safe HTML tags from text content.

            Raises AdapterError if any unrecognized tags remain.
            """
            # Known structural/formatting tags that carry no textual info
            # and can be safely removed.
            _SAFE_TAG_RE = re.compile(
                r'</?(?:'
                r'a|b|i|u|em|strong|font|br|hr|sup|sub|small|big'
                r'|nobr|wbr|center|span'
                r')(?:\s[^>]*)?>',
                re.IGNORECASE,
            )
            text = _SAFE_TAG_RE.sub('', text)

            # Check for any remaining HTML tags — these are unknown
            remaining = re.search(r'<[^>]+>', text)
            if remaining:
                # Show surrounding context for debugging
                pos = remaining.start()
                ctx_start = max(0, pos - 30)
                ctx_end = min(len(text), pos + 80)
                context = text[ctx_start:ctx_end]
                raise AdapterError(
                    f"未处理的 HTML 标签: {remaining.group(0)!r}，"
                    f"上下文: ...{context!r}...")
            return text

        def _flush(html_chunk: str, page_num: str, img: str) -> None:
            """Extract paragraphs from an html chunk and append a page."""
            paragraphs: list[str] = []

            # headings
            for m in re.finditer(r'<h3>(.*?)</h3>', html_chunk, re.DOTALL):
                text = _strip_known_tags(m.group(1)).strip()
                text = re.sub(r'[\r\n\t]+', '', text).strip()
                if text:
                    paragraphs.append(text)

            # divs
            for m in re.finditer(r'<div[^>]*>(.*?)</div>', html_chunk, re.DOTALL):
                inner = m.group(1)
                # capture viewpdf URL inside divs (second page and beyond
                # embed the image link inside the opening div)
                if not img:
                    vm = re.search(
                        r"hanji_book\?([^\s'\"]+)", inner)
                    if vm:
                        img = f"https://hanchi.ihp.sinica.edu.tw/mqlc/hanji_book?{vm.group(1)}"
                text = _strip_known_tags(inner).strip()
                text = re.sub(r'[\r\n\t]+', '', text).strip()
                if text:
                    paragraphs.append(text)

            if paragraphs or img:
                pages.append({
                    "page_number": page_num,
                    "image": img,
                    "paragraphs": paragraphs,
                })

        i = 1
        while i < len(parts):
            table_html = parts[i]
            following_html = parts[i + 1] if i + 1 < len(parts) else ""

            # page number: <table ...><a name=PX></a>DISPLAY_NUM</table>
            # the anchor tag may be self-closing or paired; the number follows it
            pn_match = re.search(
                r'<a\s+name=P\d+[^>]*>(?:</a>)?\s*([^\s<]+)', table_html)
            new_page_number = pn_match.group(1).strip() if pn_match else ""

            # image URL from the viewpdf link that immediately follows the table
            # (appears before the first div on that page)
            img_match = re.search(
                r"<a\s+class=viewpdf[^>]*hanji_book\?([^\s'\"]+)",
                following_html,
            )
            new_image = (
                f"https://hanchi.ihp.sinica.edu.tw/mqlc/hanji_book?{img_match.group(1)}"
                if img_match else ""
            )

            # flush the accumulated chunk under the previous page header
            _flush(pending_html, current_page_number, current_image)

            current_page_number = new_page_number
            current_image = new_image
            pending_html = following_html
            i += 2

        # flush the last segment
        _flush(pending_html, current_page_number, current_image)
        return pages

    @staticmethod
    def _parse_content_page(html: str, context: str = "") -> Optional[dict]:
        """Extract text from a regular content page (action 802).

        Returns ``{"title": str, "breadcrumb": str, "pages": [...]}``
        or *None* if the page has no extractable text.
        """
        result: dict = {"title": "", "breadcrumb": "", "pages": []}

        # Breadcrumb from  <a class=gobookmark ...>史／編年／明實錄／太祖(P.1)</a>
        bc_match = re.search(r'class=gobookmark[^>]*>([^<]+)</a>', html)
        if bc_match:
            breadcrumb = bc_match.group(1).strip()
            result["breadcrumb"] = breadcrumb
            parts = breadcrumb.split("／")
            chapter_title = parts[-1].strip() if parts else ""
            chapter_title = re.sub(r'\s*\([Pp]\.[^)]*\).*$', '', chapter_title)
            result["title"] = chapter_title

        # Text content in <SPAN id=fontstyle> … </SPAN>
        fontstyle_match = re.search(
            r'<SPAN\s+id=fontstyle[^>]*>(.*)</SPAN>',
            html, re.DOTALL,
        )
        if not fontstyle_match:
            return None

        pages = HanchiAdapter._extract_pages(fontstyle_match.group(1), context=context)
        if not pages:
            return None

        result["pages"] = pages
        return result

    @staticmethod
    def _parse_friendly_print(html: str, context: str = "") -> Optional[dict]:
        """Extract text from a friendly-print (action 810) page.

        Returns ``{"title": str, "breadcrumb": str, "pages": [...]}``
        or *None* if the page has no extractable text.
        """
        result: dict = {"title": "", "breadcrumb": "", "pages": []}

        # Breadcrumb / chapter title.
        title_match = re.search(
            r'<font[^>]*color:#0066CC[^>]*>\s*([^<]+)',
            html, re.IGNORECASE,
        )
        if title_match:
            breadcrumb = title_match.group(1).strip()
            if breadcrumb:
                result["breadcrumb"] = breadcrumb
                parts = breadcrumb.split("／")
                chapter_title = parts[-1].strip() if parts else ""
                chapter_title = re.sub(r'\s*\([Pp]\.[^)]*\).*$', '', chapter_title)
                result["title"] = chapter_title

        fontstyle_match = re.search(
            r'<SPAN\s+id=fontstyle[^>]*>(.*)</SPAN>',
            html, re.DOTALL,
        )
        if not fontstyle_match:
            return None

        pages = HanchiAdapter._extract_pages(fontstyle_match.group(1), context=context)
        if not pages:
            return None

        result["pages"] = pages
        return result

    # ------------------------------------------------------------------
    # Metadata parsing
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_book_metadata(html: str, book_id: str) -> BookMetadata:
        """Parse metadata from a book-level (action 802) page."""
        metadata = BookMetadata(source_id=book_id)

        # Category / breadcrumb from  <a class=gobookmark ...>史／編年／明實錄</a>
        bc_match = re.search(r'class=gobookmark[^>]*>([^<]+)</a>', html)
        if bc_match:
            breadcrumb = bc_match.group(1).strip()
            metadata.category = breadcrumb
            parts = breadcrumb.split("／")
            raw_title = parts[-1].strip() if parts else ""
            # Remove page marker / base-text note: 「周易(p.1)..[底本：…]」
            strip = lambda t: re.sub(r'\s*\([Pp]\.[^)]*\).*$', '', t).strip()  # noqa: E731
            metadata.title = strip(raw_title)
            # Below book level (prefix 4+), name it 「書名·篇名…」 so the
            # output folder says which part of the book it holds.
            _, _, node = book_id.partition(":")
            below = int(node[0]) - 3 if node[:1].isdigit() else 0
            if below > 0 and len(parts) > below:
                metadata.title = "·".join(
                    strip(p) for p in parts[-(below + 1):])

        # Publisher info from  <img ...imgbook... title='出版地 : 出版者, 年代，校勘'>
        pub_match = re.search(r"<img[^>]*imgbook[^>]*title='([^']+)'", html)
        if pub_match:
            pub_info = pub_match.group(1).strip()
            metadata.raw_metadata["publisher_info"] = pub_info
            # Split on ，(full-width comma) for collation notes
            pub_parts = pub_info.split("，")
            if pub_parts:
                lp = pub_parts[0]
                lp_match = re.match(
                    r'(.+?)\s*[:：]\s*(.+?)\s*[,，]\s*(.+)', lp)
                if lp_match:
                    metadata.place = lp_match.group(1).strip()
                    metadata.publisher = lp_match.group(2).strip()
                    metadata.date = lp_match.group(3).strip()
            if len(pub_parts) > 1:
                metadata.notes.append(pub_parts[1].strip())

        metadata.language = "lzh"
        metadata.collection_unit = "中央研究院歷史語言研究所"
        return metadata

    # ------------------------------------------------------------------
    # Public API — BaseSiteAdapter interface
    # ------------------------------------------------------------------

    async def get_metadata(self, book_id: str, index_id: str = "") -> BookMetadata:
        cgi_slug, node_id = self._parse_book_id(book_id)
        cgi_path = self._slug_to_cgi_path(cgi_slug)

        async with self._borrow_session(cgi_path) as hs:
            html = await self._request(hs, action=802, node_id=node_id)

            metadata = self._parse_book_metadata(html, book_id)
            metadata.index_id = index_id
            metadata.source_url = self._build_url(hs, 802, node_id)
            metadata.source_site = self.site_id
            return metadata

    async def get_image_list(self, book_id: str) -> List[Resource]:
        return []

    async def get_structured_text(
        self, book_id: str, index_id: str = "",
        progress_callback: Callable[[int, int], None] = None,
    ) -> Optional[StructuredText]:
        """Download full text by traversing the chapter tree.

        1. SPAWN a fresh session
        2. Fetch book-page metadata
        3. Discover all leaf chapter nodes via tree expansion
        4. Fetch each chapter's text via the friendly-print page
        5. Assemble into StructuredText
        """
        cgi_slug, book_node = self._parse_book_id(book_id)
        cgi_path = self._slug_to_cgi_path(cgi_slug)

        async with self._borrow_session(cgi_path) as hs:
            logger.info(f"Hanchi session initialized (sid={hs.session_id})")

            # Book metadata
            html = await self._request(hs, action=802, node_id=book_node)
            book_meta = self._parse_book_metadata(html, book_id)
            meta_dict = {
                "title": book_meta.title,
                "category": book_meta.category,
                "publisher": book_meta.publisher,
                "place": book_meta.place,
                "date": book_meta.date,
                "notes": book_meta.notes,
            }

            # Discover chapters
            logger.info(f"Discovering chapters for '{book_meta.title}'…")
            chapters = await self._discover_chapters(hs, book_node)

            if not chapters:
                logger.warning(f"No chapters found for {book_id}")
                return None

            logger.info(f"Found {len(chapters)} chapters, fetching text…")

            # Fetch each chapter
            total = len(chapters)
            chapter_data: list[dict] = []
            for i, ch in enumerate(chapters):
                text = await self._fetch_chapter_text(hs, ch["node_id"])
                if text:
                    chapter_data.append({
                        "node_id": ch["node_id"],
                        "title": ch.get("title") or text.get("title", f"Chapter {i+1}"),
                        "breadcrumb": text.get("breadcrumb", ""),
                        "pages": text.get("pages", []),
                    })
                    logger.info(
                        f"  [{i+1}/{total}] {ch.get('title', ch['node_id'])}")
                if progress_callback:
                    progress_callback(i + 1, total)

            if not chapter_data:
                return None

            parser = HanchiParser()
            source_url = f"{self.BASE_URL}{cgi_path}"
            return parser.parse_book(
                chapter_data, meta_dict, book_id, source_url, index_id=index_id,
            )

    # ------------------------------------------------------------------
    # Incremental discovery & download (new API)
    # ------------------------------------------------------------------

    async def discover_structure(
        self, book_id: str, index_id: str = "",
        depth: int = 1,
        progress_callback: Callable[[str, str], None] = None,
    ) -> DownloadManifest:
        """Discover Hanchi book structure progressively.

        depth=1:  top-level sections only (太祖, 太宗, ...)
        depth=2:  sections + their volume/chapter lists
        depth=-1: full recursive discovery (slow for large books)
        """
        cgi_slug, book_node = self._parse_book_id(book_id)
        cgi_path = self._slug_to_cgi_path(cgi_slug)

        async with self._borrow_session(cgi_path) as hs:
            logger.info(f"Hanchi session initialized (sid={hs.session_id})")

            # Book metadata
            html = await self._request(hs, action=802, node_id=book_node)
            book_meta = self._parse_book_metadata(html, book_id)

            manifest = DownloadManifest(
                book_id=book_id,
                source_url=f"{self.BASE_URL}{cgi_path}",
                source_site=self.site_id,
                title=book_meta.title,
                metadata={
                    "category": book_meta.category or "",
                    "publisher": book_meta.publisher or "",
                    "place": book_meta.place or "",
                    "date": book_meta.date or "",
                },
            )

            root = ManifestNode(
                id=book_node,
                title=book_meta.title,
                node_type=NodeType.ROOT,
                status=NodeStatus.DISCOVERED,
                resource_kind=ResourceKind.TEXT,
            )

            logger.info(f"Discovering structure for '{book_meta.title}' (depth={depth})…")
            await self._expand_hanchi_node(hs, root, book_node, depth, progress_callback)
            if not root.children:
                # URL pointed at a single chapter: download just that page.
                root.children.append(ManifestNode(
                    id=f"{book_node}_self",
                    title=book_meta.title,
                    node_type=NodeType.CHAPTER,
                    status=NodeStatus.DISCOVERED,
                    resource_kind=ResourceKind.TEXT,
                    source_data={"node_id": book_node},
                ))

            manifest.root = root
            manifest.discovery_complete = (depth == -1)
            return manifest

    async def _expand_hanchi_node(
        self, hs: HanchiSession, node: ManifestNode,
        node_id: str, remaining_depth: int,
        progress_callback: Callable = None,
    ):
        """Expand a Hanchi tree node to discover its children."""
        if node.children and not node.expandable:
            return  # already expanded
        if remaining_depth == 0:
            node.expandable = True
            return

        delay = self._get_request_delay()
        cgi_name = hs.cgi_path.rsplit("/", 1)[-1]
        parent_depth = int(node_id[0])

        if delay > 0:
            await asyncio.sleep(delay)

        html = await self._request(hs, action=801, node_id=node_id)

        # Parse 802 (content) and 801 (expandable) links, capturing checksum
        content_links = re.findall(
            rf'{re.escape(cgi_name)}\?@\d+\^\d+\^802\^\^\^(\d+)@@(\d+)'
            r"[^>]*class=booktree[01][^>]*>"
            r"\s*<font\s+class=tree[^>]*>(?:<b>)?([^<]+)",
            html,
        )
        expandable_nodes = set(re.findall(
            rf'{re.escape(cgi_name)}\?@\d+\^\d+\^801\^\^\^(\d+)\^',
            html,
        ))

        seen = set()
        first_child_nid: Optional[str] = None
        children_to_add: list[ManifestNode] = []
        for nid, checksum, title in content_links:
            if nid in seen:
                continue
            seen.add(nid)
            title = title.strip()

            # Ancestor/self breadcrumb nodes — skip
            if int(nid[0]) <= parent_depth:
                continue

            is_expandable = nid in expandable_nodes
            child_type = NodeType.SECTION if is_expandable else NodeType.CHAPTER

            child = ManifestNode(
                id=nid,
                title=title,
                node_type=child_type,
                status=NodeStatus.PENDING if is_expandable else NodeStatus.DISCOVERED,
                resource_kind=ResourceKind.TEXT,
                expandable=is_expandable,
                source_data={"node_id": nid},
            )

            if is_expandable and remaining_depth != 0:
                next_depth = remaining_depth - 1 if remaining_depth > 0 else -1
                await self._expand_hanchi_node(
                    hs, child, nid, next_depth, progress_callback)

            if first_child_nid is None:
                first_child_nid = nid
            children_to_add.append(child)

            if progress_callback:
                progress_callback("node_discovered", title)

        # Check whether the parent node has its own unique content by
        # comparing actual text with the first child.  As soon as any
        # difference is found we know the parent has independent content.
        if children_to_add and first_child_nid:
            has_own_content = await self._parent_has_own_content(
                hs, node_id, first_child_nid)
            if has_own_content:
                self_leaf = ManifestNode(
                    id=f"{node.id}_self",
                    title=node.title,
                    node_type=NodeType.CHAPTER,
                    status=NodeStatus.DISCOVERED,
                    resource_kind=ResourceKind.TEXT,
                    source_data={"node_id": node.source_data.get("node_id", node.id)},
                )
                node.children.append(self_leaf)

        for child in children_to_add:
            node.children.append(child)

        node.children_count = len(node.children)
        # Count text leaves
        leaves = node.get_leaf_nodes()
        node.text_count = sum(1 for n in leaves if n.id != node.id)
        if node.children:
            node.status = NodeStatus.DISCOVERED
            # Fully expanded: callers walking the tree (download_incremental's
            # auto-expand) must not expand it again — that appended every
            # child a second time and doubled the download.
            node.expandable = False

    async def _parent_has_own_content(
        self, hs: HanchiSession, parent_nid: str, first_child_nid: str,
    ) -> bool:
        """Compare actual text of parent and first child to decide
        whether the parent has its own unique content.

        Returns True as soon as any difference in paragraph text is found.
        """
        try:
            parent_text = await self._fetch_chapter_text(hs, parent_nid)
            child_text = await self._fetch_chapter_text(hs, first_child_nid)
        except Exception as e:
            logger.warning(
                f"比较父子内容时出错 parent={parent_nid} "
                f"child={first_child_nid}: {e}")
            return False

        parent_paras = self._collect_paragraphs(parent_text)
        child_paras = self._collect_paragraphs(child_text)

        if len(parent_paras) != len(child_paras):
            return True
        for p, c in zip(parent_paras, child_paras):
            if p != c:
                return True
        return False

    @staticmethod
    def _collect_paragraphs(text_data: Optional[dict]) -> list[str]:
        """Flatten all paragraph strings from parsed chapter text."""
        if not text_data or not text_data.get("pages"):
            return []
        result: list[str] = []
        for page in text_data["pages"]:
            result.extend(page.get("paragraphs", []))
        return result

    async def expand_node(
        self, book_id: str, manifest: DownloadManifest,
        node_id: str, depth: int = 1,
        progress_callback: Callable = None,
    ) -> Optional[ManifestNode]:
        """Expand a specific node in an existing manifest."""
        node = manifest.find_node(node_id)
        if not node or not node.expandable:
            return node

        cgi_slug, _ = self._parse_book_id(book_id)
        cgi_path = self._slug_to_cgi_path(cgi_slug)
        async with self._borrow_session(cgi_path) as hs:
            source_nid = node.source_data.get("node_id", node.id)
            await self._expand_hanchi_node(hs, node, source_nid, depth, progress_callback)
            return node

    async def download_node(
        self, book_id: str, node: ManifestNode,
        output_dir: Path,
        progress_callback: Callable[[int, int], None] = None,
    ) -> ManifestNode:
        """Download text for a single Hanchi chapter node.

        Uses a session pool so each concurrent download gets its own
        session (Hanchi checksums require sequential request-response).
        Sessions are returned to the pool after use for reuse.
        """
        import time as _time
        cgi_slug, _ = self._parse_book_id(book_id)
        cgi_path = self._slug_to_cgi_path(cgi_slug)

        t_acquire = _time.monotonic()
        hs = await self._acquire_session(cgi_path)
        acquire_ms = (_time.monotonic() - t_acquire) * 1000

        source_nid = node.source_data.get("node_id", node.id)
        node.status = NodeStatus.DOWNLOADING

        source_url = self._build_url(hs, 802, source_nid)
        t_req = _time.monotonic()
        try:
            html = await self._request(hs, action=802, node_id=source_nid)
            req_ms = (_time.monotonic() - t_req) * 1000
            text = self._parse_content_page(html, context=f"node_id={source_nid} url={source_url}")
        except Exception as e:
            logger.error(f"下载失败 node={source_nid} ({node.title}): {e}")
            node.status = NodeStatus.FAILED
            node.failed_items = 1
            self._release_session(cgi_path, hs)
            return node
        logger.debug(
            f"[node {source_nid}] acquire={acquire_ms:.0f}ms "
            f"request={req_ms:.0f}ms title={node.title}"
        )
        if text:
            dest_dir = Path(output_dir)
            dest_dir.mkdir(parents=True, exist_ok=True)

            safe_title = re.sub(r'[<>:"/\\|?*]', '_', node.title).strip()[:80]
            filename = f"{safe_title}.json"
            chapter_file = dest_dir / filename

            chapter_data = {
                "node_id": source_nid,
                "source_url": source_url,
                "title": node.title or text.get("title", ""),
                "breadcrumb": text.get("breadcrumb", ""),
                "pages": text.get("pages", []),
            }
            chapter_file.write_text(
                json.dumps(chapter_data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            node.status = NodeStatus.COMPLETED
            node.downloaded_items = 1
            node.total_items = 1
            node.local_path = filename
        else:
            snippet = re.sub(r"<[^>]+>|\s+", " ", html)[:120]
            logger.warning(
                f"章节无正文 node={source_nid} ({node.title}): {snippet}")
            node.status = NodeStatus.FAILED
            node.failed_items = 1

        # Return session to pool for reuse
        self._release_session(cgi_path, hs)

        if progress_callback:
            progress_callback(1, 1)
        return node

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _get_request_delay(self) -> float:
        if self.config and hasattr(self.config, "download"):
            return self.config.download.request_delay
        return 1.0

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None
