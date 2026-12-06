"""
获取 YouTube 字幕。

优先路径：
  1. 当服务器端配置了浏览器登录态/Cookie（如挂载的 linuxserver/chrome 配置卷）时，
     优先使用 yt-dlp 带登录态拉取字幕（支持 json3 / vtt / srv3），绕过数据中心 IP
     在 youtube-transcript-api 上的 RequestBlocked 封禁；
  2. 若上述路径未拿到字幕，再回退到 youtube-transcript-api。
"""

from __future__ import annotations

import html
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from youtube_transcript_api import YouTubeTranscriptApi

from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.services.proxy_config_manager import ProxyConfigManager
from app.utils.logger import get_logger

logger = get_logger(__name__)

DEFAULT_LANGS = ["zh-Hans", "zh", "zh-CN", "zh-TW", "en", "en-US", "ja"]


def _clean_text(raw: str) -> str:
    text = html.unescape(raw or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_json3_subtitles(raw_text: str) -> List[TranscriptSegment]:
    data = json.loads(raw_text)
    events = data.get("events") or []
    segments: List[TranscriptSegment] = []
    for event in events:
        segs = event.get("segs")
        t_start_ms = event.get("tStartMs")
        if not isinstance(segs, list) or t_start_ms is None:
            continue
        text = _clean_text("".join(str(s.get("utf8") or "") for s in segs if isinstance(s, dict)))
        if not text:
            continue
        start = max(0.0, float(t_start_ms) / 1000.0)
        dur_ms = event.get("dDurationMs")
        end = start + max(0.0, float(dur_ms) / 1000.0) if dur_ms else start
        segments.append(TranscriptSegment(start=round(start, 3), end=round(end, 3), text=text))

    for i, seg in enumerate(segments):
        if seg.end <= seg.start:
            next_start = segments[i + 1].start if i + 1 < len(segments) else seg.start + 1.0
            seg.end = round(max(next_start, seg.start), 3)
    return segments


def _vtt_time_to_seconds(ts: str) -> float:
    parts = ts.strip().replace(",", ".").split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    return float(parts[0])


def _parse_vtt_subtitles(raw_text: str) -> List[TranscriptSegment]:
    segments: List[TranscriptSegment] = []
    blocks = re.split(r"\r?\n\r?\n+", raw_text.strip())
    last_text = ""
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        ts_idx = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if ts_idx is None:
            continue
        ts_match = re.search(
            r"(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3})\s*-->\s*(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3})",
            lines[ts_idx],
        )
        if not ts_match:
            continue
        start = _vtt_time_to_seconds(ts_match.group(1))
        end = _vtt_time_to_seconds(ts_match.group(2))
        text = _clean_text(" ".join(lines[ts_idx + 1 :]))
        if not text or text == last_text:
            continue
        last_text = text
        segments.append(TranscriptSegment(start=round(start, 3), end=round(max(end, start), 3), text=text))
    return segments


def _parse_xml_subtitles(raw_text: str) -> List[TranscriptSegment]:
    segments: List[TranscriptSegment] = []
    for match in re.finditer(r"<text\b([^>]*)>([\s\S]*?)</text>", raw_text, flags=re.IGNORECASE):
        attrs, body = match.group(1), match.group(2)
        text = _clean_text(body)
        if not text:
            continue
        start_m = re.search(r'\bstart="([^"]+)"', attrs)
        if not start_m:
            continue
        start = max(0.0, float(start_m.group(1)))
        dur_m = re.search(r'\bdur="([^"]+)"', attrs)
        dur = float(dur_m.group(1)) if dur_m else 0.0
        segments.append(TranscriptSegment(start=round(start, 3), end=round(start + max(0.0, dur), 3), text=text))

    if not segments:
        for match in re.finditer(r"<p\b([^>]*)>([\s\S]*?)</p>", raw_text, flags=re.IGNORECASE):
            attrs, body = match.group(1), match.group(2)
            text = _clean_text(body)
            if not text:
                continue
            t_m = re.search(r'\bt="(\d+)"', attrs)
            if not t_m:
                continue
            start = max(0.0, float(t_m.group(1)) / 1000.0)
            d_m = re.search(r'\bd="(\d+)"', attrs)
            dur = float(d_m.group(1)) / 1000.0 if d_m else 0.0
            segments.append(TranscriptSegment(start=round(start, 3), end=round(start + max(0.0, dur), 3), text=text))

    return segments


def _pick_ytdlp_track(
    subtitles: Dict[str, List[Dict[str, Any]]],
    auto_captions: Dict[str, List[Dict[str, Any]]],
    langs: List[str],
) -> Optional[Tuple[str, bool, List[Dict[str, Any]]]]:
    """按优先级从 yt-dlp 提取结果中选择最佳字幕轨（人工优先，自动其次，避开非首选的机翻轨）。"""
    def _match_lang(pool: Dict[str, List[Dict[str, Any]]], prefer_orig: bool = False) -> Optional[str]:
        if not pool:
            return None
        lower_map = {k.lower(): k for k in pool.keys()}
        # 优先精确匹配
        for lang in langs:
            lk = lang.lower()
            if lk in lower_map:
                return lower_map[lk]
            if prefer_orig and f"{lk}-orig" in lower_map:
                return lower_map[f"{lk}-orig"]
        # 其次前缀匹配（如 zh -> zh-Hans，但自动字幕避免匹配 zh-en 这类机翻轨）
        for lang in langs:
            prefix = lang.lower().split("-")[0]
            for key in pool.keys():
                kl = key.lower()
                if kl == prefix or kl.startswith(f"{prefix}-"):
                    if prefer_orig and "-" in kl and not kl.endswith("-orig") and kl not in {"zh-hans", "zh-hant", "zh-cn", "zh-tw", "en-us", "en-gb"}:
                        continue
                    return key
        return None

    manual_key = _match_lang(subtitles, prefer_orig=False)
    if manual_key:
        return manual_key, False, subtitles[manual_key]

    # 若人工字幕存在其他语言（如视频本身是其他语种），仍优先于机翻自动字幕
    if subtitles:
        first_manual = next(iter(subtitles.keys()))
        return first_manual, False, subtitles[first_manual]

    auto_key = _match_lang(auto_captions, prefer_orig=True)
    if auto_key:
        return auto_key, True, auto_captions[auto_key]

    # 兜底：选带有 -orig 后缀的原始自动字幕
    for key, tracks in auto_captions.items():
        if key.lower().endswith("-orig"):
            return key, True, tracks

    if auto_captions:
        first_auto = next(iter(auto_captions.keys()))
        return first_auto, True, auto_captions[first_auto]

    return None


class YouTubeSubtitleFetcher:
    """获取 YouTube 字幕：优先使用服务器端浏览器登录态（yt-dlp），回退 youtube-transcript-api。"""

    def __init__(self):
        self._proxy = ProxyConfigManager().get_proxy_url()
        if self._proxy:
            try:
                import requests
                session = requests.Session()
                session.proxies = {"http": self._proxy, "https": self._proxy}
                self._api = YouTubeTranscriptApi(http_client=session)
                logger.info(f"YouTube 字幕走代理: {self._proxy}")
            except Exception as e:
                logger.warning(f"为 youtube-transcript-api 注入代理失败，回退无代理: {e}")
                self._api = YouTubeTranscriptApi()
        else:
            self._api = YouTubeTranscriptApi()

    def _fetch_via_ytdlp_auth(self, video_id: str, langs: List[str]) -> Optional[TranscriptResult]:
        try:
            import yt_dlp
            from app.utils.youtube_auth import youtube_ytdlp_auth_context
        except Exception:
            return None

        with youtube_ytdlp_auth_context() as (auth_opts, auth_mode):
            if auth_mode == "none":
                return None

            ydl_opts: Dict[str, Any] = {
                **auth_opts,
                "skip_download": True,
                "ignore_no_formats_error": True,
                "writesubtitles": True,
                "writeautomaticsub": True,
                "noplaylist": True,
                "quiet": True,
            }
            if self._proxy:
                ydl_opts["proxy"] = self._proxy

            url = f"https://www.youtube.com/watch?v={video_id}"
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                    subtitles = info.get("subtitles") or {}
                    auto_captions = info.get("automatic_captions") or {}
                    picked = _pick_ytdlp_track(subtitles, auto_captions, langs)
                    if not picked:
                        logger.info(f"YouTube 视频 {video_id} 无可用字幕轨道（yt-dlp/{auth_mode}）")
                        return None

                    lang_code, is_auto, formats = picked
                    # 按格式优先级下载：json3 > srv3 > vtt > 任意
                    ext_rank = {"json3": 0, "srv3": 1, "vtt": 2, "ttml": 3}
                    ordered_formats = sorted(
                        [f for f in formats if f.get("url")],
                        key=lambda f: ext_rank.get(str(f.get("ext") or "").lower(), 99),
                    )
                    for fmt in ordered_formats:
                        sub_url = fmt["url"]
                        ext = str(fmt.get("ext") or "").lower()
                        try:
                            resp = ydl.urlopen(sub_url)
                            raw_body = resp.read().decode("utf-8", errors="replace")
                        except Exception as dl_err:
                            logger.warning(f"下载 YouTube 字幕轨失败 ({lang_code}/{ext}): {dl_err}")
                            continue
                        if not raw_body.strip():
                            continue

                        if ext == "json3" or raw_body.lstrip().startswith("{"):
                            segments = _parse_json3_subtitles(raw_body)
                        elif ext == "vtt" or raw_body.lstrip().startswith("WEBVTT"):
                            segments = _parse_vtt_subtitles(raw_body)
                        else:
                            segments = _parse_xml_subtitles(raw_body)

                        if segments:
                            full_text = " ".join(seg.text for seg in segments)
                            logger.info(
                                f"通过 yt-dlp ({auth_mode}) 成功获取 YouTube 字幕: "
                                f"lang={lang_code}, auto={is_auto}, ext={ext}, 共 {len(segments)} 段"
                            )
                            return TranscriptResult(
                                language=lang_code,
                                full_text=full_text,
                                segments=segments,
                                raw={
                                    "source": "yt_dlp_browser_auth",
                                    "auth_mode": auth_mode,
                                    "language_code": lang_code,
                                    "is_generated": is_auto,
                                    "ext": ext,
                                },
                            )
            except Exception as exc:
                logger.warning(f"通过 yt-dlp ({auth_mode}) 获取 YouTube 字幕失败: {exc}")
                return None

        return None

    def fetch_subtitles(
        self,
        video_id: str,
        langs: Optional[List[str]] = None,
    ) -> Optional[TranscriptResult]:
        if langs is None:
            langs = list(DEFAULT_LANGS)

        # 1. 优先走服务器端已登录浏览器会话（yt-dlp），彻底规避机房 IP 在 transcript-api 上的 RequestBlocked
        ytdlp_result = self._fetch_via_ytdlp_auth(video_id, langs)
        if ytdlp_result and ytdlp_result.segments:
            return ytdlp_result

        # 2. 回退到 youtube-transcript-api
        try:
            transcript_list = self._api.list(video_id)

            available = []
            for t in transcript_list:
                available.append(
                    f"{t.language_code}({'auto' if t.is_generated else 'manual'})"
                )
            logger.info(f"可用字幕轨道: {', '.join(available)}")

            transcript = None
            try:
                transcript = transcript_list.find_manually_created_transcript(langs)
                logger.info(f"选中人工字幕: {transcript.language_code} ({transcript.language})")
            except Exception:
                try:
                    transcript = transcript_list.find_generated_transcript(langs)
                    logger.info(f"选中自动字幕: {transcript.language_code} ({transcript.language})")
                except Exception:
                    for t in transcript_list:
                        transcript = t
                        source = "auto" if t.is_generated else "manual"
                        logger.info(f"使用首个可用字幕: {t.language_code} ({source})")
                        break

            if not transcript:
                logger.info(f"YouTube 视频 {video_id} 没有任何可用字幕")
                return None

            fetched = transcript.fetch()
            segments = []
            for snippet in fetched:
                text = snippet.get("text", "").strip() if isinstance(snippet, dict) else getattr(snippet, "text", str(snippet)).strip()
                if not text:
                    continue
                start = snippet.get("start", 0) if isinstance(snippet, dict) else getattr(snippet, "start", 0)
                duration = snippet.get("duration", 0) if isinstance(snippet, dict) else getattr(snippet, "duration", 0)
                segments.append(TranscriptSegment(
                    start=float(start),
                    end=float(start) + float(duration),
                    text=text,
                ))

            if not segments:
                logger.warning(f"YouTube 字幕内容为空: {video_id}")
                return None

            full_text = " ".join(seg.text for seg in segments)
            logger.info(f"成功获取 YouTube 字幕，共 {len(segments)} 段")

            return TranscriptResult(
                language=transcript.language_code,
                full_text=full_text,
                segments=segments,
                raw={
                    "source": "youtube_transcript_api",
                    "language": transcript.language,
                    "language_code": transcript.language_code,
                    "is_generated": transcript.is_generated,
                },
            )

        except Exception as e:
            logger.warning(f"YouTube 字幕获取失败: {e}")
            return None
