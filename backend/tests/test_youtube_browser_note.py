"""
Tests for YouTube Storyboard parsing, screenshot cropping, vision grids,
YouTubeBrowserRequest validation, and end-to-end NoteGenerator browser flow
(without invoking server-side yt-dlp).
"""

import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import types
import unittest
from dataclasses import dataclass, field
from enum import Enum
from unittest.mock import MagicMock, patch

from PIL import Image
from pydantic import ValidationError

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {rel_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _install_minimal_package_stubs():
    """Avoid triggering backend/app/__init__.py eager imports when yt_dlp isn't installed."""
    if "app" not in sys.modules:
        app_pkg = types.ModuleType("app")
        app_pkg.__path__ = [str(ROOT / "app")]
        sys.modules["app"] = app_pkg
    for sub in ("utils", "validators", "services", "routers", "models", "enmus", "exceptions", "db", "downloaders", "gpt", "transcriber"):
        full = f"app.{sub}"
        if full not in sys.modules:
            pkg = types.ModuleType(full)
            pkg.__path__ = [str(ROOT / "app" / sub)]
            sys.modules[full] = pkg
    if "app.services.proxy_config_manager" not in sys.modules:
        proxy_mod = types.ModuleType("app.services.proxy_config_manager")

        class _ProxyConfigManager:
            def get_proxy_url(self):
                return None

        proxy_mod.ProxyConfigManager = _ProxyConfigManager
        sys.modules["app.services.proxy_config_manager"] = proxy_mod


_install_minimal_package_stubs()
url_parser_mod = _load_module("app.utils.url_parser", "app/utils/url_parser.py")
validator_mod = _load_module("app.validators.video_url_validator", "app/validators/video_url_validator.py")
storyboard_mod = _load_module("app.utils.youtube_storyboard", "app/utils/youtube_storyboard.py")

extract_video_id = url_parser_mod.extract_video_id
is_supported_video_url = validator_mod.is_supported_video_url
parse_storyboard_spec = storyboard_mod.parse_storyboard_spec
timestamp_to_frame_index = storyboard_mod.timestamp_to_frame_index
YouTubeStoryboardExtractor = storyboard_mod.YouTubeStoryboardExtractor


SAMPLE_SPEC = (
    "https://i.ytimg.com/sb/jNQXAC9IVRw/storyboard3_L$L/$N.jpg?sqp=abc"
    "|48#27#10#5#2#0#default#rs$sig0"
    "|160#90#8#2#2#5000#M$M#rs$sig1"
)


def _make_sprite_jpeg(cols: int = 2, rows: int = 2, w: int = 160, h: int = 90) -> bytes:
    """Create a 2x2 colored sprite sheet so each cropped tile has a distinct RGB color."""
    colors = [
        (220, 40, 40),   # tile 0 (0s): red
        (40, 200, 40),   # tile 1 (5s): green
        (40, 60, 220),   # tile 2 (10s): blue
        (230, 210, 30),  # tile 3 (15s): yellow
    ]
    sheet = Image.new("RGB", (cols * w, rows * h), (0, 0, 0))
    for idx, color in enumerate(colors[: cols * rows]):
        r = idx // cols
        c = idx % cols
        tile = Image.new("RGB", (w, h), color)
        sheet.paste(tile, (c * w, r * h))
    buf = io.BytesIO()
    sheet.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


class YouTubeUrlSupportTest(unittest.TestCase):
    def test_supports_watch_shorts_live_and_short_links(self):
        urls = [
            "https://www.youtube.com/watch?v=jNQXAC9IVRw",
            "https://www.youtube.com/watch?list=PL123&v=jNQXAC9IVRw",
            "https://m.youtube.com/watch?v=jNQXAC9IVRw",
            "https://www.youtube.com/shorts/jNQXAC9IVRw",
            "https://www.youtube.com/live/jNQXAC9IVRw",
            "https://youtu.be/jNQXAC9IVRw",
        ]
        for url in urls:
            self.assertTrue(is_supported_video_url(url), url)
            self.assertEqual(extract_video_id(url, "youtube"), "jNQXAC9IVRw", url)


class YouTubeStoryboardTest(unittest.TestCase):
    def test_parses_spec_selects_highest_res_and_builds_sheet_url(self):
        spec = parse_storyboard_spec(SAMPLE_SPEC)
        best = spec.best_level()
        self.assertEqual(best.level_index, 1)
        self.assertEqual((best.width, best.height), (160, 90))
        url = spec.sheet_url(best, 0)
        self.assertEqual(
            url,
            "https://i.ytimg.com/sb/jNQXAC9IVRw/storyboard3_L1/M0.jpg?sqp=abc&sigh=rs$sig1",
        )

    def test_rejects_non_ytimg_or_non_https_ssrf_specs(self):
        bad_specs = [
            "http://i.ytimg.com/sb/jNQXAC9IVRw/storyboard3_L$L/$N.jpg|160#90#4#2#2#5000#M$M#sig",
            "https://evil.example/sb/jNQXAC9IVRw/storyboard3_L$L/$N.jpg|160#90#4#2#2#5000#M$M#sig",
            "https://i.ytimg.com/vi/jNQXAC9IVRw/hqdefault.jpg|160#90#4#2#2#5000#M$M#sig",
            "https://user:pass@i.ytimg.com/sb/x/storyboard3_L$L/$N.jpg|160#90#4#2#2#5000#M$M#sig",
        ]
        for bad in bad_specs:
            with self.assertRaises(ValueError):
                parse_storyboard_spec(bad)

    def test_timestamp_mapping_fixed_and_zero_interval(self):
        spec = parse_storyboard_spec(SAMPLE_SPEC)
        lv0, lv1 = spec.levels
        self.assertEqual(timestamp_to_frame_index(10.0, 40.0, lv1), 2)
        self.assertEqual(timestamp_to_frame_index(999.0, 40.0, lv1), 7)
        self.assertEqual(timestamp_to_frame_index(20.0, 40.0, lv0), 4)

    def test_crops_exact_tile_and_builds_vision_grids(self):
        jpeg_bytes = _make_sprite_jpeg()
        extractor = YouTubeStoryboardExtractor(SAMPLE_SPEC, duration_sec=20.0)

        with patch.object(
            extractor,
            "_fetch_sheet",
            return_value=Image.open(io.BytesIO(jpeg_bytes)).convert("RGB"),
        ):
            with tempfile.TemporaryDirectory() as tmpdir:
                out_path = extractor.save_screenshot(10, tmpdir, "jNQXAC9IVRw", 0)
                self.assertIsNotNone(out_path)
                saved = Image.open(out_path)
                self.assertGreaterEqual(saved.width, 480)
                r, g, b = saved.getpixel((saved.width // 2, saved.height // 2))
                self.assertGreater(b, 180)
                self.assertLess(r, 80)

            grids = extractor.build_vision_grids(interval_sec=5, grid_size=[2, 2])
            self.assertGreaterEqual(len(grids), 1)
            self.assertTrue(grids[0].startswith("data:image/jpeg;base64,"))


def _load_note_service_and_router():
    """Load real backend/app/services/note.py & routers/note.py with stubbed optional deps."""
    for mod_name in ("yt_dlp", "ffmpeg"):
        if mod_name not in sys.modules:
            sys.modules[mod_name] = types.ModuleType(mod_name)

    _load_module("app.utils.note_helper", "app/utils/note_helper.py")
    _load_module("app.utils.screenshot_marker", "app/utils/screenshot_marker.py")
    _load_module("app.enmus.note_enums", "app/enmus/note_enums.py")
    _load_module("app.enmus.task_status_enums", "app/enmus/task_status_enums.py")
    _load_module("app.enmus.exception", "app/enmus/exception.py")
    _load_module("app.models.audio_model", "app/models/audio_model.py")
    _load_module("app.models.transcriber_model", "app/models/transcriber_model.py")
    _load_module("app.models.notes_model", "app/models/notes_model.py")
    _load_module("app.models.gpt_model", "app/models/gpt_model.py")
    _load_module("app.models.model_config", "app/models/model_config.py")

    def _stub(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m
        return m

    class _BaseErr(Exception):
        def __init__(self, code=None, message=""):
            super().__init__(message)
            self.code = code
            self.message = message

    _stub("app.exceptions.note", NoteError=_BaseErr)
    _stub("app.exceptions.provider", ProviderError=_BaseErr)
    _stub("app.db.video_task_dao", delete_task_by_video=lambda **kw: 0, insert_video_task=lambda **kw: None, get_task_by_video=lambda *a, **kw: None)
    _stub("app.downloaders.base", Downloader=object)
    _stub("app.downloaders.bilibili_downloader", BilibiliDownloader=object)
    _stub("app.downloaders.douyin_downloader", DouyinDownloader=object)
    _stub("app.downloaders.local_downloader", LocalDownloader=object)
    _stub("app.downloaders.youtube_downloader", YoutubeDownloader=object)
    _stub("app.gpt.base", GPT=object)
    _stub("app.gpt.gpt_factory", GPTFactory=object)
    _stub("app.services.constant", SUPPORT_PLATFORM_MAP={})
    _stub("app.services.provider", ProviderService=object)
    _stub("app.services.task_serial_executor", task_serial_executor=MagicMock())
    _stub("app.services.transcriber_config_manager", TranscriberConfigManager=type("TCM", (), {
        "get_whisper_model_size": lambda self: "base",
        "get_transcriber_type": lambda self: "fast-whisper",
        "is_model_ready": lambda self: {"ready": True},
    }))
    _stub("app.transcriber.base", Transcriber=object)
    _stub("app.transcriber.transcriber_provider", get_transcriber=lambda **kw: None, _transcribers={})
    _stub("app.utils.status_code", StatusCode=object)
    _stub("app.utils.video_helper", generate_screenshot=lambda *a, **kw: "")
    _stub("app.utils.video_reader", VideoReader=object)
    _stub("app.utils.response", ResponseWrapper=type("R", (), {
        "success": staticmethod(lambda data=None, msg="ok": {"code": 0, "msg": msg, "data": data}),
        "error": staticmethod(lambda msg="err", code=500, data=None: {"code": code, "msg": msg, "data": data}),
    }))

    note_service = _load_module("app.services.note", "app/services/note.py")
    note_router = _load_module("app.routers.note", "app/routers/note.py")
    return note_service, note_router


class YouTubeBrowserFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.note_service, cls.note_router = _load_note_service_and_router()

    def _base_payload(self, **overrides):
        payload = {
            "video_url": "https://www.youtube.com/watch?v=jNQXAC9IVRw",
            "platform": "youtube",
            "quality": "medium",
            "model_name": "gpt-4o",
            "provider_id": "openai",
            "format": ["toc", "summary", "screenshot", "link"],
            "screenshot": True,
            "link": True,
            "video_understanding": True,
            "video_interval": 5,
            "grid_size": [2, 2],
            "video_id": "jNQXAC9IVRw",
            "title": "Me at the zoo",
            "duration": 20.0,
            "uploader": "jawed",
            "description": "First video on YouTube",
            "tags": ["zoo", "elephants"],
            "cover_url": "https://i.ytimg.com/vi/jNQXAC9IVRw/hqdefault.jpg",
            "storyboard_spec": SAMPLE_SPEC,
            "prefetched_transcript": {
                "language": "en",
                "segments": [
                    {"start": 0.0, "end": 5.0, "text": "All right, so here we are in front of the elephants."},
                    {"start": 5.0, "end": 12.0, "text": "The cool thing about these guys is that they have really long trunks."},
                ],
            },
        }
        payload.update(overrides)
        return payload

    def test_request_allows_all_features_and_preserves_language(self):
        req = self.note_router.YouTubeBrowserRequest(**self._base_payload())
        self.assertTrue(req.screenshot)
        self.assertTrue(req.video_understanding)
        self.assertEqual(req.prefetched_transcript["language"], "en")
        self.assertEqual(req.uploader, "jawed")
        self.assertEqual(req.tags, ["zoo", "elephants"])
        self.assertEqual(req.storyboard_spec, SAMPLE_SPEC)

    def test_request_rejects_mismatched_url_and_ssrf_storyboard(self):
        with self.assertRaises(ValidationError):
            self.note_router.YouTubeBrowserRequest(
                **self._base_payload(video_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ")
            )
        with self.assertRaises(ValidationError):
            self.note_router.YouTubeBrowserRequest(
                **self._base_payload(storyboard_spec="https://evil.example/sb/x|160#90#4#2#2#5000#M$M#sig")
            )

    def test_note_generator_runs_full_youtube_browser_pipeline_without_ytdlp(self):
        jpeg_bytes = _make_sprite_jpeg()
        captured_sources = []

        class _FakeGPT:
            def summarize(self, source):
                captured_sources.append(source)
                return "# Me at the zoo\n\n*Screenshot-00:10\n\nDetails *Content-[00:10]"

        class _ExplodingDownloader:
            def download(self, *a, **kw):
                raise AssertionError("yt-dlp download must NOT be called for youtube_browser_video")

            def download_video(self, *a, **kw):
                raise AssertionError("yt-dlp download_video must NOT be called for youtube_browser_video")

            def download_subtitles(self, *a, **kw):
                raise AssertionError("download_subtitles must NOT be called when transcript cached")

        with tempfile.TemporaryDirectory() as tmpdir:
            note_dir = pathlib.Path(tmpdir) / "notes"
            shot_dir = pathlib.Path(tmpdir) / "shots"
            note_dir.mkdir()
            shot_dir.mkdir()
            task_id = "test-yt-browser-1"

            with (
                patch.object(self.note_router, "NOTE_OUTPUT_DIR", str(note_dir)),
                patch.object(self.note_service, "NOTE_OUTPUT_DIR", note_dir),
                patch.object(self.note_service, "IMAGE_OUTPUT_DIR", str(shot_dir)),
                patch.object(self.note_service, "IMAGE_BASE_URL", "/static/screenshots"),
                patch.object(
                    YouTubeStoryboardExtractor,
                    "_fetch_sheet",
                    return_value=Image.open(io.BytesIO(jpeg_bytes)).convert("RGB"),
                ),
            ):
                req = self.note_router.YouTubeBrowserRequest(**self._base_payload())
                youtube_video = req.model_dump(
                    include={"video_id", "title", "duration", "uploader", "description", "tags", "cover_url", "storyboard_spec"}
                )
                self.note_router._persist_prefetched_transcript(task_id, req.prefetched_transcript, youtube_video)

                gen = self.note_service.NoteGenerator()
                gen._get_downloader = lambda platform: _ExplodingDownloader()
                gen._get_gpt = lambda model_name, provider_id: _FakeGPT()

                result = gen.generate(
                    video_url=req.video_url,
                    platform="youtube",
                    quality=req.quality,
                    task_id=task_id,
                    model_name=req.model_name,
                    provider_id=req.provider_id,
                    link=True,
                    screenshot=True,
                    _format=["toc", "summary", "screenshot", "link"],
                    video_understanding=True,
                    video_interval=5,
                    grid_size=[2, 2],
                )

                self.assertIsNotNone(result)
                self.assertEqual(len(captured_sources), 1)
                self.assertGreaterEqual(len(captured_sources[0].video_img_urls), 1)
                self.assertTrue(captured_sources[0].video_img_urls[0].startswith("data:image/jpeg;base64,"))
                self.assertEqual(captured_sources[0].tags, ["zoo", "elephants"])

                # Screenshot marker replaced with generated storyboard image on disk
                self.assertIn("![](/static/screenshots/yt_jNQXAC9IVRw_000_10.jpg)", result.markdown)
                self.assertNotIn("*Screenshot-00:10", result.markdown)
                self.assertTrue((shot_dir / "yt_jNQXAC9IVRw_000_10.jpg").exists())

                # Timestamp jump link replaced
                self.assertIn("[原片 @ 00:10](https://www.youtube.com/watch?v=jNQXAC9IVRw&t=10s)", result.markdown)

                # Rich audio metadata cached for RAG chat
                cached_audio = json.loads((note_dir / f"{task_id}_audio.json").read_text(encoding="utf-8"))
                self.assertEqual(cached_audio["raw_info"]["uploader"], "jawed")
                self.assertEqual(cached_audio["raw_info"]["tags"], ["zoo", "elephants"])

    def test_degrades_gracefully_when_storyboard_missing(self):
        captured_sources = []

        class _FakeGPT:
            def summarize(self, source):
                captured_sources.append(source)
                return "# No storyboard\n\nSummary text"

        with tempfile.TemporaryDirectory() as tmpdir:
            note_dir = pathlib.Path(tmpdir) / "notes"
            note_dir.mkdir()
            task_id = "test-yt-no-sb"

            with (
                patch.object(self.note_router, "NOTE_OUTPUT_DIR", str(note_dir)),
                patch.object(self.note_service, "NOTE_OUTPUT_DIR", note_dir),
            ):
                req = self.note_router.YouTubeBrowserRequest(**self._base_payload(storyboard_spec=None))
                youtube_video = req.model_dump(
                    include={"video_id", "title", "duration", "uploader", "description", "tags", "cover_url", "storyboard_spec"}
                )
                self.note_router._persist_prefetched_transcript(task_id, req.prefetched_transcript, youtube_video)

                gen = self.note_service.NoteGenerator()
                gen._get_downloader = lambda platform: object()
                gen._get_gpt = lambda model_name, provider_id: _FakeGPT()

                result = gen.generate(
                    video_url=req.video_url,
                    platform="youtube",
                    quality=req.quality,
                    task_id=task_id,
                    model_name=req.model_name,
                    provider_id=req.provider_id,
                    link=True,
                    screenshot=True,
                    _format=["screenshot", "link"],
                    video_understanding=True,
                )

                self.assertIsNotNone(result)
                self.assertFalse(captured_sources[0].screenshot)
                self.assertNotIn("screenshot", captured_sources[0]._format)
                self.assertEqual(captured_sources[0].video_img_urls, [])


if __name__ == "__main__":
    unittest.main()
