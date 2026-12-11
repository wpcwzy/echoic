#!/usr/bin/env python3
"""Echoic v1.1 端到端冒烟：链接导入（URL import）。

在独立数据目录 + mock AI 管线的生产式服务上运行（task-32）：
    ECHOIC_DATA_DIR=$PWD/.cache/e2e-v11-data \\
    ECHOIC_URL_IMPORT_ALLOW_PRIVATE=true \\
    ECHOIC_YTDLP_PATH=/nonexistent/yt-dlp  # 离线确定性：站点链接走 503 分支 \\
    backend/.venv/bin/uvicorn app.main:app --port 8111

测试**不访问外部网络**：脚本自带一个绑定 127.0.0.1 的本地 HTTP fixture 服务，
用 ffmpeg 生成 wav/mp4 + 一个「扩展名 .mp3 但返回 text/html」的伪装文件。

覆盖：
  0) health / features：url_import.enabled、max_mb、ytdlp_available
  1) 鉴权：管理员登录；未登录访问导入接口 → 401
  2) 预览：直链 wav/mp4 → direct=true、标题/audio_only_supported 正确；站点链接在 yt-dlp 不可用时 503
  3) 直链音频导入 → 201（queued/downloading、source=url、source_url）→ ready →
     标题/描述/时长/转录/纪要/媒体 Range 206 全部校验
  4) 直链视频导入 → ready（media_type=video、时长、媒体 Range、分镜接口可用）
  5) 负例：非 http(s) 协议 → 400；空链接 → 422；`.mp3` 返回 HTML → 任务 failed 且中文错误含「网页」；
     站点链接 + yt-dlp 不可用 → 503 YTDLP_UNAVAILABLE
  6) 审计：recording.import_url 记录存在且 target_id 正确
  7) 输出 PASS/FAIL 矩阵与上下文 JSON（供截图脚本复用）

退出码：0 = 全部通过（允许 SKIP）；1 = 存在 FAIL。日志默认 e2e/last-run-v11.log。
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import httpx

E2E_DIR = Path(__file__).resolve().parent
REPO_ROOT = E2E_DIR.parent
sys.path.insert(0, str(E2E_DIR))

from smoke import Smoke, expect  # noqa: E402

BILIBILI_SAMPLE = "https://www.bilibili.com/video/BV1xx411c7mD"


# ------------------------------------------------------------------ fixtures
class _FixtureHandler(http.server.SimpleHTTPRequestHandler):
    """Serve generated media; ``fake.mp3`` deliberately pretends to be text/html."""

    def __init__(self, *args, directory: str, **kwargs):
        super().__init__(*args, directory=directory, **kwargs)

    def guess_type(self, path):  # noqa: N802 - stdlib hook
        if str(path).endswith("fake.mp3"):
            return "text/html; charset=utf-8"
        return super().guess_type(path)

    def log_message(self, fmt, *args):  # noqa: A003 - stdlib signature; keep output quiet
        pass


class SmokeV11(Smoke):
    def __init__(self, base_url: str, username: str, password: str, process_timeout: float,
                 context_out: Path):
        super().__init__(base_url, username, password, process_timeout)
        self.context_out = context_out
        self.fixture_dir = self.tmp / "fixtures"
        self.fixture_dir.mkdir(parents=True, exist_ok=True)
        self._httpd: http.server.ThreadingHTTPServer | None = None
        self._http_thread: threading.Thread | None = None
        self._clients: list[httpx.Client] = []

    # ---------------------------------------------------------------- fixtures
    def _ffmpeg(self, args: list[str]) -> None:
        expect(self.ffmpeg, "未找到 ffmpeg，无法生成链接导入测试素材")
        subprocess.run(
            [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args],
            check=True,
            capture_output=True,
        )

    def _make_fixtures(self) -> None:
        wav = self.fixture_dir / "sample-8s.wav"
        if not wav.exists():
            self._ffmpeg([
                "-f", "lavfi", "-i", "sine=frequency=440:duration=8",
                "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav),
            ])
        mp4 = self.fixture_dir / "sample-6s.mp4"
        if not mp4.exists():
            self._ffmpeg([
                "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25:duration=6",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(mp4),
            ])
        fake = self.fixture_dir / "fake.mp3"
        if not fake.exists():
            fake.write_bytes(b"<!doctype html><html><body>not a media file</body></html>\n")

    def _start_fixture_server(self) -> int:
        handler = lambda *a, **kw: _FixtureHandler(  # noqa: E731 - tiny adapter
            *a, directory=str(self.fixture_dir), **kw
        )
        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = int(self._httpd.server_address[1])
        self._http_thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._http_thread.start()
        return port

    def _stop_fixture_server(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:  # noqa: BLE001 - best effort
                pass
            self._httpd = None
        if self._http_thread is not None:
            self._http_thread.join(timeout=3)
            self._http_thread = None

    # ------------------------------------------------------------------ helpers
    def _new_client(self, *, auth: bool = False) -> httpx.Client:
        client = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(180.0, connect=10.0),
            follow_redirects=True,
            trust_env=False,
            headers={"User-Agent": "echoic-e2e-v11/1.0"},
        )
        if auth:
            data = self._json(client.post("/api/auth/login",
                                          json={"username": self.username, "password": self.password}))
            expect((data.get("user") or {}).get("username") == self.username,
                   f"登录失败：{data}")
        self._clients.append(client)
        return client

    def _import_url(self, client: httpx.Client, url: str, title: str = "",
                    **extra) -> dict:
        payload = {"url": url}
        if title:
            payload["title"] = title
        payload.update(extra)
        return self._json(client.post("/api/recordings/import", json=payload), expected=201)

    def _preview(self, client: httpx.Client, url: str) -> dict:
        return self._json(client.post("/api/recordings/import/preview", json={"url": url}))

    def _audit_entries(self, client: httpx.Client, **params) -> list[dict]:
        data = self._json(client.get("/api/system/audit-logs", params=params))
        return data.get("items") or []

    # ================================================================== 0/env
    def section_env(self) -> None:
        self.section("0. health / features（url_import）")
        if not self.check("v11.health", self.t_health):
            raise RuntimeError("服务不可用")
        self.check("v11.auth.login-admin", self.t_login)  # 复用 Smoke.t_login：在 self.client 上种 Cookie
        self.check("v11.features", self.t_features)

    def t_health(self):
        data = self._wait_health(timeout=60)
        expect(data.get("status") == "ok", f"health 应为 ok：{data}")
        version = str(data.get("version") or "")
        expect(version, f"health 缺少 version：{data}")
        self.ctx["version"] = version
        return f"version={version} db={data.get('db')} media={data.get('media')} ffmpeg={data.get('ffmpeg')}"

    def t_features(self):
        features = self._json(self.client.get("/api/system/features"))
        block = features.get("url_import") or {}
        expect(block.get("enabled") is True, f"url_import.enabled 应为 true：{features.get('url_import')}")
        expect(int(block.get("max_mb") or 0) >= 1, f"url_import.max_mb 异常：{block}")
        expect(isinstance(block.get("ytdlp_available"), bool),
               f"url_import.ytdlp_available 字段缺失：{block}")
        self.ctx["features"] = features
        return (f"enabled={block.get('enabled')} ytdlp_available={block.get('ytdlp_available')} "
                f"max_mb={block.get('max_mb')}")

    # ================================================================== 1/auth
    def section_auth(self) -> None:
        self.section("1. 鉴权（导入接口需登录）")
        self.check("v11.auth.unauthorized-import", self.t_unauth_import)
        self.check("v11.auth.unauthorized-preview", self.t_unauth_preview)

    def t_unauth_import(self):
        with httpx.Client(base_url=self.base_url, timeout=30.0, trust_env=False) as anon:
            resp = anon.post("/api/recordings/import", json={"url": "http://127.0.0.1:1/a.wav"})
        expect(resp.status_code == 401, f"未登录导入期望 401，实际 {resp.status_code}")
        return "未登录 POST /api/recordings/import → 401"

    def t_unauth_preview(self):
        with httpx.Client(base_url=self.base_url, timeout=30.0, trust_env=False) as anon:
            resp = anon.post("/api/recordings/import/preview", json={"url": "http://127.0.0.1:1/a.wav"})
        expect(resp.status_code == 401, f"未登录预览期望 401，实际 {resp.status_code}")
        return "未登录 POST /api/recordings/import/preview → 401"

    # ================================================================== 2/preview
    def section_preview(self) -> None:
        self.section("2. 预览（直链 / 站点链接）")
        self.check("v11.preview.direct-wav", self.t_preview_wav)
        self.check("v11.preview.direct-mp4", self.t_preview_mp4)
        if self.ctx["features"]["url_import"].get("ytdlp_available"):
            self.skip(
                "v11.preview.site-ytdlp-unavailable",
                "yt-dlp 可用（真实网络环境）；为避免外部请求，站点链路由 ECHOIC_YTDLP_PATH 不可用的离线环境覆盖",
            )
            self.ctx["site_checks"] = False
        else:
            self.check("v11.preview.site-ytdlp-unavailable", self.t_preview_site)

    def t_preview_wav(self):
        data = self._preview(self.client, self.ctx["url_wav"])
        expect(data.get("direct") is True, f"wav 预览 direct 应为 true：{data}")
        expect(data.get("provider") == "direct", f"wav 预览 provider 异常：{data}")
        expect("sample-8s" in str(data.get("title")), f"wav 预览标题异常：{data.get('title')}")
        expect(data.get("audio_only_supported") is True,
               f"wav 预览 audio_only_supported 应为 true：{data}")
        return f"direct=true title={data.get('title')} audio_only_supported={data.get('audio_only_supported')}"

    def t_preview_mp4(self):
        data = self._preview(self.client, self.ctx["url_mp4"])
        expect(data.get("direct") is True, f"mp4 预览 direct 应为 true：{data}")
        expect(data.get("audio_only_supported") is False,
               f"视频预览 audio_only_supported 应为 false：{data}")
        self.ctx["preview_mp4"] = data
        return f"direct=true title={data.get('title')} audio_only_supported=false"

    def t_preview_site(self):
        resp = self.client.post("/api/recordings/import/preview", json={"url": BILIBILI_SAMPLE})
        expect(resp.status_code == 503,
               f"yt-dlp 不可用时站点预览期望 503，实际 {resp.status_code}：{resp.text[:300]}")
        body = self._json(resp, expected=503)
        expect(body.get("code") == "YTDLP_UNAVAILABLE",
               f"站点预览错误码异常：{body}")
        self.ctx["site_checks"] = True
        return "yt-dlp 不可用 → 站点预览 503 YTDLP_UNAVAILABLE"

    # ================================================================== 3/audio
    def section_import_audio(self) -> None:
        self.section("3. 直链音频导入（queued → downloading → ready）")
        created = self.check("v11.import.audio-create", self.t_import_audio)
        if created:
            self.check("v11.import.audio-ready", self.t_audio_ready)
            self.check("v11.import.audio-transcript", self.t_audio_transcript)
            self.check("v11.import.audio-insights", self.t_audio_insights)
            self.check("v11.import.audio-media-range", self.t_audio_media_range)
        else:
            for name in ("v11.import.audio-ready", "v11.import.audio-transcript",
                         "v11.import.audio-insights", "v11.import.audio-media-range"):
                self.skip(name, "音频导入创建失败")

    def t_import_audio(self):
        data = self._import_url(self.client, self.ctx["url_wav"], "E2E v1.1 直链音频")
        expect(data.get("id"), f"导入响应缺少 id：{data}")
        expect(data.get("source") == "url", f"source 应为 url：{data.get('source')}")
        expect(data.get("source_url") == self.ctx["url_wav"],
               f"source_url 应保留原链接：{data.get('source_url')}")
        record = self._json(self.client.get(f"/api/recordings/{data['id']}"))
        expect(record.get("status") in ("queued", "processing", "ready"),
               f"导入后状态异常：{record.get('status')}")
        expect(record.get("stage") in ("downloading", "preparing", "done", "transcribing", "analyzing"),
               f"导入后 stage 异常：{record.get('stage')}")
        self.ctx["audio_id"] = int(data["id"])
        return (f"recording_id={data['id']} status={record.get('status')} stage={record.get('stage')} "
                f"source=url source_url 保留")

    def t_audio_ready(self):
        rid = self.ctx["audio_id"]
        detail, stages = self._poll_recording(rid, self.process_timeout)
        expect(detail.get("status") == "ready",
               f"直链音频导入未 ready：{detail.get('status')} error={detail.get('error_message')}")
        duration = int(detail.get("duration_ms") or 0)
        expect(abs(duration - 8000) < 3000, f"导入音频时长异常：{duration}ms（期望≈8000）")
        expect((detail.get("description") or "").strip(), "导入音频描述为空（mock 管线应自动生成）")
        expect(detail.get("source") == "url" and detail.get("source_url") == self.ctx["url_wav"],
               f"导入后 source/source_url 丢失：{detail.get('source')} / {detail.get('source_url')}")
        expect(detail.get("media_type") == "audio", f"media_type 应为 audio：{detail.get('media_type')}")
        self.ctx["audio_detail"] = detail
        return (f"ready duration={duration}ms stages={stages} description="
                f"{str(detail.get('description'))[:40]}…")

    def t_audio_transcript(self):
        data = self._json(self.client.get(f"/api/recordings/{self.ctx['audio_id']}/transcript"))
        segments = data.get("segments") or []
        expect(segments, f"导入音频转录为空：{str(data)[:300]}")
        self.ctx["audio_segments"] = len(segments)
        return f"transcript segments={len(segments)}"

    def t_audio_insights(self):
        data = self._json(self.client.get(f"/api/recordings/{self.ctx['audio_id']}/insights"))
        expect(isinstance(data, dict) and data, f"导入音频分析为空：{str(data)[:300]}")
        expect(data.get("summary") or data.get("chapters") or data.get("action_items"),
               f"导入音频分析结构异常：{str(data)[:300]}")
        return f"insights keys={sorted(data)[:8]}"

    def t_audio_media_range(self):
        rid = self.ctx["audio_id"]
        resp = self.client.get(f"/api/recordings/{rid}/media", headers={"Range": "bytes=0-1023"})
        expect(resp.status_code == 206, f"导入音频 Range 期望 206，实际 {resp.status_code}")
        content_range = resp.headers.get("content-range", "")
        expect(content_range.startswith("bytes 0-1023/"), f"Content-Range 异常：{content_range!r}")
        expect(len(resp.content) == 1024, f"Range 返回 {len(resp.content)} 字节 != 1024")
        self.ctx["audio_range_type"] = resp.headers.get("content-type", "")
        return f"media Range 206 {content_range} type={resp.headers.get('content-type')}"

    # ================================================================== 4/video
    def section_import_video(self) -> None:
        self.section("4. 直链视频导入（media_type=video / 分镜接口）")
        created = self.check("v11.import.video-create", self.t_import_video)
        if created:
            self.check("v11.import.video-ready", self.t_video_ready)
            self.check("v11.import.video-scenes", self.t_video_scenes)
            self.check("v11.import.video-media-range", self.t_video_media_range)
        else:
            for name in ("v11.import.video-ready", "v11.import.video-scenes",
                         "v11.import.video-media-range"):
                self.skip(name, "视频导入创建失败")

    def t_import_video(self):
        data = self._import_url(self.client, self.ctx["url_mp4"], "E2E v1.1 直链视频")
        expect(data.get("id"), f"视频导入响应缺少 id：{data}")
        self.ctx["video_id"] = int(data["id"])
        return f"recording_id={data['id']} source_url 保留"

    def t_video_ready(self):
        rid = self.ctx["video_id"]
        detail, stages = self._poll_recording(rid, self.process_timeout)
        expect(detail.get("status") == "ready",
               f"直链视频导入未 ready：{detail.get('status')} error={detail.get('error_message')}")
        expect(detail.get("media_type") == "video", f"media_type 应为 video：{detail.get('media_type')}")
        duration = int(detail.get("duration_ms") or 0)
        expect(abs(duration - 6000) < 3000, f"导入视频时长异常：{duration}ms（期望≈6000）")
        expect((detail.get("description") or "").strip(), "导入视频描述为空")
        self.ctx["video_detail"] = detail
        return f"ready media_type=video duration={duration}ms stages={stages}"

    def t_video_scenes(self):
        data = self._json(self.client.get(f"/api/recordings/{self.ctx['video_id']}/scenes"))
        items = data.get("items")
        expect(isinstance(items, list), f"分镜接口返回异常：{str(data)[:200]}")
        self.ctx["video_scene_count"] = len(items)
        return f"scenes items={len(items)}（单场景素材允许为空）"

    def t_video_media_range(self):
        rid = self.ctx["video_id"]
        resp = self.client.get(f"/api/recordings/{rid}/media", headers={"Range": "bytes=0-1023"})
        expect(resp.status_code == 206, f"导入视频 Range 期望 206，实际 {resp.status_code}")
        content_range = resp.headers.get("content-range", "")
        expect(content_range.startswith("bytes 0-1023/"), f"Content-Range 异常：{content_range!r}")
        return f"media Range 206 {content_range} type={resp.headers.get('content-type')}"

    # ================================================================== 5/negative
    def section_negatives(self) -> None:
        self.section("5. 负例（协议/空值/HTML 伪装/站点不可用）")
        self.check("v11.negative.bad-scheme-ftp", self.t_negative_ftp)
        self.check("v11.negative.bad-scheme-file", self.t_negative_file)
        self.check("v11.negative.empty-url", self.t_negative_empty)
        self.check("v11.negative.html-masquerade", self.t_negative_html)
        if self.ctx["features"]["url_import"].get("ytdlp_available"):
            self.skip(
                "v11.negative.site-import-unavailable",
                "yt-dlp 可用（真实网络环境）；站点导入 503 分支由 ECHOIC_YTDLP_PATH 不可用的离线环境覆盖",
            )
        else:
            self.check("v11.negative.site-import-unavailable", self.t_site_import)

    def _expect_400(self, url: str, expected_code: str = "VALIDATION_ERROR") -> dict:
        resp = self.client.post("/api/recordings/import", json={"url": url})
        expect(resp.status_code == 400, f"{url} 期望 400，实际 {resp.status_code}：{resp.text[:300]}")
        body = self._json(resp, expected=400)
        expect(body.get("code") == expected_code, f"{url} 错误码异常：{body}")
        return body

    def t_negative_ftp(self):
        body = self._expect_400("ftp://example.com/a.mp3")
        expect("http" in str(body.get("detail")).lower(), f"提示文案异常：{body}")
        return f"ftp:// → 400 {body.get('code')}：{body.get('detail')}"

    def t_negative_file(self):
        body = self._expect_400("file:///etc/passwd")
        return f"file:// → 400 {body.get('code')}"

    def t_negative_empty(self):
        resp = self.client.post("/api/recordings/import", json={"url": ""})
        expect(resp.status_code == 422, f"空链接期望 422，实际 {resp.status_code}")
        return "空链接 → 422 参数校验"

    def t_negative_html(self):
        data = self._import_url(self.client, self.ctx["url_fake_mp3"], "E2E v1.1 HTML 伪装")
        rid = int(data["id"])
        detail, stages = self._poll_recording(rid, self.process_timeout)
        expect(detail.get("status") == "failed",
               f"HTML 伪装文件应处理失败，实际 status={detail.get('status')}")
        message = str(detail.get("error_message") or "")
        expect("网页" in message or "HTML" in message or "音视频" in message,
               f"HTML 伪装错误提示不友好：{message!r}")
        self.ctx["html_failed_id"] = rid
        return f"status=failed stages={stages} error={message[:60]}…"

    def t_site_import(self):
        resp = self.client.post("/api/recordings/import", json={"url": BILIBILI_SAMPLE})
        expect(resp.status_code == 503, f"站点导入期望 503，实际 {resp.status_code}：{resp.text[:300]}")
        body = self._json(resp, expected=503)
        expect(body.get("code") == "YTDLP_UNAVAILABLE", f"错误码异常：{body}")
        return "站点导入（无 yt-dlp）→ 503 YTDLP_UNAVAILABLE"

    # ================================================================== 6/audit
    def section_audit(self) -> None:
        self.section("6. 审计日志（recording.import_url）")
        self.check("v11.audit.import-url", self.t_audit_import)

    def t_audit_import(self):
        entries = self._audit_entries(self.client, action="recording.import_url", page_size=50)
        expect(entries, "缺少 recording.import_url 审计记录")
        imported_ids = {self.ctx.get("audio_id"), self.ctx.get("video_id"), self.ctx.get("html_failed_id")}
        target_ids = {int(item.get("target_id") or 0) for item in entries}
        expect(target_ids & imported_ids, f"审计 target_id 未包含导入录音：audit={sorted(target_ids)} "
                                          f"imported={sorted(i for i in imported_ids if i)}")
        detail = entries[0].get("detail") or {}
        expect("url" in detail, f"审计 detail 缺少 url：{detail}")
        expect("provider" in detail, f"审计 detail 缺少 provider：{detail}")
        return f"recording.import_url 记录 {len(entries)} 条，detail.url/provider 存在"

    # ================================================================== 7/cleanup
    def section_summary(self) -> None:
        self.section("7. 清理（回收站）")
        self.check("v11.cleanup.trash-imported", self.t_cleanup)

    def t_cleanup(self):
        purged = 0
        for rid in (self.ctx.get("audio_id"), self.ctx.get("video_id"), self.ctx.get("html_failed_id")):
            if not rid:
                continue
            resp = self.client.delete(f"/api/recordings/{rid}")
            if resp.status_code in (200, 204):
                purged += 1
        expect(purged >= 1, "未清理任何导入录音（预期至少 1 条成功）")
        return f"已将 {purged} 条导入录音移入回收站（临时数据目录）"

    # ================================================================== runner
    def _write_context(self) -> None:
        context = {
            "base_url": self.base_url,
            "version": self.ctx.get("version"),
            "features": (self.ctx.get("features") or {}).get("url_import"),
            "audio_id": self.ctx.get("audio_id"),
            "video_id": self.ctx.get("video_id"),
            "html_failed_id": self.ctx.get("html_failed_id"),
            "fixture_urls": {
                "wav": self.ctx.get("url_wav"),
                "mp4": self.ctx.get("url_mp4"),
                "fake_mp3": self.ctx.get("url_fake_mp3"),
            },
            "video_scene_count": self.ctx.get("video_scene_count"),
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        try:
            self.context_out.parent.mkdir(parents=True, exist_ok=True)
            self.context_out.write_text(json.dumps(context, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
        except OSError as exc:
            print(f"[warn] 上下文写入失败：{exc}")

    def _summary(self) -> int:
        total = len(self.results)
        passed = sum(1 for r in self.results if r["status"] == "PASS")
        skipped = sum(1 for r in self.results if r["status"] == "SKIP")
        failed = [r for r in self.results if r["status"] == "FAIL"]
        print("\n" + "=" * 78)
        print("\033[1mPASS/FAIL 矩阵\033[0m")
        print("-" * 78)
        for row in self.results:
            color = {"PASS": "\033[1;32m", "FAIL": "\033[1;31m", "SKIP": "\033[1;33m"}.get(row["status"], "")
            detail = row["detail"].splitlines()[0] if row["detail"] else ""
            print(f"{color}{row['status']:<4}\033[0m {row['name']:<42} {row['duration']:6.2f}s  {detail}")
        print("-" * 78)
        print(f"总计 {total} 项：\033[1;32m{passed} 通过\033[0m，"
              f"\033[1;31m{len(failed)} 失败\033[0m，{skipped} 跳过")
        if failed:
            print("\n失败详情：")
            for row in failed:
                print(f"\n\033[1;31m✗ {row['name']}\033[0m")
                print(row["detail"])
            print("\n\033[1;31mE2E v1.1 SMOKE: FAIL\033[0m")
            return 1
        print("\n\033[1;32mE2E v1.1 SMOKE: PASS ✔\033[0m")
        return 0

    def run_v11(self) -> int:
        print(f"Echoic v1.1 E2E Smoke（URL import）— {time.strftime('%Y-%m-%d %H:%M:%S')}")
        print(f"目标服务: {self.base_url}")
        print(f"Python: {sys.version.split()[0]} | httpx: {httpx.__version__} | "
              f"ffmpeg: {self.ffmpeg or '缺失'}")
        print("=" * 78)
        try:
            self._make_fixtures()
            port = self._start_fixture_server()
            base = f"http://127.0.0.1:{port}"
            self.ctx["url_wav"] = f"{base}/sample-8s.wav"
            self.ctx["url_mp4"] = f"{base}/sample-6s.mp4"
            self.ctx["url_fake_mp3"] = f"{base}/fake.mp3"
            print(f"本地 fixture 服务: {base}（目录 {self.fixture_dir.name}）")
            self.section_env()
            self.section_auth()
            self.section_preview()
            self.section_import_audio()
            self.section_import_video()
            self.section_negatives()
            self.section_audit()
            self.section_summary()
        except Exception as exc:  # noqa: BLE001 - 基础环节失败也要输出矩阵
            self.record("v11.fatal", "FAIL", f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=4)}")
        finally:
            self._write_context()
            self._stop_fixture_server()
        return self._summary()

    def close(self) -> None:
        self._stop_fixture_server()
        for client in self._clients:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
        super().close()


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Echoic v1.1 端到端冒烟（URL import）")
    parser.add_argument(
        "--base-url",
        default=os.environ.get("ECHOIC_E2E_BASE_URL") or os.environ.get("ECHOIC_BASE_URL") or "http://127.0.0.1:8111",
    )
    parser.add_argument("--username", default=os.environ.get("ECHOIC_E2E_ADMIN_USERNAME") or "admin")
    parser.add_argument("--password", default=os.environ.get("ECHOIC_E2E_ADMIN_PASSWORD") or "admin123")
    parser.add_argument("--process-timeout", type=float,
                        default=float(os.environ.get("ECHOIC_E2E_PROCESS_TIMEOUT") or 120))
    parser.add_argument(
        "--context-out",
        default=os.environ.get("ECHOIC_E2E_CONTEXT_OUT_V11") or str(REPO_ROOT / ".cache" / "e2e-v11-context.json"),
    )
    parser.add_argument("--log", default=os.environ.get("ECHOIC_E2E_LOG_V11") or str(E2E_DIR / "last-run-v11.log"))
    args = parser.parse_args()

    log_path = Path(args.log)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_fh = log_path.open("w", encoding="utf-8")
    from smoke import Tee

    stdout_orig, stderr_orig = sys.stdout, sys.stderr
    sys.stdout = Tee(stdout_orig, log_fh)
    sys.stderr = Tee(stderr_orig, log_fh)
    smoke = None
    try:
        smoke = SmokeV11(
            args.base_url,
            args.username,
            args.password,
            args.process_timeout,
            Path(args.context_out),
        )
        code = smoke.run_v11()
    finally:
        if smoke is not None:
            smoke.close()
        print(f"\n日志已保存：{log_path}")
        sys.stdout, sys.stderr = stdout_orig, stderr_orig
        log_fh.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
