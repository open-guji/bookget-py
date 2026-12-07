# 项目总览

## 语言
- 始终使用中文进行交流和输出

## 用途
Bookget 是一个古籍数字资源下载与管理工具，支持从 45 个数字图书馆网站下载古籍的图片和文字资源，
并可将处理好的古籍影印上传到 Internet Archive。全异步架构，插件式适配器设计。

## 技术栈
- Python >= 3.10, 异步架构 (aiohttp + asyncio)
- 依赖: aiohttp, requests | 开发: pytest, ruff
- 入口: `python -m bookget` 或 `bookget` CLI

## 核心架构

```
bookget/
├── main.py                  # CLI 入口 (download/metadata/sites/upload 等命令)
├── ia_upload.py             # Internet Archive 上传/修补/校验 (upload/ia-patch/ia-check)
├── ia_metadata.py           # IA metadata 构建与校验（古籍 page-progression=rl 红线）
├── config.py                # 配置管理 (DownloadConfig, StorageConfig)
├── exceptions.py            # 异常体系 (15+ 自定义异常)
├── core/
│   └── resource_manager.py  # 核心协调器，串联适配器→下载器→存储
├── models/
│   └── book.py              # 数据模型 (BookMetadata, Resource, DownloadTask)
├── adapters/                # 网站适配器 (45 个已注册，registry 自动发现)
│   ├── base.py              # BaseSiteAdapter 抽象基类
│   ├── registry.py          # 适配器自动发现与注册
│   ├── iiif/                # IIIF 站点 (base_iiif.py 处理 v2/v3): Harvard, NDL, Princeton, Stanford/Berkeley, Bodleian, Kyoto, Keio, 関西大 …
│   └── other/               # 自定义接口站点: NLC Guji/Read, CText, 识典, 漢籍, 维基文库, Archive.org, IDP, 早稲田, RSL, LOC, TNM(瓦片), european.py(BnF/BL/BSB), 台湾 NCL/NPM …
├── downloaders/             # 下载器 (ImageDownloader, IIIFImageDownloader, TextDownloader, tiles.py Zoomify 拼图)
├── fetch/                   # 统一下载层 `bookget fetch`：限速/Retry-After/断点续传/sha1 校验；本机被拦时经 GitHub Actions（.github/workflows/fetch.yml）取件
├── storage/
│   └── file_storage.py      # 文件存储管理，目录结构规范
├── text_parsers/            # 文本解析器 (CText, Shidianguji, Wikisource)
│   └── base.py              # StructuredText 结构化文本模型
├── text_converters/         # Markdown / PlainText 转换器
├── pdf/                     # 归档 PDF 合成 (`bookget pdf`): schema.py 文档描述 → writer.py 纯 Python / latex.py LuaLaTeX 两种引擎，verify.py PyMuPDF 校验
└── scripts/
    └── siku_catalog_parser.py  # 四库全书目录解析辅助脚本
```

## 关键设计模式
- **适配器模式**: 每个网站一个适配器，继承 BaseSiteAdapter，通过 registry 自动发现
- **添加新站点**: 在 adapters/ 下新建文件，继承基类，实现 extract_book_id / get_metadata / get_image_list
- **结构化文本**: StructuredText 统一格式，包含 chapters → paragraphs 层级
- **断点续传**: .download_state.json 记录下载进度
- **配置来源**: 环境变量 (GUJI_*) > 配置文件 (JSON) > 默认值

## 实现状态
- 核心基础设施: 完成
- 45 个网站适配器（69 个域名）: 完成（以 `AdapterRegistry.list_adapters()` 为准，勿手数文件）
- 文字资源支持: 部分实现（ctext / 识典 / 维基文库 / 漢籍 / 国图古籍）
- IA 上传 (`upload`/`ia-patch`/`ia-check`): 完成，`internetarchive` 为可选依赖 (`pip install bookget[ia]`)
- 批量下载 (`download` 多 URL / `--url-file` / `--retry-failed`): 完成
- 归档 PDF (`bookget pdf`): 完成，见 doc/ARCHIVAL_PDF.md
- 待办与不可用站点总表: `.claude/todo.md`

## 易踩的坑
- **可选依赖不要静默降级**：OpenCC 曾被 cjk_match 依赖却没写进 pyproject，
  pip 用户繁简匹配长期静默失效（论语 配不上 論語）而毫无报错。缺依赖要么
  声明为正式依赖，要么明确告警，不能悄悄少功能。
- **站点接口版本号会变**：识典的 paragraphs 接口从 v2 升到 v3，硬匹配 "v2"
  的拦截再也不触发，结果「抓到 0 段」却还报下载成功。拦截 URL 用版本无关
  正则，且抓不到东西时要抛错而不是返回空。
- **签名 URL 不能让 aiohttp 规范化**：x-signature 里的 %2F 会被解成 /，
  签名失效返回 403。统一走 `downloaders.base.request_url()`
  （yarl.URL(..., encoded=True)）。
- **打包 exe 会静默少依赖**：PyInstaller 只打进构建环境里**装了的**东西，
  spec 的 hiddenimports 救不了没装的包；两个 spec 还一度把 PIL 写进
  excludes，导致瓦片站只在 exe 里坏。改 spec / 改依赖后跑
  `bookget-cli selftest`（CI 也会跑，不过就发不出去）。
- **书籍 ID 不保证是合法路径名**：CText 的形如 `path:analects`，
  `:` 在 Windows 上非法。落盘前过 `_safe_dirname()`。

## 取文件被拦怎么办（统一入口 `bookget fetch`）
- 任何「给一批文件 URL 取回来」的活都走 `bookget fetch`（URL / `--list` / `--commons 文件名` / `--commons-category 分类`），不要再各写临时脚本。
- 云端会话和公司出口是共享 IP：Commons、维基文库 API、哈佛 IIIF 常见 429/403，且 `Retry-After` 可达 600s。`fetch` 遇长限流**立即放弃并跳过同站后续文件**（不死等），`--via auto`（有 `gh`/GITHUB_TOKEN 时默认）把这些文件交给 GitHub runner 下载再取回 artifact；`--via local` 只在本机试。
- **哈佛 IIIF（mps/nrs/iiif.lib.harvard.edu）只能在用户本机取**：云端 403，GitHub runner 出口也 403（KX 2026-12-07 实测）。`fetch` 对这类 `local_only` 站点不会白派 Actions，直接报 blocked 并提示；做法是在用户电脑上（Remote Control 会话或用户自己终端）跑同一条 `bookget fetch --via local --list ...`，可断点续传、有 sha1/大小校验与逐条报告。
- 在 runner 里（`GITHUB_ACTIONS=true`）`fetch` 默认且只用 `--via local`，不会递归派发。
- Commons 原件地址可由文件名 md5 直接算出（`commons_upload_url`），`--no-api` 完全不碰被限流的 API（无 sha1 校验）。
- 站点级策略（最小间隔、并发、UA）集中在 `bookget/fetch/core.py` 的 `_PROFILES`；新增被拦站点在这里加一行。
- 已知：Commons 元数据 pagecount 可能错（实测 493 册报 10 页实为 180 页），页数以文件本身为准；CADAL 影印有近空白缺页占位页。

### 在别的仓/会话里用 `--via auto` 被权限系统拦时
`fetch` 只用三种固定形式的命令，授权一次即可：
1. `bookget fetch ...`（本机下载 + 触发远程）
2. `gh api -X POST|GET /repos/open-guji/bookget-py/actions/...`（派发 workflow、查 run、取 artifact；不读令牌本身）
3. 有 `GITHUB_TOKEN`/`GH_TOKEN` 环境变量时改用 requests，不调任何 gh 命令

在目标仓的 `.claude/settings.json` 加一次即可：
```json
{"permissions": {"allow": ["Bash(bookget fetch:*)", "Bash(gh api:*)"]}}
```
不要为取件去 `gh auth token`（会被拦，也没必要）。授权不到位时的退路：`bookget fetch --via gha` 只派发不取回不可用；改在 GitHub Actions 页手动 Run workflow `fetch`（填 items），浏览器下载 artifact 后放进输出目录，再跑一遍同样的 `bookget fetch` 命令，已存在且校验通过的文件会自动跳过。

**DjVu 转图**需要 `ddjvu`：`apt-get install -y djvulibre-bin`（云端会话每次都要装；fetch 本身不依赖它）。

## 开发约定
- 测试: `pytest tests/`（离线）；`pytest -m live` 真连站点
- 发版: 见 `.claude/commands/release.md`；Claude 会话推 tag 是 403，用 ai-team 仓的中转站 `process/tag.py`
- 代码检查: `ruff check bookget/`
