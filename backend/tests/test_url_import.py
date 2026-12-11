"""URL import tests (v1.1): URL validation, SSRF guard, direct download, yt-dlp
command construction and API/pipeline integration.

All tests are network-free: direct downloads hit a tiny local HTTP server and the
yt-dlp paths are monkeypatched.
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import settings
from app.core import media, storage
from app.db import Base, SessionLocal, init_db
from app.models import Recording, RecordingStatus, Stage
from app.services import url_import
from app.services.pipeline import process_recording
from app.services.queue import enqueue
from tests.test_api_helpers import make_recording, write_media


# --------------------------------------------------------------------- fixtures
@pytest.fixture()
def database():
    init_db()
    with SessionLocal() as session:
        for table in reversed(Base.metadata.sorted_tables):
            session.execute(table.delete())
        session.commit()
    with SessionLocal() as session:
        yield session


@pytest.fixture()
def allow_private(monkeypatch):
    monkeypatch.setattr(settings, "url_import_allow_private", True, raising=False)


class _MediaHandler(BaseHTTPRequestHandler):
    """Serves a WAV/HTML payload for direct-download tests."""

    payload = b""
    content_type = "audio/wav"
    status = 200

    def do_HEAD(self):  # noqa: N802 - http.server API
        self.send_response(self.status)
        self.send_header("Content-Type", self.content_type)
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()

    def do_GET(self):  # noqa: N802 - http.server API
        self.send_response(self.status)
        self.send_header("Content-Type", self.content_type)
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        self.wfile.write(self.payload)

    def log_message(self, *args):  # silence the test output
        pass


@pytest.fixture()
def audio_server():
    wav = Path(__file__).parent / ".tmp-url-import.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-ar",
            "16000",
            "-ac",
            "1",
            str(wav),
        ],
        check=True,
    )
    handler = type(
        "Handler",
        (_MediaHandler,),
        {"payload": wav.read_bytes(), "content_type": "audio/wav", "status": 200},
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/meeting.wav"
    server.shutdown()
    server.server_close()
    wav.unlink(missing_ok=True)


# ----------------------------------------------------------------- URL validation
def test_normalize_url_accepts_and_normalizes():
    assert url_import.normalize_url("  example.com/a.mp3 ") == "https://example.com/a.mp3"
    assert url_import.normalize_url("https://example.com/x") == "https://example.com/x"
    assert url_import.normalize_url("//cdn.example.com/a.m4a") == "https://cdn.example.com/a.m4a"


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "ftp://example.com/a.mp3", "javascript:alert(1)", "file:///etc/passwd"],
)
def test_normalize_url_rejects_bad_schemes(raw):
    with pytest.raises(url_import.UrlImportError):
        url_import.normalize_url(raw)


def test_normalize_url_rejects_credentials_and_spaces():
    with pytest.raises(url_import.UrlImportError):
        url_import.normalize_url("https://user:pass@example.com/a.mp3")
    with pytest.raises(url_import.UrlImportError):
        url_import.normalize_url("https://example.com/a b.mp3")


def test_classify_direct_and_site():
    assert url_import.classify_url("https://cdn.example.com/a.mp3") == ("direct", "direct")
    assert url_import.classify_url("https://www.youtube.com/watch?v=abc") == ("site", "youtube")
    assert url_import.classify_url("https://b23.tv/abc") == ("site", "bilibili")
    assert url_import.classify_url("https://www.bilibili.com/video/BV1xx") == ("site", "bilibili")


def test_guard_url_blocks_loopback_by_default(monkeypatch):
    monkeypatch.setattr(settings, "url_import_allow_private", False, raising=False)
    with pytest.raises(url_import.UrlImportError) as exc:
        url_import.guard_url("http://127.0.0.1:8080/x.wav")
    assert "内网" in str(exc.value)
    with pytest.raises(url_import.UrlImportError):
        url_import.guard_url("http://localhost/x.wav")


def test_guard_url_allows_private_when_configured(allow_private):
    url_import.guard_url("http://127.0.0.1:8080/x.wav")
    url_import.guard_url("http://10.0.0.5/x.wav")


# ----------------------------------------------------------------- direct download
def test_direct_download_writes_media_file(tmp_path, audio_server, allow_private):
    progress: list[int] = []
    result = url_import.download(
        audio_server,
        tmp_path,
        on_progress=progress.append,
    )
    assert result.path.is_file()
    assert result.ext == ".wav"
    assert result.media_type == "audio"
    assert result.size_bytes == result.path.stat().st_size > 0
    assert progress and progress[-1] > 0


def test_direct_download_rejects_html_page(tmp_path, allow_private):
    handler = type(
        "Handler",
        (_MediaHandler,),
        {"payload": b"<html><body>not media</body></html>", "content_type": "text/html", "status": 200},
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(url_import.UrlImportError) as exc:
            url_import.download(f"http://127.0.0.1:{server.server_port}/fake.mp3", tmp_path)
        assert "网页" in str(exc.value)
    finally:
        server.shutdown()
        server.server_close()


def test_direct_download_enforces_size_limit(tmp_path, audio_server, allow_private, monkeypatch):
    monkeypatch.setattr(settings, "url_import_max_mb", 0, raising=False)
    # max_mb 0 -> clamp to 1 byte via max(1, 0) MB; force a tiny limit instead
    monkeypatch.setattr(url_import, "max_bytes", lambda: 16)
    with pytest.raises(url_import.UrlImportError) as exc:
        url_import.download(audio_server, tmp_path)
    assert "大小限制" in str(exc.value)


def test_download_respects_disabled_setting(tmp_path, audio_server, allow_private, monkeypatch):
    monkeypatch.setattr(settings, "url_import_enabled", False, raising=False)
    with pytest.raises(url_import.UrlImportError) as exc:
        url_import.download(audio_server, tmp_path)
    assert exc.value.code == "IMPORT_DISABLED"


# ----------------------------------------------------------------- yt-dlp paths
def test_ytdlp_missing_raises_friendly_error(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ytdlp_path", "/nonexistent/yt-dlp", raising=False)
    monkeypatch.setattr(url_import, "guard_url", lambda url: None)
    with pytest.raises(url_import.UrlImportError) as exc:
        url_import.download("https://www.youtube.com/watch?v=abc", tmp_path)
    assert exc.value.code == "YTDLP_UNAVAILABLE"
    assert "yt-dlp" in str(exc.value)


def test_ytdlp_download_uses_audio_only_flags(tmp_path, allow_private, monkeypatch):
    """audio_only must select best-audio + extract-audio and keep the m4a output."""
    captured: dict[str, list[str]] = {}
    target = tmp_path

    class _FakeStdout:
        def __iter__(self):
            return iter(
                [
                    "[download]   0.0% of 1MiB\n",
                    "[download]  45.0% of 1MiB\n",
                    "[download] 100% of 1MiB\n",
                ]
            )

    class _FakeProc:
        returncode = 0
        stdout = _FakeStdout()
        stderr = io.StringIO("")

        def poll(self):
            # Emulate yt-dlp's final output file (audio-only -> m4a).
            (target / "download.m4a").write_bytes(b"\x00\x00\x00\x18ftypM4A ")
            return 0

        def kill(self):
            pass

    def fake_popen(args, **kwargs):
        captured["args"] = list(args)
        return _FakeProc()

    monkeypatch.setattr(url_import, "ytdlp_available", lambda: True)
    monkeypatch.setattr(url_import.subprocess, "Popen", fake_popen)
    # Metadata probe is a separate `_run_ytdlp` invocation: return empty metadata.
    monkeypatch.setattr(
        url_import,
        "_run_ytdlp",
        lambda args, timeout: subprocess.CompletedProcess(args=args, returncode=0, stdout="{}", stderr=""),
    )
    monkeypatch.setattr(url_import, "probe", lambda path, ffprobe_bin="ffprobe": media.MediaInfo(
        duration_ms=1000, media_type="audio", mime_type="audio/mp4", has_audio=True
    ))

    progress: list[int] = []
    result = url_import.download(
        "https://www.youtube.com/watch?v=abc",
        tmp_path,
        audio_only=True,
        on_progress=progress.append,
    )
    args = captured["args"]
    assert "-f" in args and args[args.index("-f") + 1] == "ba/b"
    assert "--extract-audio" in args
    assert "--audio-format" in args and args[args.index("--audio-format") + 1] == "m4a"
    assert "--merge-output-format" not in args
    assert result.ext == ".m4a"
    assert result.media_type == "audio"
    assert progress == [0, 45, 100 - 1] or progress[-1] >= 98


def test_ytdlp_video_download_prefers_merged_mp4(tmp_path, allow_private, monkeypatch):
    captured: dict[str, list[str]] = {}

    class _FakeStdout:
        def __iter__(self):
            return iter(["[download] 100% of 5MiB\n"])

    class _FakeProc:
        returncode = 0
        stdout = _FakeStdout()
        stderr = io.StringIO("")

        def poll(self):
            (tmp_path / "download.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
            return 0

        def kill(self):
            pass

    def fake_popen(args, **kwargs):
        captured["args"] = list(args)
        return _FakeProc()

    monkeypatch.setattr(url_import, "ytdlp_available", lambda: True)
    monkeypatch.setattr(url_import.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        url_import,
        "_run_ytdlp",
        lambda args, timeout: subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout=json.dumps({"title": "演示视频", "duration": 12, "uploader": "up", "extractor_key": "Youtube"}),
            stderr="",
        ),
    )
    monkeypatch.setattr(url_import, "probe", lambda path, ffprobe_bin="ffprobe": media.MediaInfo(
        duration_ms=12000, media_type="video", mime_type="video/mp4", has_audio=True, has_video=True
    ))

    result = url_import.download("https://www.youtube.com/watch?v=abc", tmp_path)
    args = captured["args"]
    assert args[args.index("-f") + 1] == "bv*+ba/b"
    assert "--merge-output-format" in args
    assert "--extract-audio" not in args
    assert result.media_type == "video"
    assert result.title == "演示视频"
    assert result.duration_ms == 12000


def test_fetch_metadata_returns_preview(monkeypatch):
    monkeypatch.setattr(url_import, "ytdlp_available", lambda: True)
    monkeypatch.setattr(
        url_import,
        "_run_ytdlp",
        lambda args, timeout: subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout=json.dumps(
                {
                    "title": "示例视频",
                    "duration": 90.5,
                    "uploader": "频道",
                    "thumbnail": "https://img.example/t.jpg",
                    "extractor_key": "Bilibili",
                }
            ),
            stderr="",
        ),
    )
    preview = url_import.fetch_metadata("https://www.bilibili.com/video/BV1xx")
    assert preview.provider == "bilibili"
    assert preview.title == "示例视频"
    assert preview.duration_ms == 90500
    assert preview.uploader == "频道"
    assert preview.direct is False


def test_fetch_metadata_direct_url_does_not_need_ytdlp(monkeypatch):
    monkeypatch.setattr(url_import, "ytdlp_available", lambda: False)
    preview = url_import.fetch_metadata("https://cdn.example.com/talk.mp3")
    assert preview.direct is True
    assert preview.title == "talk"
    assert preview.audio_only_supported is True


# ----------------------------------------------------------------- API endpoints
def test_import_api_creates_downloading_recording(auth_client, db, monkeypatch):
    monkeypatch.setattr(url_import, "classify_url", lambda url: ("direct", "direct"))
    monkeypatch.setattr(url_import, "guard_url", lambda url: None)
    response = auth_client.post(
        "/api/recordings/import",
        json={"url": "https://cdn.example.com/meeting.mp3", "title": "链接导入录音", "audio_only": True},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "queued"
    assert body["stage"] == "downloading"
    assert body["source"] == "url"
    assert body["source_url"] == "https://cdn.example.com/meeting.mp3"
    assert body["title"] == "链接导入录音"
    with SessionLocal() as session:
        recording = session.get(Recording, body["id"])
        assert recording is not None
        assert recording.source == "url"
        assert json.loads(recording.source_meta or "{}").get("audio_only") is True


def test_import_api_rejects_bad_url(auth_client):
    assert auth_client.post("/api/recordings/import", json={"url": "ftp://x/y"}).status_code == 400
    assert auth_client.post("/api/recordings/import", json={"url": "javascript:alert(1)"}).status_code == 400
    assert auth_client.post("/api/recordings/import", json={"url": ""}).status_code == 422


def test_import_api_disabled_returns_403(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "url_import_enabled", False, raising=False)
    response = auth_client.post("/api/recordings/import", json={"url": "https://cdn.example.com/a.mp3"})
    assert response.status_code == 403
    assert response.json()["code"] == "IMPORT_DISABLED"
    preview = auth_client.post("/api/recordings/import/preview", json={"url": "https://cdn.example.com/a.mp3"})
    assert preview.status_code == 403


def test_import_api_site_url_without_ytdlp_returns_503(auth_client, monkeypatch):
    monkeypatch.setattr(url_import, "guard_url", lambda url: None)
    monkeypatch.setattr(url_import, "ytdlp_available", lambda: False)
    response = auth_client.post(
        "/api/recordings/import", json={"url": "https://www.youtube.com/watch?v=abc"}
    )
    assert response.status_code == 503
    assert response.json()["code"] == "YTDLP_UNAVAILABLE"


def test_import_preview_endpoint(auth_client, monkeypatch):
    monkeypatch.setattr(
        url_import,
        "fetch_metadata",
        lambda url: url_import.PreviewResult(
            url=url, provider="youtube", title="预览标题", duration_ms=1000, direct=False
        ),
    )
    response = auth_client.post(
        "/api/recordings/import/preview", json={"url": "https://www.youtube.com/watch?v=abc"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["provider"] == "youtube"
    assert body["title"] == "预览标题"
    assert body["direct"] is False


def test_import_requires_auth(client):
    assert client.post("/api/recordings/import", json={"url": "https://example.com/a.mp3"}).status_code == 401


def test_system_features_exposes_url_import(auth_client, monkeypatch):
    monkeypatch.setattr(url_import, "ytdlp_available", lambda: True)
    body = auth_client.get("/api/system/features").json()
    assert body["url_import"]["enabled"] is True
    assert body["url_import"]["ytdlp_available"] is True
    assert body["url_import"]["max_mb"] >= 1


# ----------------------------------------------------------------- pipeline
def _make_url_recording(db, *, source_url: str, meta: dict | None = None, title: str = "链接导入处理测试") -> int:
    unique = uuid.uuid4().hex
    recording = Recording(
        uuid=unique,
        title=title,
        status=RecordingStatus.QUEUED,
        stage=Stage.DOWNLOADING,
        progress=0,
        storage_dir=f"media/{unique}",
        media_type="audio",
        original_filename="",
        original_ext="",
        language="zh",
        source="url",
        source_url=source_url,
        source_meta=json.dumps(meta or {}),
    )
    db.add(recording)
    db.commit()
    return int(recording.id)


@pytest.mark.skipif(not media.ffmpeg_available(settings.ffmpeg), reason="ffmpeg unavailable")
async def test_pipeline_downloads_url_and_processes(database, monkeypatch, tmp_path):
    fixture_wav = tmp_path / "download.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=300:duration=2",
            "-ar",
            "16000",
            "-ac",
            "1",
            str(fixture_wav),
        ],
        check=True,
    )
    downloaded: dict[str, object] = {}

    def fake_download(url, work_dir, *, audio_only=False, on_progress=None, check_cancel=None, timeout=None):
        downloaded["url"] = url
        downloaded["audio_only"] = audio_only
        target = Path(work_dir) / "download.wav"
        shutil.copyfile(fixture_wav, target)
        if on_progress:
            on_progress(100)
        return url_import.DownloadResult(
            path=target,
            filename="会议录音.wav",
            ext=".wav",
            mime_type="audio/wav",
            media_type="audio",
            size_bytes=target.stat().st_size,
            title="会议录音标题",
            duration_ms=2000,
            uploader="上传者",
            provider="direct",
            webpage_url=url,
        )

    monkeypatch.setattr(url_import, "download", fake_download)
    recording_id = _make_url_recording(
        database, source_url="https://cdn.example.com/x.wav", meta={"audio_only": True}, title="链接导入"
    )
    enqueue(database, recording_id, "all")
    await process_recording(recording_id, "all")

    with SessionLocal() as session:
        recording = session.get(Recording, recording_id)
        assert recording is not None
        assert recording.status == RecordingStatus.READY
        assert recording.stage == Stage.DONE
        assert recording.title == "会议录音标题"
        assert recording.original_ext == ".wav"
        assert recording.original_filename == "会议录音.wav"
        assert recording.duration_ms == 2000
        assert json.loads(recording.source_meta or "{}").get("audio_only") is True
        original = storage.resolve_storage_dir(recording.storage_dir) / "original.wav"
        assert original.is_file()
        from app.models import TranscriptSegment

        segments = session.scalars(
            select(TranscriptSegment).where(TranscriptSegment.recording_id == recording_id)
        ).all()
        assert segments
    assert downloaded["url"] == "https://cdn.example.com/x.wav"
    assert downloaded["audio_only"] is True


@pytest.mark.skipif(not media.ffmpeg_available(settings.ffmpeg), reason="ffmpeg unavailable")
async def test_pipeline_url_download_failure_marks_failed(database, monkeypatch):
    def failing_download(*args, **kwargs):
        raise url_import.UrlImportError("该链接返回的是网页而不是音视频文件", "URL_IMPORT_HTML")

    monkeypatch.setattr(url_import, "download", failing_download)
    recording_id = _make_url_recording(database, source_url="https://cdn.example.com/page.html")
    enqueue(database, recording_id, "all")
    await process_recording(recording_id, "all")
    with SessionLocal() as session:
        recording = session.get(Recording, recording_id)
        assert recording is not None
        assert recording.status == RecordingStatus.FAILED
        assert "网页" in (recording.error_message or "")


def test_pipeline_skips_download_when_media_already_present(database, monkeypatch):
    """Re-processing a URL recording must not download the media again."""
    called: list[str] = []
    monkeypatch.setattr(url_import, "download", lambda *a, **k: called.append("download"))

    recording_id = _make_url_recording(database, source_url="https://cdn.example.com/x.mp3")
    with SessionLocal() as session:
        recording = session.get(Recording, recording_id)
        assert recording is not None
        recording.original_filename = "already.mp3"
        recording.original_ext = ".mp3"
        session.commit()
        directory = storage.resolve_storage_dir(recording.storage_dir)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "original.mp3").write_bytes(b"FAKE-AUDIO-BYTES")

    from app.services.pipeline import _download_url_source

    _download_url_source(recording_id, 0, lambda: False)
    assert called == []