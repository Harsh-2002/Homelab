(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const number = new Intl.NumberFormat();
  let loading = false;
  let refreshTimer = 0;

  const rejectionLabels = {
    invalid: "Invalid upload",
    too_large: "Too large",
    busy: "Upload busy",
    queue_full: "Queue full",
    ip_limit: "Per-IP limit",
    global_limit: "Global limit",
    duration: "Over 10 minutes",
    probe_failed: "Unreadable audio",
  };

  const limitLabels = {
    max_upload_mb: ["Max upload", (value) => `${value} MB`],
    max_audio_seconds: ["Max duration", (value) => `${Math.round(value / 60)} minutes`],
    ip_per_hour: ["Per IP", (value) => `${value} / hour`],
    global_per_hour: ["Global", (value) => `${value} / hour`],
    queue_slots: ["Queue", (value) => `${value} waiting`],
    worker_slots: ["Worker", (value) => `${value} worker`],
  };

  const modelLabels = {
    name: "Model",
    backend: "Backend",
    quantization: "Quantization",
    threads: "Threads",
    vad: "Silence removal",
    chunk_seconds: "Chunk",
    languages: "Languages",
  };

  function set(id, value) {
    const element = $(id);
    if (element) element.textContent = value;
  }

  function text(value, fallback) {
    if (value === null || value === undefined || Number.isNaN(value)) return fallback || "—";
    return String(value);
  }

  function integer(value) {
    return number.format(Math.max(0, Math.round(value || 0)));
  }

  function percent(value, digits) {
    return `${Number(value || 0).toFixed(digits === undefined ? 1 : digits)}%`;
  }

  function milliseconds(value) {
    const ms = Number(value || 0);
    if (ms <= 0) return "0 ms";
    if (ms < 1) return "<1 ms";
    if (ms < 1000) return `${Math.round(ms)} ms`;
    if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
    return `${(ms / 60000).toFixed(1)} min`;
  }

  function minutes(value) {
    const min = Number(value || 0);
    if (min <= 0) return "0 min";
    if (min < 1) return `${Math.round(min * 60)} s`;
    if (min < 60) return `${min.toFixed(1)} min`;
    return `${(min / 60).toFixed(1)} h`;
  }

  function uptime(seconds) {
    let value = Math.max(0, Math.round(seconds || 0));
    const days = Math.floor(value / 86400);
    value %= 86400;
    const hours = Math.floor(value / 3600);
    value %= 3600;
    const mins = Math.floor(value / 60);
    if (days > 0) return `${days}d ${hours}h`;
    if (hours > 0) return `${hours}h ${mins}m`;
    if (mins > 0) return `${mins}m ${value % 60}s`;
    return `${value}s`;
  }

  function timeOf(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "now";
    return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function setStatus(status) {
    const pill = $("status-pill");
    pill.className = "status-pill";
    if (status === "busy") pill.classList.add("is-busy");
    if (status === "degraded") pill.classList.add("is-degraded");
    set("status-text", status === "ok" ? "Operational" : status === "busy" ? "Busy" : "Degraded");
  }

  function setMeter(id, value, suffix) {
    set(id, `${value}${suffix || ""}`);
  }

  function fillDetails(container, entries) {
    const element = $(container);
    element.replaceChildren();
    for (const [label, value] of entries) {
      const row = document.createElement("div");
      const term = document.createElement("dt");
      const definition = document.createElement("dd");
      term.textContent = label;
      definition.textContent = value;
      row.append(term, definition);
      element.appendChild(row);
    }
  }

  function renderSeries(series) {
    const chart = $("series-chart");
    chart.replaceChildren();
    const values = Array.isArray(series) ? series : [];
    const max = Math.max(1, ...values.map((point) => Number(point.requests) || 0));
    let total = 0;
    values.forEach((point) => {
      const count = Number(point.requests) || 0;
      total += count;
      const bar = document.createElement("span");
      const height = count > 0 ? Math.max(5, (count / max) * 100) : 2;
      bar.style.height = `${height}%`;
      if (count > 0) bar.classList.add("has-traffic");
      bar.title = `${timeOf(point.minute * 1000)} · ${count} request${count === 1 ? "" : "s"}`;
      chart.appendChild(bar);
    });
    chart.classList.toggle("is-empty", total === 0);
    chart.setAttribute("aria-label", `Requests per minute over the last 30 minutes; ${total} total requests.`);
    set("series-total", `${integer(total)} in 30 min`);
  }

  function render(data) {
    setStatus(data.status);
    const engine = data.engine || {};
    const engineState = engine.ready ? `engine ready · ${milliseconds(engine.health_ms)}` : "engine unavailable";
    set("updated", `Updated ${timeOf(data.generated_at)} · ${engineState}${data.version ? ` · v${data.version}` : ""}`);

    const queue = data.queue || {};
    const waiting = Number(queue.waiting) || 0;
    set("kpi-queue", waiting === 0 ? "0" : integer(waiting));
    set("kpi-queue-note", queue.active ? "processing now" : waiting ? "waiting now" : "worker idle");

    const requests = data.requests || {};
    const finished = (Number(requests.completed) || 0) + (Number(requests.failed) || 0);
    set("kpi-success", finished ? percent(requests.success_rate_pct) : "—");
    set("kpi-success-note", finished ? `${integer(requests.completed)} of ${integer(finished)} finished` : "no finished jobs yet");

    const latency = data.latency || {};
    const endToEnd = latency.end_to_end_ms || {};
    const latencySamples = Number(latency.samples) || 0;
    set("kpi-p95", latencySamples ? milliseconds(endToEnd.p95) : "—");
    set("kpi-p95-note", latencySamples ? "queue + processing" : "no finished jobs yet");
    set("kpi-uptime", uptime(data.uptime_seconds));
    set("kpi-uptime-note", data.since || "service start");

    const resources = data.resources || {};
    const container = resources.container || {};
    const engineResource = resources.engine || {};
    const uiResource = resources.ui || {};
    const cpu = Number(container.cpu_percent) || 0;
    const memory = Number(container.memory_mb) || 0;
    const memoryLimit = Number(container.memory_limit_mb) || 0;
    set("cpu-value", percent(cpu));
    $("cpu-bar").style.width = `${Math.min(100, cpu)}%`;
    set("memory-value", memoryLimit ? `${Math.round(memory)} / ${Math.round(memoryLimit)} MB` : `${Math.round(memory)} MB`);
    $("memory-bar").style.width = `${memoryLimit ? Math.min(100, (memory / memoryLimit) * 100) : 0}%`;
    set("engine-cpu", percent(engineResource.cpu_percent));
    set("engine-rss", `${Math.round(Number(engineResource.rss_mb) || 0)} MB`);
    set("engine-threads", text(engineResource.threads, "0"));
    set("ui-cpu", percent(uiResource.cpu_percent));
    set("ui-rss", `${Math.round(Number(uiResource.rss_mb) || 0)} MB`);
    set("ui-threads", text(uiResource.threads, "0"));
    set("resources-updated", resources.updated_at ? `sampled ${timeOf(resources.updated_at)}` : "sampling…");

    set("requests-total", integer(requests.total));
    set("requests-accepted", integer(requests.accepted));
    set("requests-completed", integer(requests.completed));
    set("requests-failed", integer(requests.failed));
    set("requests-minute", `${(Number(requests.per_minute) || 0).toFixed(2)} req/min`);

    const rejections = requests.rejected || {};
    fillDetails(
      "rejections",
      Object.keys(rejectionLabels).map((key) => [rejectionLabels[key], integer(rejections[key])])
    );

    const queueLatency = latency.queue_ms || {};
    const processing = latency.processing_ms || {};
    set("queue-p50", latencySamples ? milliseconds(queueLatency.p50) : "—");
    set("queue-p95", latencySamples ? milliseconds(queueLatency.p95) : "—");
    set("proc-p50", latencySamples ? milliseconds(processing.p50) : "—");
    set("proc-p95", latencySamples ? milliseconds(processing.p95) : "—");
    set("e2e-p50", latencySamples ? milliseconds(endToEnd.p50) : "—");
    set("e2e-p95", latencySamples ? milliseconds(endToEnd.p95) : "—");
    set("rtf", latency.rtf ? `${Number(latency.rtf).toFixed(1)}× real time` : "no samples yet");

    const audio = data.audio || {};
    set("audio-minutes", minutes(audio.minutes));
    set("audio-clips", integer(audio.clips));
    set("audio-avg", Number(audio.clips) ? milliseconds((Number(audio.avg_seconds) || 0) * 1000) : "—");
    set("audio-longest", Number(audio.clips) ? milliseconds((Number(audio.longest_seconds) || 0) * 1000) : "—");

    renderSeries(data.series);

    const limits = data.limits || {};
    fillDetails(
      "limits",
      Object.keys(limitLabels).map((key) => [limitLabels[key][0], limitLabels[key][1](limits[key])])
    );

    const model = data.model || {};
    const modelValues = {
      name: text(model.name),
      backend: text(model.backend),
      quantization: text(model.quantization),
      threads: text(model.threads),
      vad: model.vad ? "On" : "Off",
      chunk_seconds: model.chunk_seconds ? `${model.chunk_seconds} s` : "—",
      languages: text(model.languages),
    };
    fillDetails(
      "model",
      Object.keys(modelLabels).map((key) => [modelLabels[key], modelValues[key]])
    );
  }

  async function load() {
    if (loading) return;
    loading = true;
    $("refresh").disabled = true;
    try {
      const response = await fetch("/api/stats", { cache: "no-store" });
      if (!response.ok) throw new Error("stats unavailable");
      render(await response.json());
    } catch (error) {
      setStatus("degraded");
      set("updated", "Could not load stats. Retrying…");
    } finally {
      loading = false;
      $("refresh").disabled = false;
    }
  }

  const REFRESH_MS = 5000;

  function startRefresh() {
    if (!refreshTimer) refreshTimer = window.setInterval(load, REFRESH_MS);
  }

  function stopRefresh() {
    window.clearInterval(refreshTimer);
    refreshTimer = 0;
  }

  $("refresh").addEventListener("click", load);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      stopRefresh();
    } else {
      load();
      startRefresh();
    }
  });
  window.addEventListener("online", load);
  window.addEventListener("pageshow", () => {
    load();
    startRefresh();
  });
  window.addEventListener("pagehide", stopRefresh);
  load();
  startRefresh();
})();
