"""Find duplicate fan art: identical files, and the same picture saved at another size or quality.

Each group keeps its best copy (highest resolution, then largest file); the others are moved to the
Recycle Bin. If a removed copy was named <handle>_<post id>_<n> and the kept one wasn't, the kept
file takes that name. Credited copies follow: a removed file's '<name>_credit' copy is renamed to
the kept file's name if that has none, else recycled.

Run it from Image Credit ("Find duplicates…") or on its own: python duplicates.py
"""

import concurrent.futures
import ctypes
import os
import queue
import threading
import tkinter as tk
from ctypes import wintypes
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

from PIL import Image, ImageTk

import find_sources as fs
import image_credit as ic

HASH_CACHE_FILE = os.path.join(ic.APP_DIR, "duplicate_hash_cache.json")
CONFIG_FILE = os.path.join(ic.APP_DIR, "duplicates.json")
SIMILAR_BITS = 4  # fingerprints (64 bits) differing in at most this many bits count as the same picture
THUMB = 80
HASH_THREADS = 4


# ---------------------------------------------------------------- fingerprints
def picture_hash(path):
    """64-bit difference hash of an image's first frame: survives resizing and re-compression."""
    with Image.open(path) as img:
        size = img.size  # before draft(), which shrinks it
        img.draft("L", (64, 64))
        small = img.convert("L").resize((9, 8), Image.LANCZOS)
        px = list(small.getdata())
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
    return bits, size


def _stat_key(path):
    st = os.stat(path)
    return [st.st_size, int(st.st_mtime)]


class _Groups:
    """Union-find over file indexes."""

    def __init__(self, n):
        self.parent = list(range(n))

    def find(self, i):
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def join(self, a, b):
        self.parent[self.find(a)] = self.find(b)


def is_named(path):
    """Named <handle>_<post id>_<n>, as Image Credit names downloads."""
    return bool(fs.NAMED_RE.match(os.path.splitext(os.path.basename(path))[0]))


def post_names(paths):
    """The distinct (handle, post id, n) names among `paths` that follow the convention."""
    names = set()
    for p in paths:
        m = fs.NAMED_RE.match(os.path.splitext(os.path.basename(p))[0])
        if m:
            names.add((m.group(1).lower(), m.group(2), m.group(3)))
    return names


def keep_score(f):
    """Higher is better to keep: most pixels, then the conventional name, then the biggest file."""
    w, h = f.get("dims") or (0, 0)
    return (w * h, is_named(f["path"]), f["size"], -len(os.path.basename(f["path"])))


def find_duplicates(root, skip_names, skip_dirs, similar, progress, stop):
    """Return groups: [{"kind": "exact"|"similar", "files": [file dicts, best first]}].

    A file dict has path, size and dims ((w, h) or None)."""
    skip_names = {n.strip().lower() for n in skip_names if n.strip()}
    skip_dirs = {fs.norm(d) for d in skip_dirs if d}
    paths = []
    progress("Looking through the folder…")
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d.lower() not in skip_names
                   and fs.norm(os.path.join(folder, d)) not in skip_dirs]
        paths += [os.path.join(folder, n) for n in names if os.path.splitext(n)[1].lower() in fs.FILE_EXTS]
    files = []
    for p in paths:
        try:
            files.append({"path": p, "size": os.path.getsize(p), "dims": None})
        except OSError:
            pass
    groups = _Groups(len(files))

    # exact: same size, then same SHA-256
    by_size = {}
    for i, f in enumerate(files):
        by_size.setdefault(f["size"], []).append(i)
    same_size = [ix for ix in by_size.values() if len(ix) > 1]
    todo = sum(len(ix) for ix in same_size)
    done = 0
    for ix in same_size:
        by_hash = {}
        for i in ix:
            if stop.is_set():
                return []
            try:
                by_hash.setdefault(ic.file_hash(files[i]["path"]), []).append(i)
            except OSError:
                pass
            done += 1
            if done % 20 == 0:
                progress(f"Comparing identical-size files… {done:,} of {todo:,}")
        for same in by_hash.values():
            for i in same[1:]:
                groups.join(i, same[0])

    # similar: picture fingerprints, cached by path + size + modified time
    hashes = {}
    if similar:
        cache = fs.load_json(HASH_CACHE_FILE, {})
        images = [i for i, f in enumerate(files) if f["path"].lower().endswith(ic.IMAGE_EXTS)]
        need = []
        for i in images:
            c = cache.get(files[i]["path"])
            try:
                key = _stat_key(files[i]["path"])
            except OSError:
                continue
            if c and c[:2] == key:
                hashes[i] = c[2]
                files[i]["dims"] = tuple(c[3])
            else:
                need.append((i, key))

        def work(item):
            i, key = item
            try:
                bits, dims = picture_hash(files[i]["path"])
                return i, key, bits, dims
            except Exception:
                return i, key, None, None

        with concurrent.futures.ThreadPoolExecutor(HASH_THREADS) as pool:
            for n, (i, key, bits, dims) in enumerate(pool.map(work, need), 1):
                if stop.is_set():
                    break
                if bits is not None:
                    hashes[i] = bits
                    files[i]["dims"] = dims
                    cache[files[i]["path"]] = key + [bits, list(dims)]
                if n % 25 == 0:
                    progress(f"Fingerprinting pictures… {n:,} of {len(need):,}")
        try:
            fs.save_json(HASH_CACHE_FILE, cache)
        except OSError:
            pass
        if stop.is_set():
            return []

        # Two fingerprints within SIMILAR_BITS share at least one of their 8 bytes (pigeonhole),
        # so only files sharing a byte at the same position are compared.
        progress("Matching similar pictures…")
        buckets = {}
        for i, bits in hashes.items():
            for pos in range(8):
                buckets.setdefault((pos, (bits >> (pos * 8)) & 0xFF), []).append(i)
        compared = set()
        for ix in buckets.values():
            for a_n, a in enumerate(ix):
                for b in ix[a_n + 1:]:
                    if (a, b) in compared:
                        continue
                    compared.add((a, b))
                    if (hashes[a] ^ hashes[b]).bit_count() <= SIMILAR_BITS and _same_shape(files[a], files[b]):
                        groups.join(a, b)

    members = {}
    for i in range(len(files)):
        members.setdefault(groups.find(i), []).append(i)
    result = []
    for root_i, ix in members.items():
        if len(ix) < 2:
            continue
        group_files = sorted((files[i] for i in ix), key=keep_score, reverse=True)
        sizes = {f["size"] for f in group_files}
        exact = len(sizes) == 1 and len({ic.file_hash(f["path"]) for f in group_files}) == 1
        result.append({"kind": "exact" if exact else "similar", "files": group_files})
    result.sort(key=lambda g: (g["kind"] != "exact", g["files"][0]["path"].lower()))
    return result


def _same_shape(a, b, tolerance=0.05):
    """Same aspect ratio (within 5%), so a crop or a different picture isn't taken for a copy."""
    if not a["dims"] or not b["dims"]:
        return True
    (aw, ah), (bw, bh) = a["dims"], b["dims"]
    if not (aw and ah and bw and bh):
        return True
    return abs(aw / ah - bw / bh) <= tolerance * max(aw / ah, bw / bh)


# ---------------------------------------------------------------- removing
def recycle(path):
    """Move a file to the Recycle Bin (Windows). Raises OSError on failure."""
    if os.name != "nt":
        raise OSError("The Recycle Bin is only supported on Windows")

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(wFunc=FO_DELETE, pFrom=os.path.abspath(path) + "\0",
                         fFlags=FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI)
    err = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if err or op.fAnyOperationsAborted or os.path.exists(path):
        raise OSError(f"could not move to the Recycle Bin (error {err})")


def remove_duplicate(path, keeper, fandoms, handle_credits=True):
    """Recycle `path`. Its credited copy is renamed to the keeper's name if the keeper has none
    in the same quick save folder, else recycled. Returns a short note about the credited copy."""
    recycle(path)
    if not handle_credits:
        return ""
    notes = []
    for quick_dir in {d for d in (fs.fandom_quick_dir(path, fandoms), os.path.dirname(path)) if d}:
        copies = fs._credit_copies(path, quick_dir)
        if not copies:
            continue
        same_place = fs.fandom_quick_dir(keeper, fandoms) == quick_dir or os.path.dirname(keeper) == quick_dir
        if same_place and not fs._credit_copies(keeper, quick_dir):
            ic.rename_credit_copies(path, keeper, quick_dir)
            notes.append("credited copy renamed to the kept file")
        else:
            for n in copies:
                try:
                    recycle(os.path.join(quick_dir, n))
                    notes.append("credited copy recycled")
                except OSError:
                    notes.append("credited copy could not be recycled")
    return ", ".join(notes)


def adopt_name(keeper, removed, fandoms):
    """After removing a group's duplicates: if one of them had the <handle>_<post id>_<n> name and
    the kept file doesn't, rename the kept file (and its credited copies) to it.
    Returns the kept file's path, which may have changed."""
    if is_named(keeper):
        return keeper
    named = next((p for p in removed if is_named(p)), None)
    if not named:
        return keeper
    new = os.path.join(os.path.dirname(keeper),
                       os.path.splitext(os.path.basename(named))[0] + os.path.splitext(keeper)[1].lower())
    if os.path.exists(new):
        return keeper
    os.rename(keeper, new)
    for quick_dir in {d for d in (fs.fandom_quick_dir(keeper, fandoms), os.path.dirname(keeper)) if d}:
        ic.rename_credit_copies(keeper, new, quick_dir)
    return new


# ---------------------------------------------------------------- window
class DuplicateFinder(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("Find duplicates")
        self.geometry("1100x700")
        self.minsize(700, 400)
        self.settings = ic.load_settings()
        cfg = fs.load_json(CONFIG_FILE, {})
        src_cfg = fs.load_json(fs.CONFIG_FILE, {})
        fandom_dirs = sorted((f["download_dir"] for f in self.settings.get("fandoms", [])
                              if f.get("download_dir")), key=len)
        self.root_var = tk.StringVar(value=cfg.get("root") or src_cfg.get("root")
                                     or (fandom_dirs[0] if fandom_dirs else self.settings["download_dir"]))
        self.skip_var = tk.StringVar(value=cfg.get("skip", src_cfg.get("skip", fs.DEFAULT_SKIP)))
        self.similar_var = tk.BooleanVar(value=cfg.get("similar", True))
        self.credits_var = tk.BooleanVar(value=cfg.get("credits", True))
        self.events, self.stop = queue.Queue(), threading.Event()
        self.files = {}  # iid -> {"path", "keeper" (path of the group's kept file), "remove", "done"}
        self.photos = {}

        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="Fan art folder:").grid(row=0, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.root_var).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(top, text="Change…", command=self.choose_root).grid(row=0, column=2)
        ttk.Label(top, text="Skip folders:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(top, textvariable=self.skip_var).grid(row=1, column=1, sticky="ew", padx=6)
        ttk.Label(top, text="comma-separated; fandom quick save folders are always skipped",
                  foreground="#777777").grid(row=1, column=2, sticky="w")

        run = ttk.Frame(self, padding=(8, 0, 8, 6))
        run.pack(fill="x")
        self.scan_btn = ttk.Button(run, text="Scan", command=self.start_scan)
        self.scan_btn.pack(side="left")
        self.stop_btn = ttk.Button(run, text="Stop", command=self.stop.set, state="disabled")
        self.stop_btn.pack(side="left", padx=6)
        ttk.Checkbutton(run, text="Also find resized / re-saved copies", variable=self.similar_var).pack(
            side="left", padx=(6, 0))
        self.status = ttk.Label(run, text="Click Scan to look for duplicates.")
        self.status.pack(side="left", padx=12)

        bottom = ttk.Frame(self, padding=8)
        bottom.pack(side="bottom", fill="x")
        ttk.Button(bottom, text="Expand all", command=lambda: self._expand(True)).pack(side="left")
        ttk.Button(bottom, text="Collapse all", command=lambda: self._expand(False)).pack(side="left", padx=6)
        ttk.Checkbutton(bottom, text="Also handle credited copies", variable=self.credits_var).pack(
            side="left", padx=(6, 0))
        self.apply_btn = ttk.Button(bottom, text="Recycle marked (0)", command=self.apply, state="disabled")
        self.apply_btn.pack(side="right")
        ttk.Label(bottom, text="Click Keep/Remove to change it. Double-click a file to open it.",
                  foreground="#777777").pack(side="right", padx=10)

        mid = ttk.Frame(self, padding=(8, 0))
        mid.pack(fill="both", expand=True)
        style = ttk.Style(self)
        base = tkfont.nametofont("TkDefaultFont").metrics("linespace") + 6
        style.configure("Duplicates.Treeview", rowheight=max(base, THUMB + 4))
        cols = ("action", "file", "dims", "size")
        self.tree = ttk.Treeview(mid, columns=cols, show=("tree", "headings"), style="Duplicates.Treeview")
        self.tree.column("#0", width=THUMB + 50, minwidth=0, stretch=False)
        for col, label, width, stretch in (("action", "Action", 110, False), ("file", "File", 560, True),
                                           ("dims", "Size", 110, False), ("size", "File size", 90, False)):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, stretch=stretch)
        self.tree.tag_configure("group", font=tkfont.Font(weight="bold"))
        self.tree.tag_configure("conflict", font=tkfont.Font(weight="bold"), foreground="#c25e00")
        self.tree.tag_configure("remove", foreground="#b00020")
        self.tree.tag_configure("keep", foreground="#2e7d32")
        self.tree.tag_configure("done", foreground="#999999")
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(mid, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=sb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        mid.rowconfigure(0, weight=1)
        mid.columnconfigure(0, weight=1)
        self.tree.bind("<Button-1>", self._click)
        self.tree.bind("<Double-1>", self._open)

        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(100, self._poll)

    # ------------------------------------------------------------ scanning
    def choose_root(self):
        path = filedialog.askdirectory(parent=self, title="Choose your fan art folder",
                                       initialdir=self.root_var.get() or None)
        if path:
            self.root_var.set(os.path.normpath(path))

    def _save_config(self):
        try:
            fs.save_json(CONFIG_FILE, {"root": self.root_var.get(), "skip": self.skip_var.get(),
                                       "similar": self.similar_var.get(), "credits": self.credits_var.get()})
        except OSError:
            pass

    def start_scan(self):
        root = self.root_var.get().strip()
        if not os.path.isdir(root):
            ic.show_error("No folder", "Choose your fan art folder.", parent=self)
            return
        self._save_config()
        self.tree.delete(*self.tree.get_children())
        self.files, self.photos = {}, {}
        self.stop.clear()
        self.scan_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.apply_btn.config(state="disabled")
        self.settings = ic.load_settings()
        fandoms = self.settings.get("fandoms", [])
        skip_dirs = [f.get("quick_save_dir") for f in fandoms]
        similar = self.similar_var.get()

        def work():
            try:
                groups = find_duplicates(root, self.skip_var.get().split(","), skip_dirs, similar,
                                         lambda t: self.events.put(("status", t)), self.stop)
                self.events.put(("groups", groups))
                for g in groups:  # thumbnails, made off the UI thread
                    for f in g["files"]:
                        if self.stop.is_set():
                            return
                        try:
                            self.events.put(("thumb", (f["path"], ic.file_thumbnail(f["path"], THUMB))))
                        except Exception:
                            pass
            except Exception as e:
                self.events.put(("error", e))

        threading.Thread(target=work, daemon=True).start()

    def _poll(self):
        try:
            for _ in range(200):
                event, data = self.events.get_nowait()
                getattr(self, "_on_" + event)(data)
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(100, self._poll)

    def _on_status(self, text):
        self.status.config(text=text)

    def _on_error(self, e):
        self._finished()
        self.status.config(text="Scan failed")
        ic.show_error("Scan failed", e, parent=self)

    def _on_groups(self, groups):
        self._finished()
        root = self.root_var.get()
        for g in groups:
            label = "Identical files" if g["kind"] == "exact" else "Same picture, different size or quality"
            # copies named for different posts: one name is wrong, so let the user pick
            conflict = len(post_names(f["path"] for f in g["files"])) > 1
            if conflict:
                label += " — named for different posts, mark the wrong one(s)"
            gid = self.tree.insert("", "end", open=True, tags=("conflict" if conflict else "group",),
                                   values=("", f"{label} ({len(g['files'])})", "", ""))
            keeper = g["files"][0]["path"]
            for n, f in enumerate(g["files"]):
                try:
                    rel = os.path.relpath(f["path"], root)
                except ValueError:
                    rel = f["path"]
                dims = f"{f['dims'][0]}×{f['dims'][1]}" if f["dims"] else ""
                iid = self.tree.insert(gid, "end", values=("", rel, dims, _size_text(f["size"])))
                self.files[iid] = {"path": f["path"], "keeper": keeper, "remove": n > 0 and not conflict,
                                   "group": gid}
                self._style(iid)
        extra = sum(1 for f in self.files.values() if f["remove"])
        stopped = " (stopped early)" if self.stop.is_set() else ""
        self.status.config(text=f"{len(groups):,} group{'s' * (len(groups) != 1)} of duplicates, "
                                f"{extra:,} extra cop{'ies' if extra != 1 else 'y'} marked{stopped}"
                           if groups else f"No duplicates found{stopped}.")
        self._update_apply()

    def _on_thumb(self, data):
        path, img = data
        photo = ImageTk.PhotoImage(img)
        self.photos[path] = photo
        for iid, f in self.files.items():
            if f["path"] == path:
                self.tree.item(iid, image=photo)

    def _finished(self):
        self.scan_btn.config(state="normal")
        self.stop_btn.config(state="disabled")

    # ------------------------------------------------------------ rows
    def _style(self, iid):
        f = self.files[iid]
        if f.get("done"):
            self.tree.set(iid, "action", f["done"])
            self.tree.item(iid, tags=("done",))
            return
        self.tree.set(iid, "action", "☒ Remove" if f["remove"] else "☑ Keep")
        self.tree.item(iid, tags=("remove" if f["remove"] else "keep",))

    def _click(self, e):
        iid = self.tree.identify_row(e.y)
        if iid in self.files and self.tree.identify_column(e.x) == "#1" and not self.files[iid].get("done"):
            f = self.files[iid]
            f["remove"] = not f["remove"]
            group = [i for i, g in self.files.items() if g["group"] == f["group"] and not g.get("done")]
            if all(self.files[i]["remove"] for i in group):  # always keep at least one copy
                f["remove"] = False
                self.status.config(text="Each group keeps at least one copy.")
            # the kept file credited copies move to: the first kept file in the group
            keeper = next(self.files[i]["path"] for i in group if not self.files[i]["remove"])
            for i in group:
                self.files[i]["keeper"] = keeper
            self._style(iid)
            self._update_apply()
            return "break"

    def _expand(self, open_):
        for gid in self.tree.get_children():
            self.tree.item(gid, open=open_)

    def _open(self, e):
        iid = self.tree.identify_row(e.y)
        if iid in self.files:
            try:
                os.startfile(self.files[iid]["path"])
            except OSError as err:
                ic.show_error("Could not open file", err, parent=self)

    def _marked(self):
        return [(iid, f) for iid, f in self.files.items() if f["remove"] and not f.get("done")]

    def _update_apply(self):
        n = len(self._marked())
        self.apply_btn.config(text=f"Recycle marked ({n:,})", state="normal" if n else "disabled")

    # ------------------------------------------------------------ apply
    def apply(self):
        marked = self._marked()
        credits = self.credits_var.get()
        if not marked or not messagebox.askyesno(
                "Recycle duplicates",
                f"Move {len(marked):,} duplicate file(s) to the Recycle Bin?"
                + ("\n\nTheir credited copies are renamed to match the kept file, or recycled if it "
                   "already has one." if credits else "")
                + "\n\nYou can restore them from the Recycle Bin.", parent=self):
            return
        self._save_config()
        fandoms = ic.load_settings().get("fandoms", [])
        self.apply_btn.config(state="disabled")
        self.scan_btn.config(state="disabled")

        by_group = {}
        for iid, f in marked:
            by_group.setdefault(f["group"], []).append((iid, f))
        keeper_iids = {gid: next(i for i, f in self.files.items() if f["group"] == gid
                                 and f["path"] == items[0][1]["keeper"]) for gid, items in by_group.items()}

        def work():
            failed, n = [], 0
            for gid, items in by_group.items():
                keeper, removed = items[0][1]["keeper"], []
                for iid, f in items:
                    n += 1
                    try:
                        note = remove_duplicate(f["path"], keeper, fandoms, credits)
                        removed.append(f["path"])
                        self.events.put(("removed", (iid, note)))
                    except Exception as e:
                        failed.append(f"{os.path.basename(f['path'])}: {ic.error_text(e)}")
                    self.events.put(("status", f"Recycling {n:,} of {len(marked):,}…"))
                try:
                    new = adopt_name(keeper, removed, fandoms)
                    if new != keeper:
                        self.events.put(("renamed", (keeper_iids[gid], new)))
                except OSError as e:
                    failed.append(f"{os.path.basename(keeper)}: could not rename: {ic.error_text(e)}")
            self.events.put(("applied", (len(marked), failed)))

        threading.Thread(target=work, daemon=True).start()

    def _on_removed(self, data):
        iid, note = data
        self.files[iid]["done"] = "Recycled"
        self._style(iid)
        if note:
            self.tree.set(iid, "file", self.tree.set(iid, "file") + "   — " + note)

    def _on_renamed(self, data):
        iid, new = data
        self.files[iid]["path"] = new
        for f in self.files.values():
            if f["group"] == self.files[iid]["group"]:
                f["keeper"] = new
        try:
            rel = os.path.relpath(new, self.root_var.get())
        except ValueError:
            rel = new
        self.tree.set(iid, "file", f"{rel}   — renamed from the removed copy's name")

    def _on_applied(self, data):
        total, failed = data
        self.scan_btn.config(state="normal")
        self._update_apply()
        self.status.config(text=f"Moved {total - len(failed):,} file(s) to the Recycle Bin.")
        if failed:
            ic.show_error("Some files could not be recycled", "\n".join(failed[:30]), parent=self)

    def close(self):
        self.stop.set()
        self._save_config()
        self.destroy()


def _size_text(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def main():
    root = tk.Tk()
    root.withdraw()
    win = DuplicateFinder(root)
    win.protocol("WM_DELETE_WINDOW", lambda: (win.close(), root.destroy()))
    root.mainloop()


if __name__ == "__main__":
    main()
