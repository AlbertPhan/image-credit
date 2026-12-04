"""Image Credit: add an artist's name on a black bar below an image.

Bar height is a percentage of the image height and text size is a
percentage of the bar, so the credit looks the same at any resolution.

Run:  python image_credit.py [optional_image_path]
"""

import json
import os
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageTk

SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")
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
DEFAULTS = {"name": "", "bar_pct": 20, "text_pct": 60, "font": "Retro Gaming", "align": "center"}


def load_font(font_name, size):
    path = FONTS.get(font_name)
    if path:
        return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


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
    font = load_font(font_name, size)
    # Shrink until the name fits across the image width.
    while font.getlength(name) > w - 2 * margin and size > MIN_FONT_PX:
        size = max(MIN_FONT_PX, int(size * 0.9))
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


def quick_save_path(image_path):
    base, ext = os.path.splitext(image_path)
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

        top = ttk.Frame(root, padding=6)
        top.pack(fill="x")
        ttk.Button(top, text="Open image…", command=self.open_image).pack(side="left")
        ttk.Button(top, text="Save as…", command=self.save_image).pack(side="left", padx=6)
        ttk.Button(top, text="Quick save", command=self.quick_save_image).pack(side="left")
        self.info = ttk.Label(top, text="No image loaded")
        self.info.pack(side="left", padx=10)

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
            self.load(initial_path)

    def current_settings(self):
        return {"name": self.name_var.get(), "bar_pct": self.bar_var.get(),
                "text_pct": self.text_var.get(), "font": self.font_var.get(),
                "align": self.align_var.get()}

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
        self._save_image_to_path(quick_save_path(self.image_path))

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
