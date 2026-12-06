(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const el = {
    connection: $("connection"),
    connectionText: $("connectionText"),
    art: $("art"),
    artPlaceholder: $("artPlaceholder"),
    artGlow: $("artGlow"),
    title: $("title"),
    artist: $("artist"),
    album: $("album"),
    seek: $("seek"),
    currentTime: $("currentTime"),
    totalTime: $("totalTime"),
    prev: $("prev"),
    play: $("play"),
    playIcon: $("playIcon"),
    pauseIcon: $("pauseIcon"),
    next: $("next"),
    mute: $("mute"),
    volumeIcon: $("volumeIcon"),
    mutedIcon: $("mutedIcon"),
    volume: $("volume"),
    volumeLabel: $("volumeLabel"),
    offline: $("offline"),
    offlineText: $("offlineText"),
    launch: $("launch"),
    qr: $("qr"),
    url: $("url"),
    copy: $("copy"),
    altUrls: $("altUrls"),
    toast: $("toast"),
  };

  const STATUS_PLAYING = "playing";

  let state = null;
  let receivedAt = 0;
  let draggingSeek = false;
  let draggingVolume = false;
  let volumeHoldUntil = 0;
  let volumeSendTimer = null;
  let pollTimer = null;
  let pollInFlight = false;
  let connected = null;
  let failures = 0;
  let launchPending = false;
  let launchTimer = null;
  let artUrl = null;
  let artFailedFor = null;
  let toastTimer = null;
  let wakeLock = null;

  function formatTime(value) {
    const total = Math.max(0, Math.floor(Number(value) || 0));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const seconds = total % 60;
    if (hours > 0) {
      return `${hours}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
    }
    return `${minutes}:${String(seconds).padStart(2, "0")}`;
  }

  function setRange(input, value) {
    const min = Number(input.min) || 0;
    const max = Number(input.max) || 100;
    const clamped = Math.max(min, Math.min(max, Number(value) || 0));
    input.value = String(clamped);
    input.style.setProperty("--value", `${((clamped - min) / (max - min)) * 100}%`);
  }

  function showToast(text) {
    el.toast.textContent = text;
    el.toast.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.toast.classList.remove("show"), 2800);
  }

  function setConnection(ok) {
    if (connected === ok) {
      return;
    }
    connected = ok;
    el.connection.classList.toggle("is-online", ok);
    el.connection.classList.toggle("is-offline", !ok);
    el.connectionText.textContent = ok ? "ПК на связи" : "Нет связи с ПК";
  }

  function vibrate() {
    try {
      if (navigator.vibrate) {
        navigator.vibrate(8);
      }
    } catch {
      /* ignore */
    }
  }

  async function fetchJson(url, options = {}, timeout = 6000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    try {
      const response = await fetch(url, {
        ...options,
        cache: "no-store",
        signal: controller.signal,
      });
      let data = null;
      try {
        data = await response.json();
      } catch {
        data = null;
      }
      if (!response.ok) {
        throw new Error((data && data.error) || `HTTP ${response.status}`);
      }
      return data;
    } finally {
      clearTimeout(timer);
    }
  }

  function updatePlayIcon(playing) {
    el.playIcon.toggleAttribute("hidden", playing);
    el.pauseIcon.toggleAttribute("hidden", !playing);
    el.play.setAttribute("aria-label", playing ? "Пауза" : "Играть");
  }

  function updateMuteIcon(muted) {
    el.volumeIcon.toggleAttribute("hidden", muted);
    el.mutedIcon.toggleAttribute("hidden", !muted);
    el.mute.setAttribute(
      "aria-label",
      muted ? "Включить звук Яндекс Музыки" : "Выключить звук Яндекс Музыки",
    );
  }

  function clearArt() {
    artUrl = null;
    el.art.onload = null;
    el.art.onerror = null;
    el.art.hidden = true;
    el.art.removeAttribute("src");
    el.artPlaceholder.hidden = false;
    el.artGlow.style.backgroundImage = "";
    el.artGlow.classList.remove("visible");
  }

  function artUrlFor(version) {
    return `/api/art?v=${encodeURIComponent(version)}`;
  }

  function applyArt(data) {
    if (!data.has_art || !data.art_version) {
      clearArt();
      return;
    }
    const url = artUrlFor(data.art_version);
    if (url === artFailedFor) {
      return;
    }
    if (url === artUrl) {
      return;
    }
    artUrl = url;
    el.art.onload = () => {
      if (artUrl !== url) {
        return;
      }
      el.art.hidden = false;
      el.artPlaceholder.hidden = true;
      el.artGlow.style.backgroundImage = `url("${url}")`;
      el.artGlow.classList.add("visible");
    };
    el.art.onerror = () => {
      artFailedFor = url;
      clearArt();
    };
    el.art.src = url;
  }

  function renderPosition() {
    if (!state || !state.has_session || draggingSeek) {
      return;
    }
    const duration = Number(state.duration) || 0;
    if (duration <= 0) {
      el.currentTime.textContent = "0:00";
      setRange(el.seek, 0);
      return;
    }
    let position = Number(state.position) || 0;
    if (state.status === STATUS_PLAYING) {
      position += (performance.now() - receivedAt) / 1000;
    }
    position = Math.max(0, Math.min(position, duration));
    el.currentTime.textContent = formatTime(position);
    setRange(el.seek, (position / duration) * 1000);
  }

  function applyState(data) {
    state = data;
    receivedAt = performance.now();

    const hasSession = Boolean(data.has_session);

    if (hasSession) {
      if (launchPending) {
        launchPending = false;
        clearTimeout(launchTimer);
        el.launch.disabled = false;
      }

      el.offline.hidden = true;
      el.title.textContent = data.title || "Без названия";
      el.artist.textContent = data.artist || "Неизвестный исполнитель";
      el.album.textContent = data.album || "";

      document.title = `${data.title || "Яндекс Музыка"} — Пульт`;

      el.play.disabled = false;
      el.prev.disabled = !data.can_prev;
      el.next.disabled = !data.can_next;
      updatePlayIcon(data.status === STATUS_PLAYING);

      const canSeek = Boolean(data.can_seek) && (Number(data.duration) || 0) > 0;
      el.seek.disabled = !canSeek;
      el.totalTime.textContent = formatTime(data.duration);
      if (!draggingSeek) {
        renderPosition();
      }

      applyArt(data);
    } else {
      if (launchPending) {
        el.offlineText.textContent = "Запускаю Яндекс Музыку…";
      } else {
        el.offlineText.textContent = data.app_installed
          ? "Яндекс Музыка не запущена на компьютере."
          : "Приложение Яндекс Музыки не найдено на этом компьютере.";
      }
      el.offline.hidden = false;
      el.launch.hidden = launchPending || !data.app_installed;
      el.launch.disabled = launchPending;

      el.title.textContent = "Ничего не играет";
      el.artist.textContent = launchPending
        ? "Открываю приложение на ПК…"
        : "Запусти Яндекс Музыку на компьютере";
      el.album.textContent = "";
      document.title = "Пульт Яндекс Музыки";

      el.play.disabled = true;
      el.prev.disabled = true;
      el.next.disabled = true;
      el.seek.disabled = true;
      updatePlayIcon(false);
      el.currentTime.textContent = "0:00";
      el.totalTime.textContent = "0:00";
      setRange(el.seek, 0);
      clearArt();
    }

    const volumeAvailable = typeof data.volume === "number";
    el.volume.disabled = !volumeAvailable;
    el.mute.disabled = !volumeAvailable;

    if (volumeAvailable && !draggingVolume && Date.now() > volumeHoldUntil) {
      el.volume.value = String(data.volume);
      el.volumeLabel.textContent = `${data.volume}%`;
      setRange(el.volume, data.volume);
    } else if (!volumeAvailable) {
      el.volumeLabel.textContent = "—";
    }
    updateMuteIcon(Boolean(data.muted));
  }

  async function poll() {
    if (pollInFlight) {
      return;
    }
    pollInFlight = true;
    try {
      const data = await fetchJson("/api/state", {}, 5000);
      failures = 0;
      setConnection(true);
      applyState(data);
    } catch (error) {
      failures += 1;
      if (failures === 1) {
        setConnection(false);
      }
      if (failures === 3) {
        showToast("Нет связи с компьютером");
        if (!state) {
          el.title.textContent = "Нет связи с компьютером";
          el.artist.textContent = "Проверь, что пульт запущен";
        }
      }
      console.warn("Не удалось обновить состояние:", error);
    } finally {
      pollInFlight = false;
      clearTimeout(pollTimer);
      pollTimer = setTimeout(poll, document.hidden ? 3000 : 1000);
    }
  }

  function pollSoon(delay = 250) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(poll, delay);
  }

  function errorText(code) {
    if (!code) {
      return "Не получилось. Попробуй ещё раз.";
    }
    if (code === "no_session") {
      return "Яндекс Музыка не запущена на компьютере";
    }
    if (code === "timeout") {
      return "Компьютер не ответил. Попробуй ещё раз";
    }
    if (code === "app_not_found") {
      return "Не удалось найти приложение Яндекс Музыки";
    }
    if (code.startsWith("launch_failed")) {
      return "Не удалось запустить приложение";
    }
    if (code === "bad_value" || code === "bad_json" || code === "bad_action") {
      return "Некорректная команда";
    }
    console.warn("Ошибка команды:", code);
    return "Не удалось выполнить действие";
  }

  async function sendCommand(action, extra = {}) {
    vibrate();
    try {
      const data = await fetchJson(
        "/api/command",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action, ...extra }),
        },
        7000,
      );
      if (!data || data.ok === false) {
        showToast(errorText(data && data.error));
        return null;
      }
      if (data.state) {
        applyState(data.state);
      } else {
        pollSoon(300);
      }
      return data;
    } catch (error) {
      console.warn("Ошибка команды:", error);
      showToast("Нет связи с компьютером");
      setConnection(false);
      return null;
    }
  }

  function togglePlayback() {
    if (!state || !state.has_session) {
      return;
    }
    const nextStatus = state.status === STATUS_PLAYING ? "paused" : "playing";
    state.status = nextStatus;
    receivedAt = performance.now();
    updatePlayIcon(nextStatus === STATUS_PLAYING);
    sendCommand(nextStatus === STATUS_PLAYING ? "play" : "pause").then((data) => {
      if (!data) {
        pollSoon(0);
      }
    });
  }

  el.play.addEventListener("click", togglePlayback);

  el.prev.addEventListener("click", () => {
    if (state && state.has_session) {
      sendCommand("prev");
    }
  });

  el.next.addEventListener("click", () => {
    if (state && state.has_session) {
      sendCommand("next");
    }
  });

  el.launch.addEventListener("click", async () => {
    launchPending = true;
    el.launch.disabled = true;
    el.offlineText.textContent = "Запускаю Яндекс Музыку…";
    const data = await sendCommand("launch");
    if (!data) {
      launchPending = false;
      el.launch.disabled = false;
      el.offlineText.textContent = "Не удалось запустить приложение.";
      return;
    }
    el.launch.hidden = true;
    showToast("Запускаю Яндекс Музыку…");
    clearTimeout(launchTimer);
    launchTimer = setTimeout(() => {
      if (launchPending) {
        launchPending = false;
        el.launch.hidden = false;
        el.launch.disabled = false;
        el.offlineText.textContent = "Приложение не запустилось. Открой его вручную на ПК.";
        pollSoon(0);
      }
    }, 15000);
    pollSoon(700);
  });

  el.seek.addEventListener("input", () => {
    if (!state || !state.has_session || !state.duration) {
      return;
    }
    draggingSeek = true;
    const ratio = Number(el.seek.value) / 1000;
    const position = ratio * state.duration;
    el.currentTime.textContent = formatTime(position);
    setRange(el.seek, Number(el.seek.value));
  });

  el.seek.addEventListener("change", async () => {
    if (!state || !state.has_session || !state.duration) {
      draggingSeek = false;
      return;
    }
    const ratio = Number(el.seek.value) / 1000;
    const position = Math.max(0, Math.min(state.duration, ratio * state.duration));
    state.position = position;
    receivedAt = performance.now();
    draggingSeek = false;
    el.currentTime.textContent = formatTime(position);
    await sendCommand("seek", { value: position });
    pollSoon(300);
  });

  function sendVolume(value) {
    fetchJson(
      "/api/command",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "volume", value }),
      },
      4000,
    )
      .then((data) => {
        if (data && data.state) {
          applyState(data.state);
        }
      })
      .catch(() => {
        /* состояние подтянется следующим опросом */
      });
  }

  el.volume.addEventListener("input", () => {
    draggingVolume = true;
    const value = Number(el.volume.value);
    el.volumeLabel.textContent = `${value}%`;
    setRange(el.volume, value);
    clearTimeout(volumeSendTimer);
    volumeSendTimer = setTimeout(() => sendVolume(value), 110);
  });

  el.volume.addEventListener("change", () => {
    const value = Number(el.volume.value);
    clearTimeout(volumeSendTimer);
    sendVolume(value);
    volumeHoldUntil = Date.now() + 900;
    setTimeout(() => {
      draggingVolume = false;
    }, 900);
  });

  el.mute.addEventListener("click", () => {
    sendCommand("mute");
  });

  el.copy.addEventListener("click", async () => {
    const text = el.url.textContent || "";
    let copied = false;
    try {
      await navigator.clipboard.writeText(text);
      copied = true;
    } catch {
      const area = document.createElement("textarea");
      area.value = text;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      try {
        copied = document.execCommand("copy");
      } catch {
        copied = false;
      }
      area.remove();
    }
    showToast(copied ? "Адрес скопирован" : text);
  });

  function setConnectUrl(url) {
    el.url.textContent = url;
    try {
      const host = new URL(url).hostname;
      el.qr.hidden = false;
      el.qr.src = `/qr.svg?ip=${encodeURIComponent(host)}`;
    } catch {
      el.qr.hidden = true;
    }
  }

  function renderAltUrls(urls) {
    el.altUrls.innerHTML = "";
    if (urls.length < 2) {
      return;
    }
    urls.forEach((url, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "alt-url" + (index === 0 ? " active" : "");
      button.textContent = url;
      button.addEventListener("click", () => {
        el.altUrls.querySelectorAll(".alt-url").forEach((node) => node.classList.remove("active"));
        button.classList.add("active");
        setConnectUrl(url);
      });
      el.altUrls.appendChild(button);
    });
  }

  async function loadInfo() {
    try {
      const info = await fetchJson("/api/info", {}, 4000);
      const urls = info.lan_urls || [];
      if (urls.length) {
        setConnectUrl(urls[0]);
        renderAltUrls(urls);
      } else {
        el.qr.hidden = true;
        el.url.textContent = "Локальная сеть не найдена";
      }
    } catch (error) {
      console.warn("Не удалось получить адрес сервера:", error);
    }
  }

  setInterval(renderPosition, 500);

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      pollSoon(0);
      requestWakeLock();
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.repeat) {
      return;
    }
    const tag = event.target && event.target.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
      return;
    }
    if (event.code === "Space" && state && state.has_session) {
      event.preventDefault();
      togglePlayback();
    }
  });

  async function requestWakeLock() {
    try {
      if ("wakeLock" in navigator && document.visibilityState === "visible" && !wakeLock) {
        wakeLock = await navigator.wakeLock.request("screen");
        wakeLock.addEventListener("release", () => {
          wakeLock = null;
        });
      }
    } catch {
      /* необязательная функция */
    }
  }

  el.artPlaceholder.hidden = false;
  loadInfo();
  poll();
  requestWakeLock();
})();
