"""通过 Chrome 的公开作品播放器获取媒体。"""

from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

from . import audio

PAGE_HOSTS = {"douyin.com", "www.douyin.com", "v.douyin.com", "iesdouyin.com", "www.iesdouyin.com"}
_MAX_MEDIA_BYTES = 128 * 1024 * 1024
# 匿名 Chrome 打开作品页时，抖音有时把它换成精选页（/jingxuan）或首次不给播放器；重开作品页就能恢复。
ATTEMPTS = 3
PLAYER_TIMEOUT = 15
DETAIL_PATHS = ("/video/", "/note/", "/share/video/", "/share/note/")
PLAYER_JS = """() => {
    const video = Array.from(document.querySelectorAll('video')).find(v => {
        if (v.readyState < 2 || !Number.isFinite(v.duration) || v.duration <= 0) return false;
        const src = new URL(v.currentSrc);
        return src.protocol === 'blob:' || src.hostname.endsWith('.douyinvod.com');
    });
    return video && [video.duration, navigator.userAgent, video.currentSrc];
}"""


def _is_playback_media(url: str) -> bool:
    parts = urlsplit(url)
    mime = parse_qs(parts.query).get("mime_type", [""])[0]
    host = parts.hostname or ""
    return (
        parts.scheme == "https"
        and host.endswith(".douyinvod.com")
        and mime.startswith(("audio_", "video_"))
    )


def _save_media(url: str, user_agent: str, destination: Path) -> None:
    request = Request(url, headers={"Referer": "https://www.douyin.com/", "User-Agent": user_agent})
    deadline = monotonic() + 30
    with urlopen(request, timeout=10) as response, destination.open("wb") as output:
        if response.status != 200 or not _is_playback_media(response.url):
            raise RuntimeError("播放器未返回完整媒体文件")
        received = 0
        while chunk := response.read(256 * 1024):
            received += len(chunk)
            if received > _MAX_MEDIA_BYTES or monotonic() > deadline:
                raise RuntimeError("播放器媒体超过下载限制")
            output.write(chunk)


def _detail_page(url: str) -> bool:
    parts = urlsplit(url)
    return (parts.hostname or "") in PAGE_HOSTS and any(
        marker in parts.path for marker in DETAIL_PATHS)


def _wait_player(page) -> tuple[float, str, str]:
    """轮询播放器；被换成精选页时立刻失败交给重试，不为一个不会出现的播放器干等。

    抖音页面加载时会自己跳转一次，`evaluate` 正好撞上就会抛
    "Execution context was destroyed"。那只是这一次取数被打断，不是页面坏了：
    等跳转落定再取，不能因此整轮失败——否则用户看到的就是「重试 3 次仍然失败」。
    """
    deadline = monotonic() + PLAYER_TIMEOUT
    broken_context = ""
    while monotonic() < deadline:
        if not _detail_page(page.url):
            raise RuntimeError("抖音把匿名会话从作品页换成了精选页")
        try:
            value = page.evaluate(PLAYER_JS)
        except Exception as exc:  # noqa: BLE001 - 页面跳转会打断 evaluate，重取即可
            broken_context = str(exc)[:120]
            page.wait_for_timeout(300)
            continue
        if value:
            return value[0], value[1], value[2]
        page.wait_for_timeout(500)
    reason = f"（{broken_context}）" if broken_context else ""
    raise RuntimeError(f"作品页 {PLAYER_TIMEOUT} 秒内没有放出可播放的视频{reason}")


def extract_wav(url: str, wav: Path) -> None:
    """回退到无登录的公开作品页，获取完整音轨并转换为 WAV。"""
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or parts.hostname not in PAGE_HOSTS:
        raise RuntimeError("需要有效的抖音作品链接")
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as exc:
        raise RuntimeError("抖音浏览器回退需要 Chrome 和 Playwright") from exc

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        try:
            page = browser.new_page()
            observed = {}

            def remember_media(response):
                if response.ok and _is_playback_media(response.url):
                    observed[response.url] = None

            page.on("response", remember_media)
            target = url
            for attempt in range(1, ATTEMPTS + 1):
                problem = ""
                try:
                    page.goto(target, wait_until="domcontentloaded", timeout=25000)
                    if urlsplit(page.url).hostname not in PAGE_HOSTS:
                        raise RuntimeError("抖音链接没有跳转到作品页")
                    if _detail_page(page.url):
                        target = page.url
                    duration, user_agent, current_src = _wait_player(page)
                except Error as exc:
                    problem = f"Chrome 等待播放器时出错：{str(exc)[:120]}"
                except RuntimeError as exc:
                    problem = str(exc)
                else:
                    break
                if attempt == ATTEMPTS:
                    raise RuntimeError(
                        f"抖音作品页没有放出可播放的视频，已重试 {ATTEMPTS} 次（{problem}）。"
                        "匿名会话可能被跳到了精选页，稍后再发一次通常就能成功。") from None
                page.wait_for_timeout(800)
            if _is_playback_media(current_src):
                observed[current_src] = None
        finally:
            browser.close()

    candidates = list(observed)
    candidates.sort(key=lambda u: "mime_type=audio_" not in u)
    media = wav.with_name("douyin-playback.mp4")
    for candidate in candidates:
        try:
            _save_media(candidate, user_agent, media)
            audio.extract_wav(media, wav)
            with audio.WavReader(wav) as reader:
                if reader.duration > 0 and abs(reader.duration - duration) <= 0.5:
                    return
        except (OSError, RuntimeError):
            continue
        finally:
            media.unlink(missing_ok=True)
    raise RuntimeError("抖音作品已加载，但播放器未提供可提取的完整音轨")
