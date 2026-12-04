"""Image Credit: add an artist's name on a black bar below an image.

Bar height is a percentage of the image height and text size is a
percentage of the bar, so the credit looks the same at any resolution.

Run:  python image_credit.py [optional_image_path_or_twitter_url]
"""

import json
import os
import re
import sys
import threading
import tkinter as tk
import urllib.request
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageTk

APP_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(APP_DIR, "settings.json")
DOWNLOAD_DIR = os.path.join(APP_DIR, "downloads")
TWEET_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.|mobile\.)?(?:twitter|x|fxtwitter|vxtwitter|fixupx|fixvx)\.com/"
    r"(?:#!/)?([^/?#]+)/status(?:es)?/(\d+)(?:/photo/(\d+))?", re.IGNORECASE)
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
            "download_dir": DOWNLOAD_DIR, "quick_save_dir": ""}
SAME_AS_IMAGE = "Same folder as image"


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


def fetch_tweet_info(tweet_id):
    """Return (screen_name, [photo_urls]) using public tweet-embed APIs."""
    errors = []
    try:
        t = _get_json(f"https://api.fxtwitter.com/status/{tweet_id}")["tweet"]
        photos = [p["url"] for p in (t.get("media") or {}).get("photos", [])]
        return t["author"]["screen_name"], photos
    except Exception as e:
        errors.append(f"fxtwitter: {e}")
    try:
        t = _get_json(f"https://api.vxtwitter.com/Twitter/status/{tweet_id}")
        photos = [m["url"] for m in t.get("media_extended", []) if m.get("type") == "image"]
        if not photos:
            photos = [u for u in t.get("mediaURLs", []) if "/media/" in u]
        return t["user_screen_name"], photos
    except Exception as e:
        errors.append(f"vxtwitter: {e}")
    raise RuntimeError("Could not fetch tweet.\n" + "\n".join(errors))


def download_tweet_image(url, download_dir=DOWNLOAD_DIR):
    """Download the chosen photo from a tweet. Returns (local_path, handle, photo_count)."""
    parsed = parse_tweet_url(url)
    if not parsed:
        raise ValueError("That doesn't look like a Twitter/X post URL.")
    tweet_id, index = parsed
    handle, photos = fetch_tweet_info(tweet_id)
    if not photos:
        raise RuntimeError(f"Post by @{handle} has no photos.")
    if index is None or not 0 <= index < len(photos):
        index = 0
    photo_url = photos[index]
    if "pbs.twimg.com/media/" in photo_url and "name=" not in photo_url:
        photo_url += ("&" if "?" in photo_url else "?") + "name=orig"

    ext = os.path.splitext(photo_url.split("?")[0])[1].lower() or ".jpg"
    os.makedirs(download_dir, exist_ok=True)
    path = os.path.join(download_dir, f"{handle}_{tweet_id}_{index + 1}{ext}")
    req = urllib.request.Request(photo_url, headers=HTTP_HEADERS)
    with urllib.request.urlopen(req, timeout=30) as r, open(path, "wb") as f:
        f.write(r.read())
    return path, handle, len(photos)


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


def quick_save_path(image_path, out_dir=""):
    """Path for a quick save: '<name>_credit.<ext>' in out_dir (or beside the image)."""
    base, ext = os.path.splitext(image_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        base = os.path.join(out_dir, os.path.basename(base))
    if ext.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"):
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

        top = ttk.Frame(root, padding=6)
        top.pack(fill="x")
        ttk.Button(top, text="Open image…", command=self.open_image).pack(side="left")
        ttk.Button(top, text="Save as…", command=self.save_image).pack(side="left", padx=6)
        ttk.Button(top, text="Quick save", command=self.quick_save_image).pack(side="left")
        self.info = ttk.Label(top, text="No image loaded")
        self.info.pack(side="left", padx=10)

        url_row = ttk.Frame(root, padding=(6, 0, 6, 6))
        url_row.pack(fill="x")
        ttk.Label(url_row, text="Twitter/X URL:").pack(side="left")
        self.url_var = tk.StringVar()
        url_entry = ttk.Entry(url_row, textvariable=self.url_var)
        url_entry.pack(side="left", fill="x", expand=True, padx=6)
        url_entry.bind("<Return>", lambda e: self.fetch_tweet())
        ttk.Button(url_row, text="Paste", command=self.paste_url).pack(side="left", padx=(0, 6))
        self.fetch_btn = ttk.Button(url_row, text="Fetch", command=self.fetch_tweet)
        self.fetch_btn.pack(side="left")

        dir_row = ttk.Frame(root, padding=(6, 0, 6, 6))
        dir_row.pack(fill="x")
        ttk.Label(dir_row, text="Download to:").pack(side="left")
        ttk.Label(dir_row, textvariable=self.download_dir_var, foreground="#555555").pack(
            side="left", fill="x", expand=True, padx=6)
        ttk.Button(dir_row, text="Change folder…", command=self.choose_download_dir).pack(side="left")

        qs_row = ttk.Frame(root, padding=(6, 0, 6, 6))
        qs_row.pack(fill="x")
        ttk.Label(qs_row, text="Quick save to:").pack(side="left")
        ttk.Label(qs_row, textvariable=self.quick_save_label, foreground="#555555").pack(
            side="left", fill="x", expand=True, padx=6)
        ttk.Button(qs_row, text="Change folder…", command=self.choose_quick_save_dir).pack(side="left")
        ttk.Button(qs_row, text="Same as image", command=lambda: self.set_quick_save_dir("")).pack(
            side="left", padx=(6, 0))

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
                "quick_save_dir": self.quick_save_dir}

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
            title="Open image",
            filetypes=[("Images", "*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff"), ("All files", "*.*")])
        if path:
            self.load(path)

    def load(self, path):
        try:
            img = Image.open(path)
            img = ImageOps.exif_transpose(img)
            img.load()
        except Exception as e:
            messagebox.showerror("Could not open image", str(e))
            return
        self.image, self.image_path = img, path
        self.info.config(text=f"{os.path.basename(path)}  ({img.width}×{img.height})")
        self.schedule_preview()

    def paste_url(self):
        """Replace the URL box with the clipboard text, and fetch it if it's a post link."""
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            self.info.config(text="Clipboard is empty")
            return
        self.url_var.set(text.strip())
        if parse_tweet_url(self.url_var.get()):
            self.fetch_tweet()
        else:
            self.info.config(text="Clipboard doesn't contain a Twitter/X post link")

    def fetch_tweet(self):
        url = self.url_var.get().strip()
        if not url:
            return
        if not parse_tweet_url(url):
            messagebox.showerror("Not a post URL", "Paste a link like https://x.com/artist/status/123…")
            return
        self.fetch_btn.config(state="disabled")
        self.info.config(text="Downloading…")
        download_dir = self.download_dir_var.get()

        def work():
            try:
                result = download_tweet_image(url, download_dir)
            except Exception as e:
                result = e
            self.root.after(0, lambda: self._fetch_done(result))

        threading.Thread(target=work, daemon=True).start()

    def _fetch_done(self, result):
        self.fetch_btn.config(state="normal")
        if isinstance(result, Exception):
            self.info.config(text="Download failed")
            messagebox.showerror("Could not download", str(result))
            return
        path, handle, count = result
        self.name_var.set(f"X: @{handle}")
        self.load(path)
        if count > 1:
            self.info.config(text=self.info.cget("text") + f"  [post has {count} photos; add /photo/N to the URL for others]")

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
        ext = ext.lower() if ext.lower() in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff") else ".jpg"
        path = filedialog.asksaveasfilename(
            title="Save image", initialdir=os.path.dirname(self.image_path),
            initialfile=os.path.basename(base) + "_credit" + ext, defaultextension=ext,
            filetypes=[("JPEG", "*.jpg *.jpeg"), ("PNG", "*.png"), ("WebP", "*.webp"), ("All files", "*.*")])
        if not path:
            return
        self._save_image_to_path(path)

    def quick_save_image(self):
        if self.image is None:
            messagebox.showinfo("Nothing to save", "Open an image first.")
            return
        try:
            path = quick_save_path(self.image_path, self.quick_save_dir)
        except OSError as e:
            messagebox.showerror("Could not save", f"Quick save folder is not usable:\n{e}")
            return
        self._save_image_to_path(path)

    def _save_image_to_path(self, path):
        try:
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

    def on_close(self):
        save_settings(self.current_settings())
        self.root.destroy()


def main():
    root = tk.Tk()
    App(root, sys.argv[1] if len(sys.argv) > 1 else None)
    root.mainloop()


if __name__ == "__main__":
    main()
