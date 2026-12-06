"""经 GitHub Actions 出口取件：在 runner 上跑 `bookget fetch`，把 artifact 取回本地。"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import time
import uuid
import zipfile
from pathlib import Path
from typing import Dict, List

import requests

from ..logger import logger
from .core import FetchItem, FetchResult

DEFAULT_REPO = "open-guji/bookget-py"
WORKFLOW = "fetch.yml"
API = "https://api.github.com"
_MAX_INPUT_CHARS = 60000   # workflow_dispatch 单个 input 上限 65535


class _Api:
    """GitHub REST 调用：有 GITHUB_TOKEN/GH_TOKEN 用 requests，否则借已登录的 `gh api`（不接触令牌本身）。"""

    def __init__(self):
        self.token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if not self.token and not shutil.which("gh"):
            raise RuntimeError("需要 GitHub 访问：设 GITHUB_TOKEN（需 actions 读写权限），或安装并登录 gh CLI")

    def call(self, method: str, path: str, *, body: dict | None = None, params: dict | None = None,
             raw: bool = False):
        """返回 JSON；raw=True 时返回响应字节（下载 artifact 用）。"""
        if self.token:
            h = {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"}
            r = requests.request(method, API + path, headers=h, json=body, params=params, timeout=600)
            r.raise_for_status()
            if raw:
                return r.content
            return r.json() if r.content else {}
        cmd = ["gh", "api", "-X", method, path]
        for k, v in (params or {}).items():
            cmd += ["-f", f"{k}={v}"]
        stdin = None
        if body is not None:
            cmd += ["--input", "-"]
            stdin = json.dumps(body)
        p = subprocess.run(cmd, input=stdin, capture_output=True, text=not raw)
        if p.returncode != 0:
            err = p.stderr if isinstance(p.stderr, str) else p.stderr.decode("utf-8", "replace")
            raise RuntimeError(f"gh api {method} {path} 失败：{err.strip()[:300]}")
        if raw:
            return p.stdout
        return json.loads(p.stdout) if p.stdout.strip() else {}


def chunk_items(items: List[FetchItem], batch: int) -> List[List[FetchItem]]:
    """按条数和 JSON 长度切批（dispatch 输入有 64KB 上限）。"""
    batches, cur, size = [], [], 2
    for it in items:
        s = len(json.dumps(_dump(it), ensure_ascii=True)) + 1
        if cur and (len(cur) >= batch or size + s > _MAX_INPUT_CHARS):
            batches.append(cur)
            cur, size = [], 2
        cur.append(it)
        size += s
    if cur:
        batches.append(cur)
    return batches


def _dump(it: FetchItem) -> dict:
    d = {"url": it.url, "dest": it.dest}
    if it.sha1:
        d["sha1"] = it.sha1
    if it.size is not None:
        d["size"] = it.size
    return d


class GhaFetcher:
    def __init__(self, out_dir: Path, *, repo: str = DEFAULT_REPO, ref: str = "main",
                 batch: int = 8, parallel: int = 3, poll: float = 15.0, timeout: float = 7200.0):
        self.out_dir = Path(out_dir)
        self.repo, self.ref = repo, ref
        self.batch, self.parallel, self.poll, self.timeout = batch, parallel, poll, timeout
        self.api = _Api()

    def _dispatch(self, batch: List[FetchItem]) -> str:
        tag = uuid.uuid4().hex[:10]
        self.api.call("POST", f"/repos/{self.repo}/actions/workflows/{WORKFLOW}/dispatches",
                      body={"ref": self.ref, "inputs": {"tag": tag,
                            "items": json.dumps([_dump(i) for i in batch], ensure_ascii=False)}})
        return tag

    def _find_run(self, tag: str) -> dict:
        end = time.time() + 180
        while time.time() < end:
            runs = self.api.call("GET", f"/repos/{self.repo}/actions/workflows/{WORKFLOW}/runs",
                                 params={"event": "workflow_dispatch", "per_page": 50})["workflow_runs"]
            for run in runs:
                if tag in (run.get("display_title") or ""):
                    return run
            time.sleep(5)
        raise RuntimeError(f"找不到批次 {tag} 对应的 workflow run")

    def _wait(self, run_id: int) -> dict:
        end = time.time() + self.timeout
        while time.time() < end:
            run = self.api.call("GET", f"/repos/{self.repo}/actions/runs/{run_id}")
            if run["status"] == "completed":
                return run
            time.sleep(self.poll)
        raise TimeoutError(f"run {run_id} 超时")

    def _pull(self, run_id: int, tag: str) -> Path:
        arts = self.api.call("GET", f"/repos/{self.repo}/actions/runs/{run_id}/artifacts")["artifacts"]
        art = next((a for a in arts if a["name"] == f"fetch-{tag}"), None)
        if not art:
            raise RuntimeError(f"run {run_id} 没有产出 artifact（下载全失败？）")
        buf = io.BytesIO(self.api.call("GET", f"/repos/{self.repo}/actions/artifacts/{art['id']}/zip", raw=True))
        tmp = self.out_dir / f".gha-{tag}"
        shutil.rmtree(tmp, ignore_errors=True)
        with zipfile.ZipFile(buf) as z:
            z.extractall(tmp)
        return tmp

    def run_batch(self, batch: List[FetchItem]) -> List[FetchResult]:
        tag = self._dispatch(batch)
        run = self._find_run(tag)
        logger.info(f"已派发 {len(batch)} 个文件到 {run['html_url']}")
        run = self._wait(run["id"])
        tmp = self._pull(run["id"], tag)
        results = []
        report = tmp / "report.jsonl"
        by_dest: Dict[str, dict] = {}
        if report.exists():
            for line in report.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    d = json.loads(line)
                    by_dest[d["dest"]] = d
        for it in batch:
            src = tmp / it.dest
            d = by_dest.get(it.dest, {})
            if src.exists():
                dst = self.out_dir / it.dest
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), dst)
                results.append(FetchResult(it.url, it.dest, "ok", dst.stat().st_size, sha1=d.get("sha1", "")))
            else:
                results.append(FetchResult(it.url, it.dest, d.get("status", "failed"),
                                           http_status=d.get("http_status", 0),
                                           error=d.get("error", "runner 未取到"), ))
        shutil.rmtree(tmp, ignore_errors=True)
        return results

    def run(self, items: List[FetchItem]) -> List[FetchResult]:
        from concurrent.futures import ThreadPoolExecutor
        batches = chunk_items(items, self.batch)
        logger.info(f"共 {len(items)} 个文件，分 {len(batches)} 批经 GitHub Actions 下载")
        out: List[FetchResult] = []
        with ThreadPoolExecutor(self.parallel) as ex:
            for res in ex.map(self.run_batch, batches):
                out += res
        return out
