"""Find the original Twitter/X posts of fan art saved before Image Credit existed.

Files saved from a browser are named after Twitter's media ID (e.g. HPSZtltbkAA2Qeu.jpg). This
tool reads your Twitter data archive (posts you liked, replied to, reposted or quoted), looks those
posts up, and matches their media IDs to your files. Matched files can be renamed to
<handle>_<post id>_<n>.<ext>, and/or get a credited copy in their fandom's quick save folder.

Run it from Image Credit ("Find original posts…") or on its own: python find_sources.py
"""

import concurrent.futures
import csv
import json
import os
import queue
import re
import threading
import time
import tkinter as tk
import urllib.error
import webbrowser
import zipfile
from datetime import datetime
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

from PIL import ImageTk

import image_credit as ic

CACHE_FILE = os.path.join(ic.APP_DIR, "post_cache.json")
CONFIG_FILE = os.path.join(ic.APP_DIR, "find_sources.json")
LAST_SCAN_FILE = os.path.join(ic.APP_DIR, "find_sources_last_scan.json")
LOG_DIR = os.path.join(ic.APP_DIR, "source_logs")
DEFAULT_SKIP = "Reactions, References, Streamer Art Slideshow"
LOOKUP_THREADS = 4
THUMB_SIZES = (32, 48, 80, 120, 160)  # px, chosen in the window

MEDIA_ID_RE = re.compile(r"^([A-Za-z0-9_-]{15})(?: ?\(\d+\))?$")  # also "ID (1)" from repeat saves
POST_ID_RE = re.compile(r"^(\d{15,20})$")
NAMED_RE = re.compile(r"^(.+)_(\d{6,})_(\d+)$")  # <handle>_<post id>_<n>, as Image Credit names files
STATUS_URL_RE = re.compile(r"(?:twitter|x)\.com/(?:\w+|i/web)/status(?:es)?/(\d+)")
FILE_EXTS = ic.IMAGE_EXTS + ic.VIDEO_EXTS


def post_url(handle, tweet_id):
    return f"https://x.com/{handle or 'i/web'}/status/{tweet_id}"


def media_id_from_url(url):
    stem = os.path.splitext(os.path.basename((url or "").split("?")[0]))[0]
    return stem if len(stem) >= 8 else None


# ---------------------------------------------------------------- archive
def _archive_files(path):
    """Yield (name, text) for the data/*.js files of an archive .zip or extracted folder."""
    if os.path.isfile(path):
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                if name.lower().endswith(".js"):
                    yield name.replace("\\", "/"), z.read(name).decode("utf-8-sig")
        return
    for folder, _, names in os.walk(path):
        for name in names:
            if name.lower().endswith(".js"):
                full = os.path.join(folder, name)
                with open(full, encoding="utf-8-sig") as f:
                    yield os.path.relpath(full, path).replace("\\", "/"), f.read()


def _ytd_entries(text):
    """'window.YTD.like.part0 = [ ... ]' -> the list."""
    return json.loads(text[text.index("=") + 1:])


def read_archive(path):
    """Read a Twitter archive. Returns a dict:

    username: the archive owner's handle
    direct:   {post id: (handle, [(media id, index)])} known without looking anything up
              (your own posts with media, and reposts, whose media the archive includes)
    candidates: post IDs to look up, most likely first (replies, quotes, then likes)
    counts:   how many likes / replies / reposts / quotes / own posts were found
    """
    username, likes, tweets = "", [], []
    for name, text in _archive_files(path):
        base = os.path.basename(name).lower()
        if re.fullmatch(r"account(-part\d+)?\.js", base):
            for e in _ytd_entries(text):
                username = (e.get("account") or {}).get("username") or username
        elif re.fullmatch(r"like(-part\d+)?\.js", base):
            likes += [e["like"] for e in _ytd_entries(text) if "like" in e]
        elif re.fullmatch(r"tweets?(-part\d+)?\.js", base):
            tweets += [e["tweet"] for e in _ytd_entries(text) if "tweet" in e]
    if not likes and not tweets:
        raise ValueError("No like.js or tweets.js found. Choose the archive .zip, or the folder it "
                         "was extracted to.")

    direct, replies, quotes = {}, [], []
    counts = {"likes": len(likes), "replies": 0, "reposts": 0, "quotes": 0, "own posts": 0}
    for t in tweets:
        text = t.get("full_text") or t.get("text") or ""
        media = ((t.get("extended_entities") or {}).get("media")
                 or (t.get("entities") or {}).get("media") or [])
        rt = re.match(r"RT @(\w+):", text)
        if rt:
            counts["reposts"] += 1
        for i, m in enumerate(media):
            mid = media_id_from_url(m.get("media_url_https") or m.get("media_url"))
            if not mid:
                continue
            source = m.get("source_status_id_str")
            if source:  # media of a reposted (or embedded) post: belongs to that post
                handle = rt.group(1) if rt else None
                direct.setdefault(source, (handle, []))[1].append((mid, i))
            elif not rt:
                direct.setdefault(t["id_str"], (username, []))[1].append((mid, i))
                counts["own posts"] += i == 0
        if t.get("in_reply_to_status_id_str"):
            replies.append(t["in_reply_to_status_id_str"])
            counts["replies"] += 1
        for u in (t.get("entities") or {}).get("urls", []):
            q = STATUS_URL_RE.search(u.get("expanded_url") or "")
            if q and not rt:
                quotes.append(q.group(1))
                counts["quotes"] += 1
    # direct entries without a handle (rare) still need a lookup
    for tid in [tid for tid, (h, _) in direct.items() if not h]:
        del direct[tid]
        replies.insert(0, tid)

    seen, candidates = set(direct), []
    for tid in replies + quotes + [str(lk.get("tweetId")) for lk in likes if lk.get("tweetId")]:
        if tid not in seen:
            seen.add(tid)
            candidates.append(tid)
    return {"username": username, "direct": direct, "candidates": candidates, "counts": counts}


# ---------------------------------------------------------------- post lookup
class RateLimited(Exception):
    pass


def lookup_post(tweet_id):
    """{'h': handle, 'm': [[media id, index], ...]}, or {'gone': True} for deleted/private posts.

    Raises on network trouble (not cached, so it's retried next time)."""
    try:
        t = ic._get_json(f"https://api.fxtwitter.com/status/{tweet_id}")["tweet"]
        media = []
        for i, m in enumerate((t.get("media") or {}).get("all", [])):
            for url in (m.get("url"), m.get("thumbnail_url")):
                mid = media_id_from_url(url) if url and "pbs.twimg.com" in url else None
                if mid:
                    media.append([mid, i])
        return {"h": t["author"]["screen_name"], "m": media}
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RateLimited() from e
        if e.code in (401, 403, 404):
            return {"gone": True}
    except (KeyError, TypeError, ValueError):
        pass
    handle, items = ic.fetch_tweet_info(tweet_id)  # vxtwitter fallback; raises if both fail
    media = []
    for i, item in enumerate(items):
        for url in (item["url"], item.get("thumb")):
            mid = media_id_from_url(url) if url and "pbs.twimg.com" in url else None
            if mid:
                media.append([mid, i])
    return {"h": handle, "m": media}


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


# ---------------------------------------------------------------- files and plans
def norm(path):
    return os.path.normcase(os.path.abspath(path))


def index_files(root, skip_names, skip_dirs):
    """Walk the fan art folder. Returns (by_media_id, by_post_id, named, other_count)."""
    skip_names = {n.strip().lower() for n in skip_names if n.strip()}
    skip_dirs = [norm(d) for d in skip_dirs if d]
    by_media, by_post, named, other = {}, {}, [], 0
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d.lower() not in skip_names
                   and not any(norm(os.path.join(folder, d)) == s for s in skip_dirs)]
        for name in names:
            stem, ext = os.path.splitext(name)
            if ext.lower() not in FILE_EXTS:
                continue
            path = os.path.join(folder, name)
            if NAMED_RE.match(stem):
                named.append(path)
            elif MEDIA_ID_RE.match(stem):
                by_media.setdefault(MEDIA_ID_RE.match(stem).group(1), []).append(path)
            elif POST_ID_RE.match(stem):
                by_post.setdefault(stem, []).append(path)
            else:
                other += 1
    return by_media, by_post, named, other


def fandom_quick_dir(path, fandoms):
    folder = norm(os.path.dirname(path))
    for f in fandoms:
        if f.get("download_dir") and norm(f["download_dir"]) == folder:
            return f.get("quick_save_dir") or os.path.dirname(path)
    return None


def _credit_copies(stem_path, quick_dir):
    """Existing '<stem>_credit.*' files in quick_dir."""
    want = os.path.splitext(os.path.basename(stem_path))[0] + "_credit"
    try:
        return [n for n in os.listdir(quick_dir) if os.path.splitext(n)[0] == want]
    except OSError:
        return []


def plan_row(path, handle, tweet_id, index, fandoms, taken):
    """What to do with one matched file. `taken` holds target paths already planned this run."""
    folder, name = os.path.split(path)
    ext = os.path.splitext(name)[1].lower()
    new_path = os.path.join(folder, f"{handle}_{tweet_id}_{index + 1}{ext}")
    row = {"path": path, "new_path": new_path, "handle": handle, "tweet_id": tweet_id, "index": index,
           "url": post_url(handle, tweet_id), "use": True, "problem": ""}
    if norm(new_path) != norm(path) and (os.path.exists(new_path) or norm(new_path) in taken):
        row.update(use=False, problem=f"{os.path.basename(new_path)} already exists (duplicate?)")
    taken.add(norm(new_path))

    quick_dir = fandom_quick_dir(path, fandoms)
    row["quick_dir"] = quick_dir
    if not quick_dir:
        row["credit"] = "none: no fandom for this folder"
    elif _credit_copies(path, quick_dir) and norm(new_path) != norm(path):
        row["credit"] = "rename existing credited copy"
    elif _credit_copies(new_path, quick_dir):
        row["credit"] = "already credited"
    else:
        row["credit"] = "create credited copy"
    return row


def row_actions(row, rename=True, credit=True):
    """(will rename, will create a credited copy) for a row with these options on."""
    will_rename = rename and norm(row["path"]) != norm(row["new_path"])
    will_credit = credit and bool(row["quick_dir"]) and row["credit"] == "create credited copy"
    return will_rename, will_credit


def apply_row(row, settings, log, rename=True, credit=True):
    """Rename the file (and its credited copy) and/or create the credited copy. Appends to log."""
    path, new_path, quick_dir = row["path"], row["new_path"], row["quick_dir"]
    will_rename, will_credit = row_actions(row, rename, credit)
    if not will_rename:
        new_path = path  # a credited copy is then named after the current file
    if will_rename:
        if os.path.exists(new_path):
            raise FileExistsError(f"{os.path.basename(new_path)} already exists")
        os.rename(path, new_path)
        log.writerow(["rename", path, new_path])
        if quick_dir:
            old_copies = _credit_copies(path, quick_dir)
            ic.rename_credit_copies(path, new_path, quick_dir)
            for n in old_copies:
                new_name = (os.path.splitext(os.path.basename(new_path))[0] + "_credit"
                            + os.path.splitext(n)[1].lower())
                if os.path.exists(os.path.join(quick_dir, new_name)):
                    log.writerow(["rename", os.path.join(quick_dir, n), os.path.join(quick_dir, new_name)])
    if will_credit:
        ext = None
        if ic.is_motion_file(new_path):
            ext = ".mp4" if settings.get("save_as_video") else ".gif"
        dest = ic.quick_save_path(new_path, quick_dir, ext)
        if os.path.exists(dest):
            return
        ic.credit_file(new_path, dest, dict(settings, name=f"X: @{row['handle']}"))
        log.writerow(["credit", "", dest])


def undo_log(log_path):
    """Reverse a run: rename files back and delete credited copies it created. Returns (done, failed)."""
    with open(log_path, newline="", encoding="utf-8") as f:
        entries = list(csv.reader(f))
    done, failed = 0, []
    for action, src, dest in reversed(entries[1:]):
        try:
            if action == "rename":
                if os.path.exists(src):
                    raise FileExistsError(f"{os.path.basename(src)} exists again")
                os.rename(dest, src)
            elif action == "credit" and os.path.exists(dest):
                os.remove(dest)
            done += 1
        except OSError as e:
            failed.append(f"{os.path.basename(dest)}: {e}")
    return done, failed


AMBIGUOUS = "post has several images; check which one this is"


def save_last_scan(root, rows, unmatched, summary):
    """Remember a scan's results so the window can show them again without rescanning."""
    keep = ("path", "handle", "tweet_id", "index", "ambiguous")
    save_json(LAST_SCAN_FILE, {"root": root, "time": datetime.now().isoformat(timespec="minutes"),
                               "summary": summary, "unmatched": unmatched,
                               "rows": [{k: r[k] for k in keep if k in r} for r in rows]})


def reload_rows(saved_rows, fandoms):
    """Re-plan saved rows against the files as they are now; files that are gone (e.g. already
    renamed) are dropped."""
    taken, rows = set(), []
    for r in saved_rows:
        if not os.path.exists(r["path"]):
            continue
        row = plan_row(r["path"], r["handle"], r["tweet_id"], r["index"], fandoms, taken)
        if r.get("ambiguous"):
            row.update(use=False, ambiguous=True)
            row["problem"] = row["problem"] or AMBIGUOUS
        rows.append(row)
    return rows


# ---------------------------------------------------------------- one file -> its post
CREDIT_SUFFIX_RE = re.compile(r"_credit$", re.IGNORECASE)
COPY_SUFFIX_RE = re.compile(r" ?\(\d+\)$")  # "name (1)" from saving the same file twice
_media_index = {"key": None, "map": {}}


def _media_id_map():
    """{media id: (handle, post id, index)} from the post lookup cache and the last scan.
    Rebuilt only when either file changes."""
    key = tuple(os.path.getmtime(f) if os.path.exists(f) else 0 for f in (CACHE_FILE, LAST_SCAN_FILE))
    if _media_index["key"] != key:
        found = {}
        for tid, info in load_json(CACHE_FILE, {}).items():
            for mid, i in info.get("m", []) if not info.get("gone") else []:
                found.setdefault(mid, (info["h"], tid, i))
        for r in (load_json(LAST_SCAN_FILE, {}) or {}).get("rows", []):
            m = MEDIA_ID_RE.match(os.path.splitext(os.path.basename(r["path"]))[0])
            if m:
                found.setdefault(m.group(1), (r["handle"], r["tweet_id"], r["index"]))
        _media_index.update(key=key, map=found)
    return _media_index["map"]


def find_post_for_file(path):
    """Work out a file's original post from its name. Returns (post, message):

    post is {"handle", "tweet_id", "index", "url"} or None; message says how it was found or why
    not, or is None when the name doesn't look like any Twitter name. Handles
    '<handle>_<post id>_<n>', a bare post ID and a Twitter media ID, each optionally followed by
    '_credit' (a credited copy). A bare post ID may be looked up online."""
    stem = os.path.splitext(os.path.basename(path))[0]
    stem = COPY_SUFFIX_RE.sub("", CREDIT_SUFFIX_RE.sub("", stem))

    def post(handle, tid, index, how):
        url = post_url(handle, tid) + (f"/photo/{index + 1}" if index else "")
        return {"handle": handle, "tweet_id": tid, "index": index, "url": url}, how

    m = NAMED_RE.match(stem)
    if m:
        return post(m.group(1), m.group(2), int(m.group(3)) - 1, "from the file name")
    m = POST_ID_RE.match(stem)
    if m:
        info = load_json(CACHE_FILE, {}).get(stem)
        if not info:
            try:
                info = ic.retrying(lambda: lookup_post(stem), "Looking up post")
            except Exception as e:
                return None, f"could not look up post {stem}: {e}"
        if info.get("gone"):
            return None, f"post {stem} was deleted or is private"
        return post(info["h"], stem, 0, "from the post ID in the file name")
    m = MEDIA_ID_RE.match(stem)
    if m:
        hit = _media_id_map().get(m.group(1))
        if hit:
            return post(*hit, "from the media ID, via Find original posts")
        return None, ("no post found for this media ID yet; Find original posts can search your "
                      "Twitter archive for it")
    return None, None


# ---------------------------------------------------------------- scanning
class Scan:
    """Runs in a background thread; reports through a queue of (event, data)."""

    def __init__(self, archive, root, skip, fandoms, events):
        self.archive, self.root, self.skip, self.fandoms = archive, root, skip, fandoms
        self.events, self.stop = events, threading.Event()

    def emit(self, *event):
        self.events.put(event)

    def run(self):
        try:
            self._run()
        except Exception as e:  # report instead of dying silently in the thread
            self.emit("error", e)

    def _run(self):
        self.emit("status", "Looking through your fan art folder…")
        skip_dirs = [f.get("quick_save_dir") for f in self.fandoms]
        by_media, by_post, named, other = index_files(self.root, self.skip.split(","), skip_dirs)
        self.emit("status", "Reading your Twitter archive…")
        arc = read_archive(self.archive)
        cache = load_json(CACHE_FILE, {})
        taken, matched = set(), set()

        def match_post(tid, handle, media):
            for mid, i in media:
                for path in by_media.get(mid, []):
                    if norm(path) not in matched:
                        matched.add(norm(path))
                        self.emit("row", plan_row(path, handle, tid, i, self.fandoms, taken))

        for tid, (handle, media) in arc["direct"].items():
            match_post(tid, handle, media)

        # files already named <handle>_<post id>_<n> that have no credited copy yet
        for path in named:
            handle, tid, n = NAMED_RE.match(os.path.splitext(os.path.basename(path))[0]).groups()
            row = plan_row(path, handle, tid, int(n) - 1, self.fandoms, taken)
            if row["credit"] == "create credited copy":
                self.emit("row", row)

        def unmatched():
            return sum(1 for paths in by_media.values() for p in paths if norm(p) not in matched)

        def needed(tid):  # keep looking up while some file is still unmatched
            return unmatched() or any(norm(p) not in matched for p in by_post.get(tid, []))

        todo = list(by_post) + [t for t in arc["candidates"] if t not in by_post]
        looked_up = 0
        pending = [t for t in todo if t not in cache]
        for tid in todo:  # cached posts first: instant
            if tid in cache:
                self._use(tid, cache[tid], by_post, match_post, taken)
        total = len(pending)
        save_at = time.time() + 10
        with concurrent.futures.ThreadPoolExecutor(LOOKUP_THREADS) as pool:
            it = iter(pending)
            running = {}
            while True:
                while not self.stop.is_set() and len(running) < LOOKUP_THREADS * 2:
                    tid = next(it, None)
                    if tid is None or not needed(tid):
                        break
                    running[pool.submit(self._lookup, tid)] = tid
                if not running:
                    break
                finished, _ = concurrent.futures.wait(running, return_when="FIRST_COMPLETED")
                for fut in finished:
                    tid = running.pop(fut)
                    looked_up += 1
                    try:
                        info = fut.result()
                    except Exception:
                        continue  # network trouble: not cached, tried again next scan
                    cache[tid] = info
                    self._use(tid, info, by_post, match_post, taken)
                self.emit("status", f"Checked {looked_up:,} of {total:,} posts · "
                                    f"{len(matched):,} files matched, {unmatched():,} to go"
                          + (" · stopping…" if self.stop.is_set() else ""))
                if time.time() > save_at:
                    save_json(CACHE_FILE, cache)
                    save_at = time.time() + 10
        save_json(CACHE_FILE, cache)

        left = sorted(p for paths in by_media.values() for p in paths if norm(p) not in matched)
        left += sorted(p for tid, paths in by_post.items() for p in paths if norm(p) not in matched)
        self.emit("done", {"unmatched": left, "other": other, "counts": arc["counts"],
                           "username": arc["username"], "stopped": self.stop.is_set(),
                           "not_checked": total - looked_up})

    def _lookup(self, tid):
        for attempt in range(5):
            if self.stop.is_set():
                raise RuntimeError("stopped")
            try:
                return lookup_post(tid)
            except RateLimited:
                self.emit("status", "Twitter lookups are being rate limited; waiting a minute…")
                time.sleep(60)
        raise RuntimeError("rate limited")

    def _use(self, tid, info, by_post, match_post, taken):
        if info.get("gone"):
            return
        match_post(tid, info["h"], info["m"])
        for path in by_post.get(tid, []):  # file named after the post itself
            row = plan_row(path, info["h"], tid, 0, self.fandoms, taken)
            if len({i for _, i in info["m"]}) > 1:
                row.update(use=False, ambiguous=True)
                row["problem"] = row["problem"] or AMBIGUOUS
            self.emit("row", row)


# ---------------------------------------------------------------- window
class SourceFinder(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("Find original posts")
        self.geometry("1150x700")
        self.minsize(700, 400)
        self.rows, self.unmatched, self.scan = {}, [], None
        self.unmatched_rows = {}  # iid -> path, for the "not found" rows
        self.events = queue.Queue()
        self.settings = ic.load_settings()
        cfg = load_json(CONFIG_FILE, {})
        fandom_dirs = sorted((f["download_dir"] for f in self.settings.get("fandoms", [])
                              if f.get("download_dir")), key=len)
        self.archive_var = tk.StringVar(value=cfg.get("archive", ""))
        self.root_var = tk.StringVar(value=cfg.get("root") or (fandom_dirs[0] if fandom_dirs
                                                               else self.settings["download_dir"]))
        self.skip_var = tk.StringVar(value=cfg.get("skip", DEFAULT_SKIP))
        self.rename_var = tk.BooleanVar(value=cfg.get("rename", True))
        self.credit_var = tk.BooleanVar(value=cfg.get("credit", True))
        self.thumbs_var = tk.BooleanVar(value=cfg.get("thumbnails", False))
        self.thumb_size_var = tk.StringVar(value=str(cfg.get("thumbnail_size", 80)))
        self.show_unmatched_var = tk.BooleanVar(value=cfg.get("show_unmatched", False))

        # thumbnails: made by a worker thread, turned into PhotoImages on the UI thread
        self.thumbs, self.thumb_wanted = {}, set()  # path -> PhotoImage (None if unreadable), at thumb_size()
        self.thumb_requests, self.thumb_results = queue.LifoQueue(), queue.Queue()
        threading.Thread(target=self._thumb_worker, daemon=True).start()

        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="Twitter archive:").grid(row=0, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.archive_var).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(top, text="Choose .zip…", command=self.choose_zip).grid(row=0, column=2)
        ttk.Button(top, text="Choose folder…", command=self.choose_archive_dir).grid(row=0, column=3, padx=(6, 0))
        ttk.Label(top, text="Fan art folder:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(top, textvariable=self.root_var).grid(row=1, column=1, sticky="ew", padx=6)
        ttk.Button(top, text="Change…", command=self.choose_root).grid(row=1, column=2)
        ttk.Label(top, text="Skip folders:").grid(row=2, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.skip_var).grid(row=2, column=1, sticky="ew", padx=6)
        ttk.Label(top, text="comma-separated; fandom quick save folders are always skipped",
                  foreground="#777777").grid(row=2, column=2, columnspan=2, sticky="w")

        run = ttk.Frame(self, padding=(8, 0, 8, 4))
        run.pack(fill="x")
        self.scan_btn = ttk.Button(run, text="Scan", command=self.start_scan)
        self.scan_btn.pack(side="left")
        self.stop_btn = ttk.Button(run, text="Stop", command=self.stop_scan, state="disabled")
        self.stop_btn.pack(side="left", padx=6)
        self.status = ttk.Label(run, text="Choose your archive, then click Scan. Post lookups are "
                                          "cached, so a stopped scan resumes quickly.")
        self.status.pack(side="left", padx=6)

        opts = ttk.Frame(self, padding=(8, 0, 8, 6))
        opts.pack(fill="x")
        ttk.Checkbutton(opts, text="Rename files", variable=self.rename_var,
                        command=self._options_changed).pack(side="left")
        ttk.Checkbutton(opts, text="Create credited copies", variable=self.credit_var,
                        command=self._options_changed).pack(side="left", padx=(12, 0))
        ttk.Separator(opts, orient="vertical").pack(side="left", fill="y", padx=12)
        ttk.Checkbutton(opts, text="Thumbnails", variable=self.thumbs_var,
                        command=self._thumbs_changed).pack(side="left")
        size_box = ttk.Combobox(opts, textvariable=self.thumb_size_var, state="readonly", width=4,
                                values=[str(n) for n in THUMB_SIZES])
        size_box.pack(side="left", padx=(4, 0))
        size_box.bind("<<ComboboxSelected>>", lambda e: self._thumb_size_changed())
        ttk.Label(opts, text="px").pack(side="left", padx=(2, 0))
        ttk.Checkbutton(opts, text="Show unmatched files", variable=self.show_unmatched_var,
                        command=self._show_unmatched_changed).pack(side="left", padx=(12, 0))

        mid = ttk.Frame(self, padding=(8, 0))
        mid.pack(fill="both", expand=True)
        cols = ("use", "file", "new", "artist", "credit")
        self.style = ttk.Style(self)
        self.base_rowheight = tkfont.nametofont("TkDefaultFont").metrics("linespace") + 6
        self.tree = ttk.Treeview(mid, columns=cols, show=("tree", "headings"), selectmode="extended",
                                 style="SourceFinder.Treeview")
        for col, label, width, stretch in (("use", "✓", 30, False), ("file", "File", 260, True),
                                           ("new", "New name", 300, True), ("artist", "Artist", 120, False),
                                           ("credit", "Credited copy", 260, True)):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, stretch=stretch, anchor="center" if col == "use" else "w")
        self.tree.tag_configure("off", foreground="#999999")
        self.tree.tag_configure("idle", foreground="#999999")
        self.tree.tag_configure("unmatched", foreground="#999999")
        self.tree.tag_configure("problem", foreground="#b00020")
        self.tree.tag_configure("done", foreground="#2e7d32")
        # grid, not pack: the scroll bars keep their place however narrow the window is
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(mid, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=sb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        mid.rowconfigure(0, weight=1)
        mid.columnconfigure(0, weight=1)
        self.tree.bind("<Button-1>", self._click)
        self.tree.bind("<space>", lambda e: self._toggle(self.tree.selection()))
        self.tree.bind("<Double-1>", self._open_post)
        self._apply_thumb_layout()

        bottom = ttk.Frame(self, padding=8)
        bottom.pack(side="bottom", fill="x", before=mid)  # stays visible when the window is short
        ttk.Button(bottom, text="Select all", command=lambda: self._set_all(True)).pack(side="left")
        ttk.Button(bottom, text="Select none", command=lambda: self._set_all(False)).pack(side="left", padx=6)
        ttk.Button(bottom, text="Open post", command=self._open_post).pack(side="left")
        self.unmatched_btn = ttk.Button(bottom, text="Save unmatched list…", command=self.save_unmatched,
                                        state="disabled")
        self.unmatched_btn.pack(side="left", padx=(6, 0))
        ttk.Button(bottom, text="Load unmatched list…", command=self.load_unmatched).pack(side="left", padx=6)
        ttk.Button(bottom, text="Undo a previous run…", command=self.undo).pack(side="left")
        self.apply_btn = ttk.Button(bottom, text="Rename & credit selected (0)", command=self.apply)
        self.apply_btn.pack(side="right")
        ttk.Label(bottom, text="Double-click a row to open its post (or file).", foreground="#777777").pack(
            side="right", padx=10)

        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(100, self._poll)
        self.after(150, self._restore_last_scan)

    # ------------------------------------------------------------ inputs
    def _save_config(self):
        try:
            save_json(CONFIG_FILE, {"archive": self.archive_var.get(), "root": self.root_var.get(),
                                    "skip": self.skip_var.get(), "rename": self.rename_var.get(),
                                    "credit": self.credit_var.get(), "thumbnails": self.thumbs_var.get(),
                                    "thumbnail_size": self.thumb_size(),
                                    "show_unmatched": self.show_unmatched_var.get()})
        except OSError:
            pass

    def choose_zip(self):
        path = filedialog.askopenfilename(parent=self, title="Choose your Twitter archive",
                                          filetypes=[("Twitter archive", "*.zip"), ("All files", "*.*")])
        if path:
            self.archive_var.set(os.path.normpath(path))

    def choose_archive_dir(self):
        path = filedialog.askdirectory(parent=self, title="Choose the extracted archive folder")
        if path:
            self.archive_var.set(os.path.normpath(path))

    def choose_root(self):
        path = filedialog.askdirectory(parent=self, title="Choose your fan art folder",
                                       initialdir=self.root_var.get() or None)
        if path:
            self.root_var.set(os.path.normpath(path))

    def _options_changed(self):
        self._save_config()
        for iid in self.rows:
            self._style(iid)
        self._update_apply()

    # ------------------------------------------------------------ scanning
    def _clear(self):
        self.tree.delete(*self.tree.get_children())
        for iid in self.unmatched_rows:  # detached rows aren't children
            if self.tree.exists(iid):
                self.tree.delete(iid)
        self.rows, self.unmatched, self.unmatched_rows = {}, [], {}
        self.unmatched_btn.config(state="disabled")

    def start_scan(self):
        archive, root = self.archive_var.get().strip(), self.root_var.get().strip()
        if not os.path.exists(archive):
            ic.show_error("No archive", "Choose your Twitter archive (.zip or extracted folder).",
                          parent=self)
            return
        if not os.path.isdir(root):
            ic.show_error("No folder", "Choose your fan art folder.", parent=self)
            return
        self._save_config()
        self._clear()
        self.scan_btn.config(state="disabled")
        self.apply_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.settings = ic.load_settings()  # pick up fandoms changed in the main window
        self.scan = Scan(archive, root, self.skip_var.get(), self.settings.get("fandoms", []), self.events)
        threading.Thread(target=self.scan.run, daemon=True).start()

    def stop_scan(self):
        if self.scan:
            self.scan.stop.set()
            self.status.config(text="Stopping after the current lookups…")

    def _restore_last_scan(self):
        """Show the last scan's results (re-checked against the files now) instead of rescanning."""
        last = load_json(LAST_SCAN_FILE, None)
        if not last or norm(last.get("root", "")) != norm(self.root_var.get() or "."):
            return
        self.scan_btn.config(state="disabled")
        fandoms = ic.load_settings().get("fandoms", [])
        self.status.config(text="Loading the last scan…")

        def work():
            try:
                rows = reload_rows(last.get("rows", []), fandoms)
                unmatched = [p for p in last.get("unmatched", []) if os.path.exists(p)]
                self.events.put(("restored", (rows, unmatched, last)))
            except Exception as e:
                self.events.put(("error", e))

        threading.Thread(target=work, daemon=True).start()

    def _on_restored(self, data):
        rows, unmatched, last = data
        for row in rows:
            self._on_row(row)
        self._set_unmatched(unmatched)
        self._scan_finished()
        when = last.get("time", "").replace("T", " ")
        self.status.config(text=f"Last scan ({when}): {len(self.rows):,} files to update, "
                                f"{len(self.unmatched):,} not found. Click Scan to look again.")

    def _poll(self):
        try:
            while True:
                event, data = self.events.get_nowait()
                getattr(self, "_on_" + event)(data)
        except queue.Empty:
            pass
        if self.winfo_exists():
            self._poll_thumbs()
            self.after(100, self._poll)

    def _on_status(self, text):
        self.status.config(text=text)

    def _on_row(self, row):
        iid = self.tree.insert("", "end", values=(
            "☑" if row["use"] else "☐", self._rel(row["path"]),
            "(name is fine)" if norm(row["new_path"]) == norm(row["path"]) else os.path.basename(row["new_path"]),
            "@" + row["handle"], row["problem"] or row["credit"]))
        self.rows[iid] = row
        self._style(iid)
        self._set_thumb(iid, row["path"])
        self._update_apply()

    def _rel(self, path):
        try:
            return os.path.relpath(path, self.root_var.get())
        except ValueError:  # another drive
            return path

    def _on_error(self, e):
        self._scan_finished()
        self.status.config(text="Scan failed")
        ic.show_error("Scan failed", e, parent=self)

    def _on_done(self, r):
        self._scan_finished()
        self._set_unmatched(r["unmatched"])
        c = r["counts"]
        found = (f"Archive @{r['username']}: {c['likes']:,} likes, {c['replies']:,} replies, "
                 f"{c['reposts']:,} reposts, {c['quotes']:,} quotes")
        tail = (f" · stopped with {r['not_checked']:,} posts not checked yet (Scan resumes)"
                if r["stopped"] and r["not_checked"] else "")
        summary = (f"{found} · {len(self.rows):,} files to update, {len(self.unmatched):,} not found, "
                   f"{r['other']:,} with other names skipped{tail}")
        self.status.config(text=summary)
        try:
            save_last_scan(self.root_var.get(), list(self.rows.values()), self.unmatched, summary)
        except OSError:
            pass

    def _scan_finished(self):
        self.scan_btn.config(state="normal")
        self.stop_btn.config(state="disabled")
        self._update_apply()

    # ------------------------------------------------------------ unmatched files
    def _set_unmatched(self, paths):
        """Replace the "not found" rows (shown at the end of the list if Show unmatched is on)."""
        for iid in self.unmatched_rows:
            if self.tree.exists(iid):
                self.tree.delete(iid)
        self.unmatched, self.unmatched_rows = list(paths), {}
        for path in self.unmatched:
            iid = self.tree.insert("", "end", values=("", self._rel(path), "no post found", "", ""),
                                   tags=("unmatched",))
            self.unmatched_rows[iid] = path
            self._set_thumb(iid, path)
            if not self.show_unmatched_var.get():
                self.tree.detach(iid)
        self.unmatched_btn.config(state="normal" if self.unmatched else "disabled")

    def _show_unmatched_changed(self):
        self._save_config()
        show = self.show_unmatched_var.get()
        for iid in self.unmatched_rows:
            if show:
                self.tree.move(iid, "", "end")
            else:
                self.tree.detach(iid)

    def save_unmatched(self):
        path = filedialog.asksaveasfilename(parent=self, title="Save unmatched list",
                                            defaultextension=".txt", initialfile="unmatched_fanart.txt",
                                            filetypes=[("Text", "*.txt")])
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(self.unmatched) + "\n")

    def load_unmatched(self):
        path = filedialog.askopenfilename(parent=self, title="Load unmatched list",
                                          filetypes=[("Text", "*.txt"), ("All files", "*.*")])
        if not path:
            return
        with open(path, encoding="utf-8") as f:
            listed = [line.strip() for line in f if line.strip()]
        found = [p for p in listed if os.path.isfile(p)]
        self.show_unmatched_var.set(True)
        self._set_unmatched(found)
        self._save_config()
        gone = len(listed) - len(found)
        self.status.config(text=f"Loaded {len(found):,} unmatched files"
                                + (f" ({gone:,} no longer exist, e.g. renamed)" if gone else "")
                                + ". Double-click one to open it.")
        if self.unmatched_rows:
            self.tree.see(next(iter(self.unmatched_rows)))

    # ------------------------------------------------------------ thumbnails
    def thumb_size(self):
        try:
            return int(self.thumb_size_var.get())
        except ValueError:
            return 80

    def _apply_thumb_layout(self):
        on, size = self.thumbs_var.get(), self.thumb_size()
        self.style.configure("SourceFinder.Treeview",
                             rowheight=max(self.base_rowheight, size + 4) if on else self.base_rowheight)
        self.tree.column("#0", width=size + 32 if on else 0, minwidth=0, stretch=False)

    def _thumbs_changed(self):
        self._save_config()
        self._apply_thumb_layout()

    def _thumb_size_changed(self):
        """Drop thumbnails made at the old size; the rows on screen are redone first."""
        self._save_config()
        try:
            while True:
                self.thumb_requests.get_nowait()
        except queue.Empty:
            pass
        self.thumbs, self.thumb_wanted = {}, set()
        for iid in list(self.rows) + list(self.unmatched_rows):
            self.tree.item(iid, image="")
        self._apply_thumb_layout()

    def _path_of(self, iid):
        row = self.rows.get(iid)
        return row["path"] if row else self.unmatched_rows.get(iid)

    def _set_thumb(self, iid, path):
        photo = self.thumbs.get(path)
        if photo:
            self.tree.item(iid, image=photo)

    def _thumb_worker(self):
        while True:
            path, size = self.thumb_requests.get()
            try:
                img = ic.file_thumbnail(path, size)
            except Exception:
                img = None
            self.thumb_results.put((path, size, img))

    def _visible_iids(self):
        children = self.tree.get_children()
        if not children:
            return []
        lo, hi = self.tree.yview()
        first = max(0, int(lo * len(children)) - 2)
        return children[first:min(len(children), int(hi * len(children)) + 3)]

    def _poll_thumbs(self):
        """Ask for thumbnails of the rows on screen, and put finished ones on their rows."""
        done = {}
        try:
            for _ in range(50):
                path, size, img = self.thumb_results.get_nowait()
                if size == self.thumb_size():  # else made before the size was changed
                    done[path] = img
        except queue.Empty:
            pass
        for path, img in done.items():
            self.thumbs[path] = ImageTk.PhotoImage(img) if img else None
        if done:
            for iid in list(self.rows) + list(self.unmatched_rows):
                if self._path_of(iid) in done:
                    self._set_thumb(iid, self._path_of(iid))
        if not self.thumbs_var.get():
            return
        for iid in self._visible_iids():
            path = self._path_of(iid)
            if path and path not in self.thumbs and path not in self.thumb_wanted:
                self.thumb_wanted.add(path)
                self.thumb_requests.put((path, self.thumb_size()))

    # ------------------------------------------------------------ rows
    def _actions(self, row):
        return row_actions(row, self.rename_var.get(), self.credit_var.get())

    def _style(self, iid):
        row = self.rows[iid]
        if row.get("done"):
            tag = "done"
        elif row["problem"]:
            tag = "problem"
        elif not any(self._actions(row)):
            tag = "idle"  # nothing to do with the current options
        else:
            tag = "" if row["use"] else "off"
        self.tree.item(iid, tags=(tag,) if tag else ())
        self.tree.set(iid, "use", "✔" if row.get("done") else "☑" if row["use"] else "☐")

    def _toggle(self, iids):
        for iid in iids:
            row = self.rows.get(iid)
            if row and not row.get("done"):
                row["use"] = not row["use"]
                self._style(iid)
        self._update_apply()

    def _click(self, e):
        if self.tree.identify_column(e.x) == "#1" and self.tree.identify_row(e.y):
            self._toggle([self.tree.identify_row(e.y)])
            return "break"

    def _set_all(self, value):
        for iid, row in self.rows.items():
            if not row.get("done"):
                row["use"] = value
                self._style(iid)
        self._update_apply()

    def _selected_rows(self):
        return [(iid, r) for iid, r in self.rows.items()
                if r["use"] and not r.get("done") and any(self._actions(r))]

    def _action_name(self):
        rename, credit = self.rename_var.get(), self.credit_var.get()
        return ("Rename & credit" if rename and credit else "Rename" if rename
                else "Credit" if credit else None)

    def _update_apply(self):
        n = len(self._selected_rows())
        busy = self.scan_btn["state"] == "disabled"
        name = self._action_name()
        self.apply_btn.config(text=f"{name} selected ({n:,})" if name else "Nothing to do",
                              state="normal" if n and name and not busy else "disabled")

    def _open_post(self, e=None):
        iid = self.tree.identify_row(e.y) if e else (self.tree.selection() or [None])[0]
        if iid in self.rows:
            webbrowser.open(self.rows[iid]["url"])
        elif iid in self.unmatched_rows:
            try:
                os.startfile(self.unmatched_rows[iid])
            except OSError as err:
                ic.show_error("Could not open file", err, parent=self)

    # ------------------------------------------------------------ apply / undo
    def apply(self):
        chosen = self._selected_rows()
        rename, credit = self.rename_var.get(), self.credit_var.get()
        what = (f"Rename {len(chosen):,} file(s) and create their credited copies?" if rename and credit
                else f"Rename {len(chosen):,} file(s)? No credited copies will be made." if rename
                else f"Create credited copies of {len(chosen):,} file(s)? Files keep their names.")
        if not chosen or not messagebox.askyesno(
                self._action_name(), what + "\n\nA log is kept, so you can undo this run later.", parent=self):
            return
        os.makedirs(LOG_DIR, exist_ok=True)
        log_path = os.path.join(LOG_DIR, datetime.now().strftime("find_sources_%Y%m%d_%H%M%S.csv"))
        settings = ic.load_settings()
        self.scan_btn.config(state="disabled")
        self.apply_btn.config(state="disabled")
        results = queue.Queue()

        def work():
            with open(log_path, "w", newline="", encoding="utf-8") as f:
                log = csv.writer(f)
                log.writerow(["action", "from", "to"])
                for n, (iid, row) in enumerate(chosen, 1):
                    try:
                        apply_row(row, settings, log, rename, credit)
                        f.flush()
                        results.put((iid, None, n))
                    except Exception as e:
                        results.put((iid, e, n))
            results.put(None)

        failed = []

        def poll():
            try:
                while True:
                    item = results.get_nowait()
                    if item is None:
                        self.scan_btn.config(state="normal")
                        self._update_apply()
                        self.status.config(text=f"Updated {len(chosen) - len(failed):,} file(s). "
                                                f"Log: {log_path}")
                        if failed:
                            ic.show_error("Some files failed", "\n".join(failed[:30]), parent=self)
                        return
                    iid, err, n = item
                    row = self.rows[iid]
                    if err:
                        failed.append(f"{os.path.basename(row['path'])}: {ic.error_text(err)}")
                        row["problem"] = str(err)
                        self.tree.set(iid, "credit", str(err))
                    else:
                        row["done"] = True
                    self._style(iid)
                    self.status.config(text=f"Updating {n:,} of {len(chosen):,}…")
            except queue.Empty:
                pass
            self.after(100, poll)

        threading.Thread(target=work, daemon=True).start()
        poll()

    def undo(self):
        path = filedialog.askopenfilename(parent=self, title="Choose a run to undo", initialdir=LOG_DIR,
                                          filetypes=[("Find sources log", "*.csv")])
        if not path or not messagebox.askyesno(
                "Undo", "Rename those files back and delete the credited copies that run created?",
                parent=self):
            return
        done, failed = undo_log(path)
        self.status.config(text=f"Undid {done:,} change(s). Scan again to refresh the list.")
        if failed:
            ic.show_error("Some changes could not be undone", "\n".join(failed[:30]), parent=self)

    def close(self):
        if self.scan:
            self.scan.stop.set()
        self.destroy()


def main():
    root = tk.Tk()
    root.withdraw()
    win = SourceFinder(root)
    win.protocol("WM_DELETE_WINDOW", lambda: (win.close(), root.destroy()))
    root.mainloop()


if __name__ == "__main__":
    main()
