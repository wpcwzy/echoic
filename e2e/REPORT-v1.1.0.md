# Echoic v1.1 QA 验收报告

> 版本：**v1.1.0**（`backend/app/config.py` / `frontend/package.json` 均为 1.1.0）
> 执行：release-eng（task-32），2026-12-11（Asia/Shanghai）
> 范围：v1.1 新增「从链接导入」（URL import：直链媒体 + YouTube/Bilibili 等 yt-dlp 站点）
> + 既有版本回归（v0.1 / v0.2 / v0.3 / v0.3.10 / v1.0 smokes、注册/资料、分享/公开页、视频分镜、审计、PWA）
> 结论：**PASS** —— 后端 543 passed/4 skipped、前端类型检查+构建通过、`scripts/verify.sh` 14/0/0
> （含 v1.1 smoke 24/24）、Playwright 11 张截图 0 pageerror/0 横向溢出（含 downloading/ready 播放器修复
> 与移动端按钮换行修复的专项断言）、真实网络（Bilibili）预览与 audio-only 导入端到端通过、
> v1.0.4→v1.1 数据库升级路径验证通过；发布 commit `bcb5583` 的 CI（含 pgvector-staging）、
> Docker Publish（tag `v1.1.0` + push main，含 amd64/arm64 双架构 `RUN yt-dlp --version` 构建断言）、
> GHCR 匿名多架构/标签/元数据均已验证通过（见 §8）。
> 验收中发现的 2 个前端问题（移动端 hero 按钮裁切 D1、downloading 阶段隐藏播放器永久 404 D2）
> 均已由 Lead 修复并复测通过（见 §5）。
> 本报告不做提交/推送；所有改动均为 QA/发布产物（`e2e/`、`docs/screenshots/v1.1.0/`、`scripts/verify.sh`、
> `.env.example`、`Dockerfile`、`docs/DEPLOYMENT.md`），未修改应用代码。

---

## 1. 环境

| 项 | 值 |
|---|---|
| 工作区 | `/home/wpcwzy/echoic`（WSL2；当前会话内 Docker CLI 不可用，见 §3.9） |
| Python | 3.12.7（`backend/.venv`；pytest 8.4.2 / httpx / sqlalchemy 2.0.55 / yt-dlp **2026.12.06**） |
| Node | v24.19.0；Playwright Chromium（`.cache/ms-playwright`） |
| ffmpeg | 5.1.8-0+deb12u1（`/usr/bin/ffmpeg`，真实音视频转码/素材生成） |
| yt-dlp | venv **2026.12.06**（`pip install -r backend/requirements.txt` 的解析结果）；系统 PATH 另有 2026.10.26 |
| QA 服务（启用导入） | `uvicorn app.main:app` :8113，独立数据目录 `.cache/e2e-v11-qa-data`，mock AI 管线，`ECHOIC_URL_IMPORT_ENABLED=true`、`ALLOW_PRIVATE=true`、真实 yt-dlp |
| QA 服务（禁用导入） | `uvicorn app.main:app` :8114，独立数据目录，`ECHOIC_URL_IMPORT_ENABLED=false`（用于 disabled UI 截图） |
| 本地 fixture 服务 | `127.0.0.1:18082`：自建 http.server，提供 wav/mp4/`fake.mp3`(text/html)/`slow.wav`(慢速流)，**不访问外部网络** |
| 浏览器 | Chromium headless，桌面 1680×1050 / 移动 390×844（DPR 2，触摸） |

---

## 2. PASS/FAIL 矩阵

| # | 项目 | 命令/方式 | 结果 |
|---|---|---|---|
| 1 | 后端全量测试 | `cd backend && .venv/bin/python -m pytest -q` | **PASS**：**543 passed, 4 skipped**（173.72s；4 skip 为无 DSN 的 pgvector staging，符合设计） |
| 2 | URL import 专项测试 | `pytest -q backend/tests/test_url_import.py` | **PASS**：**29 passed**（URL 归一化/SSRF/本地 HTTP 直链下载/yt-dlp 参数构造/元数据/API/pipeline 下载失败与已存在跳过） |
| 3 | 前端类型检查 + 生产构建 | `cd frontend && npm run typecheck && npm run build` | **PASS**：tsc 0 错误；vite build 成功（`dist/` 由 FastAPI 同源托管） |
| 4 | 一键验证 `scripts/verify.sh`（含全部历史冒烟 + 新增 v1.1 步骤） | `./scripts/verify.sh` | **PASS**：**14 通过 / 0 失败 / 0 跳过**；v0.1(30)/v0.2(34)/v0.3/v0.3.10/v1.0/v1.1 全部 PASS |
| 5 | v1.1 冒烟 `e2e/smoke_v11.py`（verify 离线环境） | verify.sh 内：`ECHOIC_YTDLP_PATH=/nonexistent` + ALLOW_PRIVATE=true | **PASS**：**24/24**（直链音频/视频导入→ready、预览、负数负例、站点链接 503、审计、回收站清理） |
| 6 | v1.1 冒烟（QA 服务，真实 yt-dlp 可用） | `smoke_v11.py --base-url http://127.0.0.1:8113` | **PASS**：**22 passed / 2 skipped / 0 failed**（2 skip = 真实 yt-dlp 可用时为避免外网请求跳过站点 503 断言，已由 #5 离线确定性覆盖） |
| 7 | 直链音频导入全链路 | smoke_v11 §3 | **PASS**：201（`source=url`、`source_url` 保留、stage=downloading）→ ready（duration 8000ms）→ 描述/转录 8 段/纪要 → `/media` Range **206**（audio/mp4） |
| 8 | 直链视频导入全链路 | smoke_v11 §4 | **PASS**：ready（media_type=video、duration 6000ms）→ 分镜接口 200（单场景允许 0 项）→ `/media` Range **206**（video/mp4） |
| 9 | 负例 | smoke_v11 §5 | **PASS**：`ftp://`/`file://` → 400 VALIDATION_ERROR；空链接 → 422；`.mp3` 实际返回 HTML → 任务 failed 且提示「该链接返回的是网页而不是音视频文件」；无 yt-dlp 时站点链接 → 503 YTDLP_UNAVAILABLE |
| 10 | 鉴权/审计/能力开关 | smoke_v11 §1/§6；`GET /api/system/features` | **PASS**：未登录 import/preview 401；features `url_import:{enabled,ytdlp_available,max_mb}` 正确；审计 `recording.import_url` 含 url/provider/detail |
| 11 | v1.0.4 → v1.1 数据库升级 | 临时 DB：建表后 `DROP COLUMN source_url/source_meta` → `run_migrations()` 两次 | **PASS**：首次 applied `['recordings.source_url','recordings.source_meta']`，二次 no-op；新库自动建列 |
| 12 | 真实网络（Bilibili，Lead 手动 + 本机复核） | yt-dlp CLI metadata；`POST /import/preview`；`POST /import` audio_only | **PASS**：metadata exit 0（BV1GJ411x7h7，title/uploader/duration 212.393s）；preview 200（provider=bilibili，duration_ms=212393，thumbnail）；audio_only 导入 **5,408,198 bytes m4a → ready**（duration 212308ms，source_url 保留，转录/描述生成） |
| 13 | 真实 YouTube | — | **SKIP（有理由）**：Lead 在本环境实测不可用（网络/机器人校验）；未伪造任何结果；站点解析另有 #12 真实 Bilibili 证据 |
| 14 | Playwright UI 截图 + 视觉巡检 | `node e2e/screenshots_v11.mjs`（QA 服务 + disabled 服务 + fixture） | **PASS**：**11/11 截图**；0 pageerror、0 横向溢出、0 未预期失败请求；**8 项行为断言**（预览/非法 URL/disabled/downloading 无媒体错误且 audio 未挂载/ready 后 audio readyState=4 且可播放/来源 tooltip/移动端换行）全过；深浅色、桌面/移动均人工看图确认 |
| 15 | Dockerfile `yt-dlp` 构建断言 | 静态校验（本机无 Docker CLI，见 §3.9） | **PASS（静态）**：`RUN yt-dlp --version` 位于 runtime 阶段、pip install 之后；未新增 apt 包；预估镜像增量 ~**+25.3 MiB** 解压（CI 精确值待发布后验证） |
| 16 | 文档/配置 | `docs/DEPLOYMENT.md` §19 新增、§15/§16/§17/§18 更新；`.env.example` 新增 8 个变量 | **PASS**：变量/默认值/安全合规/排障/离线验收集成；文件结构校验通过 |
| 17 | 发布 CI（commit `bcb5583`） | GitHub Actions `CI` run [48715057081](https://github.com/wpcwzy/echoic/actions/runs/48715057081) | **PASS**：run 4m44s；backend **543 passed / 4 skipped**（239.94s）、frontend build 28s、**pgvector staging 61s（4 passed in 1.48s，PostgreSQL 16.16 / pgvector 1.0.0）** |
| 18 | Docker Publish（tag `v1.1.0` + push `main`） | runs [48715067080](https://github.com/wpcwzy/echoic/actions/runs/48715067080) / [48715057083](https://github.com/wpcwzy/echoic/actions/runs/48715057083) | **PASS**：均 success（job 12m02s / 11m50s），全部 step 成功；**`RUN yt-dlp --version` 在 amd64 与 arm64 两架构构建日志均执行通过**，镜像内置 yt-dlp 2026.12.6 |
| 19 | GHCR 匿名多架构/标签 | 匿名 registry API 拉取 6 个 tag | **PASS**：`v1.1.0`/`1.1.0`/`1.1`/`1`/`latest`/`sha-bcb5583` 均指向同一 OCI index `sha256:3322c3be…d4c2`，linux/amd64 + linux/arm64 + 2×attestation；labels `version=v1.1.0`/`revision=bcb5583…`；无需认证即可拉取 |
| 20 | 镜像体积增量（registry 实测） | v1.0.4 ↔ v1.1.0 manifest 层合计 | **PASS**：amd64 **+7,149,167 B（+6.82 MiB，293.21 vs 286.39 MiB）**；arm64 **+6,238,534 B（+5.95 MiB，287.80 vs 281.85 MiB）**（15 vs 14 layers） |

---

## 3. 关键证据

### 3.1 后端测试（pytest）

```
543 passed, 4 skipped in 173.72s (0:02:53)
```

- 4 skipped = `backend/tests/test_vector_pgvector_staging.py`（无 `ECHOIC_PGVECTOR_TEST_DSN` 时模块级 skip，符合设计；v1.0 发布 CI 已实测 pgvector staging 4 passed）。
- 新增 `backend/tests/test_url_import.py`：**29 passed**（见 §2 #2）。
- 全量测试在 `scripts/verify.sh` 内再次执行同样通过（168.88s）。

### 3.2 前端构建

```bash
cd frontend && npm run typecheck && npm run build
# tsc --noEmit → 0 错误；vite build → dist/ 成功
```

ImportUrlDialog、资料库「从链接导入」入口、downloading 阶段文案/时间线、详情「来源」链接均由前端 agent 实现；
Playwright 实测渲染与交互正常（§3.6）。

### 3.3 `scripts/verify.sh`（14 通过 / 0 失败 / 0 跳过）

```
== 环境检查 ==          PASS（venv Python 3.12.7 / ffmpeg / node）
== 后端测试（pytest）== PASS
== 前端类型检查+构建 == PASS（tsc + vite）
== 健康检查 ==          PASS
== E2E v0.1 冒烟 ==     PASS（30 项）
== E2E v0.2 冒烟 ==     PASS（34 项）
== E2E v0.3 冒烟 ==     PASS
== E2E v0.3.10 冒烟 ==  PASS
== E2E v1.0 冒烟 ==     PASS
== E2E v1.1 冒烟 ==     PASS   ← 24/24（新增步骤）
验证结果：14 通过 / 0 失败 / 0 跳过
```

- 发布前 D1/D2 修复后已再次执行本脚本：仍 **14 通过 / 0 失败 / 0 跳过**（含 v1.1 smoke 24/24）。
- v1.1 步骤已加入 verify.sh：服务启动前导出 `ECHOIC_URL_IMPORT_ENABLED=true`、
  `ECHOIC_URL_IMPORT_ALLOW_PRIVATE=true`、`ECHOIC_YTDLP_PATH=/nonexistent/yt-dlp-for-offline-verify`
  （保证站点链接分支离线确定性 503，直链导入仍走真实下载/管线）；详细日志 `$DATA_DIR/smoke-v11.log`。

### 3.4 v1.1 冒烟（`e2e/smoke_v11.py`）设计

- 完全**离线**：脚本自建 127.0.0.1 随机端口 http.server，用 ffmpeg 现场生成 8s wav、6s mp4，并提供
  「扩展名 `.mp3` 但 `Content-Type: text/html`」的伪装文件；
- 覆盖：health/features → 登录/未登录 401 → 预览（wav/mp4，direct/audio_only_supported）→ 直链音频导入
  → ready（标题/描述/时长/转录/纪要/媒体 Range）→ 直链视频导入 → 分镜接口 → 协议/空值/HTML/站点不可用
  负例 → 审计 `recording.import_url` → 回收站清理；结果写 `.cache/e2e-v11-context.json`；
- 退出码语义：0=全通过（允许 SKIP）、1=存在 FAIL；日志 `e2e/last-run-v11.log`。

### 3.5 真实网络证据（Bilibili；本机可直连）

```bash
yt-dlp --skip-download --dump-single-json https://www.bilibili.com/video/BV1GJ411x7h7
# → exit 0；title「【官方 MV】Never Gonna Give You Up - Rick Astley」/uploader「索尼音乐中国」/duration 212.393

POST /api/recordings/import/preview {"url": "...BV1GJ411x7h7"} → 200
# {"provider":"bilibili","title":"【官方 MV】Never Gonna Give You Up - Rick Astley",
#  "uploader":"索尼音乐中国","duration_ms":212393,"thumbnail":"http://i1.hdslb.com/...","direct":false,
#  "audio_only_supported":true,"warning":""}

POST /api/recordings/import {"url": "...BV1GJ411x7h7","audio_only":true} → 201 queued/downloading
# → ready：duration_ms=212308，size_bytes=5408198，mime_type=audio/mp4，original_filename=download.m4a，
#   source=url，source_url 保留，has_transcript=true，description 已生成
```

- 该真实导入同时进入 Playwright 截图（资料库卡片显示「E2E QA 真实 Bilibili 音频导入」03:32 时长）。
- YouTube：Lead 已说明本环境不可用（网络/机器人校验），报告按 **SKIP** 处理，未伪造。

### 3.6 Playwright 截图（`docs/screenshots/v1.1.0/`，11 张）

| 文件 | 内容 | 人工看图结论 |
|---|---|---|
| `01-library-import-entry-light.png` | 资料库「从链接导入」入口（浅色） | ✅ 三按钮布局正常、入口清晰 |
| `02-import-dialog-empty.png` | 导入弹窗空状态 | ✅ 占位提示/说明/禁用「开始导入」正确 |
| `03-import-dialog-preview.png` | 直链预览成功 | ✅ 直链媒体/直链标签、标题 sample-8s、自动回填标题、按钮可用 |
| `04-import-dialog-error.png` | 非法链接错误 | ✅ 「链接解析失败：请输入有效的 http/https 链接」 |
| `05-import-dialog-dark.png` | 深色预览 | ✅ 深色主题对比/边框/按钮正常 |
| `06-import-dialog-disabled.png` | 管理员关闭功能 | ✅ 警告「管理员已关闭链接导入（ECHOIC_URL_IMPORT_ENABLED=false）」、无导入按钮 |
| `07-detail-downloading.png` | 详情 downloading 阶段 | ✅ 「正在下载媒体」0%、步骤条激活「下载媒体」、toast、取消处理 |
| `08-detail-source-link.png` | 详情「来源」tooltip | ✅ 来源：127.0.0.1（导入溯源链接） |
| `09-detail-ready-imported.png` | 导入完成 ready | ✅ 已完成、观点树/时间线/播放条正常 |
| `10-mobile-library-import-entry.png` | 移动端资料库入口（390×844） | ✅ **D1 修复后复测**：开始录音/从链接导入一行、上传录音整行（3 按钮 2 行，rowScroll=362/362，lastRight=376≤390） |
| `11-mobile-import-dialog.png` | 移动端导入弹窗预览 | ✅ 弹窗自适应、预览/标题/按钮完整可见 |

- 机器巡检：**0 pageerror、0 横向溢出（document）、0 未预期 API 失败**；控制台 5 条为预期噪声
  （登录前 401 探测、静态资源 404）；`/media` 的 2 条 `ERR_ABORTED` 为页面跳转/重载时播放器取消请求（预期）；
- 深色/浅色主题断言：library-light `data-theme=light`（背景 lum 0.96）、dialog dark `data-theme=dark`（lum 0.07）；
- **播放器修复专项验证（D2）**：慢速直链导入 recording 12 —— downloading 阶段断言无「暂无可用媒体文件」、
  `<audio class="echoic-audio-element">` 未挂载；ready 后断言 audio `readyState=4`、`duration=40s`、
  `error=null`，点击播放按钮后 `paused=false`（可正常播放，无需刷新）；
- 报告：`e2e/screenshot-report-v11.json`（`behaviorChecks` 8 项）。

### 3.7 数据库升级（v1.0.4 → v1.1）

```
临时库（模拟 v1.0.4）：recordings 无 source_url/source_meta
run_migrations() #1 → applied ['recordings.source_url', 'recordings.source_meta']
run_migrations() #2 → []
新库（Base.metadata.create_all）→ 两列已存在，migrations no-op
```

- 说明：`source_url` / `source_meta` 为新增可空列，SQLite/PG 均无需回填；旧库启动时自动 ALTER 升级（幂等）。

### 3.8 Docker / yt-dlp 构建

Dockerfile 在 runtime 阶段 pip 安装后新增：

```dockerfile
# v1.1 链接导入：yt-dlp 随 requirements.txt 安装……构建期断言可执行文件存在，避免发布后才缺 yt-dlp
RUN yt-dlp --version
```

- 静态校验通过：断言位于 `FROM python:` 之后、`pip install -r requirements.txt` 之后、COPY 业务代码之前（第 84 行）；
- 无新增 apt 包（yt-dlp 纯 Python；站点下载复用镜像内 ffmpeg）；对 amd64/arm64 多架构无影响；
- venv 实测安装体积：`yt_dlp` 25M + `yt-dlp-2026.12.6.dist-info` 352K ≈ **+25.3 MiB 解压**（镜像层精确增量以 tag 后 CI 构建为准）；
- **本机限制**：当前 WSL 会话无 Docker CLI（Windows Docker Desktop 未运行/WSL integration 不可用），未能本地 build；
  该断言已由 tag 后 Docker Publish 在 **amd64 与 arm64 两架构**真实构建中验证通过（§8.2），
  镜像内置 yt-dlp 2026.12.6，实际镜像体积增量 registry 实测为 amd64 +6.82 MiB / arm64 +5.95 MiB 压缩（§8.3）。

### 3.9 文档与配置

- `docs/DEPLOYMENT.md`：
  - 新增 **§19 链接导入（URL import，v1.1）**：配置项表（8 变量）、yt-dlp/ffmpeg 部署、cookies.txt、
    代理、API/错误码、限制/资源、安全合规（SSRF/版权/ToS）、离线验收；
  - **§15 故障排查**新增 7 行（yt-dlp 缺失/403+cookies/不支持站点/超时/超大/直链返回网页/私网拒绝）；
  - **§16 安全清单**新增 3 条（SSRF 默认关闭、cookies 凭据保护、版权/ToS）；
  - **§17 构建说明**补充 v1.1 镜像内置 yt-dlp + 构建断言 + 体积估算；
  - **§18 验证部署**新增 v1.1 自检命令，并顺延「完整自动化验收」编号。
- `.env.example`：新增 `ECHOIC_URL_IMPORT_ENABLED / TIMEOUT_SEC / PREVIEW_TIMEOUT_SEC / MAX_MB /
  ALLOW_PRIVATE / COOKIES_FILE / PROXY` 与 `ECHOIC_YTDLP_PATH`，含中文注释与安全提示；变量格式/去重校验通过。

---

## 4. e2e / verify.sh 维护说明

- **新增**：`e2e/smoke_v11.py`、`e2e/screenshots_v11.mjs`、`e2e/screenshot-report-v11.json`、
  verify.sh 的 v1.1 步骤与 URL import 环境变量；既有 smoke（v0.1–v1.0）零改动且全绿。
- 截图脚本在调试期间遇到并修复的是 **QA 脚本自身问题**（非应用缺陷）：
  1) 非法 URL 的自动预览只清空预览、需显式点「解析链接」才显示错误 → 脚本改为点按钮后断言；
  2) SPA `navigate()` 不触发 load 事件 → 用 `waitForFunction(pathname)` 代替 `waitForURL`；
  3) preview loading→success 的 re-render 可能替换 footer 按钮节点导致真实鼠标点击 onMouseDown 目标被卸载
     → 脚本先等预览结束再点，并带 `waitForResponse` 兜底（真实用户同样会等预览完成才点，属测试时序问题）。
- `scripts/verify.sh` 仅在 `e2e/smoke_v11.py` 本地全绿后才加入（Lead 要求），最终 14/0/0。
- 发布前修复（D1/D2）后重新执行：前端 `typecheck+build`、`./scripts/verify.sh`（14/0/0）、
  Playwright 全量 11 张截图（含 downloading/ready 播放器与移动端换行专项断言）均通过。

---

## 5. 缺陷与风险

### 5.1 缺陷

| ID | 级别 | 现象 | 证据 | 状态 |
|---|---|---|---|---|
| D1 | **Minor（移动端 UI）** | 390×844 资料库 hero 新增第 3 个按钮后，`.library-hero__actions`（`width:100%`、子按钮 `flex:1`、`nowrap`）内容宽 396 > 行宽 362，「上传录音」按钮右侧超出视口被裁切（右边缘 410 > 390）；`document.scrollWidth` 未触发溢出检测（父容器裁剪），故仅人工看图发现 | 修复前 `10-mobile-library-import-entry.png`；Playwright：row w=362/scrollW=396，按钮 right=410 | ✅ **已修复并复测**：Lead 改 `app.css`（≤767px 换行：两个次按钮各 50% 一行，primary 100% 第二行）；复测 3 按钮 2 行、rowScroll 362/362、lastRight=376≤390、无横向溢出；截图已重拍 |
| D2 | **Major（功能，集成测试发现）** | URL 导入录音在 `downloading` 阶段打开详情页时提前挂载隐藏 `<audio>`，媒体尚不存在 → 永久 404，处理完成后底部播放条仍显示「暂无可用媒体文件」，必须刷新才能播放 | Lead 集成测试复现（慢速本地下载）；本报告 §3.6 的 downloading/ready 断言可回归覆盖 | ✅ **已修复并复测**：`useAudioPlayer` 新增 `mediaReady`，`RecordingDetailPage` 传 `mediaReady={status==='ready'}`，ready 前不挂载 audio；复测 downloading 无错误/无 audio，ready 后 `readyState=4 / duration=40s / 可播放`；截图 07/09 已按新 dist 重拍 |

> D1 为 v1.1 新增入口引入的移动端回归（v1.0 时该行只有 2 个按钮）；D2 为 v1.1 URL import 新增的
> downloading 早期状态缺陷。二者均已在 v1.1.0 发布前修复，属“QA/集成阶段发现并修复”，不构成发布阻塞。

### 5.2 风险与说明（非缺陷）

- **Docker 本地不可用**：无法本地构建；已由 tag 后 Docker Publish 在真实 amd64/arm64 构建中验证断言通过（§8.2）；
- **镜像体积增量**：本地 venv 估算解压 ~+25.3 MiB；registry 实测压缩后 amd64 +6.82 MiB / arm64 +5.95 MiB（§8.3）；
- **本机 QA 服务使用 yt-dlp 2026.12.06**（venv/PATH）；镜像内由 requirements 安装同一版本 2026.12.6；
- **YouTube** 未验证（环境网络/机器人校验），仅 Bilibili 有真实端到端证据；站点能力由 yt-dlp 自身覆盖，不承诺所有平台；
- **站点链接受目标平台风控/改版影响**：生产建议按 DEPLOYMENT §19 配置 cookies/代理并及时升级 yt-dlp；
- 真实网络导入会消耗带宽/磁盘（212s 音频 5.4MB；视频更大），生产需按 §19.6 设置上限与监控。

---

## 6. 已知限制（沿用既有）

- 公开分享页仅浅色主题（v1.0 既有，未在本版改变）；
- 无 Embedding Key 时语义搜索为 mock/降级（演示模式提示）；
- 链接导入的站点解析能力取决于 yt-dlp 版本与目标站点策略，本版不内置站点白名单；
- 直链仅支持 http(s)，默认拒绝内网/本机地址（SSRF 防护，需显式 `ALLOW_PRIVATE=true`）；
- cookies.txt 为明文凭据文件，需运营方按最小权限保管。

---

## 7. 产物与复现命令

**本次新增/修改（QA + 发布支持，未改应用代码）：**

- `e2e/smoke_v11.py`（离线 URL import smoke，24 项）
- `e2e/screenshots_v11.mjs` + `e2e/screenshot-report-v11.json`
- `e2e/last-run-v11.log`（verify 环境最终 smoke 日志）
- `docs/screenshots/v1.1.0/*.png`（11 张）
- `scripts/verify.sh`（v1.1 步骤 + URL import 环境变量）
- `Dockerfile`（`RUN yt-dlp --version` 构建断言）
- `.env.example`、`docs/DEPLOYMENT.md`（§19 等）

**复现：**

```bash
# 1) 后端全量测试
cd backend && .venv/bin/python -m pytest -q

# 2) 前端
cd frontend && npm run typecheck && npm run build

# 3) 一键验收（含 v1.1 离线 smoke）
cd .. && ./scripts/verify.sh

# 4) 仅 v1.1 smoke（需服务已按 verify.sh 的 URL import 环境变量启动）
backend/.venv/bin/python e2e/smoke_v11.py --base-url http://127.0.0.1:8111

# 5) UI 截图（需 :8113 启用导入 / :8114 禁用导入 / :18082 fixture）
cd e2e && HOME=$PWD/../.npm-home PLAYWRIGHT_BROWSERS_PATH=$PWD/../.cache/ms-playwright \
  ECHOIC_E2E_BASE_URL=http://127.0.0.1:8113 \
  ECHOIC_E2E_DISABLED_BASE_URL=http://127.0.0.1:8114 \
  ECHOIC_E2E_FIXTURE_BASE=http://127.0.0.1:18082 \
  node screenshots_v11.mjs
```

---

## 8. 发布验收（v1.1.0）

> 发布信息：commit **`bcb55834bf17b8ba2803c21ef36ce6c4f0216f6e`**（"feat(v1.1.0): import recordings from a URL…"），
> annotated tag **`v1.1.0`**（tag object `babedecc7cac66ba34afcf8f5c2bc0cdfc3794b2`）已推送到 `main`。
> 本段验证时间 2026-12-11 12:40–12:55（Asia/Shanghai），全部使用公开 HTTP API/匿名 registry 拉取，无需本地 Docker。

### 8.1 CI（run [48715057081](https://github.com/wpcwzy/echoic/actions/runs/48715057081)）— ✅ success

- 触发：push `main`（`bcb5583`）；总时长 **4m44s**（04:40:59Z → 04:45:43Z）；4 个 job：
  | job | 结果 | 耗时 | 证据 |
  |---|---|---|---|
  | Backend tests (pytest) | ✅ success | **4m41s** | `543 passed, 4 skipped in 239.94s`（4 skip 为无 DSN 的 pgvector staging，符合设计） |
  | Frontend build (tsc + vite) | ✅ success | **28s** | `tsc --noEmit` 0 错误；`✓ built in 5.87s` |
  | **pgvector staging (real PostgreSQL 16)** | ✅ success | **61s** | PostgreSQL **16.16** ready；`pgvector available: 1.0.0 (installed=not-created-yet)`；测试 **`4 passed in 1.48s`** |
  | Docker image build (amd64, no push) | ⏭️ skipped | — | PR-only 条件，push 事件预期跳过 |

### 8.2 Docker Publish（tag + main）— ✅ success（含 yt-dlp 构建断言）

| 触发 | run | 结果 | job 耗时 | 关键 step |
|---|---|---|---|---|
| tag `v1.1.0` | [48715067080](https://github.com/wpcwzy/echoic/actions/runs/48715067080) | ✅ success | **12m02s**（04:41:07Z→04:53:09Z） | Build and push (amd64+arm64) ✅、Verify pullable tag list ✅、make package public ✅ |
| push `main` | [48715057083](https://github.com/wpcwzy/echoic/actions/runs/48715057083) | ✅ success | **11m50s**（04:41:02Z→04:52:52Z） | 同上（latest/sha 标签） |

- **yt-dlp 构建断言在真实多架构构建中通过**（两 run 日志均可见）：
  ```
  #34 [linux/amd64 runtime  7/12] RUN yt-dlp --version
  #46 [linux/arm64 runtime  7/12] RUN yt-dlp --version
  ```
  pip 解析并安装 **yt-dlp 2026.12.6**（`requirements.txt` 行 19），构建日志同时显示 `Successfully installed … yt-dlp-2026.12.6`；
- 镜像 config history 亦包含该层：`RUN |1 PIP_INDEX_URL=https://pypi.org/simple /bin/sh -c yt-dlp --version # buildkit`；
- tag run 的 metadata 实际推送 6 个标签（1.1.0/1.1/1/v1.1.0/sha-bcb5583/latest），main run 推送 latest/sha；
  两 run 均成功，最终 registry 以最后完成的 tag run 为准（§8.3）。

### 8.3 GHCR 匿名多架构 / 标签 / 元数据 — ✅ PASS

匿名 registry API（无任何凭据，`ghcr.io/token` 匿名 token + manifest/config 拉取；本机无 Docker CLI 时等价于 `docker pull` 的 registry 校验）：

| tag | OCI index digest | platforms |
|---|---|---|
| `v1.1.0` / `1.1.0` / `1.1` / `1` / `latest` / `sha-bcb5583` | **`sha256:3322c3be89f31d6bce43ffc2972d2808ca49dc21668e35b17709d6de1c48d4c2`**（6 个 tag 同一个 index） | `linux/amd64`、`linux/arm64`、2× `unknown/unknown` attestation |

- 子 manifest（platform manifests）：
  - amd64: `sha256:d960faa2b2d3f3c092d300fc36f77cd51a70f5edd4e532ce9dcda8899cdc9afb`，
    config `sha256:93eb89d12a670d3220900a569107f3fc3a79e91cf18fa636903a9687ac2d17eb`；
  - arm64: `sha256:2e62102f83a7917339dbb4030aa367ac1546a534d687bde454263c802181bac6`，
    config `sha256:76e5f48dc8a87396a8c91680eb1a4d4a7edecc0f1d73d642953eaa7e5aa5c4c9`；
  - 2 个 attestation manifest（`vnd.docker.reference.type=attestation-manifest`，各 838 B）。
- 镜像 labels（amd64/arm64 一致）：`org.opencontainers.image.version=v1.1.0`、
  `revision=bcb55834bf17b8ba2803c21ef36ce6c4f0216f6e`、`source=https://github.com/wpcwzy/echoic`、
  `title=Echoic`、`licenses=MIT`、`created=2026-12-11T04:41:23.692Z`；
- **匿名可拉取**：所有 tag 在无认证情况下可解析 index/manifest/config blob；无需登录 GHCR。
- 说明：v1.1.0 的 `latest`/`sha-bcb5583` 与语义化 tag **指向同一个 OCI index**（tag run 的 metadata 同时推送了这 6 个
  标签，最终覆盖了 main run 的 latest/sha），与 v1.0 时“两组不同 digest”不同；对用户更简单一致，均等价于 v1.1.0 镜像。

### 8.4 镜像体积增量（registry 实测，对比 v1.0.4）

| 架构 | v1.0.4（压缩层合计） | v1.1.0（压缩层合计） | 增量 | 层数 |
|---|---|---|---|---|
| linux/amd64 | 300,303,838 B（286.39 MiB） | 307,453,005 B（293.21 MiB） | **+7,149,167 B（+6.82 MiB）** | 14 → 15 |
| linux/arm64 | 295,542,121 B（281.85 MiB） | 301,780,655 B（287.80 MiB） | **+6,238,534 B（+5.95 MiB）** | 14 → 15 |

- 增量符合预期（yt-dlp wheel ~3.2 MB + 依赖与层开销）；镜像体积可由 registry manifest 直接测得，非估算。

### 8.5 发布验收结论

- ✅ CI（backend / frontend / **pgvector-staging**）全绿；
- ✅ Docker Publish（tag `v1.1.0` + push `main`）全绿，**amd64/arm64 双架构 `RUN yt-dlp --version` 构建断言通过**；
- ✅ GHCR 6 个 tag 均为 amd64+arm64+attestations 的同一 OCI index，version/revision/source 元数据正确、匿名可拉取；
- ✅ 镜像体积增量 +6.82 MiB（amd64）/ +5.95 MiB（arm64，压缩层），符合预期；
- **v1.1.0 发布验收：PASS。**

---

## 附：验证命令（可复现）

```bash
# CI / Docker Publish 运行
gh run list --commit bcb5583 --json databaseId,workflowName,status,conclusion
gh run view 48715057081 --json jobs
gh run view 48715067080 --log | grep -E "RUN yt-dlp --version|passed"

# GHCR 匿名校验（无需 docker login）
TOKEN=$(curl -sS "https://ghcr.io/token?scope=repository:wpcwzy/echoic:pull&service=ghcr.io" \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
for tag in v1.1.0 1.1.0 1.1 1 latest sha-bcb5583; do
  curl -sS -o /dev/null -w "$tag -> %{http_code}\n" \
    -H "Authorization: Bearer $TOKEN" \
    -H 'Accept: application/vnd.oci.image.index.v1+json' \
    "https://ghcr.io/v2/wpcwzy/echoic/manifests/$tag"
done
# 期望全部 200；digest 一致性可用 docker manifest inspect ghcr.io/wpcwzy/echoic:v1.1.0 检查
```

