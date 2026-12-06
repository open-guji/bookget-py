# bookget-py 待办

> 2026-12-06 重写。之前的完整历史（v0.4.0 交付、v0.5.0 盘点、Phase 1–4 逐站记录）
> 已移到 [`doc/archive/todo-历史-2026.md`](../doc/archive/todo-历史-2026.md)。
> 新的实测结论请写进下面对应小节，别再在顶部堆「下发任务」。

## 现状（2026-12-06）

- 45 个适配器、69 个域名；离线测试 770+ passed；`ruff` 全绿
- 已发布 v0.4.0（37 个适配器）。v0.4.1（patch，2026-12-06 用户定：先不发 0.5）带上：8 个新站（IDP、东大东文研、庆应斯道、
  関西大、米沢、喃遗产、早稲田、RSL）、故宫 Open Data 重写、`bookget pdf`、
  Intel Mac 可执行文件（#10）、archive.org / Princeton / 大英图书馆修复
- 用户 issue：#1、#2 已修复关闭；#10 由 PR #11 修复

## P1 — 修坏的、补验证

- [ ] **港科大 hkust**：整站迁到 CollectiveAccess，图片对脚本 403（见下表）。目前只给出明确提示
- [ ] **国立公文書館**：整站改版，需要一条有影像的条目 URL 做锚点
- [ ] **大英图书馆**：已改用 `bl.digirati.io`，manifest 外部确认存在，图片下载未在本机真跑
- [ ] **本机 live 验证**（沙箱 IP 被拦）：berkeley、harvard、stanford（缺一个真 druid）、
      bnf_gallica、npm_taipei、hku
- [x] UI：搜索 / 匹配页（2026-12-06 完成，「搜索书目」标签页 + `/api/match`）

## P2 — 扩展

- [ ] **登录态支持**：广州大典、国家哲社、南京大学（元数据免登录，取图要登录）
- [ ] **中国大陆新站**（海外沙箱连不上，需在本机做）：天一阁、深圳、山东、甘肃、温州、
      中央美院、国图 mylib / ouroots
- [ ] **日韩等剩余站点**：宫内厅、京大人文研、駒澤、奎章阁、高丽大、韩国国立中央图书馆、
      越南汉喃 hannom、史密森 asia.si.edu、山东中医药大学
- [ ] UI：上传到 Internet Archive（CLI 的 upload / ia-patch / ia-check 已完成）
- [ ] 文本质量抽样：ctext / 维基文库 / 识典 / 漢籍 的章节层级、夹注、Markdown 输出
- [ ] 元数据深字段：nlc_read（作者/年代）、ncl_rbook（书志字段）；中研院明实录浏览路径
- [ ] 小项：`[tiles]` 的 Pillow 缺失时统一告警；nlc_guji 册名传不到下载结果（Resource 无 title 字段）

## 暂缓

- **HathiTrust**（2026-12-06 决定暂不做）：Cloudflare 挑战拦截所有脚本请求，服务条款禁止自动下载。
  分支 `claude/hathitrust-adapter` 有只取元数据的适配器，保留不合并
- FamilySearch（需账号）、香港中文大学（WAF 全拦）

## 新增适配器规约（勿忘）

- 必须在 `tests/fixtures/site_urls.yaml` 登记（覆盖率守卫强制）
- 尽量在 `tests/fixtures/live_urls.yaml` 登记一条真实 URL，并本地 `pytest -m live` 真跑一次
- 「适配器存在」不等于「适配器能用」；SPA 站最快的路是让用户直接给一条真实条目 URL

## 不可用站点总表（2026-09-20 沙箱实测，2026-12-06 复核大英图书馆）

> 这张表的用途：**别再重复调查**。每条都是实测结论，不是推断。
> 「沙箱受限」的几条在你本机（家用网络/大陆网络）很可能是通的，
> 不要因为这里记了不通就把适配器删掉。

### 站点自己死了（代码要重做，与网络无关）

> 大英图书馆已于 2026-12-06 改用重建后的 `bl.digirati.io` IIIF v3 接口，移出本表。

| 站点 | 症状 | 解除条件 |
|---|---|---|
| 国立公文書館 `www.digital.archives.go.jp` | **整站改版**：上游依赖的 `DAS/meta/listPhoto` 已 **404**。新站是 SPA，`/api/search` 可用但 `keyword` 参数被忽略（hitnum 恒为全量 429 万），`/crosssearch` 表单字段是 dbid/fond/vt，条目页（如 `/item/5576305`）是服务端渲染但**不含任何影像地址**，IIIF 常见路径全 404 | 需要一条**确有影像的条目 URL**做锚点，再反推影像接口 |
| `hkust` | 整站迁到 `digitalcollections.hkust.edu.hk`（CollectiveAccess）。manifest 入口是 `/service.php/IIIF/manifest/ca_objects:{内部ID}`（IIIF v3，可取），但图片 `representation:{id}:{n}` **403**（info.json 却 200），带 Referer/Origin/UA 均无效；且该对象只有 Ebook/Thumb 两个 representation，非逐页图 | 需反推图片 403 的凭据，可能要登录。属整站重写 |

### 需要登录态（功能缺口，不是 bug）

| 站点 | 症状 |
|---|---|
| 广州大典 `gzdd.gzlib.org.cn` | 可达；`api/Search/Detail` 元数据免登录，`api/Search/ReadBook` 页图 401 需 Bearer + fingerprint |
| 国家哲社 `www.ncpssd.cn` | 可达，首页就有古籍列表入口；但取书接口 `/Literature/readurl` **302 跳 `/login`** |
| 南京大学 `jsgxgj.nju.edu.cn` | 可达；取图接口 `/portal/book/view` 直接回 `{"code":10006,"message":"用户未登录"}`，且 bookId 是加密的（`getBookById` 报「解码失败」） |

### 站点反爬 / 封本沙箱 IP（本机大概率可用）

| 站点 | 症状 |
|---|---|
| `berkeley` | 整站 **AWS WAF JS 挑战**：curl 拿 `202 + 空体 + x-amzn-waf-action: challenge`；无头 Chromium（CA 已导入 NSS）被 ELB **403** |
| `harvard` | IIIF manifest 持续 **429**，非偶发 |
| `stanford` | 检索站 searchworks 被 **F5 Shape**（TSPD）拦 + captcha；**但 manifest 主机 purl.stanford.edu 可达**，只缺一个真 druid |
| `bnf_gallica` | manifest 500 / 403 / 连接被丢弃三种都撞到，基本是封 IP |
| `cuhk` | WAF 全拦（旧档已记，本轮未复验） |
| `idp.bl.uk` | Cloudflare **403**（IDP 其余镜像正常，柏林/国图已验证可用） |

### 从海外沙箱连不上（纯网络位置问题）

- 大陆：天一阁 `gj.tianyige.com.cn`、深圳 `yun.szlib.org.cn`、山东 `guji.sdlib.com`、
  甘肃 `zszy.gslib.com.cn`、温州 `oyjy.wzlib.cn`、央美 `dlib.cafa.edu.cn`、
  NLC 子站 `mylib.nlc.cn` / `ouroots.nlc.cn`
- 日韩：京大人文研 `kanji.zinbun.kyoto-u.ac.jp`、駒澤 `repo.komazawa-u.ac.jp`、
  奎章阁 `kyudb.snu.ac.kr`、高丽大 `kostma.korea.ac.kr`
- 韩国国立中央图书馆 `lod.nl.go.kr`：**503**，取图主机 `viewer.nl.go.kr:8080`
  也连不上（上游正是走这个主机）
- 越南汉喃 `hannom.nlv.gov.vn`、云南方志 `dfz.yn.gov.cn`、近代史
  `www.modernhistory.org.cn` 连不上；HathiTrust、史密森 `asia.si.edu`、
  山东中医药大学 `gjsztsg.sdutcm.edu.cn` 一律 **403**
- **普林斯顿 catalog 域不必做**：`catalog.princeton.edu` 的记录是纯印本 MARC，
  字段里没有任何数字对象；普林的数字化影像在 figgy/dpul，已由 princeton 适配器覆盖
- IDP 镜像：俄罗斯 `idp.orientalstudies.ru`（503）、韩国 `idp.korea.ac.kr`（DNS 不解析）
- `hku`：IIIF 主机可达但 catalog 主机连接被丢弃；且 fixture 里的 id 返回空 manifest
  （**旧档记的「站点疑下线」已过时**）

### 样本/资料不足，等你给一条真实 item URL

`stanford`（一个 druid）、`npm_taipei`（首页 200 但 `/api/Painting/*`、
`/Antique/setJsonU` 所有数据接口一律 500）、`hku`

