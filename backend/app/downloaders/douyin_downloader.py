import contextlib
import logging
import os
import re
from typing import Optional, Union

import requests
import yt_dlp
from dotenv import load_dotenv

from app.downloaders.base import Downloader, YDL_RETRY_OPTS
from app.enmus.note_enums import DownloadQuality
from app.models.audio_model import AudioDownloadResult
from app.services.cookie_manager import CookieConfigManager
from app.utils.path_helper import get_data_dir

load_dotenv()
logger = logging.getLogger(__name__)

DOUYIN_DOMAIN = "https://www.douyin.com"
MODERN_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


@contextlib.contextmanager
def _douyin_auth_context():
    """加载抖音 Cookie（优先后台 CookieConfigManager，其次复用服务器端 Chrome 登录态）。"""
    try:
        from app.utils.youtube_auth import youtube_ytdlp_auth_context
    except Exception:
        yield {}, "none"
        return

    with youtube_ytdlp_auth_context(platform="douyin") as ctx:
        yield ctx


class DouyinDownloader(Downloader):
    def __init__(self, cookie=None):
        super().__init__()
        self._explicit_cookie = cookie

    @staticmethod
    def find_url(string: str) -> list:
        return re.findall(
            r"https?://(?:[a-zA-Z0-9]|[$-_@.&+]|[!*(),]|(?:%[0-9a-fA-F][0-9a-fA-F]))+",
            string or "",
        )

    def extract_video_id(self, url: str) -> str:
        urls = self.find_url(url)
        target = urls[0] if urls else (url or "")

        # 尝试先直接从 URL 提取，未命中再跟随短链跳转（如 v.douyin.com）
        for pattern in (r"video/(\d+)", r"note/(\d+)", r"modal_id=(\d+)", r"aweme_id=(\d+)"):
            match = re.search(pattern, target)
            if match:
                return match.group(1)

        if target:
            try:
                resp = requests.get(
                    target,
                    headers={"User-Agent": MODERN_UA},
                    allow_redirects=True,
                    timeout=15,
                    stream=True,
                )
                resolved = resp.url
                resp.close()
                for pattern in (r"video/(\d+)", r"note/(\d+)", r"modal_id=(\d+)", r"aweme_id=(\d+)"):
                    match = re.search(pattern, resolved)
                    if match:
                        return match.group(1)
            except Exception as exc:
                logger.warning("解析抖音短链接失败: %s", exc)
        return ""

    def _canonical_url(self, video_url: str) -> tuple[str, str]:
        video_id = self.extract_video_id(video_url)
        if video_id:
            return f"{DOUYIN_DOMAIN}/video/{video_id}", video_id
        urls = self.find_url(video_url)
        return (urls[0] if urls else video_url), ""

    @staticmethod
    def _format_douyin_error(exc: Exception) -> ValueError:
        msg = str(exc)
        if any(k in msg for k in ("Fresh cookies", "403", "Forbidden", "Uifid", "login", "ArgusSecurityPlugin")):
            return ValueError(
                "抖音反爬拦截，需要有效的抖音浏览器 Cookie。"
                "请在服务器浏览器（youtube-remote-browser）打开一次 douyin.com 完成加载/登录，"
                "或在 BiliNote 设置 → 下载器管理中填写抖音 Cookie 后重试。"
            )
        return ValueError(f"抖音视频解析失败：{msg}")

    def download(
        self,
        video_url: str,
        output_dir: Union[str, None] = None,
        quality: DownloadQuality = "fast",
        need_video: Optional[bool] = False,
        skip_download: bool = False,
    ) -> AudioDownloadResult:
        if output_dir is None:
            output_dir = get_data_dir()
        if not output_dir:
            output_dir = self.cache_data
        os.makedirs(output_dir, exist_ok=True)

        canonical_url, parsed_id = self._canonical_url(video_url)
        output_tmpl = os.path.join(output_dir, "%(id)s.%(ext)s")

        try:
            with _douyin_auth_context() as (auth_opts, auth_mode):
                ydl_opts = {
                    **YDL_RETRY_OPTS,
                    **auth_opts,
                    "format": "bestaudio/best",
                    "outtmpl": output_tmpl,
                    "noplaylist": True,
                    "quiet": False,
                    "http_headers": {
                        "User-Agent": MODERN_UA,
                        "Referer": f"{DOUYIN_DOMAIN}/",
                    },
                }
                if skip_download:
                    ydl_opts["skip_download"] = True
                    ydl_opts["ignore_no_formats_error"] = True

                if auth_mode != "none":
                    logger.info("抖音下载器已加载认证方式: %s", auth_mode)

                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(canonical_url, download=not skip_download)
                    video_id = str(info.get("id") or parsed_id)
                    title = info.get("title") or info.get("description") or video_id
                    duration = info.get("duration") or 0
                    cover_url = info.get("thumbnail") or ""
                    ext = info.get("ext") or "mp4"
                    file_path = os.path.join(output_dir, f"{video_id}.{ext}")
                    if not skip_download and not os.path.exists(file_path):
                        prepared = ydl.prepare_filename(info)
                        if os.path.exists(prepared):
                            file_path = prepared

            return AudioDownloadResult(
                file_path=file_path,
                title=title,
                duration=duration,
                cover_url=cover_url,
                platform="douyin",
                video_id=video_id,
                raw_info={
                    "tags": info.get("tags") or [],
                    "uploader": info.get("uploader") or "",
                    "description": info.get("description") or "",
                    "webpage_url": info.get("webpage_url") or canonical_url,
                },
                video_path=None,
            )
        except Exception as exc:
            logger.error("抖音音频/元信息下载失败: %s", exc)
            raise self._format_douyin_error(exc) from exc

    def download_video(self, video_url: str, output_dir: Union[str, None] = None) -> str:
        if output_dir is None:
            output_dir = get_data_dir()
        if not output_dir:
            output_dir = self.cache_data
        os.makedirs(output_dir, exist_ok=True)

        canonical_url, parsed_id = self._canonical_url(video_url)
        if parsed_id:
            cached = os.path.join(output_dir, f"{parsed_id}.mp4")
            if os.path.exists(cached):
                return cached

        output_tmpl = os.path.join(output_dir, "%(id)s.%(ext)s")
        try:
            with _douyin_auth_context() as (auth_opts, auth_mode):
                ydl_opts = {
                    **YDL_RETRY_OPTS,
                    **auth_opts,
                    "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
                    "outtmpl": output_tmpl,
                    "noplaylist": True,
                    "quiet": False,
                    "merge_output_format": "mp4",
                    "http_headers": {
                        "User-Agent": MODERN_UA,
                        "Referer": f"{DOUYIN_DOMAIN}/",
                    },
                }
                if auth_mode != "none":
                    logger.info("抖音视频下载已加载认证方式: %s", auth_mode)

                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(canonical_url, download=True)
                    video_id = str(info.get("id") or parsed_id)
                    video_path = os.path.join(output_dir, f"{video_id}.mp4")
                    if not os.path.exists(video_path):
                        prepared = ydl.prepare_filename(info)
                        if os.path.exists(prepared):
                            video_path = prepared

            if not os.path.exists(video_path):
                raise FileNotFoundError(f"抖音视频文件未找到: {video_path}")
            return video_path
        except Exception as exc:
            logger.error("抖音视频下载失败: %s", exc)
            raise self._format_douyin_error(exc) from exc
