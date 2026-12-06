"""
服务器端 YouTube 免 Cookie 管理认证辅助模块。

自动读取服务器侧持久化浏览器（如 linuxserver/chrome 容器挂载的只读配置卷）中的
最新 Chrome/Chromium 登录态，每次请求前将 Cookies 数据库拍一份临时只读快照交给
yt-dlp（cookiesfrombrowser），避免：
  1. 手动导出/定期刷新 cookies.txt
  2. 只读挂载卷或运行中 Chrome 造成的 SQLite 锁/只读报错
  3. 仅依赖外部浏览器扩展才能处理 YouTube 链接的限制

优先级：
  1. 环境变量 YOUTUBE_COOKIES_FROM_BROWSER（如 chrome:/youtube-chrome/.config/google-chrome）
  2. 自动探测常见挂载路径（/youtube-chrome/.config/google-chrome 等）
  3. 环境变量 YOUTUBE_COOKIE_FILE（Netscape cookies.txt）
  4. CookieConfigManager().get("youtube")（后台页面填写的 Cookie）
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Dict, Iterator, Optional, Tuple

logger = logging.getLogger(__name__)

AUTO_BROWSER_CANDIDATES: Tuple[Tuple[str, str], ...] = (
    ("chrome", "/youtube-chrome/.config/google-chrome"),
    ("chromium", "/youtube-chrome/.config/chromium"),
    ("chrome", "/config/.config/google-chrome"),
    ("chromium", "/config/.config/chromium"),
)

AUTH_COOKIE_NAMES = frozenset({
    "SAPISID",
    "__Secure-1PSID",
    "__Secure-3PSID",
    "__Secure-1PAPISID",
    "__Secure-3PAPISID",
    "LOGIN_INFO",
})


def _find_cookie_db(profile_dir: Path) -> Optional[Path]:
    for rel in ("Default/Cookies", "Cookies", "Default/Network/Cookies"):
        candidate = profile_dir / rel
        if candidate.is_file():
            return candidate
    return None


def discover_browser_profile() -> Optional[Tuple[str, Path]]:
    """探测可用的服务器端浏览器用户目录。"""
    configured = (os.getenv("YOUTUBE_COOKIES_FROM_BROWSER") or "").strip()
    if configured:
        if ":" in configured:
            browser, raw_path = configured.split(":", 1)
            browser = browser.strip().lower() or "chrome"
            path = Path(raw_path.strip())
            if _find_cookie_db(path):
                return browser, path
            logger.warning("YOUTUBE_COOKIES_FROM_BROWSER 路径下未找到 Cookies 数据库: %s", path)
            return None
        return configured.lower(), Path("")

    for browser, raw_path in AUTO_BROWSER_CANDIDATES:
        path = Path(raw_path)
        if _find_cookie_db(path):
            return browser, path
    return None


def _snapshot_chrome_profile(profile_dir: Path, dest_dir: Path) -> Path:
    """将 Chrome 的 Local State 与 Cookies 相关文件复制到临时目录，避免 SQLite 锁或只读挂载报错。"""
    local_state = profile_dir / "Local State"
    if local_state.is_file():
        shutil.copy2(local_state, dest_dir / "Local State")

    cookie_db = _find_cookie_db(profile_dir)
    if cookie_db is None:
        raise FileNotFoundError(f"未在 {profile_dir} 下找到 Chrome Cookies 数据库")

    rel_parent = cookie_db.parent.relative_to(profile_dir)
    target_parent = dest_dir / rel_parent
    target_parent.mkdir(parents=True, exist_ok=True)

    for suffix in ("", "-journal", "-wal", "-shm"):
        src = cookie_db.parent / f"{cookie_db.name}{suffix}"
        if src.is_file():
            shutil.copy2(src, target_parent / src.name)

    return dest_dir


def _write_netscape_cookies_from_header(
    cookie_header: str,
    target_path: Path,
    domain: str = ".youtube.com",
) -> Path:
    """将 name=value; name2=value2 形式的 Cookie 字符串转成 Netscape 格式文件供 yt-dlp 使用。"""
    lines = ["# Netscape HTTP Cookie File"]
    for part in cookie_header.split(";"):
        item = part.strip()
        if "=" not in item:
            continue
        name, value = item.split("=", 1)
        name = name.strip()
        value = value.strip()
        if not name:
            continue
        lines.append(f"{domain}\tTRUE\t/\tTRUE\t2147483647\t{name}\t{value}")
    target_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target_path


def _detect_js_runtime_opts() -> Dict[str, object]:
    """检测可用 JS 运行时（deno/node），自动启用 yt-dlp EJS 解密 YouTube n-challenge。"""
    opts: Dict[str, object] = {}
    runtimes: Dict[str, Dict[str, str]] = {}
    for name in ("deno", "node"):
        binary = shutil.which(name)
        if binary:
            runtimes[name] = {"path": binary}
    if runtimes:
        opts["js_runtimes"] = runtimes
        # 允许 yt-dlp 在内置脚本过期时拉取最新 challenge solver
        opts["remote_components"] = ["ejs:github"]
    return opts


@contextlib.contextmanager
def youtube_ytdlp_auth_context(platform: str = "youtube") -> Iterator[Tuple[Dict[str, object], str]]:
    """
    构建带浏览器登录态与 JS 运行时配置的 yt-dlp 参数字典，并在退出时清理临时快照。

    支持多平台（默认 youtube，也支持 douyin 等复用同一服务器端 Chrome 登录态）。

    Yields:
        (ydl_auth_opts, auth_mode)
    """
    opts: Dict[str, object] = _detect_js_runtime_opts()
    tmp_dir: Optional[tempfile.TemporaryDirectory] = None
    auth_mode = "none"
    cookie_domain = f".{platform}.com"

    try:
        # 非 YouTube 平台（如抖音）：如果用户在 BiliNote 后台手动配置了该平台 Cookie，优先使用；
        # 否则自动复用服务器端持久化 Chrome 浏览器中的登录态。
        if platform != "youtube":
            try:
                from app.services.cookie_manager import CookieConfigManager

                raw_platform_cookie = CookieConfigManager().get(platform)
            except Exception:
                raw_platform_cookie = None

            if raw_platform_cookie and raw_platform_cookie.strip():
                tmp_dir = tempfile.TemporaryDirectory(prefix=f"{platform}_cookie_file_")
                cookie_path = _write_netscape_cookies_from_header(
                    raw_platform_cookie.strip(),
                    Path(tmp_dir.name) / "cookies.txt",
                    domain=cookie_domain,
                )
                opts["cookiefile"] = str(cookie_path)
                auth_mode = f"cookie_manager:{platform}"
                yield opts, auth_mode
                return

        discovered = discover_browser_profile()
        if discovered is not None:
            browser, profile_dir = discovered
            if str(profile_dir):
                tmp_dir = tempfile.TemporaryDirectory(prefix=f"{platform}_browser_profile_")
                snap = _snapshot_chrome_profile(profile_dir, Path(tmp_dir.name))
                opts["cookiesfrombrowser"] = (browser, str(snap), None, None)
                auth_mode = f"browser:{browser}:{profile_dir}"
            else:
                opts["cookiesfrombrowser"] = (browser, None, None, None)
                auth_mode = f"browser:{browser}"
        else:
            cookie_file = (os.getenv("YOUTUBE_COOKIE_FILE") or "").strip() if platform == "youtube" else ""
            if cookie_file and Path(cookie_file).is_file():
                opts["cookiefile"] = cookie_file
                auth_mode = f"cookiefile:{cookie_file}"
            else:
                try:
                    from app.services.cookie_manager import CookieConfigManager

                    raw_cookie = CookieConfigManager().get(platform)
                except Exception:
                    raw_cookie = None

                if raw_cookie and raw_cookie.strip():
                    tmp_dir = tempfile.TemporaryDirectory(prefix=f"{platform}_cookie_file_")
                    cookie_path = _write_netscape_cookies_from_header(
                        raw_cookie.strip(),
                        Path(tmp_dir.name) / "cookies.txt",
                        domain=cookie_domain,
                    )
                    opts["cookiefile"] = str(cookie_path)
                    auth_mode = f"cookie_manager:{platform}"

        yield opts, auth_mode
    finally:
        if tmp_dir is not None:
            tmp_dir.cleanup()


def extract_cookie_header_for_domain(domain_suffix: str) -> str:
    """从服务器端持久化 Chrome 浏览器快照中提取指定域名的 Cookie 请求头字符串。"""
    discovered = discover_browser_profile()
    if discovered is None:
        return ""
    try:
        import yt_dlp

        browser, profile_dir = discovered
        with tempfile.TemporaryDirectory(prefix="browser_ck_hdr_") as tmp_name:
            if str(profile_dir):
                snap = _snapshot_chrome_profile(profile_dir, Path(tmp_name))
                cfd = (browser, str(snap), None, None)
            else:
                cfd = (browser, None, None, None)
            ydl = yt_dlp.YoutubeDL({"cookiesfrombrowser": cfd, "quiet": True})
            pairs = [
                f"{c.name}={c.value}"
                for c in ydl.cookiejar
                if domain_suffix in (c.domain or "") and c.name and c.value is not None
            ]
            return "; ".join(pairs)
    except Exception as exc:
        logger.warning("从服务器浏览器提取 %s Cookie 失败: %s", domain_suffix, exc)
        return ""


def check_youtube_auth_status() -> Dict[str, object]:
    """检查当前服务器端浏览器登录态配置情况（不返回任何 Cookie 明文）。"""
    status: Dict[str, object] = {
        "configured": False,
        "authenticated": False,
        "mode": "none",
        "youtube_cookie_count": 0,
        "bilibili_cookie_count": 0,
        "bilibili_authenticated": False,
        "douyin_cookie_count": 0,
        "js_runtimes": list((_detect_js_runtime_opts().get("js_runtimes") or {}).keys()),
    }

    try:
        import yt_dlp

        with youtube_ytdlp_auth_context() as (auth_opts, mode):
            status["mode"] = mode
            status["configured"] = mode != "none"
            if mode == "none":
                return status
            ydl = yt_dlp.YoutubeDL({**auth_opts, "quiet": True})
            yt_names = [c.name for c in ydl.cookiejar if "youtube.com" in (c.domain or "")]
            bili_names = [c.name for c in ydl.cookiejar if "bilibili.com" in (c.domain or "")]
            dy_names = [c.name for c in ydl.cookiejar if "douyin.com" in (c.domain or "")]
            status["youtube_cookie_count"] = len(yt_names)
            status["authenticated"] = any(name in AUTH_COOKIE_NAMES for name in yt_names)
            status["bilibili_cookie_count"] = len(bili_names)
            status["bilibili_authenticated"] = "SESSDATA" in bili_names
            status["douyin_cookie_count"] = len(dy_names)
    except Exception as exc:
        logger.warning("检查服务器端浏览器登录态失败: %s", exc)
        status["error"] = str(exc)

    return status
