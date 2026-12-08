(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const DB_NAME = "asr-history";
  const DB_VERSION = 1;
  const STORE = "entries";
  const MAX_ENTRIES = 120;
  const MAX_UPLOAD = 200 * 1024 * 1024;

  const els = {
    status: $("status"),
    statusText: $("status-text"),
    themeToggle: $("theme-toggle"),
    themeIcon: $("theme-icon"),
    empty: $("empty"),
    history: $("history"),
    count: $("count"),
    clear: $("clear"),
    entries: $("entries"),
    mic: $("mic"),
    micIcon: $("mic-icon"),
    composerTitle: $("composer-title"),
    composerSub: $("composer-sub"),
    wave: $("wave"),
    upload: $("upload"),
    cancel: $("cancel"),
    progress: $("progress"),
    error: $("error"),
    errorText: $("error-text"),
    errorAction: $("error-action"),
    privacyText: $("privacy-text"),
    file: $("file"),
    live: $("live"),
  };

  let db = null;
  let dbFailed = false;
  let entries = [];
  let state = "idle";
  let recorder = null;
  let chunks = [];
  let stream = null;
  let startedAt = 0;
  let timerId = 0;
  let audioCtx = null;
  let analyser = null;
  let waveRaf = 0;
  let wakeLock = null;
  let transcribeAbort = null;
  let transcribeTimer = 0;
  let transcribeStart = 0;
  let lastAttempt = null;
  let clearTimer = 0;

  const newId = () => (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`);

  function setUse(el, id) {
    if (el) el.setAttribute("href", id);
  }

  function iconButton(label, icon) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "icon-button";
    button.setAttribute("aria-label", label);
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", icon);
    svg.appendChild(use);
    button.appendChild(svg);
    return button;
  }

  function fmtDuration(ms) {
    const total = Math.max(0, Math.floor(ms / 1000));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  function fmtWhen(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    const now = new Date();
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const day = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    const diff = Math.round((start - day) / 86400000);
    const time = d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
    if (diff === 0) return `Today ${time}`;
    if (diff === 1) return `Yesterday ${time}`;
    const date = d.toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
      year: d.getFullYear() === now.getFullYear() ? undefined : "numeric",
    });
    return `${date} ${time}`;
  }

  function setState(next) {
    state = next;
    document.body.dataset.state = next;
    const recording = next === "recording";
    const transcribing = next === "transcribing";

    els.mic.disabled = transcribing;
    els.mic.setAttribute("aria-pressed", String(recording));
    els.mic.setAttribute("aria-label", recording ? "Stop recording" : transcribing ? "Transcribing" : "Start recording");
    setUse(els.micIcon, recording ? "#i-stop" : "#i-mic");
    els.wave.hidden = !recording;
    els.progress.hidden = !transcribing;
    els.cancel.hidden = !transcribing;
    els.upload.disabled = recording || transcribing;

    if (recording) {
      els.composerTitle.textContent = "0:00";
      els.composerSub.textContent = "Recording";
    } else if (transcribing) {
      els.composerTitle.textContent = "Transcribing";
      els.composerSub.textContent = "Preparing audio";
    } else {
      els.composerTitle.textContent = entries.length ? "Record another note" : "Tap to record";
      els.composerSub.textContent = "Private, on l3b";
    }
  }

  function setStatus(ok, label) {
    els.status.classList.toggle("is-offline", !ok);
    els.statusText.textContent = label || (ok ? "local" : "offline");
    els.status.title = ok ? "Private service on l3b" : "Transcription service is offline";
  }

  async function checkHealth() {
    try {
      const response = await fetch("/api/health", { cache: "no-store" });
      setStatus(response.ok);
    } catch (error) {
      setStatus(false);
    }
  }

  async function openDb() {
    if (!("indexedDB" in window)) throw new Error("no indexeddb");
    return new Promise((resolve, reject) => {
      const request = indexedDB.open(DB_NAME, DB_VERSION);
      request.onupgradeneeded = () => {
        const database = request.result;
        if (!database.objectStoreNames.contains(STORE)) {
          const store = database.createObjectStore(STORE, { keyPath: "id" });
          store.createIndex("createdAt", "createdAt");
        }
      };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
  }

  function requestResult(request) {
    return new Promise((resolve, reject) => {
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
  }

  async function readEntries() {
    if (!db) return [];
    const request = db.transaction(STORE, "readonly").objectStore(STORE).getAll();
    const all = await requestResult(request);
    return all.sort((a, b) => String(b.createdAt).localeCompare(String(a.createdAt)));
  }

  async function putEntry(entry) {
    if (!db) return;
    await new Promise((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite");
      tx.objectStore(STORE).put(entry);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
    await trimEntries();
  }

  async function deleteEntry(id) {
    if (!db) return;
    await new Promise((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite");
      tx.objectStore(STORE).delete(id);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  }

  async function trimEntries() {
    if (!db) return;
    const all = await readEntries();
    if (all.length <= MAX_ENTRIES) return;
    const tx = db.transaction(STORE, "readwrite");
    for (const entry of all.slice(MAX_ENTRIES)) tx.objectStore(STORE).delete(entry.id);
    await new Promise((resolve, reject) => {
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  }

  async function clearEntries() {
    if (!db) return;
    await new Promise((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite");
      tx.objectStore(STORE).clear();
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  }

  function createEntry(entry, isNew) {
    const article = document.createElement("article");
    article.className = "entry" + (isNew ? " is-new" : "");
    article.dataset.id = entry.id;

    const meta = document.createElement("div");
    meta.className = "entry-meta";
    const time = document.createElement("time");
    time.dateTime = entry.createdAt;
    time.textContent = fmtWhen(entry.createdAt);
    meta.appendChild(time);
    if (entry.durationMs > 0) {
      const duration = document.createElement("span");
      duration.className = "duration";
      duration.textContent = fmtDuration(entry.durationMs);
      meta.appendChild(duration);
    }

    const text = document.createElement("p");
    text.className = "entry-text";
    text.textContent = entry.text;

    const actions = document.createElement("div");
    actions.className = "entry-actions";
    const copy = iconButton("Copy transcript", "#i-copy");
    copy.addEventListener("click", () => copyText(entry.text, copy));
    const remove = iconButton("Delete transcript", "#i-trash");
    remove.addEventListener("click", () => removeEntry(entry.id));
    actions.append(copy, remove);

    article.append(meta, text, actions);
    if (isNew) {
      window.setTimeout(() => article.classList.remove("is-new"), 500);
    }
    return article;
  }

  function syncVisibility() {
    const has = entries.length > 0;
    els.empty.hidden = has;
    els.history.hidden = !has;
    els.count.textContent = has ? `${entries.length} ${entries.length === 1 ? "note" : "notes"}` : "";
    els.clear.hidden = !has;
    if (state === "idle") {
      els.composerTitle.textContent = has ? "Record another note" : "Tap to record";
    }
  }

  function renderAll() {
    els.entries.replaceChildren(...entries.map((entry) => createEntry(entry, false)));
    syncVisibility();
  }

  async function loadHistory() {
    try {
      db = await openDb();
      entries = await readEntries();
    } catch (error) {
      dbFailed = true;
      entries = [];
      els.privacyText.textContent = "History can’t be saved in this browser.";
    }
    renderAll();
  }

  async function saveEntry(entry) {
    entries.unshift(entry);
    els.entries.prepend(createEntry(entry, true));
    syncVisibility();
    if (!db) return;
    try {
      await putEntry(entry);
    } catch (error) {
      dbFailed = true;
      els.privacyText.textContent = "History can’t be saved in this browser.";
    }
  }

  async function removeEntry(id) {
    const node = document.querySelector(`.entry[data-id="${CSS.escape(id)}"]`);
    entries = entries.filter((entry) => entry.id !== id);
    if (node) node.remove();
    syncVisibility();
    try {
      await deleteEntry(id);
    } catch (error) {
      /* The in-memory list is the visible truth if storage fails. */
    }
  }

  function copyText(text, button) {
    const done = () => {
      button.classList.add("is-done");
      button.setAttribute("aria-label", "Copied");
      const use = button.querySelector("use");
      setUse(use, "#i-check");
      window.setTimeout(() => {
        button.classList.remove("is-done");
        button.setAttribute("aria-label", "Copy transcript");
        setUse(use, "#i-copy");
      }, 1600);
    };

    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done));
    } else {
      fallbackCopy(text, done);
    }
  }

  function fallbackCopy(text, done) {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    try {
      document.execCommand("copy");
      done();
    } catch (error) {
      /* Clipboard is optional; do not claim success. */
    } finally {
      area.remove();
    }
  }

  function showError(message, retryable) {
    els.error.hidden = false;
    els.errorText.textContent = message;
    els.errorAction.hidden = false;
    els.errorAction.textContent = retryable ? "Retry" : "Dismiss";
    if (!retryable) lastAttempt = null;
  }

  function hideError() {
    els.error.hidden = true;
    els.errorText.textContent = "";
    els.errorAction.hidden = true;
  }

  function updateTimer() {
    if (state !== "recording" || !startedAt) return;
    els.composerTitle.textContent = fmtDuration(performance.now() - startedAt);
  }

  function startTimer() {
    updateTimer();
    timerId = window.setInterval(updateTimer, 200);
  }

  function stopTimer() {
    if (timerId) window.clearInterval(timerId);
    timerId = 0;
  }

  function pickMime() {
    const types = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4"];
    for (const type of types) {
      if (window.MediaRecorder && MediaRecorder.isTypeSupported(type)) return type;
    }
    return "";
  }

  function startWave(input) {
    try {
      audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      const source = audioCtx.createMediaStreamSource(input);
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256;
      analyser.smoothingTimeConstant = 0.82;
      source.connect(analyser);
      audioCtx.resume().catch(() => {});
      const data = new Uint8Array(analyser.fftSize);
      const bars = Array.from(els.wave.querySelectorAll("span"));
      const draw = () => {
        if (!analyser) return;
        analyser.getByteTimeDomainData(data);
        let sum = 0;
        for (let i = 0; i < data.length; i += 1) {
          const value = (data[i] - 128) / 128;
          sum += value * value;
        }
        const level = Math.min(1, Math.sqrt(sum / data.length) * 5);
        const now = performance.now();
        bars.forEach((bar, index) => {
          const wobble = 0.72 + 0.28 * Math.sin(now / 180 + index * 0.8);
          bar.style.height = `${(6 + level * 19 * wobble).toFixed(1)}px`;
        });
        waveRaf = window.requestAnimationFrame(draw);
      };
      draw();
    } catch (error) {
      analyser = null;
    }
  }

  function cleanupCapture() {
    stopTimer();
    if (waveRaf) window.cancelAnimationFrame(waveRaf);
    waveRaf = 0;
    analyser = null;
    if (audioCtx) {
      audioCtx.close().catch(() => {});
      audioCtx = null;
    }
    if (stream) {
      stream.getTracks().forEach((track) => track.stop());
      stream = null;
    }
    if (wakeLock && wakeLock.release) {
      wakeLock.release().catch(() => {});
      wakeLock = null;
    }
    els.wave.querySelectorAll("span").forEach((bar) => {
      bar.style.height = "6px";
    });
  }

  async function requestWakeLock() {
    try {
      if ("wakeLock" in navigator) wakeLock = await navigator.wakeLock.request("screen");
    } catch (error) {
      wakeLock = null;
    }
  }

  async function startRecording() {
    hideError();
    if (state === "transcribing") return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
      showError("This browser does not support microphone recording.", false);
      return;
    }
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
    } catch (error) {
      const message = error && error.name === "NotAllowedError"
        ? "Microphone access was denied. Allow it in your browser settings, then try again."
        : "No microphone is available.";
      showError(message, false);
      return;
    }

    const mime = pickMime();
    try {
      recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
    } catch (error) {
      cleanupCapture();
      showError("Recording could not start in this browser.", false);
      return;
    }

    chunks = [];
    recorder.ondataavailable = (event) => {
      if (event.data && event.data.size) chunks.push(event.data);
    };
    recorder.onerror = () => {
      cleanupCapture();
      recorder = null;
      setState("idle");
      showError("Recording stopped unexpectedly. Try again.", false);
    };
    recorder.onstop = finishRecording;
    recorder.start(1000);
    startedAt = performance.now();
    setState("recording");
    startTimer();
    startWave(stream);
    requestWakeLock();
  }

  function stopRecording() {
    if (recorder && recorder.state !== "inactive") recorder.stop();
  }

  async function finishRecording() {
    const durationMs = performance.now() - startedAt;
    const type = (recorder && recorder.mimeType) || "audio/webm";
    const blob = new Blob(chunks, { type });
    chunks = [];
    cleanupCapture();
    recorder = null;
    startedAt = 0;

    if (blob.size < 1200) {
      setState("idle");
      showError("That recording was too short. Tap the mic and try again.", false);
      return;
    }
    const extension = type.includes("mp4") ? "m4a" : type.includes("ogg") ? "ogg" : "webm";
    await transcribe(blob, durationMs, `recording.${extension}`);
  }

  function startTranscribeTimer() {
    transcribeStart = performance.now();
    const tick = () => {
      if (state !== "transcribing") return;
      els.composerSub.textContent = `${fmtDuration(performance.now() - transcribeStart)} elapsed`;
    };
    tick();
    transcribeTimer = window.setInterval(tick, 250);
  }

  function stopTranscribeTimer() {
    if (transcribeTimer) window.clearInterval(transcribeTimer);
    transcribeTimer = 0;
  }

  async function transcribe(blob, durationMs, name) {
    hideError();
    lastAttempt = { blob, durationMs, name };
    transcribeAbort = new AbortController();
    setState("transcribing");
    startTranscribeTimer();

    const form = new FormData();
    form.append("file", blob, name);
    form.append("vad", "true");

    try {
      const response = await fetch("/api/transcribe", {
        method: "POST",
        body: form,
        signal: transcribeAbort.signal,
      });
      let data = null;
      try {
        data = await response.json();
      } catch (error) {
        data = null;
      }
      if (!response.ok) {
        const error = new Error("request failed");
        error.status = response.status;
        throw error;
      }
      const text = data && typeof data.text === "string" ? data.text.trim() : "";
      if (!text) {
        throw new Error("empty");
      }

      const entry = {
        id: newId(),
        text,
        createdAt: new Date().toISOString(),
        durationMs: Math.max(0, Math.round(durationMs || 0)),
        source: name.startsWith("recording.") ? "microphone" : "upload",
      };
      await saveEntry(entry);
      lastAttempt = null;
      stopTranscribeTimer();
      setState("idle");
      hideError();
      setStatus(true);
      els.live.textContent = "Transcript saved.";
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (error) {
      stopTranscribeTimer();
      setState("idle");
      if (error && error.name === "AbortError") {
        showError("Transcription cancelled.", false);
        return;
      }
      if (error && error.status === 413) {
        showError("That recording is too large. Try a shorter clip.", false);
      } else if (error && error.status === 415) {
        showError("That audio format is not supported.", false);
      } else if (error && (error.status === 401 || error.status === 403)) {
        showError("The local transcription service rejected the request.", false);
      } else if (error && error.status >= 500) {
        setStatus(false);
        showError("The local transcription service is unavailable. Try again.", true);
      } else if (error && error.message === "empty") {
        showError("No speech was detected. Try again closer to the microphone.", true);
      } else {
        setStatus(false);
        showError("Transcription failed. Check your connection and try again.", true);
      }
    } finally {
      transcribeAbort = null;
    }
  }

  function cancelTranscription() {
    if (transcribeAbort) transcribeAbort.abort();
  }

  async function getAudioDuration(file) {
    return new Promise((resolve) => {
      const url = URL.createObjectURL(file);
      const audio = new Audio();
      let settled = false;
      const finish = (value) => {
        if (settled) return;
        settled = true;
        URL.revokeObjectURL(url);
        resolve(value);
      };
      audio.preload = "metadata";
      audio.onloadedmetadata = () => finish(Number.isFinite(audio.duration) ? audio.duration * 1000 : 0);
      audio.onerror = () => finish(0);
      window.setTimeout(() => finish(0), 4000);
      audio.src = url;
    });
  }

  async function handleFile(file) {
    if (!file) return;
    hideError();
    if (file.size > MAX_UPLOAD) {
      showError("That file is larger than 200 MB.", false);
      return;
    }
    if (file.size < 100) {
      showError("That file is empty.", false);
      return;
    }
    const durationMs = await getAudioDuration(file);
    await transcribe(file, durationMs, file.name || "audio");
  }

  function clearHistory() {
    if (!entries.length) return;
    if (!els.clear.classList.contains("is-armed")) {
      els.clear.classList.add("is-armed");
      els.clear.textContent = "Confirm clear";
      window.clearTimeout(clearTimer);
      clearTimer = window.setTimeout(() => {
        els.clear.classList.remove("is-armed");
        els.clear.textContent = "Clear all";
      }, 4000);
      return;
    }
    window.clearTimeout(clearTimer);
    els.clear.classList.remove("is-armed");
    els.clear.textContent = "Clear all";
    entries = [];
    renderAll();
    clearEntries().catch(() => {
      els.privacyText.textContent = "History can’t be saved in this browser.";
    });
    els.live.textContent = "History cleared.";
  }

  function bind() {
    els.themeToggle.addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try {
        localStorage.setItem("asr-theme", next);
      } catch (error) {
        /* Preference is optional. */
      }
      syncTheme();
    });

    els.mic.addEventListener("click", () => {
      if (state === "recording") stopRecording();
      else if (state === "idle") startRecording();
    });

    els.cancel.addEventListener("click", cancelTranscription);
    els.upload.addEventListener("click", () => els.file.click());
    els.file.addEventListener("change", () => {
      const file = els.file.files && els.file.files[0];
      els.file.value = "";
      handleFile(file);
    });
    els.clear.addEventListener("click", clearHistory);
    els.errorAction.addEventListener("click", () => {
      if (els.errorAction.textContent === "Retry" && lastAttempt) {
        const attempt = lastAttempt;
        hideError();
        transcribe(attempt.blob, attempt.durationMs, attempt.name);
      } else {
        hideError();
      }
    });

    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      if (state === "recording") stopRecording();
      else if (state === "transcribing") cancelTranscription();
    });

    window.addEventListener("beforeunload", (event) => {
      if (state === "recording" || state === "transcribing") {
        event.preventDefault();
        event.returnValue = "";
      }
    });

    window.matchMedia("(prefers-color-scheme: dark)").addEventListener?.("change", (event) => {
      try {
        if (localStorage.getItem("asr-theme")) return;
      } catch (error) {
        return;
      }
      document.documentElement.dataset.theme = event.matches ? "dark" : "light";
      syncTheme();
    });
  }

  function syncTheme() {
    const dark = document.documentElement.dataset.theme === "dark";
    setUse(els.themeIcon, dark ? "#i-sun" : "#i-moon");
    els.themeToggle.setAttribute("aria-label", dark ? "Switch to light theme" : "Switch to dark theme");
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", dark ? "#0a0a09" : "#f5f5f2");
  }

  async function init() {
    bind();
    syncTheme();
    setState("idle");
    await loadHistory();
    checkHealth();
  }

  init();
})();
