"""`bookget fetch`：把一批文件稳稳拿下来（本机直连，被拦自动改走 GitHub Actions）。"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import List

from ..logger import logger
from urllib.parse import urlsplit

from .core import Fetcher, FetchItem, FetchResult, host_profile, load_items


def add_parser(subparsers) -> None:
    p = subparsers.add_parser(
        "fetch",
        help="Download plain files (djvu/pdf/jpg...) with throttling, resume, checksums, "
             "and a GitHub Actions fallback when this machine is blocked",
        description="统一下载入口。清单来源：位置参数 URL、--list 文件（txt/tsv/jsonl）、"
                    "--commons 文件名、--commons-category 分类。"
                    "本机被 429/403 拦住的文件，--via auto（有 GitHub 令牌时的默认）会交给 "
                    "GitHub Actions 出口去下，并把结果取回同一目录。",
    )
    p.add_argument("url", nargs="*", help="File URL(s)")
    p.add_argument("--list", dest="list_file", help="Item list: txt/tsv (url[<TAB>dest]) or jsonl")
    p.add_argument("--commons", action="append", default=[], metavar="TITLE",
                   help="Wikimedia Commons file title (repeatable)")
    p.add_argument("--commons-category", help="Fetch every file of a Commons category")
    p.add_argument("--no-api", action="store_true",
                   help="Commons: build upload.wikimedia.org URLs directly, skip the (rate-limited) API; "
                        "no sha1/size verification")
    p.add_argument("-o", "--output", default="./downloads/fetch", help="Output directory")
    p.add_argument("--report", help="Write one JSON result per line (default: <output>/fetch_report.jsonl)")
    p.add_argument("--via", choices=["local", "gha", "auto"], default=None,
                   help="local: this machine only; gha: GitHub Actions runner only; "
                        "auto: local first, blocked ones via gha (default when a GitHub token exists)")
    p.add_argument("--repo", default="open-guji/bookget-py", help="Repo holding fetch.yml (gha)")
    p.add_argument("--ref", default="main", help="Branch of that repo to run (gha)")
    p.add_argument("--batch", type=int, default=8, help="Files per Actions run (gha, default 8)")
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--max-wait", type=float, default=120.0,
                   help="Longest Retry-After (seconds) to wait in place before giving up on a host")


def _default_via() -> str:
    # runner 里（GITHUB_ACTIONS=true）只能本机直连，绝不再派发，避免递归
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return "local"
    return "auto" if _have_token() else "local"


def _have_token() -> bool:
    if os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"):
        return True
    import shutil
    return shutil.which("gh") is not None


async def _collect(args) -> List[FetchItem]:
    items: List[FetchItem] = []
    for u in args.url:
        from .core import _name_from_url
        items.append(FetchItem(u, _name_from_url(u)))
    if args.list_file:
        items += load_items(args.list_file)
    titles = list(args.commons)
    if args.commons_category:
        from .wikimedia import list_category
        titles += await list_category(args.commons_category)
    if titles:
        from .wikimedia import resolve_commons
        items += await resolve_commons(titles, use_api=not args.no_api)
    seen, out = set(), []
    for it in items:
        if (it.url, it.dest) not in seen:
            seen.add((it.url, it.dest))
            out.append(it)
    return out


async def cmd_fetch(args) -> int:
    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    items = await _collect(args)
    if not items:
        logger.error("没有要下载的文件（给 URL、--list、--commons 或 --commons-category）")
        return 2

    via = args.via or _default_via()
    results: List[FetchResult] = []
    todo = items
    report = Path(args.report) if args.report else out_dir / "fetch_report.jsonl"

    if via in ("local", "auto"):
        async with Fetcher(out_dir, concurrency=args.concurrency, max_wait=args.max_wait) as f:
            results = await f.fetch_all(items, log_path=report)
        todo = [it for it, r in zip(items, results) if r.status in ("rate_limited", "blocked")]
        results = [r for r in results if r.status not in ("rate_limited", "blocked")]
        if todo and via == "local":
            results += [FetchResult(it.url, it.dest, "rate_limited", error="本机被限流/拦截；加 --via gha") for it in todo]
            todo = []
    # 已知 runner 出口也进不去的站点（哈佛）：不派发，明确告知要在用户本机取
    local_only = [it for it in todo if host_profile(urlsplit(it.url).hostname or "").local_only]
    if local_only:
        todo = [it for it in todo if it not in local_only]
        results += [FetchResult(it.url, it.dest, "blocked",
                                error="该站点对云端和 GitHub runner 出口都拦，只能在用户本机"
                                      "（或 Remote Control）运行同一条 bookget fetch --via local")
                    for it in local_only]
    if todo:
        from .remote import GhaFetcher
        logger.info(f"{len(todo)} 个文件本机取不到，改走 GitHub Actions（{args.repo}）")
        loop = asyncio.get_running_loop()
        gha = GhaFetcher(out_dir, repo=args.repo, ref=args.ref, batch=args.batch)
        remote = await loop.run_in_executor(None, gha.run, todo)
        results += remote
        # 本地阶段已把「被拦」写进报告；远程结果追加在后，以后出现的为准
        with open(report, "a", encoding="utf-8") as f:
            for r in remote:
                f.write(r.to_json() + "\n")
    good = sum(r.good for r in results)
    bad = [r for r in results if not r.good]
    print(f"完成 {good}/{len(items)}；失败 {len(bad)}；明细 {report}")
    for r in bad[:20]:
        print(f"  [{r.status}] {r.dest} {r.error}", file=sys.stderr)
    return 0 if not bad else 1
