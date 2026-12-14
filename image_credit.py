"""Image Credit: add an artist's name on a black bar below an image.

Bar height is a percentage of the image height and text size is a
percentage of the bar, so the credit looks the same at any resolution.

Run:  python image_credit.py [optional_image_path_or_twitter_url]
"""

import errno
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
import webbrowser
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageSequence, ImageTk

if getattr(sys, "frozen", False):
    # Built EXE: code runs from a temp folder, so keep settings/downloads beside the .exe.
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(APP_DIR, "settings.json")
DOWNLOAD_DIR = os.path.join(APP_DIR, "downloads")
TWEET_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.|mobile\.)?(?:twitter|x|fxtwitter|vxtwitter|fixupx|fixvx)\.com/"
    r"(?:#!/)?([^/?#]+)/status(?:es)?/(\d+)(?:/(?:photo|video)/(\d+))?", re.IGNORECASE)
HTTP_HEADERS = {"User-Agent": "image-credit/1.0"}
FONT_DIRS = [os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")]
USER_FONT_ROOT = os.environ.get("LOCALAPPDATA")
if USER_FONT_ROOT:
    FONT_DIRS.append(os.path.join(USER_FONT_ROOT, "Microsoft", "Windows", "Fonts"))
CANDIDATE_FONTS = {
    "Arial": "arial.ttf",
    "Arial Bold": "arialbd.ttf",
    "Retro Gaming": "Retro Gaming.ttf",
    "Segoe UI": "segoeui.ttf",
    "Segoe UI Bold": "segoeuib.ttf",
    "Calibri": "calibri.ttf",
    "Verdana": "verdana.ttf",
    "Georgia": "georgia.ttf",
    "Times New Roman": "times.ttf",
    "Consolas": "consola.ttf",
}
FONTS = {}
for name, filename in CANDIDATE_FONTS.items():
    for font_dir in FONT_DIRS:
        path = os.path.join(font_dir, filename)
        if os.path.isfile(path):
            FONTS[name] = path
            break

MIN_BAR_PX = 30      # bar never smaller than this, so tiny images stay legible
MIN_FONT_PX = 8
DEFAULTS = {"name": "", "bar_pct": 20, "text_pct": 60, "font": "Retro Gaming", "align": "center",
            "download_dir": DOWNLOAD_DIR, "quick_save_dir": "",
            "download_as_video": False, "save_as_video": False,
            # Named folder pairs: [{"name", "download_dir", "quick_save_dir"}]
            "fandoms": [], "fandom": ""}
SAME_AS_IMAGE = "Same folder as image"
NO_FANDOM = "(No fandom)"
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff")
ANIMATED_EXTS = (".gif", ".webp", ".png")
VIDEO_EXTS = (".mp4", ".mov", ".m4v", ".webm", ".mkv")
# Limits when turning a regular video into a GIF, to keep file size and memory sane.
VIDEO_GIF_MAX_SECONDS = 30
VIDEO_GIF_MAX_FPS = 15
VIDEO_GIF_MAX_SIDE = 720  # px, longest side


def load_font(font_name, size):
    path = FONTS.get(font_name)
    if path:
        return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def max_fitting_size(font_name, text, avail):
    """Largest font size (>= MIN_FONT_PX) whose text width fits within avail pixels."""
    ref = 100
    size = max(MIN_FONT_PX, int(ref * avail / max(1, load_font(font_name, ref).getlength(text))))
    # Width isn't perfectly linear in size (hinting), so correct the estimate.
    while load_font(font_name, size + 1).getlength(text) <= avail:
        size += 1
    while size > MIN_FONT_PX and load_font(font_name, size).getlength(text) > avail:
        size -= 1
    return size


def render(img, name, bar_pct, text_pct, font_name, align):
    """Return a new image: the original with a black credit bar added below."""
    w, h = img.size
    bar_h = max(MIN_BAR_PX, round(h * bar_pct / 100))
    canvas = Image.new("RGB", (w, h + bar_h), "black")
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        canvas.paste(rgba, (0, 0), rgba)
    else:
        canvas.paste(img.convert("RGB"), (0, 0))

    name = name.strip()
    if not name:
        return canvas

    margin = max(4, round(w * 0.03))
    size = max(MIN_FONT_PX, round(bar_h * text_pct / 100))
    avail = w - 2 * margin
    if load_font(font_name, size).getlength(name) > avail:
        # Too wide: cap at the largest size that fits. That cap doesn't depend on
        # the requested size, so a bigger slider value never gives smaller text.
        size = min(size, max_fitting_size(font_name, name, avail))
    font = load_font(font_name, size)

    y = h + bar_h / 2
    if align == "left":
        xy, anchor = (margin, y), "lm"
    elif align == "right":
        xy, anchor = (w - margin, y), "rm"
    else:
        xy, anchor = (w / 2, y), "mm"
    ImageDraw.Draw(canvas).text(xy, name, font=font, fill="white", anchor=anchor)
    return canvas


def read_animation(img):
    """For an animated image return (frames, durations_ms, loop); otherwise None."""
    if not getattr(img, "is_animated", False) or getattr(img, "n_frames", 1) < 2:
        return None
    frames, durations = [], []
    for frame in ImageSequence.Iterator(img):
        durations.append(frame.info.get("duration", img.info.get("duration", 100)) or 100)
        frames.append(frame.convert("RGBA"))
    return frames, durations, img.info.get("loop", 0)


def render_animation(frames, name, bar_pct, text_pct, font_name, align):
    """Add the credit bar to every frame. The text is drawn once and reused."""
    h = frames[0].height
    first = render(frames[0], name, bar_pct, text_pct, font_name, align)
    bar = first.crop((0, h, first.width, first.height))
    out = []
    for f in frames:
        canvas = render(f, "", bar_pct, text_pct, font_name, align)
        canvas.paste(bar, (0, h))
        out.append(canvas)
    return out


def save_animation(frames, durations, loop, path):
    """Save frames as an animated GIF, WebP or PNG (APNG), chosen by file extension."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".gif":
        frames = [f.convert("RGB").quantize(colors=256, method=Image.Quantize.MEDIANCUT,
                                            dither=Image.Dither.FLOYDSTEINBERG) for f in frames]
    extra = {"disposal": 1} if ext == ".gif" else {}
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=durations,
                   loop=loop, **extra)


def parse_tweet_url(text):
    """Return (tweet_id, photo_index or None) for a Twitter/X status URL, else None."""
    m = TWEET_URL_RE.search(text.strip())
    if not m:
        return None
    return m.group(2), (int(m.group(3)) - 1 if m.group(3) else None)


# ---------------------------------------------------------------- network: watchdog and retries
NET_TIMEOUT = 10   # seconds a connection or read may wait for the server
STALL_LIMIT = 15   # seconds without progress before a try is given up (also covers DNS hangs)
RETRY_WAIT = 10    # seconds between tries
RETRY_TRIES = 3


class Cancelled(Exception):
    """The user cancelled, or a stalled try was given up on."""


class NetworkTrouble(RuntimeError):
    """A network failure that may pass if tried again."""


_net = threading.local()  # per thread: progress(text), cancel (Event), beat()


def heartbeat():
    """Network code calls this as it makes progress. Raises Cancelled in a try that was given up."""
    beat = getattr(_net, "beat", None)
    if beat:
        beat()


def is_retryable(e):
    if isinstance(e, urllib.error.HTTPError):
        return e.code == 429 or e.code >= 500
    return isinstance(e, (NetworkTrouble, TimeoutError, ConnectionError, urllib.error.URLError))


def _watched(fn, cancel):
    """Run fn() in its own thread; give up if it makes no progress for STALL_LIMIT seconds
    (TimeoutError) or the user cancels (Cancelled). A thread given up on can't be stopped, so it
    is left to finish in the background and its result is ignored."""
    box, last, given_up = [], [time.monotonic()], threading.Event()

    def beat():
        if given_up.is_set():
            raise Cancelled()
        last[0] = time.monotonic()

    def run():
        _net.beat = beat
        try:
            box.append((True, fn()))
        except BaseException as e:
            box.append((False, e))

    t = threading.Thread(target=run, daemon=True)
    t.start()
    while True:
        t.join(0.2)
        if box:
            ok, value = box[0]
            if ok:
                return value
            raise value
        if cancel.is_set():
            given_up.set()
            raise Cancelled()
        if time.monotonic() - last[0] > STALL_LIMIT:
            given_up.set()
            raise TimeoutError(f"no response for {STALL_LIMIT} seconds")


def retrying(fn, what):
    """Run fn() with the stall watchdog, retrying network failures RETRY_TRIES times,
    RETRY_WAIT seconds apart. Progress and cancelling come from the job thread (App._background)."""
    progress = getattr(_net, "progress", None) or (lambda text: None)
    cancel = getattr(_net, "cancel", None) or threading.Event()
    for attempt in range(1, RETRY_TRIES + 1):
        if attempt > 1:
            progress(f"{what} (try {attempt} of {RETRY_TRIES})…")
        try:
            return _watched(fn, cancel)
        except Cancelled:
            raise
        except Exception as e:
            if not is_retryable(e) or attempt == RETRY_TRIES:
                raise
            reason = "timed out" if isinstance(e, TimeoutError) else "failed"
            for left in range(RETRY_WAIT, 0, -1):
                progress(f"{what} {reason}, retrying in {left} s (try {attempt + 1} of {RETRY_TRIES})…")
                if cancel.wait(1):
                    raise Cancelled()


def _get_json(url):
    heartbeat()
    req = urllib.request.Request(url, headers=HTTP_HEADERS)
    with urllib.request.urlopen(req, timeout=NET_TIMEOUT) as r:
        data = json.load(r)
    heartbeat()
    return data


def _fx_video_item(m):
    """fxtwitter GIF/video entry -> (kind, url).

    kind is "gif" or "video" with an MP4 URL, or "gif_file" if fxtwitter gave a ready-made GIF.
    """
    kind = m["type"]
    mp4s = [m.get("url", "")] + [f.get("url", "") for f in m.get("formats") or []]
    mp4s = [u for u in mp4s if ".mp4" in u.split("?")[0]]
    if mp4s:
        return kind, mp4s[0]
    if kind == "gif" and (m.get("transcode_url") or "").split("?")[0].endswith(".gif"):
        return "gif_file", m["transcode_url"]
    raise RuntimeError(f"fxtwitter returned a {kind} without an MP4 URL")


def _thumb_url(url):
    """Small version of a Twitter image URL, for picker thumbnails."""
    if "pbs.twimg.com/" in url:
        return url.split("?")[0] + "?name=small"
    return url


def fetch_tweet_info(tweet_id):
    """Return (screen_name, [item]) using public tweet-embed APIs.

    Each item is a dict: kind ("photo", "gif", "gif_file" or "video"), url (what to download),
    thumb (small preview image URL or None) and duration (seconds, videos only, or None).
    Twitter serves GIFs as silent MP4 videos.
    Raises NetworkTrouble if a network failure (worth retrying) was among the reasons it failed.
    """
    errors, failures = [], []
    try:
        t = _get_json(f"https://api.fxtwitter.com/status/{tweet_id}")["tweet"]
        items = []
        for m in (t.get("media") or {}).get("all", []):
            if m.get("type") == "photo":
                items.append({"kind": "photo", "url": m["url"], "thumb": _thumb_url(m["url"]),
                              "duration": None})
            elif m.get("type") in ("gif", "video"):
                kind, url = _fx_video_item(m)
                thumb = m.get("thumbnail_url")
                if not thumb and ".mp4" not in m.get("url", ""):
                    thumb = m.get("url")  # GIF entries sometimes carry the poster image here
                items.append({"kind": kind, "url": url, "thumb": thumb and _thumb_url(thumb),
                              "duration": m.get("duration") or None})
        return t["author"]["screen_name"], items
    except Exception as e:
        errors.append(f"fxtwitter: {e}")
        failures.append(e)
    try:
        t = _get_json(f"https://api.vxtwitter.com/Twitter/status/{tweet_id}")
        kinds = {"image": "photo", "gif": "gif", "video": "video"}
        items = []
        for m in t.get("media_extended", []):
            if m.get("type") not in kinds:
                continue
            kind = kinds[m["type"]]
            thumb = m.get("thumbnail_url") or (m["url"] if kind == "photo" else None)
            ms = m.get("duration_millis")
            items.append({"kind": kind, "url": m["url"], "thumb": thumb and _thumb_url(thumb),
                          "duration": ms / 1000 if ms else None})
        if not items:
            items = [{"kind": "photo", "url": u, "thumb": _thumb_url(u), "duration": None}
                     for u in t.get("mediaURLs", []) if "/media/" in u]
        return t["user_screen_name"], items
    except Exception as e:
        errors.append(f"vxtwitter: {e}")
        failures.append(e)
    message = "Could not fetch tweet.\n" + "\n".join(errors)
    if any(is_retryable(e) for e in failures):
        raise NetworkTrouble(message)
    raise RuntimeError(message)


def describe_item(item):
    """Short label for a media item, e.g. 'Photo', 'GIF' or 'Video 1:05'."""
    if item["kind"] == "video":
        d = item.get("duration")
        return f"Video {int(d) // 60}:{int(d) % 60:02d}" if d else "Video"
    return "Photo" if item["kind"] == "photo" else "GIF"


def fetch_thumbnail(url, size=160):
    """Download a preview image and shrink it to fit a size x size box."""
    req = urllib.request.Request(url, headers=HTTP_HEADERS)
    with urllib.request.urlopen(req, timeout=NET_TIMEOUT) as r:
        img = Image.open(io.BytesIO(r.read()))
        img.load()
    img = img.convert("RGB")
    img.thumbnail((size, size), Image.LANCZOS)
    return img


def find_ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def temp_file(suffix, prefix="image_credit_"):
    """Path of a new empty file in the system temp folder."""
    fd, path = tempfile.mkstemp(suffix=suffix, prefix=prefix)
    os.close(fd)
    return path


def run_ffmpeg(args, what, out=None):
    """Run ffmpeg with args; with `out`, ffmpeg's output file is appended to args.

    ffmpeg writes `out` in the system temp folder and the result is then copied into place:
    ffmpeg can fail to create files in some synced folders (e.g. Nextcloud, "Invalid argument")
    where Python can write fine."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("GIF and video support needs ffmpeg: install it, "
                           "or run  pip install imageio-ffmpeg")
    tmp = temp_file(os.path.splitext(out)[1]) if out else None
    try:
        result = subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", *args, *([tmp] if tmp else [])],
            capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode != 0:
            err = result.stderr.decode("utf-8", "replace").strip()[-500:]
            raise RuntimeError(f"ffmpeg could not {what}:\n{err}")
        if tmp:
            shutil.copyfile(tmp, out)
        return result.stdout
    finally:
        if tmp:
            remove_quietly(tmp)


def gif_limit_filter():
    """ffmpeg filter prefix applying the VIDEO_GIF_* fps and size limits."""
    side = VIDEO_GIF_MAX_SIDE
    return (f"fps='min(source_fps,{VIDEO_GIF_MAX_FPS})',"
            f"scale='min({side},iw)':'min({side},ih)':force_original_aspect_ratio=decrease:flags=lanczos,setsar=1,")


# Build a palette from the clip itself so colours stay accurate.
GIF_PALETTE_FILTER = "split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=5"


def video_first_frame(path):
    """Return the first frame of a video as a PIL image."""
    data = run_ffmpeg(["-i", path, "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
                      "read the video")
    img = Image.open(io.BytesIO(data))
    img.load()
    return img


def credit_motion(src, dest, bar, to_gif, limit_gif=False):
    """Add the credit bar image `bar` below every frame of a video or GIF using ffmpeg.

    Writes an MP4 (H.264, keeps audio) or, with to_gif, an animated GIF.
    """
    # The bar goes in the system temp folder, not beside dest: a sync client (Nextcloud,
    # OneDrive…) watching the output folder can lock a new file there before ffmpeg reads it.
    bar_file = temp_file(".png", "image_credit_bar_")
    bar.save(bar_file)
    try:
        stack = f"[0:v]pad=iw:ih+{bar.height}:0:0:black[p];[p][1:v]overlay=0:H-h"
        if to_gif:
            pre = gif_limit_filter() if limit_gif else ""
            graph = f"{stack}[s];[s]{pre}{GIF_PALETTE_FILTER}"
            trim = ["-t", str(VIDEO_GIF_MAX_SECONDS)] if limit_gif else []
            run_ffmpeg([*trim, "-i", src, "-i", bar_file, "-filter_complex", graph,
                        "-an", "-loop", "0"], "make the GIF", out=dest)
        else:
            # H.264 needs even dimensions.
            graph = f"{stack},pad=ceil(iw/2)*2:ceil(ih/2)*2,format=yuv420p[v]"
            run_ffmpeg(["-i", src, "-i", bar_file, "-filter_complex", graph,
                        "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-crf", "18",
                        "-preset", "medium", "-c:a", "aac", "-b:a", "192k",
                        "-movflags", "+faststart"], "make the MP4", out=dest)
    finally:
        remove_quietly(bar_file)


def remove_quietly(path):
    """Delete a temporary file, ignoring errors (e.g. it's still locked by another program)."""
    try:
        os.remove(path)
    except OSError:
        pass


def mp4_to_gif(src, dest, limit=False):
    """Convert an MP4 to an animated GIF using ffmpeg.

    Twitter 'GIFs' are converted as-is. With limit=True (regular videos), the clip is
    trimmed and scaled down to the VIDEO_GIF_* limits, and the audio is dropped.
    """
    pre = gif_limit_filter() if limit else ""
    trim = ["-t", str(VIDEO_GIF_MAX_SECONDS)] if limit else []
    run_ffmpeg([*trim, "-i", src, "-an", "-vf", pre + GIF_PALETTE_FILTER, "-loop", "0"],
               "convert to GIF", out=dest)


def _download_once(url, path):
    """One try: download into a temp file, then copy it into place, so a try that stalls or is
    cancelled never leaves a half-written file behind."""
    heartbeat()
    tmp = temp_file(os.path.splitext(path)[1], "image_credit_dl_")
    try:
        req = urllib.request.Request(url, headers=HTTP_HEADERS)
        with urllib.request.urlopen(req, timeout=NET_TIMEOUT) as r, open(tmp, "wb") as f:
            while True:
                heartbeat()
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
        heartbeat()
        shutil.copyfile(tmp, path)
    finally:
        remove_quietly(tmp)


def _download(url, path):
    """Download url to path, retrying if it stalls or the network fails."""
    retrying(lambda: _download_once(url, path), "Download")


def media_ext(item, keep_video=False):
    """The file extension a media item is saved with."""
    kind = item["kind"]
    if kind in ("gif", "video"):
        return ".mp4" if keep_video else ".gif"
    if kind == "gif_file":
        return ".gif"
    return os.path.splitext(item["url"].split("?")[0])[1].lower() or ".jpg"


def download_media_item(item, stem, keep_video=False):
    """Download one media item to `stem` + extension and return the file path.

    GIFs and videos are converted to animated GIF files, or kept as MP4 with keep_video."""
    kind, media_url = item["kind"], item["url"]
    path = stem + media_ext(item, keep_video)
    if kind in ("gif", "video") and not keep_video:
        # Temp copy outside the download folder, so a sync client there can't lock it.
        tmp = temp_file(".mp4", "image_credit_dl_")
        try:
            _download(media_url, tmp)
            mp4_to_gif(tmp, path, limit=(kind == "video"))
        finally:
            remove_quietly(tmp)
        return path
    if "pbs.twimg.com/media/" in media_url and "name=" not in media_url:
        media_url += ("&" if "?" in media_url else "?") + "name=orig"
    _download(media_url, path)
    return path


def media_stem(download_dir, handle, tweet_id, index):
    os.makedirs(download_dir, exist_ok=True)
    return os.path.join(download_dir, f"{handle}_{tweet_id}_{index + 1}")


CONVENTION_RE = re.compile(r"_\d{6,}_\d+$")  # <handle>_<post id>_<item number>


def same_ext(a, b):
    a, b = a.lower(), b.lower()
    return a == b or {a, b} == {".jpg", ".jpeg"}


def media_id(item):
    """Twitter's name for the media file (e.g. 'HPSZtltbkAA2Qeu'), which is what a browser's
    "Save image as" uses as the filename."""
    stem = os.path.splitext(os.path.basename(item["url"].split("?")[0]))[0]
    return stem if len(stem) >= 8 else None


def find_downloaded(download_dir, tweet_id, index, ext, mid=None):
    """An earlier download of item `index` of a post, or None.

    Matches '<anything>_<post id>_<item number><ext>' (ignoring the handle, in case the artist
    renamed), or '<media id><ext>' as saved from a browser."""
    suffix = f"_{tweet_id}_{index + 1}".lower()
    try:
        names = sorted(os.listdir(download_dir))
    except OSError:
        return None
    by_media_id = None
    for name in names:
        path = os.path.join(download_dir, name)
        stem, e = os.path.splitext(name)
        if not same_ext(e, ext) or not os.path.isfile(path) or os.path.getsize(path) == 0:
            continue
        if stem.lower().endswith(suffix):
            return path
        if mid and stem == mid and by_media_id is None:
            by_media_id = path
    return by_media_id


def file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_duplicate(path):
    """Another file in the same folder with exactly the same contents as `path`, or None.

    Only files of the same size are hashed, so this stays fast in a big folder."""
    folder, size = os.path.dirname(path), os.path.getsize(path)
    ext = os.path.splitext(path)[1]
    own_hash = None
    for name in sorted(os.listdir(folder)):
        other = os.path.join(folder, name)
        if (not same_ext(os.path.splitext(name)[1], ext) or not os.path.isfile(other)
                or os.path.normcase(os.path.abspath(other)) == os.path.normcase(os.path.abspath(path))
                or os.path.getsize(other) != size):
            continue
        own_hash = own_hash or file_hash(path)
        if file_hash(other) == own_hash:
            return other
    return None


def rename_credit_copies(old_path, new_path, credit_dir):
    """Rename '<old name>_credit.*' in credit_dir to match a renamed download, so the next
    quick save overwrites it instead of making a second copy."""
    old_stem = os.path.splitext(os.path.basename(old_path))[0] + "_credit"
    new_stem = os.path.splitext(os.path.basename(new_path))[0] + "_credit"
    try:
        names = os.listdir(credit_dir)
    except OSError:
        return
    for name in names:
        stem, ext = os.path.splitext(name)
        target = os.path.join(credit_dir, new_stem + ext.lower())
        if stem == old_stem and not os.path.exists(target):
            try:
                os.rename(os.path.join(credit_dir, name), target)
            except OSError:
                pass


def get_media_item(item, download_dir, handle, tweet_id, index, keep_video=False, credit_dir=None):
    """Download a media item unless it's already in download_dir.

    A copy found under another name (e.g. saved from a browser as '<media id>.jpg') is renamed to
    '<handle>_<post id>_<n>.<ext>', and so is its credited copy in credit_dir (default: download_dir).

    Returns (path, status): status is "new", "existing" (found without downloading), "renamed"
    (found and renamed) or "duplicate" (the download was identical to another post's file,
    e.g. a repost, so the new copy was deleted and that file is used)."""
    ext = media_ext(item, keep_video)
    stem = media_stem(download_dir, handle, tweet_id, index)
    credit_dir = credit_dir or download_dir

    def adopt(old, new):
        try:
            os.replace(old, new)
        except OSError:
            return old, "existing"  # e.g. the file is open elsewhere: use it as it is
        rename_credit_copies(old, new, credit_dir)
        return new, "renamed"

    existing = find_downloaded(download_dir, tweet_id, index, ext, media_id(item))
    if existing:
        if CONVENTION_RE.search(os.path.splitext(existing)[0]):
            return existing, "existing"
        return adopt(existing, stem + ext)
    path = download_media_item(item, stem, keep_video)
    dup = find_duplicate(path)
    if not dup:
        return path, "new"
    if CONVENTION_RE.search(os.path.splitext(dup)[0]):  # belongs to another post: leave its name
        os.remove(path)
        return dup, "duplicate"
    return adopt(dup, path)  # same bytes, so replacing the new download is a rename of the old file


def download_tweet_image(url, download_dir=DOWNLOAD_DIR, keep_video=False):
    """Download one photo/GIF/video from a tweet (the /photo/N one, else the first).

    Returns (local_path, handle, media_count)."""
    parsed = parse_tweet_url(url)
    if not parsed:
        raise ValueError("That doesn't look like a Twitter/X post URL.")
    tweet_id, index = parsed
    handle, items = fetch_tweet_info(tweet_id)
    if not items:
        raise RuntimeError(f"Post by @{handle} has no photos, GIFs or videos.")
    if index is None or not 0 <= index < len(items):
        index = 0
    path, _ = get_media_item(items[index], download_dir, handle, tweet_id, index, keep_video)
    return path, handle, len(items)


def load_media(path):
    """Open an image, animation or video. Returns (first_frame, animation_or_None, is_video)."""
    if path.lower().endswith(VIDEO_EXTS):
        return video_first_frame(path), None, True
    img = Image.open(path)
    animation = read_animation(img)
    if animation:
        return animation[0][0], animation, False
    img = ImageOps.exif_transpose(img)
    img.load()
    return img, None, False


def is_motion_file(path):
    """True for videos and animated images (without decoding every frame)."""
    if path.lower().endswith(VIDEO_EXTS):
        return True
    try:
        with Image.open(path) as img:
            return getattr(img, "is_animated", False) and getattr(img, "n_frames", 1) > 1
    except Exception:
        return False


def file_thumbnail(path, size=64):
    """Small RGB thumbnail of a file's first frame."""
    if path.lower().endswith(VIDEO_EXTS):
        img = video_first_frame(path)
    else:
        img = Image.open(path)
        img.seek(0)
        img.draft("RGB", (size * 2, size * 2))  # JPEGs: decode at reduced size, much faster
    img = img.convert("RGB")
    img.thumbnail((size, size), Image.LANCZOS)
    return img


def credit_file(src, dest, s):
    """Add the credit bar to `src` and write it to `dest`; the format follows dest's extension.

    s holds name, bar_pct, text_pct, font and align. Videos and GIFs can be written as MP4 or
    GIF (videos turned into GIFs get the VIDEO_GIF_* limits); a still image can't become an MP4.
    """
    img, animation, is_video = load_media(src)
    ext = os.path.splitext(dest)[1].lower()
    args = (s["name"], s["bar_pct"], s["text_pct"], s["font"], s["align"])
    first = render(img, *args)
    if ext == ".mp4" or (is_video and ext == ".gif"):
        if not (animation or is_video):
            raise ValueError("MP4 output is only for GIFs and videos.")
        bar = first.crop((0, img.height, first.width, first.height))
        to_gif = ext == ".gif"
        credit_motion(src, dest, bar, to_gif, limit_gif=is_video and to_gif)
    elif animation and ext in ANIMATED_EXTS:
        frames, durations, loop = animation
        save_animation(render_animation(frames, *args), durations, loop, dest)
    elif ext in (".jpg", ".jpeg"):
        first.save(dest, quality=95, subsampling=0)
    else:
        first.save(dest)


def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            s.update(json.load(f))
    except (OSError, ValueError):
        pass
    if s["font"] not in FONTS and FONTS:
        s["font"] = next(iter(FONTS))
    return s


def save_settings(s):
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
    except OSError:
        pass


def quick_save_path(image_path, out_dir="", ext=None):
    """Path for a quick save: '<name>_credit.<ext>' in out_dir (or beside the image).

    An existing file there is overwritten, so re-saving with new settings replaces the old copy.
    ext overrides the output extension (default: same as the source)."""
    base, src_ext = os.path.splitext(image_path)
    ext = ext or src_ext
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        base = os.path.join(out_dir, os.path.basename(base))
    if ext.lower() not in IMAGE_EXTS + (".mp4",):
        ext = ".jpg"

    return base + "_credit" + ext.lower()


CLOUD_HINT = ("\n\nIf this folder is synced by Nextcloud, OneDrive, Dropbox or another cloud "
              "service, check that its app is running: some won't let files be created there "
              "while it's closed.")


def error_text(e):
    """'ErrorType: message' for an exception, so a copied error says what kind it was.

    "Invalid argument" when creating a file usually means a cloud-synced folder whose sync
    app isn't running, so that gets a hint."""
    text = f"{type(e).__name__}: {e}"
    if (isinstance(e, OSError) and e.errno == errno.EINVAL) or "Invalid argument" in str(e):
        text += CLOUD_HINT
    return text


def show_error(title, message, parent=None):
    """Error dialog like messagebox.showerror, but the text can be selected and has a Copy button."""
    parent = parent or tk._default_root
    message = error_text(message) if isinstance(message, BaseException) else str(message)
    win = tk.Toplevel(parent)
    win.withdraw()
    win.title(title)
    win.transient(parent)
    frame = ttk.Frame(win, padding=12)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(1, weight=1)
    frame.rowconfigure(0, weight=1)
    ttk.Label(frame, image="::tk::icons::error").grid(row=0, column=0, sticky="n", padx=(0, 10))

    width = min(max([len(line) for line in message.splitlines()] + [40]), 90)
    rows = sum(max(1, -(-len(line) // width)) for line in message.splitlines() or [""])
    text = tk.Text(frame, wrap="word", width=width, height=min(max(rows, 2), 20), relief="flat",
                   background=win.cget("background"), font="TkDefaultFont", cursor="xterm")
    text.insert("1.0", message)
    text.config(state="disabled")  # read-only, but still selectable with the mouse and Ctrl+C
    text.grid(row=0, column=1, sticky="nsew")
    if rows > 20:
        sb = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        sb.grid(row=0, column=2, sticky="ns")
        text.config(yscrollcommand=sb.set)

    buttons = ttk.Frame(frame)
    buttons.grid(row=1, column=0, columnspan=3, sticky="e", pady=(10, 0))

    def copy():
        win.clipboard_clear()
        win.clipboard_append(f"{title}\n{message}")
        copy_btn.config(text="Copied")

    copy_btn = ttk.Button(buttons, text="Copy error", command=copy)
    copy_btn.pack(side="left", padx=(0, 6))
    ok = ttk.Button(buttons, text="OK", command=win.destroy)
    ok.pack(side="left")
    win.bind("<Escape>", lambda e: win.destroy())
    win.bind("<Return>", lambda e: win.destroy())
    win.bell()
    win.deiconify()
    if parent is not None and parent.winfo_viewable():
        win.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - win.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - win.winfo_height()) // 3
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
    ok.focus_set()
    win.grab_set()
    win.wait_window()


class MediaPicker(tk.Toplevel):
    """Dialog showing every photo/GIF/video in a post, with checkboxes to choose which to get."""

    THUMB = 160

    def __init__(self, parent, handle, items, quick_save, on_done, on_cancel, already=()):
        super().__init__(parent)
        self.items, self.on_done, self.on_cancel = items, on_done, on_cancel
        self.title(f"@{handle}: {len(items)} items in this post")
        self.transient(parent)
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self.cancel)

        grid = ttk.Frame(self, padding=10)
        grid.pack()
        self.vars, self.thumb_labels, self._photos = [], [], {}
        cols = 4 if len(items) > 4 else len(items)
        for i, item in enumerate(items):
            card = ttk.Frame(grid, padding=4)
            card.grid(row=i // cols, column=i % cols, padx=4, pady=4, sticky="n")
            thumb = tk.Label(card, text="Loading…" if item.get("thumb") else "No preview",
                             width=22, height=10, bg="#333333", fg="#bbbbbb", cursor="hand2")
            thumb.pack()
            var = tk.BooleanVar(value=True)
            thumb.bind("<Button-1>", lambda e, v=var: (v.set(not v.get()), self._update_buttons()))
            ttk.Checkbutton(card, text=f"{i + 1}. {describe_item(item)}", variable=var,
                            command=self._update_buttons).pack(pady=(4, 0))
            if i in already:
                ttk.Label(card, text="Already downloaded", foreground="#2e7d32").pack()
            self.vars.append(var)
            self.thumb_labels.append(thumb)

        bar = ttk.Frame(self, padding=(10, 0, 10, 10))
        bar.pack(fill="x")
        ttk.Button(bar, text="Select all", command=lambda: self._set_all(True)).pack(side="left")
        ttk.Button(bar, text="Select none", command=lambda: self._set_all(False)).pack(side="left", padx=6)
        ttk.Button(bar, text="Cancel", command=self.cancel).pack(side="right")
        self.save_btn = ttk.Button(bar, text="Download & quick save selected",
                                   command=lambda: self.finish(True))
        self.save_btn.pack(side="right", padx=6)
        self.dl_btn = ttk.Button(bar, text="Download selected", command=lambda: self.finish(False))
        self.dl_btn.pack(side="right")
        default = self.save_btn if quick_save else self.dl_btn
        default.focus_set()
        self.bind("<Return>", lambda e: default.invoke())
        self.bind("<Escape>", lambda e: self.cancel())

        self._load_thumbnails()
        self.grab_set()

    def selected(self):
        return [i for i, v in enumerate(self.vars) if v.get()]

    def _set_all(self, value):
        for v in self.vars:
            v.set(value)
        self._update_buttons()

    def _update_buttons(self):
        n = len(self.selected())
        state = "normal" if n else "disabled"
        self.dl_btn.config(state=state, text=f"Download selected ({n})")
        self.save_btn.config(state=state, text=f"Download & quick save selected ({n})")

    def _load_thumbnails(self):
        self._update_buttons()
        results = {}

        def work():
            for i, item in enumerate(self.items):
                if item.get("thumb"):
                    try:
                        results[i] = fetch_thumbnail(item["thumb"], self.THUMB)
                    except Exception:
                        results[i] = None

        def poll():
            if not self.winfo_exists():
                return
            for i, img in list(results.items()):
                if i in self._photos:
                    continue
                label = self.thumb_labels[i]
                if img is None:
                    label.config(text="No preview")
                    self._photos[i] = None
                else:
                    self._photos[i] = ImageTk.PhotoImage(img)
                    label.config(image=self._photos[i], text="", width=self.THUMB, height=self.THUMB)
            if len(self._photos) < sum(1 for it in self.items if it.get("thumb")):
                self.after(100, poll)

        threading.Thread(target=work, daemon=True).start()
        self.after(100, poll)

    def finish(self, quick_save):
        chosen = self.selected()
        if not chosen:
            return
        self.grab_release()
        self.destroy()
        self.on_done(chosen, quick_save)

    def cancel(self):
        self.grab_release()
        self.destroy()
        self.on_cancel()


class App:
    def __init__(self, root, initial_path=None):
        self.root = root
        self.image = None
        self.image_path = None
        self.animation = None  # (frames, durations, loop) for animated GIF/WebP/PNG
        self.video_path = None  # set when the loaded file is a video
        self.batch = []  # files downloaded together from one post, shown as a strip
        self.download_note = ""  # e.g. "already downloaded", shown after the next save
        self._batch_photos = []
        self._preview_job = None
        self._photo = None
        self.post_url = None  # original post of a manually opened file, if its name gave it away

        root.title("Image Credit")
        root.geometry("900x700")
        root.minsize(500, 400)

        s = load_settings()
        self.name_var = tk.StringVar(value=s["name"])
        self.bar_var = tk.IntVar(value=s["bar_pct"])
        self.text_var = tk.IntVar(value=s["text_pct"])
        self.font_var = tk.StringVar(value=s["font"])
        self.align_var = tk.StringVar(value=s["align"])
        self.download_dir_var = tk.StringVar(value=s["download_dir"] or DOWNLOAD_DIR)
        self.quick_save_dir = s["quick_save_dir"]
        self.quick_save_label = tk.StringVar(value=self.quick_save_dir or SAME_AS_IMAGE)
        self.fandoms = [dict(f) for f in s["fandoms"] if isinstance(f, dict) and f.get("name")]
        self.fandom_var = tk.StringVar(value=s["fandom"] if self._fandom(s["fandom"]) else NO_FANDOM)
        self.download_as_video_var = tk.BooleanVar(value=bool(s["download_as_video"]))
        self.save_as_video_var = tk.BooleanVar(value=bool(s["save_as_video"]))

        top = ttk.Frame(root, padding=6)
        top.pack(fill="x")
        ttk.Button(top, text="Open image…", command=self.open_image).pack(side="left")
        save_as_btn = ttk.Button(top, text="Save as…", command=self.save_image)
        save_as_btn.pack(side="left", padx=6)
        quick_btn = ttk.Button(top, text="Quick save", command=self.quick_save_image)
        quick_btn.pack(side="left")
        self.save_buttons = (save_as_btn, quick_btn)
        ttk.Button(top, text="Find duplicates…", command=self.open_duplicate_finder).pack(side="right")
        ttk.Button(top, text="Find original posts…", command=self.open_source_finder).pack(side="right", padx=(0, 6))
        self.info = ttk.Label(top, text="No image loaded")
        self.info.pack(side="left", padx=10)

        url_row = ttk.Frame(root, padding=(6, 0, 6, 6))
        url_row.pack(fill="x")
        ttk.Label(url_row, text="Twitter/X URL:").pack(side="left")
        self.url_var = tk.StringVar()
        url_entry = ttk.Entry(url_row, textvariable=self.url_var)
        url_entry.pack(side="left", fill="x", expand=True, padx=6)
        url_entry.bind("<Return>", lambda e: self.fetch_tweet())
        paste_btn = ttk.Button(url_row, text="Paste and Download", command=self.paste_url)
        paste_btn.pack(side="left", padx=(0, 6))
        paste_save_btn = ttk.Button(url_row, text="Paste, DL, & quick save",
                                    command=lambda: self.paste_url(quick_save=True))
        paste_save_btn.pack(side="left", padx=(0, 6))
        self.fetch_btn = ttk.Button(url_row, text="Download", command=self.fetch_tweet)
        self.fetch_btn.pack(side="left")
        self.fetch_buttons = (paste_btn, paste_save_btn, self.fetch_btn)
        # shown while looking up or downloading a post
        self.cancel_btn = ttk.Button(url_row, text="Cancel", command=self.cancel_fetch)
        self.fetch_cancel = threading.Event()
        self.open_post_btn = ttk.Button(url_row, text="Open post", state="disabled",
                                        command=lambda: self.post_url and webbrowser.open(self.post_url))
        self.open_post_btn.pack(side="left", padx=(6, 0))

        fandom_row = ttk.Frame(root, padding=(6, 0, 6, 6))
        fandom_row.pack(fill="x")
        ttk.Label(fandom_row, text="Fandom:").pack(side="left")
        self.fandom_box = ttk.Combobox(fandom_row, textvariable=self.fandom_var, state="readonly", width=30)
        self.fandom_box.pack(side="left", padx=6)
        self.fandom_box.bind("<<ComboboxSelected>>", lambda e: self.select_fandom(self.fandom_var.get()))
        ttk.Button(fandom_row, text="New…", command=self.new_fandom).pack(side="left")
        ttk.Button(fandom_row, text="Rename…", command=self.rename_fandom).pack(side="left", padx=6)
        ttk.Button(fandom_row, text="Delete", command=self.delete_fandom).pack(side="left")
        self._refresh_fandoms()

        dir_row = ttk.Frame(root, padding=(6, 0, 6, 6))
        dir_row.pack(fill="x")
        ttk.Label(dir_row, text="Download to:").pack(side="left")
        ttk.Label(dir_row, textvariable=self.download_dir_var, foreground="#555555", width=1).pack(
            side="left", fill="x", expand=True, padx=6)
        ttk.Checkbutton(dir_row, text="Keep GIFs/videos as MP4", variable=self.download_as_video_var,
                        command=lambda: save_settings(self.current_settings())).pack(side="left", padx=(0, 6))
        ttk.Button(dir_row, text="Change folder…", command=self.choose_download_dir).pack(side="left")
        ttk.Button(dir_row, text="Open", command=self.open_download_dir).pack(side="left", padx=(6, 0))

        qs_row = ttk.Frame(root, padding=(6, 0, 6, 6))
        qs_row.pack(fill="x")
        ttk.Label(qs_row, text="Quick save to:").pack(side="left")
        ttk.Label(qs_row, textvariable=self.quick_save_label, foreground="#555555", width=1).pack(
            side="left", fill="x", expand=True, padx=6)
        ttk.Checkbutton(qs_row, text="Save GIFs/videos as MP4", variable=self.save_as_video_var,
                        command=lambda: save_settings(self.current_settings())).pack(side="left", padx=(0, 6))
        ttk.Button(qs_row, text="Change folder…", command=self.choose_quick_save_dir).pack(side="left")
        ttk.Button(qs_row, text="Same as image", command=lambda: self.set_quick_save_dir("")).pack(
            side="left", padx=(6, 0))
        ttk.Button(qs_row, text="Open", command=self.open_quick_save_dir).pack(side="left", padx=(6, 0))

        self.preview = tk.Label(root, bg="#333333")
        self.preview.pack(fill="both", expand=True, padx=6)
        # Strip of items downloaded from one post; packed above the preview when in use.
        self.batch_frame = ttk.Frame(root, padding=(6, 0, 6, 6))
        self.preview.bind("<Configure>", lambda e: self.schedule_preview())

        ctl = ttk.Frame(root, padding=8)
        ctl.pack(fill="x")
        ctl.columnconfigure(1, weight=1)

        ttk.Label(ctl, text="Artist name:").grid(row=0, column=0, sticky="w")
        ttk.Entry(ctl, textvariable=self.name_var).grid(row=0, column=1, columnspan=2, sticky="ew", pady=2)

        ttk.Label(ctl, text="Bar height:").grid(row=1, column=0, sticky="w")
        tk.Scale(ctl, from_=3, to=20, orient="horizontal", variable=self.bar_var,
                 showvalue=True).grid(row=1, column=1, sticky="ew")
        ttk.Label(ctl, text="% of image height").grid(row=1, column=2, sticky="w")

        ttk.Label(ctl, text="Text size:").grid(row=2, column=0, sticky="w")
        tk.Scale(ctl, from_=30, to=90, orient="horizontal", variable=self.text_var,
                 showvalue=True).grid(row=2, column=1, sticky="ew")
        ttk.Label(ctl, text="% of bar height").grid(row=2, column=2, sticky="w")

        row = ttk.Frame(ctl)
        row.grid(row=3, column=0, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Label(row, text="Font:").pack(side="left")
        ttk.Combobox(row, textvariable=self.font_var, values=list(FONTS),
                     state="readonly", width=18).pack(side="left", padx=(4, 16))
        ttk.Label(row, text="Align:").pack(side="left")
        for label, val in (("Left", "left"), ("Centre", "center"), ("Right", "right")):
            ttk.Radiobutton(row, text=label, value=val, variable=self.align_var).pack(side="left", padx=2)

        for v in (self.name_var, self.bar_var, self.text_var, self.font_var, self.align_var):
            v.trace_add("write", lambda *a: self.schedule_preview())

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        if initial_path:
            if parse_tweet_url(initial_path):
                self.url_var.set(initial_path)
                self.fetch_tweet()
            elif self.load(initial_path):
                self.find_post(initial_path)

    def current_settings(self):
        return {"name": self.name_var.get(), "bar_pct": self.bar_var.get(),
                "text_pct": self.text_var.get(), "font": self.font_var.get(),
                "align": self.align_var.get(), "download_dir": self.download_dir_var.get(),
                "quick_save_dir": self.quick_save_dir,
                "download_as_video": self.download_as_video_var.get(),
                "save_as_video": self.save_as_video_var.get(),
                "fandoms": self.fandoms,
                "fandom": "" if self.fandom_var.get() == NO_FANDOM else self.fandom_var.get()}

    # ------------------------------------------------------------ fandoms
    def _fandom(self, name):
        return next((f for f in self.fandoms if f["name"] == name), None)

    def _refresh_fandoms(self):
        self.fandom_box["values"] = [NO_FANDOM] + sorted((f["name"] for f in self.fandoms), key=str.lower)

    def select_fandom(self, name):
        """Switch to a fandom's download and quick save folders (NO_FANDOM keeps the current ones)."""
        f = self._fandom(name)
        self.fandom_var.set(name if f else NO_FANDOM)
        if f:
            self.download_dir_var.set(f["download_dir"] or DOWNLOAD_DIR)
            self.quick_save_dir = f["quick_save_dir"]
            self.quick_save_label.set(self.quick_save_dir or SAME_AS_IMAGE)
        save_settings(self.current_settings())

    def _ask_fandom_name(self, title, initial=""):
        name = simpledialog.askstring(title, "Fandom name:", initialvalue=initial, parent=self.root)
        name = (name or "").strip()
        if not name:
            return None
        if name == NO_FANDOM or self._fandom(name):
            show_error(title, f'There is already a fandom called "{name}".')
            return None
        return name

    def new_fandom(self):
        """Create a fandom from the folders currently shown; then Change folder… edits it."""
        name = self._ask_fandom_name("New fandom")
        if not name:
            return
        self.fandoms.append({"name": name, "download_dir": self.download_dir_var.get(),
                             "quick_save_dir": self.quick_save_dir})
        self._refresh_fandoms()
        self.select_fandom(name)
        self.info.config(text=f'Created "{name}" with the current folders. Use Change folder… to set its own.')

    def rename_fandom(self):
        f = self._fandom(self.fandom_var.get())
        if not f:
            return
        name = simpledialog.askstring("Rename fandom", "Fandom name:", initialvalue=f["name"], parent=self.root)
        name = (name or "").strip()
        if name == f["name"]:
            return
        if name and (name == NO_FANDOM or self._fandom(name)):
            show_error("Rename fandom", f'There is already a fandom called "{name}".')
            return
        if not name:
            return
        f["name"] = name
        self._refresh_fandoms()
        self.select_fandom(name)

    def delete_fandom(self):
        f = self._fandom(self.fandom_var.get())
        if not f:
            return
        if not messagebox.askyesno("Delete fandom",
                                   f'Delete "{f["name"]}"? Its folders and files are not touched.',
                                   parent=self.root):
            return
        self.fandoms.remove(f)
        self._refresh_fandoms()
        self.select_fandom(NO_FANDOM)

    def _update_fandom(self, key, value):
        """Folder changes while a fandom is selected are saved to that fandom."""
        f = self._fandom(self.fandom_var.get())
        if f:
            f[key] = value

    def _ask_dir(self, title, current):
        path = filedialog.askdirectory(
            title=title, mustexist=False,
            initialdir=current if current and os.path.isdir(current) else os.path.expanduser("~"))
        return os.path.normpath(path) if path else None

    def choose_download_dir(self):
        path = self._ask_dir("Choose download folder", self.download_dir_var.get())
        if path:
            self.download_dir_var.set(path)
            self._update_fandom("download_dir", path)
            save_settings(self.current_settings())

    def _open_folder(self, path):
        """Open a folder in Explorer, creating it first if it doesn't exist yet."""
        try:
            os.makedirs(path, exist_ok=True)
            os.startfile(path)
        except OSError as e:
            show_error("Could not open folder", f"{path}\n\n{e}")

    def open_download_dir(self):
        self._open_folder(self.download_dir_var.get() or DOWNLOAD_DIR)

    def open_quick_save_dir(self):
        if self.quick_save_dir:
            self._open_folder(self.quick_save_dir)
        elif self.image_path:
            self._open_folder(os.path.dirname(os.path.abspath(self.image_path)))
        else:
            messagebox.showinfo("No folder yet", "Quick save is set to save beside the image. "
                                "Open an image first, or choose a quick save folder.")

    def choose_quick_save_dir(self):
        current = self.quick_save_dir or (os.path.dirname(self.image_path) if self.image_path else "")
        path = self._ask_dir("Choose quick save folder", current)
        if path:
            self.set_quick_save_dir(path)

    def set_quick_save_dir(self, path):
        self.quick_save_dir = path
        self.quick_save_label.set(path or SAME_AS_IMAGE)
        self._update_fandom("quick_save_dir", path)
        save_settings(self.current_settings())

    def open_image(self):
        path = filedialog.askopenfilename(
            title="Open image or video",
            filetypes=[("Images and videos", " ".join("*" + e for e in IMAGE_EXTS + VIDEO_EXTS)),
                       ("Images", " ".join("*" + e for e in IMAGE_EXTS)),
                       ("Videos", " ".join("*" + e for e in VIDEO_EXTS)), ("All files", "*.*")])
        if path and self.load(path):
            self.find_post(path)

    def find_post(self, path):
        """Find a manually opened file's original post from its name (also for '<name>_credit'
        copies). If found, fill in the artist name and post link."""
        import find_sources  # imported here: find_sources imports this module
        self.post_url = None
        self.open_post_btn.config(state="disabled")

        def done(result):
            if path != self.image_path:
                return  # another file was opened meanwhile
            post, message = (None, f"could not find the post: {result}") if isinstance(result, Exception) \
                else result
            if post:
                self.post_url = post["url"]
                self.open_post_btn.config(state="normal")
                self.url_var.set(post["url"])
                self.name_var.set(f"X: @{post['handle']}")
                note = f"  · post by @{post['handle']} ({message})"
            else:
                note = f"  · {message}" if message else ""
            self.info.config(text=self.info.cget("text") + note)

        def job(progress):
            _net.progress = lambda text: None  # keep the opened file's details on the status line
            return find_sources.find_post_for_file(path)

        self._background(job, done)

    def load(self, path):
        try:
            img, animation, is_video = load_media(path)
        except Exception as e:
            show_error("Could not open file", str(e))
            return False
        self.image, self.image_path, self.animation = img, path, animation
        self.video_path = path if is_video else None
        if path not in self.batch:
            self._clear_batch()
        else:
            self._highlight_batch()
        frames = f", {len(animation[0])} frames" if animation else ", video" if is_video else ""
        self.download_note = ""
        self.info.config(text=f"{os.path.basename(path)}  ({img.width}×{img.height}{frames})")
        self.schedule_preview()
        return True

    def paste_url(self, quick_save=False):
        """Replace the URL box with the clipboard text, and fetch it if it's a post link.

        With quick_save, the downloaded media is quick-saved as soon as it loads."""
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            self.info.config(text="Clipboard is empty")
            return
        self.url_var.set(text.strip())
        if parse_tweet_url(self.url_var.get()):
            self.fetch_tweet(quick_save=quick_save)
        else:
            self.info.config(text="Clipboard doesn't contain a Twitter/X post link")

    def _set_busy(self, busy, buttons=None):
        for b in buttons or (self.save_buttons + self.fetch_buttons):
            b.config(state="disabled" if busy else "normal")

    def _set_fetching(self, fetching):
        """Disable the download buttons and show Cancel while a post is looked up or downloaded."""
        self._set_busy(fetching, self.fetch_buttons)
        if fetching:
            self.fetch_cancel = threading.Event()
            self.cancel_btn.config(state="normal")
            self.cancel_btn.pack(side="left", padx=(6, 0), before=self.open_post_btn)
        else:
            self.cancel_btn.pack_forget()

    def cancel_fetch(self):
        self.fetch_cancel.set()
        self.cancel_btn.config(state="disabled")
        self.info.config(text="Cancelling…")

    def _background(self, job, on_done, cancel=None):
        """Run job(progress) off the UI thread, then on_done(result_or_exception) on it.

        job may call progress(text) to update the status line. Tk isn't thread-safe, so the
        worker only stores values and the UI thread polls for them. Network calls made through
        retrying() report their retries with progress and stop when `cancel` (an Event) is set."""
        box, status = [], [None]

        def work():
            _net.progress = lambda text: status.__setitem__(0, text)
            _net.cancel = cancel or threading.Event()
            try:
                box.append(job(lambda text: status.__setitem__(0, text)))
            except Exception as e:
                box.append(e)

        def poll():
            if status[0]:
                self.info.config(text=status[0])
                status[0] = None
            if box:
                on_done(box[0])
            else:
                self.root.after(100, poll)

        threading.Thread(target=work, daemon=True).start()
        self.root.after(100, poll)

    def fetch_tweet(self, quick_save=False):
        url = self.url_var.get().strip()
        if not url:
            return
        parsed = parse_tweet_url(url)
        if not parsed:
            show_error("Not a post URL", "Paste a link like https://x.com/artist/status/123…")
            return
        if str(self.fetch_btn["state"]) == "disabled":
            return  # a download is already running
        self._set_fetching(True)
        self.info.config(text="Looking up post…")
        self.post_url = url if url.lower().startswith("http") else "https://" + url
        self.open_post_btn.config(state="normal")
        tweet_id, index = parsed
        download_dir, keep_video = self.download_dir_var.get(), self.download_as_video_var.get()

        def job(progress):
            handle, items = retrying(lambda: fetch_tweet_info(tweet_id), "Looking up post")
            already = None
            if len(items) > 1 and not (index is not None and 0 <= index < len(items)):
                # the picker marks items already in the download folder; listing a synced folder
                # can hang (e.g. a stuck cloud client), so give up on that after STALL_LIMIT seconds
                progress("Checking the download folder…")
                try:
                    already = _watched(lambda: {
                        i for i, item in enumerate(items)
                        if find_downloaded(download_dir, tweet_id, i, media_ext(item, keep_video),
                                           media_id(item))}, _net.cancel)
                except TimeoutError:
                    already = None
            return handle, items, already

        self._background(job, lambda result: self._info_done(result, tweet_id, index, quick_save),
                         cancel=self.fetch_cancel)

    def _info_done(self, result, tweet_id, index, quick_save):
        if isinstance(result, Cancelled):
            self._set_fetching(False)
            self.info.config(text="Download cancelled")
            return
        if isinstance(result, Exception):
            self._set_fetching(False)
            self.info.config(text="Download failed")
            show_error("Could not download", result)
            return
        handle, items, already = result
        if not items:
            self._set_fetching(False)
            self.info.config(text="Nothing to download")
            show_error("Could not download", f"Post by @{handle} has no photos, GIFs or videos.")
            return
        if index is not None and 0 <= index < len(items):
            chosen = [index]  # the link points at one specific photo/video
        elif len(items) == 1:
            chosen = [0]
        else:
            self.info.config(text=f"Choose what to download from @{handle}'s post…"
                             + ("  (couldn't check the download folder for earlier downloads)"
                                if already is None else ""))
            self.cancel_btn.pack_forget()  # the picker has its own Cancel

            def cancelled():
                self._set_fetching(False)
                self.info.config(text="Download cancelled")

            MediaPicker(self.root, handle, items, quick_save,
                        lambda sel, qs: self._download_items(handle, tweet_id, items, sel, qs), cancelled,
                        already or set())
            return
        self._download_items(handle, tweet_id, items, chosen, quick_save)

    def _download_items(self, handle, tweet_id, items, indices, quick_save):
        download_dir = self.download_dir_var.get()
        keep_video = self.download_as_video_var.get()
        credit_dir = self.quick_save_dir or download_dir
        self._set_fetching(True)

        def job(progress):
            results = []
            for n, i in enumerate(indices, 1):
                progress(f"Downloading {n} of {len(indices)} ({describe_item(items[i])})…"
                         if len(indices) > 1 else "Downloading…")
                try:
                    path, status = get_media_item(items[i], download_dir, handle, tweet_id, i, keep_video,
                                                  credit_dir)
                    thumb = file_thumbnail(path) if len(indices) > 1 else None
                    results.append((i, path, thumb, status))
                except Cancelled as e:
                    results.append((i, e, None, None))
                    break  # skip the remaining items too
                except Exception as e:
                    results.append((i, e, None, None))
            return results

        self._background(job, lambda results: self._downloads_done(handle, results, quick_save),
                         cancel=self.fetch_cancel)

    def _downloads_done(self, handle, results, quick_save):
        self._set_fetching(False)
        if isinstance(results, Exception):  # unexpected failure outside the per-item handling
            results = [(0, results, None, None)]
        cancelled = any(isinstance(err, Cancelled) for _, err, _, _ in results)
        results = [r for r in results if not isinstance(r[1], Cancelled)]
        if cancelled and not results:
            self.info.config(text="Download cancelled")
            return
        ok, seen = [], set()
        for _, path, thumb, _ in results:
            # two items can resolve to the same file (identical pictures); show it once
            if not isinstance(path, Exception) and os.path.normcase(path) not in seen:
                seen.add(os.path.normcase(path))
                ok.append((path, thumb))
        failed = [(i, err) for i, err, _, _ in results if isinstance(err, Exception)]
        skipped = sum(1 for *_, status in results if status in ("existing", "renamed", "duplicate"))
        if ok:
            self.name_var.set(f"X: @{handle}")
            if len(ok) > 1:
                self._show_batch([p for p, _ in ok], [t for _, t in ok])
            else:
                self._clear_batch()
            loaded = self.load(ok[0][0])
            if loaded:
                if skipped:
                    self.download_note = ("  (already downloaded, used the existing file)" if len(results) == 1
                                          else f"  ({skipped} of {len(results)} already downloaded)")
                self.info.config(text=self.info.cget("text") + self.download_note)
            if loaded and quick_save:
                if len(ok) > 1:
                    self.quick_save_all()
                else:
                    self.quick_save_image()
        if cancelled:
            self.info.config(text=self.info.cget("text") + "  (cancelled the rest)")
        if failed:
            details = "\n".join(f"Item {i + 1}: {err}" for i, err in failed)
            if not ok:
                self.info.config(text="Download failed")
            show_error("Could not download",
                                 f"{len(failed)} of {len(results)} item(s) failed:\n\n{details}")

    # ------------------------------------------------------------ batch strip
    def _show_batch(self, paths, thumbs):
        self._clear_batch()
        self.batch = list(paths)
        ttk.Label(self.batch_frame, text="From this post:").pack(side="left", padx=(0, 6))
        self._batch_buttons = []
        for path, thumb in zip(paths, thumbs):
            photo = ImageTk.PhotoImage(thumb) if thumb else None
            self._batch_photos.append(photo)
            b = tk.Button(self.batch_frame, image=photo, text=os.path.basename(path) if not photo else "",
                          relief="flat", bd=3, command=lambda p=path: self.load(p))
            b.pack(side="left", padx=2)
            self._batch_buttons.append((path, b))
        self.quick_all_btn = ttk.Button(self.batch_frame, text=f"Quick save all ({len(paths)})",
                                        command=self.quick_save_all)
        self.quick_all_btn.pack(side="left", padx=(10, 0))
        ttk.Button(self.batch_frame, text="Close", command=self._clear_batch).pack(side="left", padx=6)
        self.batch_frame.pack(fill="x", before=self.preview)
        self._highlight_batch()

    def _highlight_batch(self):
        for path, b in getattr(self, "_batch_buttons", []):
            current = path == self.image_path
            b.config(relief="solid" if current else "flat", bg="#2f7de1" if current else "#d9d9d9")

    def _clear_batch(self):
        self.batch, self._batch_photos, self._batch_buttons = [], [], []
        for child in self.batch_frame.winfo_children():
            child.destroy()
        self.batch_frame.pack_forget()

    def quick_save_all(self):
        """Quick save every item in the strip with the current credit settings."""
        if not self.batch:
            return
        s = self.current_settings()
        save_video = self.save_as_video_var.get()
        out_dir = self.quick_save_dir
        sources = list(self.batch)
        buttons = self.save_buttons + self.fetch_buttons + (self.quick_all_btn,)
        self._set_busy(True, buttons)

        def job(progress):
            saved, failed = [], []
            for n, src in enumerate(sources, 1):
                progress(f"Saving {n} of {len(sources)}…")
                try:
                    ext = (".mp4" if save_video else ".gif") if is_motion_file(src) else None
                    dest = quick_save_path(src, out_dir, ext)
                    credit_file(src, dest, s)
                    saved.append(dest)
                except Exception as e:
                    failed.append((os.path.basename(src), e))
            return saved, failed

        def done(result):
            self._set_busy(False, buttons)
            if isinstance(result, Exception):
                result = ([], [("save", result)])
            saved, failed = result
            save_settings(s)
            self.info.config(text=f"Saved {len(saved)} of {len(sources)} files" + self.download_note)
            if failed:
                show_error("Could not save", "\n".join(f"{name}: {error_text(e)}" for name, e in failed))

        self._background(job, done)

    def compose(self):
        s = self.current_settings()
        return render(self.image, s["name"], s["bar_pct"], s["text_pct"], s["font"], s["align"])

    def schedule_preview(self):
        if self._preview_job:
            self.root.after_cancel(self._preview_job)
        self._preview_job = self.root.after(120, self.update_preview)

    def update_preview(self):
        self._preview_job = None
        if self.image is None:
            return
        out = self.compose()
        box_w = max(1, self.preview.winfo_width() - 10)
        box_h = max(1, self.preview.winfo_height() - 10)
        out.thumbnail((box_w, box_h), Image.LANCZOS)
        self._photo = ImageTk.PhotoImage(out)
        self.preview.config(image=self._photo)

    def save_image(self):
        if self.image is None:
            messagebox.showinfo("Nothing to save", "Open an image first.")
            return
        base, ext = os.path.splitext(self.image_path)
        ext = self._motion_ext() or (ext.lower() if ext.lower() in IMAGE_EXTS else ".jpg")
        path = filedialog.asksaveasfilename(
            title="Save image", initialdir=os.path.dirname(self.image_path),
            initialfile=os.path.basename(base) + "_credit" + ext, defaultextension=ext,
            filetypes=[("JPEG", "*.jpg *.jpeg"), ("PNG", "*.png"), ("WebP", "*.webp"), ("GIF", "*.gif"),
                       ("MP4 video", "*.mp4"), ("All files", "*.*")])
        if not path:
            return
        self._save_image_to_path(path)

    def quick_save_image(self):
        if self.image is None:
            messagebox.showinfo("Nothing to save", "Open an image first.")
            return
        try:
            path = quick_save_path(self.image_path, self.quick_save_dir, self._motion_ext())
        except OSError as e:
            show_error("Could not save", f"Quick save folder is not usable:\n{e}")
            return
        self._save_image_to_path(path)

    def _motion_ext(self):
        """Output extension for GIF/video sources (per the MP4 checkbox), else None."""
        if self.animation or self.video_path:
            return ".mp4" if self.save_as_video_var.get() else ".gif"
        return None

    def _save_image_to_path(self, path):
        ext = os.path.splitext(path)[1].lower()
        if ext == ".mp4" and not (self.animation or self.video_path):
            show_error("Could not save", "MP4 output is only for GIFs and videos.")
            return
        s = self.current_settings()
        src = self.image_path
        if self.animation:
            busy = f"Saving animation ({len(self.animation[0])} frames)…"
        elif self.video_path or ext == ".mp4":
            busy = f"Saving {'GIF' if ext == '.gif' else 'MP4'}…"
        else:
            busy = "Saving…"
        self.info.config(text=busy)
        self._set_busy(True)

        def done(result):
            self._set_busy(False)
            if isinstance(result, Exception):
                self.info.config(text="Save failed")
                show_error("Could not save", result)
                return
            save_settings(s)
            self.info.config(text=f"Saved {os.path.basename(path)}" + self.download_note)

        self._background(lambda progress: credit_file(src, path, s), done)

    def open_source_finder(self):
        import find_sources  # imported here: find_sources imports this module
        win = getattr(self, "_source_finder", None)
        if win is not None and win.winfo_exists():
            win.lift()
            return
        self._source_finder = find_sources.SourceFinder(self.root)

    def open_duplicate_finder(self):
        import duplicates  # imported here: duplicates imports this module
        win = getattr(self, "_duplicate_finder", None)
        if win is not None and win.winfo_exists():
            win.lift()
            return
        self._duplicate_finder = duplicates.DuplicateFinder(self.root)

    def on_close(self):
        save_settings(self.current_settings())
        self.root.destroy()


ICON_FILE = "milky_small_icon.png"
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)


def icon_images(sizes=ICON_SIZES):
    """The app icon at each size, trimmed to the drawing on a transparent square.
    Bundled with the EXE in sys._MEIPASS."""
    folder = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    img = Image.open(os.path.join(folder, ICON_FILE)).convert("RGBA")
    img = img.crop(img.getchannel("A").getbbox() or (0, 0, *img.size))
    n = max(img.size)
    square = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    square.paste(img, ((n - img.width) // 2, (n - img.height) // 2))
    return [square.resize((s, s), Image.LANCZOS) for s in sizes]


def save_icon(path):
    """Write the multi-size .ico used for the EXE (called by build_exe.bat)."""
    images = icon_images()
    images[-1].save(path, sizes=[im.size for im in images], append_images=images[:-1])


def set_window_icon(root):
    """Use the app icon for the title bar and taskbar."""
    try:
        root._icons = [ImageTk.PhotoImage(im) for im in icon_images((64, 32, 16))]
        root.iconphoto(True, *root._icons)
    except Exception:
        pass  # no icon is better than not starting


def main():
    root = tk.Tk()
    set_window_icon(root)
    # The EXE has no console, so show unexpected errors in a dialog instead of losing them.
    def report_error(exc_type, exc, tb):
        import traceback
        show_error("Image Credit error",
                             "".join(traceback.format_exception(exc_type, exc, tb))[-2000:])
    root.report_callback_exception = report_error
    try:
        App(root, sys.argv[1] if len(sys.argv) > 1 else None)
    except Exception:
        report_error(*sys.exc_info())
        raise
    root.mainloop()


if __name__ == "__main__":
    main()
