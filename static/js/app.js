// @ts-check

/**
 * @typedef {Object} StatusResponse
 * @property {string} status
 * @property {string | null} current_video
 * @property {string | null} error
 * @property {boolean} simulated
 * @property {number | null} current_time
 * @property {number | null} duration
 */

/**
 * @typedef {Object} ReloadTokens
 * @property {string} css
 * @property {string} other
 */

/**
 * Look up an element by id, typed as the given element class.
 * Every id used here is always rendered by index.html, so a missing
 * element is a bug and throws rather than returning null.
 *
 * @template {HTMLElement} T
 * @param {string} id
 * @param {{ new (): T }} type
 * @returns {T}
 */
function byId(id, type) {
  const el = document.getElementById(id);
  if (!(el instanceof type)) {
    throw new Error(`Element #${id} missing or not a ${type.name}`);
  }
  return el;
}

/** @param {string} name */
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

/** @param {"back" | "forward"} direction */
async function seekVideo(direction) {
  const res = await fetch(`/seek/${direction}`, { method: "POST" });
  const data = await res.json();
  if (!data.ok) {
    alert(data.error || "Failed to seek");
  }
  pollStatus();
}

/** @param {SubmitEvent} event */
async function seekToMinutes(event) {
  event.preventDefault();
  const input = byId("goto-minutes", HTMLInputElement);
  const minutes = parseFloat(input.value);
  if (isNaN(minutes) || minutes < 0) {
    alert("Enter a number of minutes (0 or more)");
    return;
  }
  const res = await fetch("/seek_to", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ minutes }),
  });
  const data = await res.json();
  if (!data.ok) {
    alert(data.error || "Failed to seek");
  } else {
    input.value = "";
  }
  pollStatus();
}

/** @param {string} text */
function setStatus(text) {
  byId("status-text", HTMLElement).textContent = text;
}

/** @param {string} name */
function stripExt(name) {
  return name.replace(/\.[^/.]+$/, "");
}

/** @param {string | null} currentVideo */
function updateVideoRows(currentVideo) {
  document.querySelectorAll("li.video-row").forEach((row) => {
    if (!(row instanceof HTMLElement)) return;
    const video = row.dataset.video;
    const name = row.querySelector(".name");
    const btn = row.querySelector(".row-action");
    if (!video || !name || !(btn instanceof HTMLButtonElement)) return;

    const isPlaying = video === currentVideo;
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

/** @param {number | null | undefined} seconds */
function formatTime(seconds) {
  if (seconds == null || isNaN(seconds)) return "--:--";
  seconds = Math.max(0, Math.floor(seconds));
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

async function pollStatus() {
  const res = await fetch("/status");
  /** @type {StatusResponse} */
  const data = await res.json();
  let text = data.status.charAt(0).toUpperCase() + data.status.slice(1);
  if (data.current_video) text += " — " + stripExt(data.current_video);
  if (data.status === "error" && data.error) text += " (" + data.error + ")";
  setStatus(text);

  byId("time-text", HTMLElement).textContent =
    `${formatTime(data.current_time)} / ${formatTime(data.duration)}`;

  const hasVideo = !!data.current_video;
  byId("back-btn", HTMLButtonElement).disabled = !hasVideo;
  byId("forward-btn", HTMLButtonElement).disabled = !hasVideo;
  byId("goto-minutes", HTMLInputElement).disabled = !hasVideo;
  byId("goto-btn", HTMLButtonElement).disabled = !hasVideo;

  updateVideoRows(data.current_video);

  const preview = document.getElementById("sim-preview");
  if (preview instanceof HTMLImageElement) {
    preview.src = "/static/sim_preview/current_frame.png?t=" + Date.now();
  }
}

setInterval(pollStatus, 2000);

/** Set by an inline script in index.html when running in simulated mode. */
const devWindow = /** @type {Window & { DEV_RELOAD?: boolean }} */ (window);

if (devWindow.DEV_RELOAD) {
  /** @type {ReloadTokens | null} */
  let lastTokens = null;

  const pollDevReload = async () => {
    try {
      const res = await fetch("/dev/reload-token");
      /** @type {ReloadTokens} */
      const tokens = await res.json();
      if (lastTokens) {
        if (tokens.other !== lastTokens.other) {
          location.reload();
          return;
        }
        if (tokens.css !== lastTokens.css) {
          document.querySelectorAll('link[rel="stylesheet"]').forEach((link) => {
            if (!(link instanceof HTMLLinkElement)) return;
            const url = new URL(link.href, location.href);
            url.searchParams.set("t", String(Date.now()));
            link.href = url.toString();
          });
        }
      }
      lastTokens = tokens;
    } catch (e) {
      // dev server likely restarting - ignore and retry next tick
    }
  };

  setInterval(pollDevReload, 1000);
}
