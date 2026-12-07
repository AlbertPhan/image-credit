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

GIFs and videos work too. Twitter stores GIFs as short videos, so the app converts them back to real animated GIFs with ffmpeg. Regular videos are also converted to GIFs, with the sound removed. To keep the file size down, video GIFs are limited to the first 30 seconds, 15 fps and 720 px on the longest side (change `VIDEO_GIF_*` at the top of `image_credit.py` to adjust). Twitter GIFs are converted without limits. Converting needs either `pip install imageio-ffmpeg` (listed in `requirements.txt`) or `ffmpeg` on your PATH.

You can also open animated GIF, WebP or PNG files, and videos (`.mp4`, `.mov`, `.m4v`, `.webm`, `.mkv`), directly. The preview shows the first frame. Saving as `.gif`, `.webp` or `.png` adds the credit bar to every frame and keeps the timing; saving as `.jpg` keeps only the first frame. Saving as `.mp4` works for GIFs and videos, and keeps a video's sound.

Two checkboxes control the MP4 options. Both are remembered in `settings.json`:

- **Keep GIFs/videos as MP4** (next to **Download to**): save fetched GIFs and videos as the original MP4 instead of converting them to GIF. No size or length limits apply.
- **Save GIFs/videos as MP4** (next to **Quick save to**): Quick save writes credited GIFs and videos as MP4 instead of GIF. **Save as…** also suggests `.mp4`. When a video is saved as a GIF, the `VIDEO_GIF_*` limits apply.

Adjust the name, bar height, text size, font and alignment, and check the live preview. Click **Save as…** to choose an output path, or **Quick save** to save with `_credit` appended to the filename. By default Quick save puts the file beside the source image. Use **Quick save to → Change folder…** to send credited images to a separate folder, or **Same as image** to switch back. The **Open** buttons next to **Download to** and **Quick save to** open those folders in Explorer. If that filename already exists, Quick save overwrites it, so you can re-save after changing the settings. The original image is not changed. Your last settings are saved to `settings.json`.

### Fandoms

To sort art by fandom, make a **fandom** for each pair of download and quick save folders, e.g. "Casualties Unknown" → `Fanart\Casualties Unknown` and `Fanart\Streamer Art Slideshow\Casualties Unknown`. Art that doesn't belong to a fandom can have its own pair too, e.g. "Uncategorized" → `Fanart` and `Fanart\Streamer Art Slideshow`.

- **New…** creates a fandom from the folders currently shown. While a fandom is selected, **Change folder…** and **Same as image** change that fandom's folders.
- Picking a fandom in the dropdown switches both folders. **(No fandom)** leaves the folders as they are, so you can set them by hand.
- **Rename…** and **Delete** affect only the list. Folders and files are never touched.
- The app remembers the fandom you used for each artist, both when you download and when you quick save. The next time you fetch a post by that artist, it switches to that fandom before downloading. The status line then shows e.g. `Fandom: Casualties Unknown (remembered for @1SidedCircle)`. To move an artist to another fandom, pick it before quick saving, or before the next download.

Credit settings (name, bar, text size, font, alignment) are shared by all fandoms.

The app checks both system-wide and current-user Windows font folders for fonts listed in `CANDIDATE_FONTS` in `image_credit.py`.

## Build a standalone EXE

Double-click `build_exe.bat` (or run it from a terminal). It installs PyInstaller and builds `dist\ImageCredit.exe`, a single file of about 73 MB that runs without Python and includes ffmpeg for GIF and video support.

The EXE keeps `settings.json` and its default `downloads/` folder in the same folder as the EXE, so put it somewhere you can write to (not `Program Files`). To keep your current settings, copy `settings.json` next to it. It takes a few seconds to start because a single-file EXE unpacks itself each launch, and Windows SmartScreen may warn about an unknown publisher the first time it runs.
