"""下载核心：一个文件 = 一个 FetchItem，Fetcher 负责把它安全落盘。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlsplit, unquote

import aiohttp

from ..logger import logger

DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
# Wikimedia 要求机器人写明项目与联系方式；泛用浏览器 UA 反而更容易被限流。
WIKIMEDIA_UA = "bookget-py/0.4 (https://github.com/open-guji/bookget-py; open-guji project)"

# 被限流时，等待超过这个秒数就不原地干等，直接报 rate_limited，让上层换出口。
DEFAULT_MAX_WAIT = 120.0


@dataclass
class HostProfile:
    """某个站点的下载策略：最短请求间隔、UA。"""
    min_interval: float = 0.5
    user_agent: str = DEFAULT_UA
    max_concurrency: int = 4
    # True：已实测 GitHub runner 出口也进不去（如哈佛 403），被拦时别白派 Actions，
    # 直接提示「只能用户本机/Remote Control 取」
    local_only: bool = False


_PROFILES = {
    "wikimedia.org": HostProfile(min_interval=2.0, user_agent=WIKIMEDIA_UA, max_concurrency=2),
    "wikipedia.org": HostProfile(min_interval=2.0, user_agent=WIKIMEDIA_UA, max_concurrency=2),
    "archive.org": HostProfile(min_interval=1.0, max_concurrency=2),
    "harvard.edu": HostProfile(min_interval=1.0, max_concurrency=2, local_only=True),  # 2026-12-07 实测 runner 也 403
}


def host_profile(url_or_host: str) -> HostProfile:
    host = urlsplit(url_or_host).hostname if "//" in url_or_host else url_or_host
    host = (host or "").lower()
    for suffix, prof in _PROFILES.items():
        if host == suffix or host.endswith("." + suffix):
            return prof
    return HostProfile()


@dataclass
class FetchItem:
    url: str
    dest: str                       # 相对输出目录的路径
    sha1: Optional[str] = None
    size: Optional[int] = None
    headers: Dict[str, str] = field(default_factory=dict)


@dataclass
class FetchResult:
    url: str
    dest: str
    # ok | skipped | rate_limited | blocked | not_found | failed
    status: str
    bytes: int = 0
    sha1: str = ""
    http_status: int = 0
    retry_after: float = 0.0
    error: str = ""

    @property
    def good(self) -> bool:
        return self.status in ("ok", "skipped")

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)


def _sha1_file(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_retry_after(value: Optional[str], default: float) -> float:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return default


class Fetcher:
    """带限速、续传、校验的批量下载器。

    - 同一站点两次请求间隔不小于 profile.min_interval，并发不超过 max_concurrency
    - 429/503：Retry-After ≤ max_wait 就原地等，更久则返回 rate_limited 不再硬撞
    - 403：返回 blocked（多半是出口 IP 被拦，换出口，别重试）
    - 下载到 `<dest>.part`，支持 Range 续传；完成后校验大小/sha1 再改名
    """

    def __init__(self, out_dir: Path, *, retries: int = 4, max_wait: float = DEFAULT_MAX_WAIT,
                 timeout: float = 600.0, concurrency: int = 4):
        self.out_dir = Path(out_dir)
        self.retries = retries
        self.max_wait = max_wait
        self.timeout = timeout
        self.concurrency = concurrency
        self._session: Optional[aiohttp.ClientSession] = None
        self._last: Dict[str, float] = {}
        self._gates: Dict[str, asyncio.Semaphore] = {}
        self._lock = asyncio.Lock()
        # 某站点撞上长时限流后，同批后面的文件直接跳过，别一个个去撞
        self._tripped: Dict[str, FetchResult] = {}

    async def __aenter__(self):
        # trust_env=True：沙箱/公司网络的 HTTPS_PROXY 与 CA 环境变量生效
        self._session = aiohttp.ClientSession(
            trust_env=True, timeout=aiohttp.ClientTimeout(total=None, sock_read=self.timeout))
        return self

    async def __aexit__(self, *exc):
        if self._session:
            await self._session.close()

    async def _throttle(self, host: str, prof: HostProfile):
        async with self._lock:
            now = time.monotonic()
            wait = self._last.get(host, 0) + prof.min_interval - now
            self._last[host] = max(now, self._last.get(host, 0) + prof.min_interval)
        if wait > 0:
            await asyncio.sleep(wait)

    def _gate(self, host: str, prof: HostProfile) -> asyncio.Semaphore:
        if host not in self._gates:
            self._gates[host] = asyncio.Semaphore(prof.max_concurrency)
        return self._gates[host]

    def _verify(self, path: Path, item: FetchItem) -> Optional[str]:
        if item.size is not None and path.stat().st_size != item.size:
            return f"大小不符：{path.stat().st_size} != {item.size}"
        if item.sha1 and _sha1_file(path) != item.sha1.lower():
            return "sha1 不符"
        return None

    async def fetch(self, item: FetchItem) -> FetchResult:
        host = (urlsplit(item.url).hostname or "").lower()
        prof = host_profile(host)
        dest = self.out_dir / item.dest
        if host in self._tripped:
            t = self._tripped[host]
            return FetchResult(item.url, item.dest, t.status, http_status=t.http_status,
                               retry_after=t.retry_after, error="同站点已被限流/拦截，本批跳过")

        if dest.exists() and dest.stat().st_size > 0 and not self._verify(dest, item):
            if item.size is not None or item.sha1:
                return FetchResult(item.url, item.dest, "skipped", dest.stat().st_size)

        async with self._gate(host, prof):
            res = await self._fetch_with_retry(item, dest, host, prof)
        if res.status in ("rate_limited", "blocked"):
            self._tripped[host] = res
        return res

    async def _fetch_with_retry(self, item, dest: Path, host, prof) -> FetchResult:
        part = dest.with_name(dest.name + ".part")
        dest.parent.mkdir(parents=True, exist_ok=True)
        last = FetchResult(item.url, item.dest, "failed")
        for attempt in range(1, self.retries + 1):
            await self._throttle(host, prof)
            headers = {"User-Agent": prof.user_agent, **item.headers}
            have = part.stat().st_size if part.exists() else 0
            if have:
                headers["Range"] = f"bytes={have}-"
            try:
                async with self._session.get(item.url, headers=headers) as r:
                    st = r.status
                    if st in (429, 503):
                        ra = _parse_retry_after(r.headers.get("Retry-After"), 30.0 * attempt)
                        last = FetchResult(item.url, item.dest, "rate_limited",
                                           http_status=st, retry_after=ra, error=f"HTTP {st}")
                        if ra > self.max_wait:
                            return last
                        logger.warning(f"{host} 限流，等 {ra:.0f}s（{attempt}/{self.retries}）")
                        await asyncio.sleep(ra)
                        continue
                    if st in (401, 403):
                        return FetchResult(item.url, item.dest, "blocked", http_status=st,
                                           error=f"HTTP {st}（多半是出口 IP 被拦，换出口）")
                    if st == 404:
                        return FetchResult(item.url, item.dest, "not_found", http_status=st)
                    if st == 416 and have:        # 续传位置越界：.part 已完整或损坏，重来
                        part.unlink(missing_ok=True)
                        continue
                    if st not in (200, 206):
                        last = FetchResult(item.url, item.dest, "failed", http_status=st,
                                           error=f"HTTP {st}")
                        await asyncio.sleep(2 * attempt)
                        continue
                    mode = "ab" if st == 206 and have else "wb"
                    with open(part, mode) as f:
                        async for chunk in r.content.iter_chunked(1 << 20):
                            f.write(chunk)
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                last = FetchResult(item.url, item.dest, "failed", error=f"{type(e).__name__}: {e}")
                await asyncio.sleep(2 * attempt)
                continue

            problem = self._verify(part, item)
            if problem:
                part.unlink(missing_ok=True)
                last = FetchResult(item.url, item.dest, "failed", error=problem)
                continue
            part.replace(dest)
            return FetchResult(item.url, item.dest, "ok", dest.stat().st_size,
                               sha1=_sha1_file(dest), http_status=200)
        return last

    async def fetch_all(self, items: List[FetchItem], log_path: Optional[Path] = None) -> List[FetchResult]:
        sem = asyncio.Semaphore(self.concurrency)
        log = open(log_path, "a", encoding="utf-8") if log_path else None

        async def one(it: FetchItem) -> FetchResult:
            async with sem:
                r = await self.fetch(it)
            logger.info(f"[{r.status}] {it.dest} {r.error}".rstrip())
            if log:
                log.write(r.to_json() + "\n")
                log.flush()
            return r

        try:
            return await asyncio.gather(*(one(i) for i in items))
        finally:
            if log:
                log.close()


def _name_from_url(url: str) -> str:
    return unquote(Path(urlsplit(url).path).name) or "download.bin"


def load_items(path: str) -> List[FetchItem]:
    """读清单：.jsonl（{url,dest,sha1,size}）或纯文本/TSV（url[<TAB>dest]），# 开头为注释。"""
    items: List[FetchItem] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("{"):
            d = json.loads(line)
            items.append(FetchItem(url=d["url"], dest=d.get("dest") or _name_from_url(d["url"]),
                                   sha1=d.get("sha1"), size=d.get("size")))
        else:
            parts = line.split("\t")
            items.append(FetchItem(url=parts[0], dest=parts[1] if len(parts) > 1 else _name_from_url(parts[0])))
    return items
