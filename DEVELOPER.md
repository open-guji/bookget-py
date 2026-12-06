# 开发者指南

## 环境搭建

```bash
# 克隆仓库
git clone https://github.com/open-guji/bookget-py.git
cd bookget-py

# 安装开发依赖
pip install -e ".[dev,browser]"
playwright install chromium

# 需要用到 Internet Archive 上传功能时再加装
pip install -e ".[ia]"

# 代码检查（应当全绿；配置见 pyproject [tool.ruff]）
ruff check bookget/

# 运行测试
pytest tests/
```

> **lint 口径**：`select = ["F","E4","E7","E9"]`，即 pyflakes（未定义名、
> 未使用 import/变量、重复 dict 键这类**真错**）加上会真正出问题的那部分
> pycodestyle，不含大段风格规则。此前无配置、按全默认规则会报约 700 条，
> 绝大多数是风格噪音，导致整体被无视、真问题被淹没。要放宽请**有意识地**
> 改这份 select，别顺手加回全量。`ruff check` 现在是全绿的，新增告警即回归。

## 项目结构

```
bookget/
├── main.py                  # CLI 入口，命令解析，交互模式
├── ia_upload.py             # Internet Archive 上传/修补/校验 (upload/ia-patch/ia-check)
├── ia_metadata.py           # IA metadata 构建与校验（古籍 page-progression=rl 红线）
├── config.py                # 配置管理 (DownloadConfig, StorageConfig)
├── exceptions.py            # 异常体系 (15+ 自定义异常)
├── logger.py                # 日志配置
├── utils.py                 # 工具函数
├── core/
│   └── resource_manager.py  # 核心协调器，串联 适配器→下载器→存储
├── models/
│   ├── book.py              # BookMetadata, Resource, Creator
│   └── manifest.py          # DownloadManifest, ManifestNode (树形清单)
├── adapters/                # 网站适配器
│   ├── base.py              # BaseSiteAdapter 抽象基类
│   ├── registry.py          # 自动发现与注册
│   ├── iiif/                # IIIF 协议站点（约 20 个，多数只需 manifest URL 模板）
│   │   ├── base_iiif.py     #   IIIF 基类（Presentation v2/v3）+ GenericIIIFAdapter
│   │   ├── stanford.py      #   含 Berkeley 子类
│   │   └── …                #   harvard / ndl / princeton / bodleian / kyoto / keio …
│   └── other/               # 自定义接口站点
│       ├── european.py      #   BnF + BL（bl.digirati.io IIIF v3）+ BSB
│       ├── shidianguji.py   #   使用 Playwright 浏览器自动化
│       ├── taiwan.py        #   NCL + NPM 故宮 Open Data (IIIF; persist_raw_metadata → raw.npm_taipei.json)
│       ├── idp.py           #   国际敦煌项目，一个适配器覆盖 7 个镜像域
│       ├── tnm.py           #   Zoomify 瓦片拼图（downloaders/tiles.py）
│       └── …                #   ctext / hanchi / nlc_guji / wikisource / archive_org / waseda / rsl …
├── downloaders/             # 下载器
│   ├── base.py              #   ImageDownloader, TextDownloader
│   ├── iiif.py              #   IIIFImageDownloader
│   └── tiles.py             #   Zoomify 瓦片拼接（需 [tiles] extra 的 Pillow）
├── storage/
│   └── file_storage.py      # 文件存储，目录结构管理
├── pdf/                     # `bookget pdf` 归档 PDF
│   ├── schema.py            #   文档描述（NPM 单记录 / NPM 整件作品 / 通用），两种引擎共用
│   ├── writer.py            #   无依赖 PDF 写入器：JPEG 原样嵌入、Info/XMP、书签、页标签、附件
│   ├── sheet.py             #   Pillow 栅格化资料表（native 引擎）
│   ├── latex.py             #   LuaLaTeX 引擎（排版资料表，需 TeX Live）
│   ├── verify.py            #   PyMuPDF 校验（图片逐字节一致、无空白页）
│   └── build.py             #   组装入口 build_book_pdf(engine=native|latex)
├── text_parsers/            # 网页→结构化文本
│   ├── base.py              #   StructuredText 数据模型
│   ├── ctext_parser.py
│   ├── hanchi_parser.py
│   ├── shidianguji_parser.py
│   └── wikisource_parser.py
├── text_converters/         # 结构化文本→输出格式
│   ├── markdown_converter.py
│   └── plaintext_converter.py
└── server/                  # Web UI 后端
    ├── app.py               #   aiohttp 应用工厂
    ├── routes.py            #   REST API 路由
    ├── tasks.py             #   异步任务管理
    ├── sse.py               #   Server-Sent Events
    └── static.py            #   静态文件服务
```

### 前端

```
ui/
├── app/                     # Web UI 应用 (React + Vite + TypeScript)
├── src/                     # npm 库源码
├── dist-app/                # 构建产物，嵌入到 bookget-ui 可执行文件
├── package.json
└── vite.config.ts
```

### 打包

```
packaging/
├── build.py                 # 构建脚本 (Windows + macOS)
├── cli.spec                 # PyInstaller CLI 配置
└── ui.spec                  # PyInstaller UI 配置 (含前端资源)
```

## 核心流程

```
用户输入 URL
    ↓
AdapterRegistry.get_for_url(url)  → 匹配适配器
    ↓
ResourceManager.discover()        → 调用适配器获取书籍结构
    ↓
ResourceManager.download_incremental()
    ├── adapter.get_image_list()  → 获取图片 URL 列表
    ├── adapter.get_structured_text()  → 获取文字内容
    ├── ImageDownloader.download() → 并行下载图片
    └── FileStorage.save()        → 保存到本地
```

## 上传到 Internet Archive

```bash
pip install -e ".[ia]"
ia configure --username <email> --password <pass>   # 写入 ~/.config/internetarchive/ia.ini

# 上传（首次会强制校验 metadata，古籍必须 page-progression=rl）
bookget upload <identifier> <file1.pdf> [<file2.pdf> ...] --metadata-file metadata.json
bookget upload <identifier> <file.pdf> --set title=... --set creator=曹霑 --set date=1791

# 修补已存在 item 的 metadata
bookget ia-patch <identifier> --set description="..."

# 只校验，不改动
bookget ia-check <identifier>
```

`--metadata-file` 支持 JSON/YAML，字段规范与必填项见 `bookget/ia_metadata.py`
（`REQUIRED_FIELDS`）。`--no-strict` 关闭古籍 `page-progression=rl` 硬约束（非古籍场景用）。
下载 IA 上已有资源走标准 `bookget download <archive.org URL>`（`adapters/other/archive_org.py`），
不在本命令范围内。

## 添加新网站适配器

1. 在 `adapters/other/` 下创建新文件（IIIF 站点放 `adapters/iiif/`）

2. 继承 `BaseSiteAdapter`，实现必要方法：

```python
from bookget.adapters.base import BaseSiteAdapter
from bookget.adapters.registry import AdapterRegistry
from bookget.models.book import BookMetadata, Resource

@AdapterRegistry.register
class MyAdapter(BaseSiteAdapter):
    site_name = "我的站点"
    site_id = "my_site"
    base_urls = ["example.com"]

    # 能力声明
    supports_images = True
    supports_text = False

    def extract_book_id(self, url: str) -> str:
        """从 URL 提取书籍 ID"""
        ...

    async def get_metadata(self, book_id: str, *, index_id: str = "") -> BookMetadata:
        """获取书籍元数据"""
        ...

    async def get_image_list(self, book_id: str, *, index_id: str = "") -> list[Resource]:
        """获取图片资源列表"""
        ...
```

3. 在 `registry.py` 的 `_ADAPTER_MODULES` 列表中添加模块路径（PyInstaller 需要）

4. 在 `packaging/cli.spec` 和 `packaging/ui.spec` 的 `hiddenimports` 中添加模块

### 可选方法

| 方法 | 用途 |
|------|------|
| `get_structured_text()` | 获取结构化文字内容 |
| `get_text_content()` | 获取纯文本内容 |
| `get_iiif_manifest()` | 获取 IIIF Manifest |
| `get_pdf_url()` | 获取 PDF 下载链接 |
| `discover_structure()` | 自定义结构发现逻辑 |
| `download_node()` | 自定义节点下载逻辑 |

## 测试策略

下载功能依赖外部站点（部分需 Playwright/cookie/IP），不能全靠真连站点跑 CI。测试分三层：

| 层 | 文件 | 联网 | 默认跑 | 作用 |
|----|------|:----:|:------:|------|
| L1 路由 / ID 抽取 | `tests/test_site_routing.py` + `tests/fixtures/site_urls.yaml` | 否 | ✅ | 每站多个 URL 形态都路由到正确适配器、`extract_book_id` 非空 |
| L2 适配器单元 | `tests/test_adapters.py` 等 | 否 | ✅ | `extract_book_id`、`_parse_metadata`、manifest URL 等纯逻辑 |
| L3 真连下载路径 | `tests/test_live_download.py` + `tests/fixtures/live_urls.yaml` | 是 | ❌ | 真打站点跑 extract→metadata→images/text，确认下载没坏 |

```bash
pytest                      # 默认：只跑离线层（快、确定、CI 安全）
pytest -m live              # 只跑真连层（手动/定时，验证下载功能）
pytest -m live tests/test_live_download.py -v   # 逐站看
```

- `live` 标记的测试由 `pyproject.toml` 的 `addopts = "-m 'not live'"` 默认排除。
- **新增适配器时**：
  1. **必须**在 `site_urls.yaml` 给该 `site_id` 加 ≥1 个 URL（最好多个形态）。`test_site_routing.py` 有覆盖率守卫——漏登记会直接失败。
  2. **建议**在 `live_urls.yaml` 加一条**真实可用**的 URL（先本地 `pytest -m live` 验证通过再提交）。Playwright/cookie/IP-gated 站点（识典、ncl_rbook、read.nlc.cn、guji.nlc.cn、hanchi）不放 live_urls，用各自的专用测试。
- L1 的多 URL 形态曾抓出真实 bug：通用 IIIF 适配器会"截胡"任意 `*manifest*.json` URL——已在 `registry.get_for_url` 修复（域名专属适配器优先于无域名的 catch-all）。
- L3 也抓出真实 bug：NDL 元数据漏了主标题字段 `0001Dtct`——已修。

> L2 可进一步加「录制真实 manifest/API 响应到 `tests/fixtures/` → 离线解析断言图片数/标题」的子层（cassette 式），对网络不可达但解析逻辑关键的站点尤其有用，按需补。

## 结构化文本

文本解析器将网页内容转为统一的 `StructuredText` 格式：

```
章节 (chapter)
  └── 段落 (paragraph)
        └── 文本内容
```

支持的 `content_type`：`single_chapter`、`book_with_chapters`、`catalog_entries`、`commentary`、`poetry_collection`

转换器将 `StructuredText` 输出为 Markdown 或纯文本。

## Server API

Web UI 后端提供以下 API：

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/sites` | GET | 列出支持的网站 |
| `/api/sites/check?url=` | GET | 检查 URL 是否支持 |
| `/api/discover` | POST | 发现书籍结构 |
| `/api/expand` | POST | 展开清单节点 |
| `/api/download` | POST | 开始下载任务 |
| `/api/download/{task_id}` | DELETE | 取消下载 |
| `/api/tasks` | GET | 列出所有任务 |
| `/api/tasks/{task_id}` | GET | 查询任务状态 |
| `/api/events` | GET | SSE 事件流 |

## 配置系统

优先级：环境变量 (`GUJI_*`) > 配置文件 (JSON) > 默认值

### DownloadConfig

| 字段 | 默认值 | 说明 |
|------|--------|------|
| `concurrent_downloads` | 4 | 并行下载数 |
| `retry_attempts` | 3 | 重试次数 |
| `retry_delay` | 1.0 | 重试间隔（秒） |
| `timeout` | 30.0 | 请求超时（秒） |
| `request_delay` | 0.5 | 请求间隔（限流） |
| `min_image_size` | 1024 | 最小有效图片字节数 |

### StorageConfig

| 字段 | 默认值 | 说明 |
|------|--------|------|
| `output_root` | `./downloads` | 输出根目录 |
| `cache_dir` | `./.cache` | 缓存目录 |
| `temp_dir` | `./.temp` | 临时目录 |

## 构建可执行文件

```bash
# 构建全部
python packaging/build.py

# 仅构建 CLI
python packaging/build.py cli

# 仅构建 UI（会先编译前端）
python packaging/build.py ui
```

产物输出到 `dist/` 目录。

### GitHub Actions 自动构建

推送 `v*` 标签自动触发 Windows + macOS 双平台构建，产物上传到 GitHub Releases：

```bash
git tag v0.1.0
git push --tags
```

## 发布到 PyPI

```bash
# 构建 sdist + wheel
python -m build

# 上传
python -m twine upload dist/*.tar.gz dist/*.whl
```
