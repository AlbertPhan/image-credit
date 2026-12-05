"""Image Credit: add an artist's name on a black bar below an image.

Bar height is a percentage of the image height and text size is a
percentage of the bar, so the credit looks the same at any resolution.

Run:  python image_credit.py [optional_image_path_or_twitter_url]
"""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
import urllib.request
from tkinter import filedialog, messagebox, ttk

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
            "download_as_video": False, "save_as_video": False}
SAME_AS_IMAGE = "Same folder as image"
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


def _get_json(url):
    req = urllib.request.Request(url, headers=HTTP_HEADERS)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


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


def fetch_tweet_info(tweet_id):
    """Return (screen_name, [(kind, url)]) using public tweet-embed APIs.

    kind is "photo", "gif" (Twitter serves GIFs as silent MP4 videos) or "video".
    """
    errors = []
    try:
        t = _get_json(f"https://api.fxtwitter.com/status/{tweet_id}")["tweet"]
        items = []
        for m in (t.get("media") or {}).get("all", []):
            if m.get("type") == "photo":
                items.append(("photo", m["url"]))
            elif m.get("type") in ("gif", "video"):
                items.append(_fx_video_item(m))
        return t["author"]["screen_name"], items
    except Exception as e:
        errors.append(f"fxtwitter: {e}")
    try:
        t = _get_json(f"https://api.vxtwitter.com/Twitter/status/{tweet_id}")
        kinds = {"image": "photo", "gif": "gif", "video": "video"}
        items = [(kinds[m["type"]], m["url"]) for m in t.get("media_extended", []) if m.get("type") in kinds]
        if not items:
            items = [("photo", u) for u in t.get("mediaURLs", []) if "/media/" in u]
        return t["user_screen_name"], items
    except Exception as e:
        errors.append(f"vxtwitter: {e}")
    raise RuntimeError("Could not fetch tweet.\n" + "\n".join(errors))


def find_ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def run_ffmpeg(args, what):
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("GIF and video support needs ffmpeg: install it, "
                           "or run  pip install imageio-ffmpeg")
    result = subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", *args], capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode != 0:
        err = result.stderr.decode("utf-8", "replace").strip()[-500:]
        raise RuntimeError(f"ffmpeg could not {what}:\n{err}")
    return result.stdout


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
    bar_file = dest + ".bar.png"
    bar.save(bar_file)
    try:
        stack = f"[0:v]pad=iw:ih+{bar.height}:0:0:black[p];[p][1:v]overlay=0:H-h"
        if to_gif:
            pre = gif_limit_filter() if limit_gif else ""
            graph = f"{stack}[s];[s]{pre}{GIF_PALETTE_FILTER}"
            trim = ["-t", str(VIDEO_GIF_MAX_SECONDS)] if limit_gif else []
            run_ffmpeg([*trim, "-i", src, "-i", bar_file, "-filter_complex", graph,
                        "-an", "-loop", "0", dest], "make the GIF")
        else:
            # H.264 needs even dimensions.
            graph = f"{stack},pad=ceil(iw/2)*2:ceil(ih/2)*2,format=yuv420p[v]"
            run_ffmpeg(["-i", src, "-i", bar_file, "-filter_complex", graph,
                        "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-crf", "18",
                        "-preset", "medium", "-c:a", "aac", "-b:a", "192k",
                        "-movflags", "+faststart", dest], "make the MP4")
    finally:
        if os.path.exists(bar_file):
            os.remove(bar_file)


def mp4_to_gif(src, dest, limit=False):
    """Convert an MP4 to an animated GIF using ffmpeg.

    Twitter 'GIFs' are converted as-is. With limit=True (regular videos), the clip is
    trimmed and scaled down to the VIDEO_GIF_* limits, and the audio is dropped.
    """
    pre = gif_limit_filter() if limit else ""
    trim = ["-t", str(VIDEO_GIF_MAX_SECONDS)] if limit else []
    run_ffmpeg([*trim, "-i", src, "-an", "-vf", pre + GIF_PALETTE_FILTER, "-loop", "0", dest],
               "convert to GIF")


def _download(url, path):
    req = urllib.request.Request(url, headers=HTTP_HEADERS)
    with urllib.request.urlopen(req, timeout=60) as r, open(path, "wb") as f:
        shutil.copyfileobj(r, f)


def download_tweet_image(url, download_dir=DOWNLOAD_DIR, keep_video=False):
    """Download the chosen photo/GIF/video from a tweet. Returns (local_path, handle, media_count).

    GIFs and videos are converted to animated GIF files, or kept as MP4 with keep_video."""
    parsed = parse_tweet_url(url)
    if not parsed:
        raise ValueError("That doesn't look like a Twitter/X post URL.")
    tweet_id, index = parsed
    handle, items = fetch_tweet_info(tweet_id)
    if not items:
        raise RuntimeError(f"Post by @{handle} has no photos, GIFs or videos.")
    if index is None or not 0 <= index < len(items):
        index = 0
    kind, media_url = items[index]
    os.makedirs(download_dir, exist_ok=True)
    stem = os.path.join(download_dir, f"{handle}_{tweet_id}_{index + 1}")

    if kind in ("gif", "video") and keep_video:
        path = stem + ".mp4"
        _download(media_url, path)
        return path, handle, len(items)
    if kind in ("gif", "video"):
        path = stem + ".gif"
        tmp = stem + ".download.mp4"
        try:
            _download(media_url, tmp)
            mp4_to_gif(tmp, path, limit=(kind == "video"))
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        return path, handle, len(items)
    if kind == "gif_file":
        path = stem + ".gif"
        _download(media_url, path)
        return path, handle, len(items)

    if "pbs.twimg.com/media/" in media_url and "name=" not in media_url:
        media_url += ("&" if "?" in media_url else "?") + "name=orig"
    ext = os.path.splitext(media_url.split("?")[0])[1].lower() or ".jpg"
    path = stem + ext
    _download(media_url, path)
    return path, handle, len(items)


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

    ext overrides the output extension (default: same as the source)."""
    base, src_ext = os.path.splitext(image_path)
    ext = ext or src_ext
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        base = os.path.join(out_dir, os.path.basename(base))
    if ext.lower() not in IMAGE_EXTS + (".mp4",):
        ext = ".jpg"

    path = base + "_credit" + ext.lower()
    suffix = 2
    while os.path.exists(path):
        path = f"{base}_credit_{suffix}{ext.lower()}"
        suffix += 1
    return path


class App:
    def __init__(self, root, initial_path=None):
        self.root = root
        self.image = None
        self.image_path = None
        self.animation = None  # (frames, durations, loop) for animated GIF/WebP/PNG
        self.video_path = None  # set when the loaded file is a video
        self._preview_job = None
        self._photo = None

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

        dir_row = ttk.Frame(root, padding=(6, 0, 6, 6))
        dir_row.pack(fill="x")
        ttk.Label(dir_row, text="Download to:").pack(side="left")
        ttk.Label(dir_row, textvariable=self.download_dir_var, foreground="#555555").pack(
            side="left", fill="x", expand=True, padx=6)
        ttk.Checkbutton(dir_row, text="Keep GIFs/videos as MP4", variable=self.download_as_video_var,
                        command=lambda: save_settings(self.current_settings())).pack(side="left", padx=(0, 6))
        ttk.Button(dir_row, text="Change folder…", command=self.choose_download_dir).pack(side="left")
        ttk.Button(dir_row, text="Open", command=self.open_download_dir).pack(side="left", padx=(6, 0))

        qs_row = ttk.Frame(root, padding=(6, 0, 6, 6))
        qs_row.pack(fill="x")
        ttk.Label(qs_row, text="Quick save to:").pack(side="left")
        ttk.Label(qs_row, textvariable=self.quick_save_label, foreground="#555555").pack(
            side="left", fill="x", expand=True, padx=6)
        ttk.Checkbutton(qs_row, text="Save GIFs/videos as MP4", variable=self.save_as_video_var,
                        command=lambda: save_settings(self.current_settings())).pack(side="left", padx=(0, 6))
        ttk.Button(qs_row, text="Change folder…", command=self.choose_quick_save_dir).pack(side="left")
        ttk.Button(qs_row, text="Same as image", command=lambda: self.set_quick_save_dir("")).pack(
            side="left", padx=(6, 0))
        ttk.Button(qs_row, text="Open", command=self.open_quick_save_dir).pack(side="left", padx=(6, 0))

        self.preview = tk.Label(root, bg="#333333")
        self.preview.pack(fill="both", expand=True, padx=6)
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
            else:
                self.load(initial_path)

    def current_settings(self):
        return {"name": self.name_var.get(), "bar_pct": self.bar_var.get(),
                "text_pct": self.text_var.get(), "font": self.font_var.get(),
                "align": self.align_var.get(), "download_dir": self.download_dir_var.get(),
                "quick_save_dir": self.quick_save_dir,
                "download_as_video": self.download_as_video_var.get(),
                "save_as_video": self.save_as_video_var.get()}

    def _ask_dir(self, title, current):
        path = filedialog.askdirectory(
            title=title, mustexist=False,
            initialdir=current if current and os.path.isdir(current) else os.path.expanduser("~"))
        return os.path.normpath(path) if path else None

    def choose_download_dir(self):
        path = self._ask_dir("Choose download folder", self.download_dir_var.get())
        if path:
            self.download_dir_var.set(path)
            save_settings(self.current_settings())

    def _open_folder(self, path):
        """Open a folder in Explorer, creating it first if it doesn't exist yet."""
        try:
            os.makedirs(path, exist_ok=True)
            os.startfile(path)
        except OSError as e:
            messagebox.showerror("Could not open folder", f"{path}\n\n{e}")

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
        save_settings(self.current_settings())

    def open_image(self):
        path = filedialog.askopenfilename(
            title="Open image or video",
            filetypes=[("Images and videos", " ".join("*" + e for e in IMAGE_EXTS + VIDEO_EXTS)),
                       ("Images", " ".join("*" + e for e in IMAGE_EXTS)),
                       ("Videos", " ".join("*" + e for e in VIDEO_EXTS)), ("All files", "*.*")])
        if path:
            self.load(path)

    def load(self, path):
        animation = video = None
        try:
            if path.lower().endswith(VIDEO_EXTS):
                img, video = video_first_frame(path), path
            else:
                img = Image.open(path)
                animation = read_animation(img)
                if animation:
                    img = animation[0][0]
                else:
                    img = ImageOps.exif_transpose(img)
                    img.load()
        except Exception as e:
            messagebox.showerror("Could not open file", str(e))
            return False
        self.image, self.image_path, self.animation, self.video_path = img, path, animation, video
        frames = f", {len(animation[0])} frames" if animation else ", video" if video else ""
        self.info.config(text=f"{os.path.basename(path)}  ({img.width}×{img.height}{frames})")
        self.schedule_preview()
        return True

    def paste_url(self, quick_save=False):
        """Replace the URL box with the clipboard text, and fetch it if it's a post link.

        With quick_save, the downloaded image is quick-saved as soon as it loads."""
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

    def fetch_tweet(self, quick_save=False):
        url = self.url_var.get().strip()
        if not url:
            return
        if not parse_tweet_url(url):
            messagebox.showerror("Not a post URL", "Paste a link like https://x.com/artist/status/123…")
            return
        if str(self.fetch_btn["state"]) == "disabled":
            return  # a download is already running
        for b in self.fetch_buttons:
            b.config(state="disabled")
        self.info.config(text="Downloading…")
        download_dir = self.download_dir_var.get()
        keep_video = self.download_as_video_var.get()

        box = []

        def work():
            try:
                box.append(download_tweet_image(url, download_dir, keep_video))
            except Exception as e:
                box.append(e)

        # Tk isn't thread-safe, so the worker only stores its result and the
        # UI thread polls for it.
        def poll():
            if box:
                self._fetch_done(box[0], quick_save)
            else:
                self.root.after(100, poll)

        threading.Thread(target=work, daemon=True).start()
        self.root.after(100, poll)

    def _fetch_done(self, result, quick_save=False):
        for b in self.fetch_buttons:
            b.config(state="normal")
        if isinstance(result, Exception):
            self.info.config(text="Download failed")
            messagebox.showerror("Could not download", str(result))
            return
        path, handle, count = result
        self.name_var.set(f"X: @{handle}")
        if not self.load(path):
            return
        if quick_save:
            self.quick_save_image()
        if count > 1:
            self.info.config(text=self.info.cget("text") + f"  [post has {count} photos/videos; add /photo/N to the URL for others]")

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
            messagebox.showerror("Could not save", f"Quick save folder is not usable:\n{e}")
            return
        self._save_image_to_path(path)

    def _motion_ext(self):
        """Output extension for GIF/video sources (per the MP4 checkbox), else None."""
        if self.animation or self.video_path:
            return ".mp4" if self.save_as_video_var.get() else ".gif"
        return None

    def _save_image_to_path(self, path):
        ext = os.path.splitext(path)[1].lower()
        try:
            if ext == ".mp4":
                if not (self.animation or self.video_path):
                    messagebox.showerror("Could not save", "MP4 output is only for GIFs and videos.")
                    return
                self._save_motion_with_ffmpeg(path, to_gif=False)
                return
            if self.video_path and ext == ".gif":
                self._save_motion_with_ffmpeg(path, to_gif=True)
                return
            if self.animation and ext in ANIMATED_EXTS:
                self._save_animation_in_background(path)
                return
            out = self.compose()
            if path.lower().endswith((".jpg", ".jpeg")):
                out.save(path, quality=95, subsampling=0)
            else:
                out.save(path)
        except Exception as e:
            messagebox.showerror("Could not save", str(e))
            return
        save_settings(self.current_settings())
        self.info.config(text=f"Saved {os.path.basename(path)}")

    def _save_animation_in_background(self, path):
        """Save an animated GIF/WebP/PNG with Pillow, adding the bar to every frame."""
        frames, durations, loop = self.animation
        s = self.current_settings()

        def job():
            out = render_animation(frames, s["name"], s["bar_pct"], s["text_pct"], s["font"], s["align"])
            save_animation(out, durations, loop, path)

        self._run_save_in_background(path, job, f"Saving animation ({len(frames)} frames)…",
                                     f" ({len(frames)} frames)")

    def _save_motion_with_ffmpeg(self, path, to_gif):
        """Save a video (or GIF) with the credit bar using ffmpeg, as MP4 or GIF."""
        s = self.current_settings()
        first = self.compose()
        bar = first.crop((0, self.image.height, first.width, first.height))
        src = self.video_path or self.image_path
        # Videos turned into GIFs get the same size/fps/length limits as downloads.
        limit = bool(self.video_path) and to_gif

        def job():
            credit_motion(src, path, bar, to_gif, limit_gif=limit)

        kind = "GIF" if to_gif else "MP4"
        self._run_save_in_background(path, job, f"Saving {kind}…", "", settings=s)

    def _run_save_in_background(self, path, job, busy_text, done_suffix, settings=None):
        """Run a slow save off the UI thread; the UI thread polls for the result."""
        s = settings or self.current_settings()
        buttons = self.save_buttons + self.fetch_buttons
        for b in buttons:
            b.config(state="disabled")
        self.info.config(text=busy_text)
        box = []

        def work():
            try:
                job()
                box.append(None)
            except Exception as e:
                box.append(e)

        def poll():
            if not box:
                self.root.after(100, poll)
                return
            for b in buttons:
                b.config(state="normal")
            if box[0] is not None:
                self.info.config(text="Save failed")
                messagebox.showerror("Could not save", str(box[0]))
                return
            save_settings(s)
            self.info.config(text=f"Saved {os.path.basename(path)}{done_suffix}")

        threading.Thread(target=work, daemon=True).start()
        self.root.after(100, poll)

    def on_close(self):
        save_settings(self.current_settings())
        self.root.destroy()


def main():
    root = tk.Tk()
    # The EXE has no console, so show unexpected errors in a dialog instead of losing them.
    def report_error(exc_type, exc, tb):
        import traceback
        messagebox.showerror("Image Credit error",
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
