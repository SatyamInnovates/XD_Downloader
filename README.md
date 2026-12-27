# XD Downloader

A simple desktop download manager built in Python. Direct files download over multiple threads with pause/resume and speed limiting, and links from sites like YouTube and X (Twitter) get routed through `yt-dlp`.
<img width="907" height="555" alt="image" src="https://github.com/user-attachments/assets/ca326b49-2ece-46af-9939-663b92538c51" />



I made it as IDM is very good but paid so i though of making my own IDM 


## Tech Stack
- **Python 3.11+**
- **PySide6** – desktop GUI
- **requests** – chunked HTTP downloads, mirror pinning, and resume support
- **yt-dlp** (`yt-dlp[default,deno]`) – YouTube, X/Twitter, and other supported media sites
- **ffmpeg** – merges separate video and audio streams
- **Deno** (or Node.js) – JS runtime for YouTube support

## Run Locally

Install `ffmpeg` first if you do not already have it (e.g. `sudo dnf install ffmpeg` on Fedora, `sudo apt install ffmpeg` on Ubuntu/Debian, or `sudo pacman -S ffmpeg` on Arch).

Then, from the `XD_Downloader` folder:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m frontend.gui
```

*(On Windows, use `.venv\Scripts\activate` instead of `source .venv/bin/activate`.)*

Video sites change pretty often, so if YouTube or X stops working down the road, update `yt-dlp` inside your virtual environment:

```bash
pip install -U "yt-dlp[default,deno]"
```
