import contextlib
import os
import logging
from abc import ABC
from typing import Union, Optional, List

import yt_dlp

from app.downloaders.base import Downloader, DownloadQuality, YDL_RETRY_OPTS
from app.downloaders.youtube_subtitle import YouTubeSubtitleFetcher
from app.models.notes_model import AudioDownloadResult
from app.models.transcriber_model import TranscriptResult
from app.services.proxy_config_manager import ProxyConfigManager
from app.utils.path_helper import get_data_dir
from app.utils.url_parser import extract_video_id

logger = logging.getLogger(__name__)


def _apply_proxy(ydl_opts: dict) -> dict:
    """YouTube 在国内需要代理。配置了全局代理就塞进 yt-dlp opts。"""
    proxy = ProxyConfigManager().get_proxy_url()
    if proxy:
        ydl_opts['proxy'] = proxy
        logger.info(f"yt-dlp 走代理: {proxy}")
    return ydl_opts


@contextlib.contextmanager
def _youtube_auth_context():
    """加载服务器端 YouTube 登录态与 JS 运行时；单元测试 stub 缺失时安全退回空配置。"""
    try:
        from app.utils.youtube_auth import youtube_ytdlp_auth_context
    except Exception:
        yield {}, "none"
        return

    with youtube_ytdlp_auth_context() as ctx:
        yield ctx


class YoutubeDownloader(Downloader, ABC):
    def __init__(self):

        super().__init__()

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

        output_path = os.path.join(output_dir, "%(id)s.%(ext)s")

        with _youtube_auth_context() as (auth_opts, auth_mode):
            ydl_opts = {
                **YDL_RETRY_OPTS,
                **auth_opts,
                'format': 'bestaudio[ext=m4a]/bestaudio/best',
                'outtmpl': output_path,
                'noplaylist': True,
                'quiet': False,
            }

            if skip_download:
                ydl_opts['skip_download'] = True
                # 只取元信息时并不需要媒体流。yt-dlp 版本落后于 YouTube player 时，
                # nsig 解析失败会导致所有音视频格式被丢弃，此时格式选择会抛
                # "Requested format is not available"，把一个已经拿到字幕的任务带崩。
                ydl_opts['ignore_no_formats_error'] = True

            if auth_mode != "none":
                logger.info(f"YouTube 下载器已自动加载登录态: {auth_mode}")

            _apply_proxy(ydl_opts)
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(video_url, download=not skip_download)
                video_id = info.get("id")
                title = info.get("title")
                duration = info.get("duration", 0)
                cover_url = info.get("thumbnail")
                # skip_download 时 yt-dlp 返回 ext=None，默认值不会生效，避免拼出 "xxx.None"
                ext = info.get("ext") or "m4a"
                audio_path = os.path.join(output_dir, f"{video_id}.{ext}")

        return AudioDownloadResult(
            file_path=audio_path,
            title=title,
            duration=duration,
            cover_url=cover_url,
            platform="youtube",
            video_id=video_id,
            raw_info={
                'tags': info.get('tags') or [],
                'uploader': info.get('uploader') or info.get('channel') or '',
                'description': info.get('description') or '',
                'webpage_url': info.get('webpage_url') or video_url,
            },
            video_path=None,
        )

    def download_video(
        self,
        video_url: str,
        output_dir: Union[str, None] = None,
    ) -> str:
        """
        下载视频，返回视频文件路径
        """
        if output_dir is None:
            output_dir = get_data_dir()
        video_id = extract_video_id(video_url, "youtube")
        video_path = os.path.join(output_dir, f"{video_id}.mp4")
        if os.path.exists(video_path):
            return video_path
        os.makedirs(output_dir, exist_ok=True)
        output_path = os.path.join(output_dir, "%(id)s.%(ext)s")

        with _youtube_auth_context() as (auth_opts, auth_mode):
            ydl_opts = {
                **YDL_RETRY_OPTS,
                **auth_opts,
                'format': 'bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[ext=mp4]/best',
                'outtmpl': output_path,
                'noplaylist': True,
                'quiet': False,
                'merge_output_format': 'mp4',  # 确保合并成 mp4
            }

            if auth_mode != "none":
                logger.info(f"YouTube 视频下载已自动加载登录态: {auth_mode}")

            _apply_proxy(ydl_opts)
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(video_url, download=True)
                video_id = info.get("id")
                video_path = os.path.join(output_dir, f"{video_id}.mp4")

        if not os.path.exists(video_path):
            raise FileNotFoundError(f"视频文件未找到: {video_path}")

        return video_path

    def download_subtitles(self, video_url: str, output_dir: str = None,
                           langs: List[str] = None) -> Optional[TranscriptResult]:
        """
        获取 YouTube 字幕（优先服务器端已登录浏览器会话，其次 youtube-transcript-api）。
        """
        if langs is None:
            langs = ['zh-Hans', 'zh', 'zh-CN', 'zh-TW', 'en', 'en-US', 'ja']

        video_id = extract_video_id(video_url, "youtube")
        fetcher = YouTubeSubtitleFetcher()
        print(
            f"尝试获取字幕，video_id={video_id}, langs={langs}"
        )
        return fetcher.fetch_subtitles(video_id, langs)
