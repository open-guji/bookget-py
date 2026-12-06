# 发布流程

## 发布新版本

### 1. 更新版本号

同时改两处，保持一致：

- `pyproject.toml` 的 `version`
- `bookget/__init__.py` 的 `__version__`

### 2. 发 tag 前先空跑一次

在 GitHub Actions 里手动触发 `Build & Release`（workflow_dispatch）。手动触发时
`pypi` / `release` 两个 job 会自动跳过，只验证四个平台的构建和 `selftest` 冒烟。

### 3. 打 tag

tag 打在 main 上发版合并提交上，只用 annotated tag，打了不改不删。

- **Claude 会话**：直接推 tag 会被拒（HTTP 403），改用中转站（open-guji-core/ai-team 仓，令牌同 send.py）：

  ```bash
  python3 process/tag.py open-guji/bookget-py <main 上提交的 40 位 sha> v0.4.1 "<说明>"
  ```

- **维护者本人**：

  ```bash
  git checkout main && git pull
  git tag -a v0.4.1 -m "v0.4.1"
  git push origin v0.4.1
  ```

### 4. 自动构建与发布

推送 tag 后，GitHub Actions 自动完成：

| 步骤 | 说明 |
|------|------|
| **build** | 在 Windows / macOS (arm64 + Intel) / Linux 构建 `bookget-cli` 和 `bookget-ui` |
| **pypi** | 构建 sdist + wheel，通过 Trusted Publisher (OIDC) 发布到 PyPI |
| **release** | 创建 GitHub Release，附带 8 个可执行文件 |

产物命名：
- `bookget-cli-windows.exe` / `bookget-cli-macos` / `bookget-cli-macos-intel` / `bookget-cli-linux`
- `bookget-ui-windows.exe` / `bookget-ui-macos` / `bookget-ui-macos-intel` / `bookget-ui-linux`

---

## PyPI Trusted Publisher 配置（首次）

GitHub Actions 使用 OIDC 令牌直接发布到 PyPI，无需 API token。首次需在 PyPI 配置：

1. 前往 https://pypi.org/manage/project/bookget/settings/publishing/
2. 添加 GitHub publisher：
   - **Owner**: `open-guji`
   - **Repository**: `bookget-py`
   - **Workflow**: `release.yml`
   - **Environment**: （留空）

> 如果 PyPI 上还没有 `bookget` 项目，第一次需要手动 `twine upload` 占位后再配置 Trusted Publisher。

---

## 用户使用方式

### 方式 A：下载 Release（最简单）

1. 前往 [Releases](https://github.com/open-guji/bookget-py/releases) 页面
2. 下载对应平台的文件
3. 双击运行（macOS/Linux 先 `chmod +x`）

### 方式 B：pip install

```bash
pip install bookget
bookget              # 交互模式
bookget download URL # 命令行模式
bookget serve        # 启动 Web 界面
```

---

## 本地构建测试

```bash
# 安装构建依赖
pip install -e ".[dev]"
pip install pyinstaller

# 构建前端
cd ui && npm install && npm run build:app && cd ..

# 构建可执行文件
python packaging/build.py       # 构建 cli + ui
python packaging/build.py cli   # 只构建 cli
python packaging/build.py ui    # 只构建 ui

# 产物在 dist/ 目录下
ls dist/
```

## 手动触发构建

在 GitHub Actions 页面手动触发 `Build & Release` workflow（workflow_dispatch），用于测试构建流程。手动触发只上传 artifacts，不会创建 Release 或发布 PyPI。
