"""
YouTube Storyboard 精灵图解析与裁切工具。

用于在浏览器导入 YouTube 字幕模式下，无需后端运行 yt-dlp 下载视频，
直接从 YouTube 静态 CDN（i.ytimg.com/sb/...）拉取故事板精灵图，
提供：
  1. 原片截图（*Screenshot-mm:ss 替换）
  2. 多模态视频理解抽帧拼图（GPTSource.video_img_urls）
"""

from __future__ import annotations

import base64
import io
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote, urlparse

import httpx
from PIL import Image, ImageDraw, ImageFont

from app.services.proxy_config_manager import ProxyConfigManager

logger = logging.getLogger(__name__)

ALLOWED_STORYBOARD_HOST = "i.ytimg.com"
ALLOWED_STORYBOARD_PREFIX = "/sb/"
MAX_STORYBOARD_SPEC_LENGTH = 8192
MAX_SHEETS_PER_TASK = 24


@dataclass(frozen=True)
class StoryboardLevel:
    level_index: int
    width: int
    height: int
    total_count: int
    cols: int
    rows: int
    interval_ms: int
    name_template: str
    sigh: str

    @property
    def frames_per_sheet(self) -> int:
        return self.cols * self.rows

    @property
    def pixels(self) -> int:
        return self.width * self.height


@dataclass(frozen=True)
class StoryboardSpec:
    base_url: str
    levels: Tuple[StoryboardLevel, ...]

    def best_level(self) -> StoryboardLevel:
        # 优先选择单帧像素面积最大的清晰度级别；面积相同取帧数更多的
        return max(self.levels, key=lambda lv: (lv.pixels, lv.total_count))

    def sheet_url(self, level: StoryboardLevel, sheet_index: int) -> str:
        name = level.name_template.replace("$M", str(sheet_index))
        url = self.base_url.replace("$L", str(level.level_index)).replace("$N", name)
        if level.sigh:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}sigh={quote(level.sigh, safe='-_.~!$')}"
        _validate_storyboard_url(url)
        return url


def _validate_storyboard_url(url: str) -> None:
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != ALLOWED_STORYBOARD_HOST
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.path.startswith(ALLOWED_STORYBOARD_PREFIX)
    ):
        raise ValueError("非法的 YouTube Storyboard 地址")


def parse_storyboard_spec(spec: str) -> StoryboardSpec:
    """解析 YouTube playerStoryboardSpecRenderer.spec 字符串。"""
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("Storyboard spec 为空")
    if len(spec) > MAX_STORYBOARD_SPEC_LENGTH:
        raise ValueError("Storyboard spec 过长")

    parts = spec.strip().split("|")
    if len(parts) < 2:
        raise ValueError("Storyboard spec 缺少清晰度层级")

    base_url = parts[0].strip()
    _validate_storyboard_url(base_url)

    levels: List[StoryboardLevel] = []
    for idx, raw_level in enumerate(parts[1:]):
        fields = raw_level.split("#")
        if len(fields) < 8:
            continue
        try:
            width = int(fields[0])
            height = int(fields[1])
            total_count = int(fields[2])
            cols = int(fields[3])
            rows = int(fields[4])
            interval_ms = int(fields[5])
            name_template = fields[6].strip()
            sigh = fields[7].strip()
        except ValueError:
            continue

        if width <= 0 or height <= 0 or total_count <= 0 or cols <= 0 or rows <= 0:
            continue
        if not name_template or not re.fullmatch(r"[A-Za-z0-9_$-]{1,32}", name_template):
            continue

        levels.append(
            StoryboardLevel(
                level_index=idx,
                width=width,
                height=height,
                total_count=total_count,
                cols=cols,
                rows=rows,
                interval_ms=max(interval_ms, 0),
                name_template=name_template,
                sigh=sigh,
            )
        )

    if not levels:
        raise ValueError("Storyboard spec 中没有有效的清晰度层级")

    return StoryboardSpec(base_url=base_url, levels=tuple(levels))


def timestamp_to_frame_index(
    timestamp_sec: float,
    duration_sec: float,
    level: StoryboardLevel,
) -> int:
    """把秒级时间戳映射到 Storyboard 中的帧索引。"""
    ts = max(0.0, float(timestamp_sec))
    if level.interval_ms > 0:
        idx = int(round((ts * 1000.0) / level.interval_ms))
    elif duration_sec > 0 and level.total_count > 1:
        idx = int(round((ts / float(duration_sec)) * (level.total_count - 1)))
    else:
        idx = 0
    return max(0, min(idx, level.total_count - 1))


class YouTubeStoryboardExtractor:
    """带精灵图内存缓存的 YouTube Storyboard 裁切器。"""

    def __init__(self, spec_str: str, duration_sec: float = 0.0, timeout: float = 15.0):
        self.spec = parse_storyboard_spec(spec_str)
        self.level = self.spec.best_level()
        self.duration_sec = max(0.0, float(duration_sec))
        self.timeout = timeout
        self._sheet_cache: Dict[int, Optional[Image.Image]] = {}

    def _get_proxy(self) -> Optional[str]:
        try:
            return ProxyConfigManager().get_proxy_url()
        except Exception:
            return None

    def _fetch_sheet(self, sheet_index: int) -> Optional[Image.Image]:
        if sheet_index in self._sheet_cache:
            return self._sheet_cache[sheet_index]
        if len(self._sheet_cache) >= MAX_SHEETS_PER_TASK:
            logger.warning("Storyboard 精灵图下载数量已达上限，跳过 sheet=%s", sheet_index)
            return None

        url = self.spec.sheet_url(self.level, sheet_index)
        proxy = self._get_proxy()
        try:
            with httpx.Client(timeout=self.timeout, proxy=proxy, follow_redirects=False) as client:
                resp = client.get(url)
                if resp.status_code != 200:
                    logger.warning("拉取 Storyboard 失败 (HTTP %s): %s", resp.status_code, url)
                    self._sheet_cache[sheet_index] = None
                    return None
                img = Image.open(io.BytesIO(resp.content)).convert("RGB")
                self._sheet_cache[sheet_index] = img
                return img
        except Exception as exc:
            logger.warning("下载 Storyboard 精灵图异常 (sheet=%s): %s", sheet_index, exc)
            self._sheet_cache[sheet_index] = None
            return None

    def extract_frame(self, timestamp_sec: float) -> Optional[Image.Image]:
        frame_idx = timestamp_to_frame_index(timestamp_sec, self.duration_sec, self.level)
        per_sheet = self.level.frames_per_sheet
        sheet_idx = frame_idx // per_sheet
        tile_idx = frame_idx % per_sheet
        row = tile_idx // self.level.cols
        col = tile_idx % self.level.cols

        sheet = self._fetch_sheet(sheet_idx)
        if sheet is None:
            return None

        left = col * self.level.width
        top = row * self.level.height
        right = min(left + self.level.width, sheet.width)
        bottom = min(top + self.level.height, sheet.height)
        if left >= sheet.width or top >= sheet.height or right <= left or bottom <= top:
            return None
        return sheet.crop((left, top, right, bottom))

    def save_screenshot(
        self,
        timestamp_sec: int,
        output_dir: str,
        video_id: str,
        idx: int,
    ) -> Optional[str]:
        """裁切并保存单张时间戳截图，返回落盘文件路径。"""
        frame = self.extract_frame(timestamp_sec)
        if frame is None:
            return None

        os.makedirs(output_dir, exist_ok=True)
        safe_vid = re.sub(r"[^A-Za-z0-9_-]", "", video_id)[:16] or "yt"
        # 适度放大低分辨率精灵图以提升 Markdown 阅读清晰度
        if frame.width < 480:
            scale = 480 / frame.width
            frame = frame.resize(
                (480, max(1, int(round(frame.height * scale)))),
                Image.Resampling.LANCZOS,
            )

        filename = f"yt_{safe_vid}_{idx:03d}_{int(max(0, timestamp_sec))}.jpg"
        target = Path(output_dir) / filename
        frame.save(target, format="JPEG", quality=90)
        return str(target)

    def build_vision_grids(
        self,
        interval_sec: int = 6,
        grid_size: Optional[List[int]] = None,
        max_grids: int = 12,
    ) -> List[str]:
        """生成与 VideoReader 格式一致的 base64 拼图网格，供视觉模型理解视频画面。"""
        if not grid_size or len(grid_size) < 2:
            cols, rows = 2, 2
        else:
            rows = max(1, min(int(grid_size[0]), 6))
            cols = max(1, min(int(grid_size[1]), 6))

        per_grid = cols * rows
        max_frames = per_grid * max_grids
        step = max(1, int(interval_sec or 6))

        duration = int(self.duration_sec)
        if duration <= 0 and self.level.interval_ms > 0:
            duration = int((self.level.total_count * self.level.interval_ms) / 1000)
        if duration <= 0:
            return []

        # 如果视频很长，自适应拉大采样步长以覆盖全片而非只看前几分钟
        estimated_frames = (duration // step) + 1
        if estimated_frames > max_frames:
            step = max(step, int(duration // max(max_frames - 1, 1)) + 1)

        timestamps = list(range(0, duration + 1, step))[:max_frames]
        tiles: List[Tuple[int, Image.Image]] = []
        for ts in timestamps:
            frame = self.extract_frame(ts)
            if frame is not None:
                tiles.append((ts, frame))

        if not tiles:
            return []

        unit_w = max(self.level.width, 320)
        unit_h = max(1, int(round(unit_w * self.level.height / self.level.width)))
        font = ImageFont.load_default()

        encoded_grids: List[str] = []
        for start in range(0, len(tiles), per_grid):
            group = tiles[start : start + per_grid]
            canvas = Image.new("RGB", (unit_w * cols, unit_h * rows), (255, 255, 255))
            for i, (ts, tile) in enumerate(group):
                resized = tile.resize((unit_w, unit_h), Image.Resampling.LANCZOS)
                draw = ImageDraw.Draw(resized)
                mm, ss = divmod(ts, 60)
                label = f"{mm:02d}:{ss:02d}"
                draw.rectangle([4, 4, 54, 20], fill=(0, 0, 0))
                draw.text((8, 6), label, fill="yellow", font=font)
                x = (i % cols) * unit_w
                y = (i // cols) * unit_h
                canvas.paste(resized, (x, y))

            buf = io.BytesIO()
            canvas.save(buf, format="JPEG", quality=82)
            encoded = base64.b64encode(buf.getvalue()).decode("ascii")
            encoded_grids.append(f"data:image/jpeg;base64,{encoded}")

        return encoded_grids
