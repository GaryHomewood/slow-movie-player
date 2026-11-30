#!/usr/bin/env python3
"""
Flask app: pick a video from the assets folder, stream its frames one
at a time from ffmpeg, and loop them forever on a Waveshare e-ink display.

Frames are NOT pre-extracted to disk. Instead, a single ffmpeg process is kept 
running with its stdout piped to us; we read one raw frame at a time, hand it to
PIL, display it, then read the next. When the film ends, ffmpeg exits and we
start a fresh process to loop back to the beginning.

Playback runs in a background thread so the web UI stays responsive
while the display loops. Selecting a new video stops whatever is
currently looping and starts the new one.
"""

import hashlib
import math
import re
import subprocess
import threading
from pathlib import Path

from flask import Flask, render_template, jsonify, request
from PIL import Image

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
ASSETS_DIR = BASE_DIR / "assets"          # put your .mp4/.mov/etc here

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}

# Frame extraction settings.
#
# SECONDS_BETWEEN_EXTRACTED_FRAMES: how far apart (in source-video time)
# consecutive extracted frames are. E.g. 0.5 means "grab a frame every
# half second of the film." Smaller = smoother motion but more frames
# to push through the pipe and onto the panel.
# SECONDS_BETWEEN_EXTRACTED_FRAMES = 0.125   # i.e. 8 frames/sec of source video
SECONDS_BETWEEN_EXTRACTED_FRAMES = 1

# SECONDS_PER_DISPLAYED_FRAME: how long each frame is held on the eink
# panel before moving to the next one. E-ink refresh is the real
# bottleneck on most panels (often 1-3s+ per full refresh), so this is
# a floor - the panel's own refresh time may end up being the longer of
# the two.
# SECONDS_PER_DISPLAYED_FRAME = 4
SECONDS_PER_DISPLAYED_FRAME = 10

# How far the forward/back buttons jump, in source-video seconds.
SEEK_SECONDS = 150  # 2.5 minutes

# --------------------------------------------------------------------------
# E-ink driver wrapper
# --------------------------------------------------------------------------
#
# Fill in EPD_MODULE with your exact Waveshare panel module name, e.g.
# "epd7in5_V2", "epd2in13_V2", "epd4in2", etc. These come from the
# waveshare_epd package that ships in the official Waveshare e-Paper repo:
#   https://github.com/waveshareteam/e-Paper
#   RaspberryPi_JetsonNano/python/lib/waveshare_epd/
#
# Install it (on the Pi) with something like:
#   git clone https://github.com/waveshareteam/e-Paper.git
#   cp -r e-Paper/RaspberryPi_JetsonNano/python/lib/waveshare_epd \
#         <your-venv>/lib/python3.*/site-packages/
#
EPD_MODULE = "epd7in5_V2"  # <-- CHANGE THIS to match your panel


class EinkDisplay:
    """Thin wrapper around the Waveshare epd module.

    Always saves the last frame to disk for the web UI preview. Falls
    back to a "simulated" mode (no hardware output) if the waveshare_epd
    package or RPi.GPIO / spidev aren't available - e.g. when developing
    off-device.
    """

    def __init__(self):
        self.epd = None
        self.width = 800
        self.height = 480
        self.simulated = False
        self._lock = threading.Lock()

        # The last frame is always written here so the web UI can show a
        # preview, whether or not real eink hardware is attached.
        preview_dir = BASE_DIR / "static" / "sim_preview"
        preview_dir.mkdir(parents=True, exist_ok=True)
        self._preview_path = preview_dir / "current_frame.png"

        try:
            module = __import__("waveshare_epd", fromlist=[EPD_MODULE])
            epd_module = getattr(module, EPD_MODULE)
            self.epd = epd_module.EPD()
            self.width = self.epd.width
            self.height = self.epd.height
            self.epd.init()
            self.epd.Clear()
        except Exception as exc:  # ImportError, RuntimeError (no GPIO), etc.
            print(f"[eink] Falling back to simulated display ({exc!r}).")
            self.simulated = True

    def prepare_frame(self, img: Image.Image) -> Image.Image:
        """Fit an in-memory frame to the panel, converting to the right mode."""
        # Resize to fit panel while preserving aspect ratio, then pad
        # onto a panel-sized canvas (letterbox), matching the framing
        # conventions you use elsewhere - centered, clean background.
        target_w, target_h = self.width, self.height
        img_ratio = img.width / img.height
        target_ratio = target_w / target_h

        if img_ratio > target_ratio:
            new_w = target_w
            new_h = round(target_w / img_ratio)
        else:
            new_h = target_h
            new_w = round(target_h * img_ratio)

        img = img.resize((new_w, new_h), Image.LANCZOS)

        canvas = Image.new("L", (target_w, target_h), 0)  # black bg
        offset = ((target_w - new_w) // 2, (target_h - new_h) // 2)
        canvas.paste(img.convert("L"), offset)

        # Most Waveshare panels want 1-bit ('1') or 4-gray ('L'); '1' is
        # the safe universal default. Dither for nicer-looking output.
        return canvas.convert("1")

    def show(self, img: Image.Image):
        with self._lock:
            frame = self.prepare_frame(img)
            frame.save(self._preview_path)
            if self.simulated:
                return
            self.epd.display(self.epd.getbuffer(frame))

    def sleep(self):
        if not self.simulated and self.epd is not None:
            try:
                self.epd.sleep()
            except Exception:
                pass


# --------------------------------------------------------------------------
# Video listing
# --------------------------------------------------------------------------

def safe_slug(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", name).strip("_")


def list_videos():
    if not ASSETS_DIR.exists():
        return []
    videos = [
        p.name for p in sorted(ASSETS_DIR.iterdir())
        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
    ]
    return videos


# --------------------------------------------------------------------------
# Streaming frame generator
# --------------------------------------------------------------------------
#
# Rather than pre-extracting every frame to disk (impractical for a full
# film - potentially tens of thousands of files), we run ffmpeg once,
# have it write raw RGB24 frames to stdout, and read exactly one frame's
# worth of bytes at a time. Each chunk is turned into a PIL Image
# in-memory and handed straight to the display. Nothing touches disk.



def probe_dimensions(video_path: Path):
    """Get the source video's width/height via ffprobe."""
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height",
        "-of", "csv=p=0",
        str(video_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 or not result.stdout.strip():
        raise RuntimeError(f"ffprobe failed: {result.stderr[-2000:]}")
    width_str, height_str = result.stdout.strip().split(",")[:2]
    return int(width_str), int(height_str)


def probe_duration(video_path: Path) -> float:
    """Get the video's duration in seconds via ffprobe."""
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "csv=p=0",
        str(video_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 or not result.stdout.strip():
        raise RuntimeError(f"ffprobe failed: {result.stderr[-2000:]}")
    return float(result.stdout.strip())


def stream_frames(video_path: Path, target_width: int, target_height: int, start_time: float = 0.0):
    """
    Generator that yields one PIL Image per frame, decoded from a single
    streaming ffmpeg process. Scales down to roughly the panel's size as
    part of the ffmpeg filter (cheap, and avoids piping full-res frames
    over a pipe for no reason) while preserving aspect ratio - final
    precise fit/letterboxing still happens in EinkDisplay.prepare_frame.

    The caller is responsible for calling .close() on the returned
    generator (or letting it run to exhaustion) so the ffmpeg process
    gets cleaned up.
    """
    # Scale so the longer dimension roughly matches the panel, cheaply,
    # without upscaling tiny source video and without piping 4K frames.
    scale_filter = (
        f"scale='min({target_width},iw)':'min({target_height},ih)':"
        f"force_original_aspect_ratio=decrease"
    )

    cmd = [
        "ffmpeg",
        "-nostdin",
        "-ss", f"{max(start_time, 0.0):.3f}",
        "-i", str(video_path),
        "-vf", f"fps=1/{SECONDS_BETWEEN_EXTRACTED_FRAMES},{scale_filter}",
        "-f", "rawvideo",
        "-pix_fmt", "rgb24",
        "-an", "-sn",
        "-",
    ]

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    )

    try:
        # We don't know the exact post-scale dimensions ffmpeg picked
        # without parsing stderr, so probe with ffprobe-equivalent: read
        # frame size by computing it ourselves from the same formula
        # ffmpeg used, matching its "decrease" rounding.
        src_w, src_h = probe_dimensions(video_path)
        ratio = min(target_width / src_w, target_height / src_h, 1.0)
        frame_w = max(1, int(src_w * ratio)) & ~1   # ffmpeg rounds to even
        frame_h = max(1, int(src_h * ratio)) & ~1
        frame_size = frame_w * frame_h * 3  # RGB24 = 3 bytes/pixel

        def read_exact(stream, n):
            """Read exactly n bytes, or fewer only at true EOF."""
            chunks = []
            remaining = n
            while remaining > 0:
                chunk = stream.read(remaining)
                if not chunk:
                    break  # EOF
                chunks.append(chunk)
                remaining -= len(chunk)
            return b"".join(chunks)

        while True:
            raw = read_exact(proc.stdout, frame_size)
            if len(raw) < frame_size:
                break  # EOF / stream ended
            img = Image.frombuffer("RGB", (frame_w, frame_h), raw, "raw", "RGB", 0, 1)
            yield img.copy()  # copy: buffer is reused/invalidated next read
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        proc.wait(timeout=5)


# --------------------------------------------------------------------------
# Playback loop (background thread)
# --------------------------------------------------------------------------

class Player:
    def __init__(self, display: EinkDisplay):
        self.display = display
        self._thread = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self.current_video = None
        self.status = "idle"   # idle | extracting | playing | error
        self.error = None
        self.duration = None       # seconds, or None if unknown
        self.current_time = 0.0    # seconds into the source video

    def play(self, video_name: str, start_time: float = 0.0):
        with self._lock:
            self._start_locked(video_name, start_time)

    def seek(self, delta_seconds: float) -> bool:
        """Jump forward/back within the currently playing video.

        Clamped to [0, duration) so seeking past either end can never
        error out - it just holds at the start/end frame's neighborhood.
        Returns False if nothing is currently playing.
        """
        with self._lock:
            if not self.current_video:
                return False
            return self._seek_to_locked(self.current_time + delta_seconds)

    def seek_to(self, seconds: float) -> bool:
        """Jump to an absolute position (in seconds) in the current video.

        Clamped the same way as seek(). Returns False if nothing is
        currently playing.
        """
        with self._lock:
            if not self.current_video:
                return False
            return self._seek_to_locked(seconds)

    def _seek_to_locked(self, seconds: float) -> bool:
        new_time = max(seconds, 0.0)
        if self.duration:
            # Leave a small margin so ffmpeg always has at least one
            # frame left to decode after seeking near the very end.
            max_time = max(self.duration - 1.0, 0.0)
            new_time = min(new_time, max_time)
        self._start_locked(self.current_video, new_time)
        return True

    def _start_locked(self, video_name: str, start_time: float):
        # Stop whatever's currently running first.
        self._stop_locked()

        self.current_video = video_name
        self.status = "starting"
        self.error = None
        self.current_time = start_time
        try:
            self.duration = probe_duration(ASSETS_DIR / video_name)
        except Exception:
            self.duration = None  # unknown - seeking still works, just unclamped at the top end

        self._stop_event = threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(video_name, start_time, self._stop_event), daemon=True
        )
        self._thread.start()

    def stop(self):
        with self._lock:
            self._stop_locked()

    def _stop_locked(self):
        if self._thread and self._thread.is_alive():
            self._stop_event.set()
            self._thread.join(timeout=5)
        self.status = "idle"
        self.current_video = None
        self.current_time = 0.0
        self.duration = None

    def _run(self, video_name: str, start_time: float, stop_event: threading.Event):
        video_path = ASSETS_DIR / video_name
        try:
            self.status = "playing"
            offset = start_time
            while not stop_event.is_set():
                got_any_frame = False
                attempt_start = offset
                gen = stream_frames(video_path, self.display.width, self.display.height, start_time=offset)
                try:
                    for frame in gen:
                        if stop_event.is_set():
                            break
                        got_any_frame = True
                        self.current_time = offset
                        self.display.show(frame)
                        offset += SECONDS_BETWEEN_EXTRACTED_FRAMES
                        stop_event.wait(SECONDS_PER_DISPLAYED_FRAME)
                finally:
                    gen.close()  # ensures the ffmpeg subprocess is cleaned up

                if not got_any_frame:
                    if attempt_start > 0.0:
                        # Reached the end of the video (or a seek landed
                        # past the last decodable frame) - loop back to
                        # the start instead of treating it as an error.
                        offset = 0.0
                        continue
                    self.status = "error"
                    self.error = "No frames could be decoded from video."
                    return
                # Reached the natural end of the stream - loop back around.
                offset = 0.0
        except Exception as exc:
            self.status = "error"
            self.error = str(exc)


# --------------------------------------------------------------------------
# Flask app
# --------------------------------------------------------------------------

app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
display = EinkDisplay()
player = Player(display)


@app.route("/")
def index():
    videos = list_videos()
    return render_template(
        "index.html",
        videos=videos,
        current_video=player.current_video,
        status=player.status,
        simulated=display.simulated,
    )


@app.route("/play/<video_name>", methods=["POST"])
def play(video_name):
    videos = list_videos()
    if video_name not in videos:
        return jsonify({"ok": False, "error": "Video not found"}), 404
    player.play(video_name)
    return jsonify({"ok": True, "video": video_name})


@app.route("/stop", methods=["POST"])
def stop():
    player.stop()
    return jsonify({"ok": True})


@app.route("/seek/<direction>", methods=["POST"])
def seek(direction):
    if direction == "forward":
        delta = SEEK_SECONDS
    elif direction == "back":
        delta = -SEEK_SECONDS
    else:
        return jsonify({"ok": False, "error": "Invalid seek direction"}), 400

    if not player.seek(delta):
        return jsonify({"ok": False, "error": "No video is currently playing"}), 400
    return jsonify({"ok": True, "current_time": player.current_time, "duration": player.duration})


@app.route("/seek_to", methods=["POST"])
def seek_to():
    data = request.get_json(silent=True) or {}
    try:
        minutes = float(data.get("minutes"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Enter a number of minutes"}), 400
    if not math.isfinite(minutes) or minutes < 0:
        return jsonify({"ok": False, "error": "Minutes must be zero or more"}), 400

    if not player.seek_to(minutes * 60):
        return jsonify({"ok": False, "error": "No video is currently playing"}), 400
    return jsonify({"ok": True, "current_time": player.current_time, "duration": player.duration})


@app.route("/status")
def status():
    return jsonify({
        "status": player.status,
        "current_video": player.current_video,
        "error": player.error,
        "simulated": display.simulated,
        "current_time": player.current_time,
        "duration": player.duration,
    })


# --------------------------------------------------------------------------
# Dev-only auto-reload
# --------------------------------------------------------------------------
#
# No real hot-module-reload here - just enough to avoid a manual browser
# refresh while tweaking the UI. The client polls /dev/reload-token: a CSS
# change swaps the stylesheet <link> in place (no reload, no lost player
# state), while an HTML/JS change triggers a full page reload. Only polled
# client-side when running in simulated mode (see index.html).

def _mtime_token(paths):
    parts = [f"{p}:{p.stat().st_mtime_ns}" for p in sorted(paths) if p.is_file()]
    return hashlib.sha1("|".join(parts).encode()).hexdigest()


@app.route("/dev/reload-token")
def dev_reload_token():
    css_dir = BASE_DIR / "static" / "css"
    js_dir = BASE_DIR / "static" / "js"
    templates_dir = BASE_DIR / "templates"
    css_files = css_dir.rglob("*") if css_dir.exists() else []
    other_files = [
        *(templates_dir.rglob("*") if templates_dir.exists() else []),
        *(js_dir.rglob("*") if js_dir.exists() else []),
    ]
    return jsonify({
        "css": _mtime_token(css_files),
        "other": _mtime_token(other_files),
    })


if __name__ == "__main__":
    # debug=False, use_reloader=False: a reloader spawning a second process
    # would also try to init the eink display/GPIO a second time.
    app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False)
