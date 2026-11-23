# E-ink Video Player

Flask app: pick a video, extract its frames with ffmpeg, loop them forever
on a Waveshare e-ink display.

## Setup (on the Raspberry Pi)

1. **System deps**

   ```bash
   sudo apt update
   sudo apt install -y ffmpeg python3-venv
   sudo raspi-config nonint do_spi 0   # enable SPI if not already on
   ```

2. **Waveshare driver library**

   ```bash
   git clone https://github.com/waveshareteam/e-Paper.git
   ```

   You need the `waveshare_epd` package from:
   `e-Paper/RaspberryPi_JetsonNano/python/lib/waveshare_epd`

3. **Python environment**

   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   pip install RPi.GPIO spidev
   cp -r e-Paper/RaspberryPi_JetsonNano/python/lib/waveshare_epd \
         venv/lib/python3.*/site-packages/
   ```

4. **Set your panel model** — open `app.py` and change:

   ```python
   EPD_MODULE = "epd7in5_V2"  # <-- set to your exact model
   ```

   Valid names match the files in `waveshare_epd/`, e.g. `epd2in13_V2`,
   `epd4in2`, `epd7in5_V2`, `epd5in83b_V2`, etc.

5. **Add videos** to the `assets/` folder (`.mp4`, `.mov`, `.mkv`, `.avi`,
   `.webm`, `.m4v`).

6. **Run**

   ```bash
   python3 app.py
   ```

   Visit `http://<pi-ip>:5000` from any device on your network.

## How it works

- The video list page reads `assets/` and shows a Play button per video.
- Selecting a video spawns a background thread that:
  1. Starts a single ffmpeg process per loop pass, piping raw decoded
     frames straight to Python over stdout (no per-frame files, no
     pre-extraction step) — this is what makes full-length films
     practical rather than just short clips.
  2. Reads exactly one frame's worth of bytes at a time, builds a PIL
     image in memory, fits it to the panel, and pushes it via
     `epd.display(epd.getbuffer(image))`.
  3. When ffmpeg reaches the end of the file and exits, a fresh ffmpeg
     process is started from the beginning — this is the "loop forever."
- Selecting a new video while one is playing stops the old ffmpeg
  process and loop first.
- Nothing is cached to disk between plays — re-selecting a video always
  re-streams from the start of the file.

## Running off-device (no eink hardware)

If `waveshare_epd` / `RPi.GPIO` / `spidev` aren't importable (e.g. testing
on a laptop), the app automatically falls back to a **simulated display**:
each "frame" is written to `static/sim_preview/current_frame.png` and
shown in the web UI instead, so you can test the whole pipeline without
hardware.

## Tuning

In `app.py`:

- `SECONDS_BETWEEN_EXTRACTED_FRAMES` — how far apart, in source-video
  time, consecutive extracted frames are. E.g. `0.5` grabs one frame
  every half-second of the film. Smaller = smoother motion but more
  frames to push through the pipe and onto the panel.
- `SECONDS_PER_DISPLAYED_FRAME` — how long each frame is held on the
  eink panel before moving to the next. E-ink refresh is usually the
  real bottleneck (often 1-3s+ per full refresh on many panels), so this
  is a floor — the panel's own refresh time may end up being the longer
  of the two.

Frames are scaled down inside the ffmpeg pipeline itself (to roughly the
panel's resolution) before being piped over to Python, so large source
files don't cost you full-resolution decode/transfer per frame.

## Notes on full vs partial refresh

This implementation uses the panel's default full-refresh `display()`
call for every frame, which is the safest, most universally-supported
path across Waveshare models — but on most panels a full refresh takes
1-3+ seconds and visibly flashes. If your panel's library exposes a
faster partial-refresh method (e.g. `displayPartial`, `display_Fast`,
or similar — naming varies by model), swap it in inside `EinkDisplay.show()`
for smoother-looking playback, at the cost of more ghosting over time.

## TODO

[ ] label case for the video on the pi
[ ] show image preview regardless of whether eink is present
[ ] longer time between refresh and between sample
[ ] possible partial refresh support (if the library exposes it)
[ ] add skip to minutes controls
[ ] find minutes for key sequences in each film
