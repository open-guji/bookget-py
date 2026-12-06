"""统一资源下载层（`bookget fetch`）。

适配器管「怎么列出一本书的资源」，这一层管「怎么把一个文件稳稳拿下来」：
限速、遵守 Retry-After、断点续传、校验 sha1/大小、按站点选 UA，
以及在本机被拦（429/403）时改走 GitHub Actions 的出口。
"""
from .core import FetchItem, FetchResult, Fetcher, host_profile, load_items
from .wikimedia import commons_upload_url, resolve_commons

__all__ = [
    "FetchItem", "FetchResult", "Fetcher", "host_profile", "load_items",
    "commons_upload_url", "resolve_commons",
]
