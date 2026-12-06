"""Tests for server-side YouTube auto browser auth and yt-dlp subtitle parsing."""

import importlib.util
import os
import pathlib
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {rel_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _install_stubs():
    if "app" not in sys.modules:
        pkg = types.ModuleType("app")
        pkg.__path__ = [str(ROOT / "app")]
        sys.modules["app"] = pkg
    for sub in ("utils", "services", "models", "downloaders"):
        full = f"app.{sub}"
        if full not in sys.modules:
            p = types.ModuleType(full)
            p.__path__ = [str(ROOT / "app" / sub)]
            sys.modules[full] = p
    if "youtube_transcript_api" not in sys.modules:
        yt_api = types.ModuleType("youtube_transcript_api")
        yt_api.YouTubeTranscriptApi = object
        sys.modules["youtube_transcript_api"] = yt_api
    if "app.utils.logger" not in sys.modules:
        import logging
        lmod = types.ModuleType("app.utils.logger")
        lmod.get_logger = logging.getLogger
        sys.modules["app.utils.logger"] = lmod
    if "app.services.proxy_config_manager" not in sys.modules:
        pmod = types.ModuleType("app.services.proxy_config_manager")
        pmod.ProxyConfigManager = type("PCM", (), {"get_proxy_url": lambda self: None})
        sys.modules["app.services.proxy_config_manager"] = pmod
    _load_module("app.models.transcriber_model", "app/models/transcriber_model.py")


_install_stubs()
youtube_auth = _load_module("app.utils.youtube_auth", "app/utils/youtube_auth.py")
youtube_subtitle = _load_module("app.downloaders.youtube_subtitle", "app/downloaders/youtube_subtitle.py")


class YouTubeServerAuthTest(unittest.TestCase):
    def test_snapshots_chrome_profile_to_temp_dir_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            profile = pathlib.Path(tmpdir) / "google-chrome"
            (profile / "Default").mkdir(parents=True)
            (profile / "Local State").write_text('{"os_crypt":{}}', encoding="utf-8")
            (profile / "Default" / "Cookies").write_bytes(b"sqlite-data")

            with patch.dict(os.environ, {"YOUTUBE_COOKIES_FROM_BROWSER": f"chrome:{profile}"}):
                with youtube_auth.youtube_ytdlp_auth_context() as (opts, mode):
                    self.assertIn("cookiesfrombrowser", opts)
                    browser, snap_path, _, _ = opts["cookiesfrombrowser"]
                    self.assertEqual(browser, "chrome")
                    self.assertTrue(mode.startswith("browser:chrome:"))
                    self.assertNotEqual(snap_path, str(profile))
                    self.assertTrue((pathlib.Path(snap_path) / "Default" / "Cookies").is_file())
                    self.assertTrue((pathlib.Path(snap_path) / "Local State").is_file())
                    captured_snap = snap_path

                # Ephemeral snapshot must be cleaned up after context exits
                self.assertFalse(pathlib.Path(captured_snap).exists())

    def test_falls_back_to_cookie_file_env(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cookie_file = pathlib.Path(tmpdir) / "cookies.txt"
            cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
            with (
                patch.object(youtube_auth, "AUTO_BROWSER_CANDIDATES", ()),
                patch.dict(os.environ, {"YOUTUBE_COOKIES_FROM_BROWSER": "", "YOUTUBE_COOKIE_FILE": str(cookie_file)}),
            ):
                with youtube_auth.youtube_ytdlp_auth_context() as (opts, mode):
                    self.assertEqual(opts.get("cookiefile"), str(cookie_file))
                    self.assertTrue(mode.startswith("cookiefile:"))


class YouTubeYtdlpSubtitleParsingTest(unittest.TestCase):
    def test_picks_manual_zh_over_auto_translated_tracks(self):
        subs = {
            "ar": [{"ext": "json3", "url": "https://example/ar"}],
            "zh": [{"ext": "json3", "url": "https://example/zh"}],
            "en-US": [{"ext": "json3", "url": "https://example/en"}],
        }
        auto = {
            "zh-ar": [{"ext": "json3", "url": "https://example/zh-ar"}],
            "en-orig": [{"ext": "json3", "url": "https://example/en-orig"}],
        }
        picked = youtube_subtitle._pick_ytdlp_track(subs, auto, youtube_subtitle.DEFAULT_LANGS)
        self.assertIsNotNone(picked)
        lang, is_auto, _ = picked
        self.assertEqual(lang, "zh")
        self.assertFalse(is_auto)

    def test_avoids_machine_translated_auto_captions_when_orig_exists(self):
        auto = {
            "zh-ar": [{"ext": "json3", "url": "https://example/zh-ar"}],
            "en-orig": [{"ext": "json3", "url": "https://example/en-orig"}],
        }
        picked = youtube_subtitle._pick_ytdlp_track({}, auto, youtube_subtitle.DEFAULT_LANGS)
        self.assertIsNotNone(picked)
        lang, is_auto, _ = picked
        self.assertEqual(lang, "en-orig")
        self.assertTrue(is_auto)

    def test_parses_json3_and_vtt_subtitles(self):
        json3 = '{"events":[{"tStartMs":1000,"dDurationMs":2000,"segs":[{"utf8":"你好 &amp; 世界"}]},{"tStartMs":3500,"segs":[{"utf8":"第二句"}]}]}'
        segs = youtube_subtitle._parse_json3_subtitles(json3)
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[0].text, "你好 & 世界")
        self.assertEqual(segs[0].start, 1.0)
        self.assertEqual(segs[0].end, 3.0)

        vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:03.500\nHello <b>world</b>\n\n00:00:04.000 --> 00:00:06.000\nSecond cue\n"
        vsegs = youtube_subtitle._parse_vtt_subtitles(vtt)
        self.assertEqual(len(vsegs), 2)
        self.assertEqual(vsegs[0].text, "Hello world")
        self.assertEqual(vsegs[1].start, 4.0)


if __name__ == "__main__":
    unittest.main()
