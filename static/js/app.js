async function playVideo(name) {
  setStatus("starting…");
  const res = await fetch(`/play/${encodeURIComponent(name)}`, { method: "POST" });
  const data = await res.json();
  if (!data.ok) {
    alert(data.error || "Failed to start playback");
  }
  pollStatus();
}

async function stopVideo() {
  setStatus("stopping…");
  await fetch("/stop", { method: "POST" });
  pollStatus();
}

async function seekVideo(direction) {
  const res = await fetch(`/seek/${direction}`, { method: "POST" });
  const data = await res.json();
  if (!data.ok) {
    alert(data.error || "Failed to seek");
  }
  pollStatus();
}

function setStatus(text) {
  document.getElementById("status-text").textContent = text;
}

function stripExt(name) {
  return name ? name.replace(/\.[^/.]+$/, "") : name;
}

function updateVideoRows(currentVideo) {
  document.querySelectorAll("li.video-row").forEach((row) => {
    const video = row.dataset.video;
    const isPlaying = video === currentVideo;
    const name = row.querySelector(".name");
    const btn = row.querySelector(".row-action");
    name.classList.toggle("playing", isPlaying);
    name.classList.toggle("dimmed", !isPlaying && !!currentVideo);
    if (isPlaying) {
      btn.textContent = "Stop";
      btn.classList.add("stop");
      btn.classList.remove("invisible");
      btn.onclick = stopVideo;
    } else {
      btn.textContent = "Play";
      btn.classList.remove("stop");
      btn.classList.toggle("invisible", !!currentVideo);
      btn.onclick = () => playVideo(video);
    }
  });
}

function formatTime(seconds) {
  if (seconds == null || isNaN(seconds)) return "--:--";
  seconds = Math.max(0, Math.floor(seconds));
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

async function pollStatus() {
  const res = await fetch("/status");
  const data = await res.json();
  let text = data.status.charAt(0).toUpperCase() + data.status.slice(1);
  if (data.current_video) text += " — " + stripExt(data.current_video);
  if (data.status === "error" && data.error) text += " (" + data.error + ")";
  setStatus(text);

  document.getElementById("time-text").textContent =
    `${formatTime(data.current_time)} / ${formatTime(data.duration)}`;

  const hasVideo = !!data.current_video;
  document.getElementById("back-btn").disabled = !hasVideo;
  document.getElementById("forward-btn").disabled = !hasVideo;

  updateVideoRows(data.current_video);

  const preview = document.getElementById("sim-preview");
  if (preview) {
    preview.src = "/static/sim_preview/current_frame.png?t=" + Date.now();
  }
}

setInterval(pollStatus, 2000);

if (window.DEV_RELOAD) {
  let lastTokens = null;

  async function pollDevReload() {
    try {
      const res = await fetch("/dev/reload-token");
      const tokens = await res.json();
      if (lastTokens) {
        if (tokens.other !== lastTokens.other) {
          location.reload();
          return;
        }
        if (tokens.css !== lastTokens.css) {
          document.querySelectorAll('link[rel="stylesheet"]').forEach((link) => {
            const url = new URL(link.href, location.href);
            url.searchParams.set("t", Date.now());
            link.href = url.toString();
          });
        }
      }
      lastTokens = tokens;
    } catch (e) {
      // dev server likely restarting - ignore and retry next tick
    }
  }

  setInterval(pollDevReload, 1000);
}
