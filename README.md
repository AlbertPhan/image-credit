# Image Credit

A small desktop app that adds an artist's name on a black bar below an image.

The bar height is a percentage of the image height, and the text size is a percentage of the bar height. This keeps the credit readable at any resolution.

## Setup

    pip install -r requirements.txt

## Use

    python image_credit.py            # then choose an image with "Open image…"
    python image_credit.py photo.jpg  # open an image straight away
    python image_credit.py https://x.com/artist/status/123  # fetch from a post

To credit art from Twitter/X, click **Paste** to paste the post link from your clipboard and download it, or **Paste & quick save** to also quick-save the credited image in one click. You can also type or paste the link into **Twitter/X URL** and press **Fetch** (or Enter). The app downloads the full-size photo to the folder shown under **Download to** (by default a `downloads/` folder beside the app; click **Change folder…** to choose another) and sets the artist name to `X: @handle`. If a post has more than one photo, GIF or video, a picker opens with a preview of each. All items are ticked at first: untick the ones you don't want, then click **Download selected** or **Download & quick save selected**. A link ending in `/photo/2` or `/video/2` skips the picker and downloads just that item. When several items are downloaded, a strip of thumbnails appears above the preview: click one to edit it, or click **Quick save all** to credit them all with the current settings. Items you have already downloaded are not downloaded again. The app looks in the download folder for `<handle>_<post id>_<n>` (ignoring the handle, in case the artist renamed) or for Twitter's own media filename, such as `HPSZtltbkAA2Qeu.jpg` from a browser's "Save image as". The picker marks these items **Already downloaded**. A new download that is byte-for-byte identical to a file already in the folder is not kept either. An existing copy with any other name is renamed to `<handle>_<post id>_<n>.<ext>`, and so is its `_credit` copy in the quick save folder, so the next quick save overwrites it instead of making a second one. A file that already belongs to another post, such as the same picture from a repost, keeps its name, and the app uses it as is. Posts are fetched through the public fxtwitter API, with vxtwitter as a fallback, so you do not need a Twitter login.

If a lookup or download stops responding for 15 seconds, or the network fails, the app gives up on that try and retries 10 seconds later. The status line counts down to the retry, and it tries 3 times before showing an error. While a post is being looked up or downloaded, a **Cancel** button appears next to **Download**. Downloads go to a temp file first, so a stalled or cancelled try never leaves a half-written file in your folder. To change the timings, edit `STALL_LIMIT`, `RETRY_WAIT` and `RETRY_TRIES` at the top of `image_credit.py`.

GIFs and videos work too. Twitter stores GIFs as short videos, so the app converts them back to real animated GIFs with ffmpeg. Regular videos are also converted to GIFs, with the sound removed. To keep the file size down, video GIFs are limited to the first 30 seconds, 15 fps and 720 px on the longest side (change `VIDEO_GIF_*` at the top of `image_credit.py` to adjust). Twitter GIFs are converted without limits. Converting needs either `pip install imageio-ffmpeg` (listed in `requirements.txt`) or `ffmpeg` on your PATH.

You can also open animated GIF, WebP or PNG files, and videos (`.mp4`, `.mov`, `.m4v`, `.webm`, `.mkv`), directly. The preview shows the first frame. Saving as `.gif`, `.webp` or `.png` adds the credit bar to every frame and keeps the timing; saving as `.jpg` keeps only the first frame. Saving as `.mp4` works for GIFs and videos, and keeps a video's sound.

When you open a file yourself (**Open image…**, or a path on the command line), the app works out its original post from the file name, sets the artist name to `X: @handle` and puts the post link in the URL box; **Open post** opens it in your browser. This works for credited copies (`…_credit`) too. It recognises `<handle>_<post id>_<n>` names, a bare post ID (looked up online), and Twitter media IDs such as `HPSZtltbkAA2Qeu.jpg`. A media ID can't be searched on Twitter, so those are found only among posts **Find original posts** has already looked up.

Two checkboxes control the MP4 options. Both are remembered in `settings.json`:

- **Keep GIFs/videos as MP4** (next to **Download to**): save fetched GIFs and videos as the original MP4 instead of converting them to GIF. No size or length limits apply.
- **Save GIFs/videos as MP4** (next to **Quick save to**): Quick save writes credited GIFs and videos as MP4 instead of GIF. **Save as…** also suggests `.mp4`. When a video is saved as a GIF, the `VIDEO_GIF_*` limits apply.

Adjust the name, bar height, text size, font and alignment, and check the live preview. Click **Save as…** to choose an output path, or **Quick save** to save with `_credit` appended to the filename. By default Quick save puts the file beside the source image. Use **Quick save to → Change folder…** to send credited images to a separate folder, or **Same as image** to switch back. The **Open** buttons next to **Download to** and **Quick save to** open those folders in Explorer. If that filename already exists, Quick save overwrites it, so you can re-save after changing the settings. The original image is not changed. Your last settings are saved to `settings.json`.

### Fandoms

To sort art by fandom, make a **fandom** for each pair of download and quick save folders, e.g. "Casualties Unknown" → `Fanart\Casualties Unknown` and `Fanart\Streamer Art Slideshow\Casualties Unknown`. Art that doesn't belong to a fandom can have its own pair too, e.g. "Uncategorized" → `Fanart` and `Fanart\Streamer Art Slideshow`.

- **New…** creates a fandom from the folders currently shown. While a fandom is selected, **Change folder…** and **Same as image** change that fandom's folders.
- Picking a fandom in the dropdown switches both folders. **(No fandom)** leaves the folders as they are, so you can set them by hand.
- **Rename…** and **Delete** affect only the list. Folders and files are never touched.
- Pick the fandom before pasting a link. Downloads and quick saves go to the folders of the fandom selected at the time. The fandom only changes when you pick another one.

Credit settings (name, bar, text size, font, alignment) are shared by all fandoms.

### Find original posts of older saves

Art saved from a browser before using this app is usually named after Twitter's media ID, e.g. `HPSZtltbkAA2Qeu.jpg`. **Find original posts…** (top right) finds the posts those files came from, using your Twitter data archive.

1. Request your archive: x.com → Settings → Your account → Download an archive of your data. It arrives as a `.zip`.
2. Open **Find original posts…**, choose the `.zip` (or the folder you extracted it to) and your fan art folder, then click **Scan**.
   - Folders listed under **Skip folders** are left alone (by default Reactions, References and Streamer Art Slideshow), and so are fandom quick save folders.
   - The tool checks your own posts, reposts, posts you replied to or quoted, and posts you liked. Reposts and your own posts are matched straight from the archive. The others are looked up one by one, which can take a while for thousands of likes.
   - Lookups are cached in `post_cache.json`, so **Stop** and **Scan** again resume quickly. Scanning stops early once every file is matched.
3. Review the list. Untick anything you don't want, and double-click a row to open its post. Tick **Thumbnails** to see a preview on each row, and pick its size (32–160 px) beside it.
4. Choose what to do with **Rename files** and **Create credited copies** (either or both), then click the button at the bottom right:
   - **Rename files**: each file is renamed to `<handle>_<post id>_<n>.<ext>`. An old credited copy is renamed to match.
   - **Create credited copies**: if the file's folder belongs to a fandom, a credited copy (`X: @handle`, with your current credit settings) is made in the fandom's quick save folder.
   - Rows with nothing to do under the current options are grayed out and skipped.
   - Files that already follow the naming convention but have no credited copy are listed too.
   - Files in a folder without a fandom are only renamed. Add a fandom for that folder and scan again to credit them.
5. Each run is logged in `source_logs/`. **Undo a previous run…** renames the files back and deletes the credited copies that run made.

Matching is by filename only. Files with other names (from other sites, or renamed by hand) are skipped. Files whose post wasn't found (e.g. it was deleted, or wasn't liked or replied to) are listed in gray with **Show unmatched files**; double-click one to open it. **Save unmatched list…** saves them to a text file, and **Load unmatched list…** shows a saved list again.

The window remembers the last scan, so reopening it shows those results straight away (files renamed since are dropped). Click **Scan** to look again; post lookups are cached, so a rescan only looks up posts it hasn't seen.

You can also run it on its own: `python find_sources.py`.

The app checks both system-wide and current-user Windows font folders for fonts listed in `CANDIDATE_FONTS` in `image_credit.py`.

### Find duplicates

Art saved more than once, e.g. from a browser before using this app and again through it, can be cleaned up with **Find duplicates…** (top right).

1. Check the fan art folder and **Skip folders** (fandom quick save folders are always skipped), then click **Scan**.
2. Duplicates are listed in groups with thumbnails:
   - **Identical files**: byte-for-byte the same.
   - **Same picture, different size or quality** (with **Also find resized / re-saved copies** ticked): matched by a visual fingerprint, so a small browser save is found next to the full-size download. Pictures with a different shape (e.g. crops) are not matched. Review these before removing.
3. In each group the highest-resolution copy (then the largest file) is marked **Keep** and the others **Remove**. Click the Action cell to change it; each group always keeps one. Double-click a file to open it.
4. Click **Recycle marked** to move the marked files to the Recycle Bin, so you can restore them.
   - If a removed copy was named `<handle>_<post id>_<n>` and the kept one wasn't, the kept file takes that name.
   - With **Also handle credited copies**, a removed file's `_credit` copy is renamed to match the kept file if it has none, or recycled otherwise.

Fingerprints are cached in `duplicate_hash_cache.json`, so later scans are faster.

## Build a standalone EXE

Double-click `build_exe.bat` (or run it from a terminal). It installs PyInstaller and builds `dist\ImageCredit.exe`, a single file of about 73 MB that runs without Python and includes ffmpeg for GIF and video support.

The EXE keeps `settings.json` and its default `downloads/` folder in the same folder as the EXE, so put it somewhere you can write to (not `Program Files`). To keep your current settings, copy `settings.json` next to it. It takes a few seconds to start because a single-file EXE unpacks itself each launch, and Windows SmartScreen may warn about an unknown publisher the first time it runs.
