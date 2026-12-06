"""Wikimedia Commons 辅助：不走 API 直拼原件地址；API 查 sha1/大小时自带退避。"""
from __future__ import annotations

import asyncio
import hashlib
from typing import Dict, List, Optional
from urllib.parse import quote

import aiohttp

from ..logger import logger
from .core import FetchItem, WIKIMEDIA_UA

API_URL = "https://commons.wikimedia.org/w/api.php"


def commons_upload_url(title: str) -> str:
    """由文件名直接算出 upload.wikimedia.org 上的原件地址，不用调 API。

    规则：路径取 md5(下划线文件名) 的前 1、前 2 位十六进制。
    title 可带或不带 ``File:`` 前缀。
    """
    name = title.removeprefix("File:").replace(" ", "_")
    h = hashlib.md5(name.encode("utf-8")).hexdigest()
    return f"https://upload.wikimedia.org/wikipedia/commons/{h[0]}/{h[:2]}/{quote(name)}"


async def _api_get(session: aiohttp.ClientSession, params: dict, *, tries: int = 5,
                   max_wait: float = 120.0) -> Optional[dict]:
    """调 API；429 按 Retry-After 退避，超过 max_wait 就放弃返回 None。"""
    for attempt in range(1, tries + 1):
        async with session.get(API_URL, params={**params, "format": "json", "formatversion": "2"},
                               headers={"User-Agent": WIKIMEDIA_UA}) as r:
            if r.status == 200:
                return await r.json()
            if r.status in (429, 503):
                try:
                    ra = float(r.headers.get("Retry-After", ""))
                except ValueError:
                    ra = 20.0 * attempt
                if ra > max_wait:
                    logger.warning(f"Commons API 限流 Retry-After={ra:.0f}s，放弃（可用 --no-api 直拼地址）")
                    return None
                await asyncio.sleep(ra)
                continue
            r.raise_for_status()
    return None


async def resolve_commons(titles: List[str], *, use_api: bool = True) -> List[FetchItem]:
    """把 Commons 文件名变成带 sha1/大小的 FetchItem。

    API 被限流时降级为只拼地址（无 sha1/大小校验），保证能先把文件拿下来。
    """
    infos: Dict[str, dict] = {}
    if use_api:
        async with aiohttp.ClientSession(trust_env=True) as s:
            for i in range(0, len(titles), 50):
                batch = ["File:" + t.removeprefix("File:") for t in titles[i:i + 50]]
                data = await _api_get(s, {"action": "query", "titles": "|".join(batch),
                                          "prop": "imageinfo", "iiprop": "url|size|sha1"})
                if data is None:
                    break
                norm = {n["to"]: n["from"] for n in data.get("query", {}).get("normalized", [])}
                for p in data.get("query", {}).get("pages", []):
                    if p.get("missing") or not p.get("imageinfo"):
                        continue
                    infos[norm.get(p["title"], p["title"])] = p["imageinfo"][0]
                    infos[p["title"]] = p["imageinfo"][0]
    items = []
    for t in titles:
        full = "File:" + t.removeprefix("File:").replace("_", " ")
        info = infos.get(full) or infos.get("File:" + t.removeprefix("File:"))
        name = t.removeprefix("File:").replace(" ", "_")
        items.append(FetchItem(
            url=(info or {}).get("url") or commons_upload_url(t),
            dest=name,
            sha1=(info or {}).get("sha1"),
            size=(info or {}).get("size"),
        ))
    return items


async def list_category(category: str) -> List[str]:
    """列出分类下的全部文件名（含 File: 前缀）。"""
    titles: List[str] = []
    cont = None
    cat = category if category.startswith("Category:") else "Category:" + category
    async with aiohttp.ClientSession(trust_env=True) as s:
        while True:
            params = {"action": "query", "list": "categorymembers", "cmtitle": cat,
                      "cmtype": "file", "cmlimit": "500"}
            if cont:
                params["cmcontinue"] = cont
            data = await _api_get(s, params)
            if data is None:
                raise RuntimeError("Commons API 被限流，无法列分类；请改传文件名清单，或用 --via gha")
            titles += [m["title"] for m in data["query"]["categorymembers"]]
            cont = data.get("continue", {}).get("cmcontinue")
            if not cont:
                return titles
