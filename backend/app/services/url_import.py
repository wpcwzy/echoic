"""Import recordings from a URL (v1.1).

Two source kinds are supported:

* **direct media URL** — an HTTP(S) link to an audio/video file. The file is
  streamed with a size cap and native media probing; no external tool needed.
* **site URL** (YouTube, Bilibili, and everything else ``yt-dlp`` understands)
  — metadata is read with ``yt-dlp -J`` and the media is downloaded with
  ``yt-dlp`` (best video+audio, or audio-only on request).

Downloads are performed by the pipeline's prepare stage (DB job queue), so an
imported recording is queued immediately and the long download never blocks the
API process. ``download()`` below is the single entry point used by the
pipeline; ``fetch_metadata()`` powers the preview endpoint.

Security: URLs must be http(s); unless ``url_import_allow_private`` is enabled,
direct URLs that resolve to loopback/private/link-local addresses are rejected
(SSRF guard). Redirects are followed and size/time limits enforced.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import shutil
import socket
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import unquote, urljoin, urlparse

import httpx

from ..config import settings
from ..core.media import MediaError, guess_media_type, guess_mime, probe

logger = logging.getLogger(__name__)

DIRECT_MEDIA_EXTS = {
    ".mp3",
    ".m4a",
    ".aac",
    ".wav",
    ".ogg",
    ".oga",
    ".opus",
    ".flac",
    ".amr",
    ".wma",
    ".mp4",
    ".m4v",
    ".mov",
    ".webm",
    ".mkv",
    ".avi",
    ".mpeg",
    ".mpg",
    ".ts",
}
SITE_HOSTS = {
    "youtube.com": "youtube",
    "youtu.be": "youtube",
    "music.youtube.com": "youtube",
    "bilibili.com": "bilibili",
    "b23.tv": "bilibili",
    "vimeo.com": "vimeo",
    "soundcloud.com": "soundcloud",
    "twitter.com": "x",
    "x.com": "x",
    "tiktok.com": "tiktok",
}
DIRECT_CONTENT_PREFIXES = ("audio/", "video/", "application/ogg", "application/mp4")
HTML_CONTENT_TYPES = ("text/html", "application/xhtml+xml")
CHUNK_SIZE = 1024 * 256
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) Echoic-URL-Import/1.1"


class UrlImportError(Exception):
    """User-facing import failure (message is shown to the user as-is)."""

    def __init__(self, message: str, code: str = "URL_IMPORT_FAILED") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class DownloadResult:
    path: Path
    filename: str
    ext: str
    mime_type: str
    media_type: str
    size_bytes: int
    title: str = ""
    duration_ms: int = 0
    uploader: str = ""
    thumbnail: str = ""
    provider: str = ""
    webpage_url: str = ""
    meta: dict = field(default_factory=dict)


@dataclass
class PreviewResult:
    url: str
    provider: str = "direct"
    title: str = ""
    uploader: str = ""
    duration_ms: int = 0
    thumbnail: str = ""
    direct: bool = False
    audio_only_supported: bool = True
    warning: str = ""

    def as_dict(self) -> dict:
        return {
            "url": self.url,
            "provider": self.provider,
            "title": self.title,
            "uploader": self.uploader,
            "duration_ms": self.duration_ms,
            "thumbnail": self.thumbnail,
            "direct": self.direct,
            "audio_only_supported": self.audio_only_supported,
            "warning": self.warning,
        }


# --------------------------------------------------------------------- helpers
def _settings_float(name: str, default: float) -> float:
    try:
        return float(getattr(settings, name, default) or default)
    except (TypeError, ValueError):
        return default


def _settings_int(name: str, default: int) -> int:
    try:
        return int(getattr(settings, name, default) or default)
    except (TypeError, ValueError):
        return default


def import_enabled() -> bool:
    return bool(getattr(settings, "url_import_enabled", True))


def max_bytes() -> int:
    return max(1, _settings_int("url_import_max_mb", 2048)) * 1024 * 1024


def download_timeout_sec() -> int:
    return max(30, _settings_int("url_import_timeout_sec", 1800))


def preview_timeout_sec() -> int:
    return max(5, _settings_int("url_import_preview_timeout_sec", 60))


def ytdlp_binary() -> str:
    return str(getattr(settings, "ytdlp_path", "yt-dlp") or "yt-dlp").strip() or "yt-dlp"


def ytdlp_available() -> bool:
    return bool(shutil.which(ytdlp_binary()))


def allow_private() -> bool:
    return bool(getattr(settings, "url_import_allow_private", False))


def normalize_url(raw: str) -> str:
    """Validate and normalise a user supplied URL (raises :class:`UrlImportError`)."""
    value = (raw or "").strip()
    if not value:
        raise UrlImportError("请输入要导入的链接", "VALIDATION_ERROR")
    if len(value) > 2048:
        raise UrlImportError("链接过长（最多 2048 个字符）", "VALIDATION_ERROR")
    scheme_match = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):", value)
    if scheme_match:
        scheme = scheme_match.group(1).lower()
        if scheme not in ("http", "https"):
            raise UrlImportError("只支持 http/https 链接", "VALIDATION_ERROR")
        rest = value[len(scheme_match.group(1)) + 1 :]
        if not rest.startswith("//"):
            value = f"{scheme}://{rest.lstrip('/')}"
    elif value.startswith("//"):
        value = "https:" + value
    else:
        # Be forgiving: "youtube.com/watch?v=..." -> https://...
        value = "https://" + value
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https"):
        raise UrlImportError("只支持 http/https 链接", "VALIDATION_ERROR")
    if not parsed.hostname:
        raise UrlImportError("链接缺少有效的主机名", "VALIDATION_ERROR")
    if parsed.username or parsed.password:
        raise UrlImportError("链接中不允许包含用户名或密码", "VALIDATION_ERROR")
    if any(ch.isspace() for ch in value):
        raise UrlImportError("链接中不能包含空格", "VALIDATION_ERROR")
    return value


def _is_private_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        # Unresolvable host: let the downloader produce the real error.
        return False
    for info in infos:
        address = info[4][0]
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            return True
    return False


def guard_url(url: str) -> None:
    """Refuse direct URLs pointing at loopback/private networks (SSRF guard)."""
    if allow_private():
        return
    host = urlparse(url).hostname or ""
    if host and _is_private_host(host):
        raise UrlImportError(
            "该链接指向内网/本机地址，已按安全策略拒绝；如确需导入内网媒体，"
            "请在设置中开启「允许内网链接」（ECHOIC_URL_IMPORT_ALLOW_PRIVATE=true）",
            "PRIVATE_ADDRESS_BLOCKED",
        )


def _host_key(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    for suffix, provider in SITE_HOSTS.items():
        if host == suffix or host.endswith("." + suffix):
            return provider
    return ""


def _extension_from_url(url: str) -> str:
    path = unquote(urlparse(url).path or "")
    ext = Path(path).suffix.lower()
    return ext if ext in DIRECT_MEDIA_EXTS else ""


def is_direct_media_url(url: str) -> bool:
    """Best-effort, network-free guess: direct media file vs. site page."""
    return bool(_extension_from_url(url)) and not _host_key(url)


def _filename_from_url(url: str, fallback_ext: str = "") -> str:
    path = unquote(urlparse(url).path or "")
    name = Path(path).name
    if not name:
        name = "imported"
    ext = Path(name).suffix.lower() or fallback_ext
    stem = Path(name).stem or "imported"
    return f"{stem}{ext}"


def _http_client(*, timeout: float | httpx.Timeout) -> httpx.Client:
    """HTTP client for URL imports.

    Proxy environment variables are ignored by default (a malformed global
    ``NO_PROXY``/``all_proxy`` must not break imports); set
    ``ECHOIC_URL_IMPORT_PROXY`` to use an explicit proxy instead.
    """
    proxy = str(getattr(settings, "url_import_proxy", "") or "").strip() or None
    return httpx.Client(
        follow_redirects=True,
        timeout=timeout,
        headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
        trust_env=False,
        proxy=proxy,
    )


def _probe_remote(url: str, *, timeout: float) -> tuple[str, str]:
    """HEAD (fallback GET range) a direct URL; returns (content_type, final_url)."""
    with _http_client(timeout=timeout) as client:
        final_url = url
        content_type = ""
        try:
            response = client.head(url)
            final_url = str(response.url)
            content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
            if response.status_code >= 400 or content_type in HTML_CONTENT_TYPES:
                # Some hosts reject HEAD: retry with a 1-byte ranged GET.
                response = client.get(url, headers={"Range": "bytes=0-0"})
                final_url = str(response.url)
                content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
        except httpx.HTTPError as exc:
            raise UrlImportError(f"无法访问该链接：{exc}", "URL_UNREACHABLE") from exc
    guard_url(final_url)
    return content_type, final_url


def classify_url(url: str) -> tuple[str, str]:
    """Return ``("direct"|"site", provider)`` without downloading anything."""
    provider = _host_key(url)
    if provider:
        return "site", provider
    if is_direct_media_url(url):
        return "direct", "direct"
    try:
        content_type, _ = _probe_remote(url, timeout=min(15, preview_timeout_sec()))
    except UrlImportError:
        return "site", "generic"
    if content_type.startswith(DIRECT_CONTENT_PREFIXES) or content_type in DIRECT_CONTENT_PREFIXES:
        if content_type.startswith("audio/"):
            return "direct", "direct"
        if content_type.startswith("video/"):
            return "direct", "direct"
        return "direct", "generic"
    return "site", "generic"


# ------------------------------------------------------------------ yt-dlp helpers
def _ytdlp_base_args() -> list[str]:
    args = [ytdlp_binary(), "--no-warnings", "--no-playlist", "--no-progress"]
    cookies = str(getattr(settings, "url_import_cookies_file", "") or "").strip()
    if cookies:
        args += ["--cookies", cookies]
    proxy = str(getattr(settings, "url_import_proxy", "") or "").strip()
    if proxy:
        args += ["--proxy", proxy]
    return args


def _run_ytdlp(args: list[str], *, timeout: float) -> subprocess.CompletedProcess:
    if not ytdlp_available():
        raise UrlImportError(
            "服务器未安装 yt-dlp，无法解析站点链接。请安装 yt-dlp（镜像已内置）后重试",
            "YTDLP_UNAVAILABLE",
        )
    try:
        return subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise UrlImportError("解析链接超时，请稍后重试或换用更短的链接", "URL_TIMEOUT") from exc
    except OSError as exc:
        raise UrlImportError(f"无法运行 yt-dlp：{exc}", "YTDLP_UNAVAILABLE") from exc


def _friendly_ytdlp_error(stderr: str) -> str:
    text = (stderr or "").strip()
    lowered = text.lower()
    if "sign in" in lowered or "cookies" in lowered or "login" in lowered:
        return "该链接需要登录/Cookie 才能下载；请在设置中配置站点 Cookie 后重试"
    if "private video" in lowered or "unavailable" in lowered or "not available" in lowered:
        return "视频不可访问（可能是私享、地区限制或已被删除）"
    if "unsupported url" in lowered:
        return "yt-dlp 不支持该链接的站点"
    if "http error 403" in lowered or "forbidden" in lowered:
        return "站点拒绝了下载请求（403），可能是防盗链或需要 Cookie"
    if "http error 429" in lowered:
        return "站点限流（429），请稍后再试"
    if "timed out" in lowered or "timeout" in lowered:
        return "下载站点超时，请稍后重试"
    detail = text.splitlines()[-1] if text else ""
    return f"yt-dlp 下载失败：{detail[:300]}" if detail else "yt-dlp 下载失败"


def fetch_metadata(url: str) -> PreviewResult:
    """Read title/duration/provider for a URL (best effort; never downloads media)."""
    url = normalize_url(url)
    kind, provider = classify_url(url)
    parsed = urlparse(url)
    fallback_title = Path(unquote(parsed.path)).name or parsed.hostname or url
    if kind == "direct" and _extension_from_url(url):
        ext = _extension_from_url(url)
        return PreviewResult(
            url=url,
            provider="direct",
            title=Path(_filename_from_url(url)).stem or fallback_title,
            direct=True,
            audio_only_supported=not guess_media_type(ext).startswith("video"),
        )
    if not ytdlp_available():
        if kind == "direct":
            return PreviewResult(
                url=url,
                provider="direct",
                title=Path(_filename_from_url(url)).stem or fallback_title,
                direct=True,
                warning="服务器未安装 yt-dlp，将按直链下载",
            )
        raise UrlImportError(
            "服务器未安装 yt-dlp，无法解析 YouTube/Bilibili 等站点链接",
            "YTDLP_UNAVAILABLE",
        )
    proc = _run_ytdlp(
        [*_ytdlp_base_args(), "--dump-single-json", "--skip-download", url],
        timeout=preview_timeout_sec(),
    )
    if proc.returncode != 0:
        if kind == "direct":
            return PreviewResult(
                url=url,
                provider="direct",
                title=Path(_filename_from_url(url)).stem or fallback_title,
                direct=True,
                warning="未能读取站点元信息，将按直链下载",
            )
        raise UrlImportError(_friendly_ytdlp_error(proc.stderr), "URL_METADATA_FAILED")
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError:
        data = {}
    if data.get("_type") == "playlist" and data.get("entries"):
        data = data["entries"][0] or {}
    title = str(data.get("title") or "").strip() or fallback_title
    duration_ms = int(float(data.get("duration") or 0) * 1000) if data.get("duration") else 0
    uploader = str(data.get("uploader") or data.get("channel") or "").strip()
    thumbnail = str(data.get("thumbnail") or "").strip()
    extractor = str(data.get("extractor_key") or data.get("extractor") or "").strip().lower()
    if extractor:
        provider = provider if provider != "generic" else extractor
    return PreviewResult(
        url=url,
        provider=provider or "generic",
        title=title[:255],
        uploader=uploader[:120],
        duration_ms=duration_ms,
        thumbnail=thumbnail[:1024],
        direct=False,
        audio_only_supported=True,
    )


# ------------------------------------------------------------------- downloaders
def _download_direct(
    url: str,
    work_dir: Path,
    *,
    on_progress: Callable[[int], None],
    check_cancel: Callable[[], bool],
    timeout: float,
) -> DownloadResult:
    guard_url(url)
    filename = _filename_from_url(url)
    target = work_dir / f"download{Path(filename).suffix or '.bin'}"
    limit = max_bytes()
    size = 0
    content_type = ""
    try:
        with _http_client(timeout=httpx.Timeout(timeout, connect=30.0)) as client:
            with client.stream("GET", url) as response:
                if response.status_code >= 400:
                    raise UrlImportError(
                        f"下载失败：HTTP {response.status_code}", "URL_DOWNLOAD_FAILED"
                    )
                guard_url(str(response.url))
                content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
                if content_type in HTML_CONTENT_TYPES:
                    raise UrlImportError(
                        "该链接返回的是网页而不是音视频文件；请粘贴直接的媒体文件地址，"
                        "或使用站点链接（YouTube/Bilibili 等）由 yt-dlp 下载",
                        "URL_IMPORT_HTML",
                    )
                declared = response.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > limit:
                    raise UrlImportError(
                        f"文件超过大小限制（{_settings_int('url_import_max_mb', 2048)} MB）",
                        "IMPORT_TOO_LARGE",
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("wb") as handle:
                    for chunk in response.iter_bytes(CHUNK_SIZE):
                        if check_cancel():
                            raise UrlImportError("导入已取消", "CANCELLED")
                        size += len(chunk)
                        if size > limit:
                            raise UrlImportError(
                                f"文件超过大小限制（{_settings_int('url_import_max_mb', 2048)} MB）",
                                "IMPORT_TOO_LARGE",
                            )
                        handle.write(chunk)
                        if declared and declared.isdigit():
                            try:
                                on_progress(min(99, int(size * 100 / max(1, int(declared)))))
                            except Exception:  # noqa: BLE001 - progress must never fail the import
                                pass
    except httpx.HTTPError as exc:
        raise UrlImportError(f"下载失败：{exc}", "URL_DOWNLOAD_FAILED") from exc
    if size <= 0:
        raise UrlImportError("下载到的文件为空", "URL_DOWNLOAD_FAILED")
    ext = target.suffix.lower()
    if ext not in DIRECT_MEDIA_EXTS:
        ext = _extension_for_content_type(content_type) or ".bin"
    return _finalize_download(
        target,
        work_dir,
        filename=_filename_from_url(url, ext),
        ext=ext,
        provider="direct",
        title=Path(_filename_from_url(url)).stem,
        webpage_url=url,
    )


def _extension_for_content_type(content_type: str) -> str:
    mapping = {
        "audio/mpeg": ".mp3",
        "audio/mp4": ".m4a",
        "audio/aac": ".aac",
        "audio/wav": ".wav",
        "audio/x-wav": ".wav",
        "audio/ogg": ".ogg",
        "audio/opus": ".opus",
        "audio/flac": ".flac",
        "video/mp4": ".mp4",
        "video/quicktime": ".mov",
        "video/webm": ".webm",
        "video/x-matroska": ".mkv",
        "video/x-msvideo": ".avi",
    }
    return mapping.get((content_type or "").split(";")[0].strip().lower(), "")


def _download_with_ytdlp(
    url: str,
    work_dir: Path,
    *,
    audio_only: bool,
    on_progress: Callable[[int], None],
    check_cancel: Callable[[], bool],
    timeout: float,
) -> DownloadResult:
    guard_url(url)
    meta: dict = {}
    try:
        probe_proc = _run_ytdlp(
            [*_ytdlp_base_args(), "--dump-single-json", "--skip-download", url],
            timeout=min(120.0, timeout),
        )
        if probe_proc.returncode == 0:
            meta = json.loads(probe_proc.stdout or "{}")
            if meta.get("_type") == "playlist" and meta.get("entries"):
                meta = meta["entries"][0] or {}
    except (UrlImportError, ValueError):
        meta = {}

    template = str(work_dir / "download.%(ext)s")
    args = [
        ytdlp_binary(),
        "--no-playlist",
        "--no-warnings",
        "--newline",
        "--no-part",
        "--restrict-filenames",
        "--max-filesize",
        str(max_bytes()),
        "-o",
        template,
    ]
    cookies = str(getattr(settings, "url_import_cookies_file", "") or "").strip()
    if cookies:
        args += ["--cookies", cookies]
    proxy = str(getattr(settings, "url_import_proxy", "") or "").strip()
    if proxy:
        args += ["--proxy", proxy]
    if audio_only:
        args += ["-f", "ba/b", "--extract-audio", "--audio-format", "m4a", "--audio-quality", "0"]
    else:
        args += ["-f", "bv*+ba/b", "--merge-output-format", "mp4"]
    args.append(url)

    if not ytdlp_available():
        raise UrlImportError(
            "服务器未安装 yt-dlp，无法下载站点链接。请安装 yt-dlp（镜像已内置）后重试",
            "YTDLP_UNAVAILABLE",
        )
    proc = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    cancelled = threading.Event()

    def _read_stdout() -> None:
        last_progress = -1
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                if check_cancel():
                    cancelled.set()
                    proc.kill()
                    return
                match = re.search(r"\[download\]\s+(\d+(?:\.\d+)?)%", line)
                if match:
                    percent = min(99, int(float(match.group(1))))
                    if percent != last_progress:
                        last_progress = percent
                        try:
                            on_progress(percent)
                        except Exception:  # noqa: BLE001 - progress must not fail the import
                            pass
        except (ValueError, OSError):  # pipe closed after kill
            return

    reader = threading.Thread(target=_read_stdout, name="ytdlp-progress", daemon=True)
    reader.start()
    deadline = time.monotonic() + max(10.0, timeout)
    try:
        while proc.poll() is None:
            if check_cancel():
                cancelled.set()
                proc.kill()
                break
            if time.monotonic() > deadline:
                proc.kill()
                raise UrlImportError("下载超时，请稍后重试或改用更短的内容", "URL_TIMEOUT")
            time.sleep(0.2)
    finally:
        reader.join(timeout=10)
    stderr = proc.stderr.read() if proc.stderr is not None else ""
    if cancelled.is_set():
        raise UrlImportError("导入已取消", "CANCELLED")
    if proc.returncode != 0:
        raise UrlImportError(_friendly_ytdlp_error(stderr or ""), "URL_DOWNLOAD_FAILED")

    candidates = sorted(
        (path for path in work_dir.glob("download.*") if path.is_file()),
        key=lambda path: path.stat().st_size,
        reverse=True,
    )
    if not candidates:
        raise UrlImportError("yt-dlp 未产生输出文件", "URL_DOWNLOAD_FAILED")
    target = candidates[0]
    if target.stat().st_size > max_bytes():
        raise UrlImportError(
            f"文件超过大小限制（{_settings_int('url_import_max_mb', 2048)} MB）",
            "IMPORT_TOO_LARGE",
        )
    title = str(meta.get("title") or "").strip()
    uploader = str(meta.get("uploader") or meta.get("channel") or "").strip()
    extractor = str(meta.get("extractor_key") or meta.get("extractor") or "").strip().lower()
    duration = meta.get("duration")
    duration_ms = int(float(duration) * 1000) if duration else 0
    return _finalize_download(
        target,
        work_dir,
        filename=target.name,
        ext=target.suffix.lower(),
        provider=extractor or "generic",
        title=title or target.stem,
        uploader=uploader,
        thumbnail=str(meta.get("thumbnail") or ""),
        duration_ms=duration_ms,
        webpage_url=str(meta.get("webpage_url") or url),
        extra_meta={k: meta.get(k) for k in ("id", "extractor", "channel", "upload_date")},
    )


def _finalize_download(
    path: Path,
    work_dir: Path,
    *,
    filename: str,
    ext: str,
    provider: str,
    title: str,
    uploader: str = "",
    thumbnail: str = "",
    duration_ms: int = 0,
    webpage_url: str = "",
    extra_meta: dict | None = None,
) -> DownloadResult:
    ext = (ext or path.suffix or ".bin").lower()
    if ext not in DIRECT_MEDIA_EXTS:
        raise UrlImportError(
            f"下载到的文件类型（{ext or '未知'}）不是支持的音视频格式", "UNSUPPORTED_MEDIA"
        )
    mime = guess_mime(ext)
    media_type = guess_media_type(ext)
    size = path.stat().st_size
    probed_duration = duration_ms
    try:
        info = probe(path, ffprobe_bin=settings.ffprobe)
        probed_duration = probed_duration or int(info.duration_ms or 0)
        mime = info.mime_type or mime
        media_type = info.media_type or media_type
    except MediaError:
        # ffprobe may be missing; the pipeline will fail with a clear message later.
        pass
    safe_ext = Path(filename).suffix.lower()
    if safe_ext not in DIRECT_MEDIA_EXTS:
        filename = f"{Path(filename).stem or 'imported'}{ext}"
    return DownloadResult(
        path=path,
        filename=filename[:255],
        ext=ext,
        mime_type=mime,
        media_type=media_type,
        size_bytes=size,
        title=title[:255],
        duration_ms=probed_duration,
        uploader=uploader[:120],
        thumbnail=thumbnail[:1024],
        provider=provider or "generic",
        webpage_url=webpage_url,
        meta=extra_meta or {},
    )


def download(
    url: str,
    work_dir: Path,
    *,
    audio_only: bool = False,
    on_progress: Callable[[int], None] | None = None,
    check_cancel: Callable[[], bool] | None = None,
    timeout: float | None = None,
) -> DownloadResult:
    """Download ``url`` into ``work_dir`` (direct media or yt-dlp site link)."""
    if not import_enabled():
        raise UrlImportError("管理员已关闭链接导入功能", "IMPORT_DISABLED")
    url = normalize_url(url)
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    progress = on_progress or (lambda _percent: None)
    cancelled = check_cancel or (lambda: False)
    timeout_s = float(timeout or download_timeout_sec())
    kind, _provider = classify_url(url)
    if kind == "direct":
        return _download_direct(
            url,
            work_dir,
            on_progress=progress,
            check_cancel=cancelled,
            timeout=timeout_s,
        )
    return _download_with_ytdlp(
        url,
        work_dir,
        audio_only=audio_only,
        on_progress=progress,
        check_cancel=cancelled,
        timeout=timeout_s,
    )


def read_source_meta(raw: str | None) -> dict:
    """Decode the JSON blob stored on ``Recording.source_meta`` (never raises)."""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def source_meta_json(result: DownloadResult, *, extra: dict | None = None) -> str:
    """Stable JSON blob stored on ``Recording.source_meta``.

    ``extra`` preserves import-time options/state (e.g. ``audio_only``) when the
    downloader metadata is written back after the download.
    """
    payload = {
        **(extra or {}),
        "provider": result.provider,
        "uploader": result.uploader,
        "thumbnail": result.thumbnail,
        "webpage_url": result.webpage_url,
        "duration_ms": int(result.duration_ms or 0),
        "title": result.title,
        **{key: value for key, value in (result.meta or {}).items() if value is not None},
    }
    return json.dumps(payload, ensure_ascii=False)[:4000]


def cleanup_work_dir(path: Path | None) -> None:
    if path is None:
        return
    try:
        shutil.rmtree(path, ignore_errors=True)
    except Exception:  # noqa: BLE001 - best effort
        logger.debug("failed to clean url import work dir %s", path, exc_info=True)


def iter_media_files(directory: Path) -> Iterable[Path]:
    for path in sorted(Path(directory).glob("download.*")):
        if path.is_file():
            yield path


__all__ = [
    "DownloadResult",
    "PreviewResult",
    "UrlImportError",
    "classify_url",
    "cleanup_work_dir",
    "download",
    "download_timeout_sec",
    "fetch_metadata",
    "guard_url",
    "import_enabled",
    "is_direct_media_url",
    "max_bytes",
    "normalize_url",
    "preview_timeout_sec",
    "source_meta_json",
    "ytdlp_available",
]