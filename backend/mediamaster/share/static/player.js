(() => {
  "use strict";
  const tools = document.querySelector(".watch-tools");
  if (!tools) return;
  tools.hidden = false;
  const el = id => document.getElementById(id);
  const video = document.querySelector(".video-stage video");
  const quality = el("quality"), audio = el("language"), subs = el("captions");
  const sound = el("sound"), status = el("watch-status");
  const canvas = document.createElement("canvas");
  video.after(canvas);
  const expand = el("expand");
  expand.onclick = () => document.fullscreenElement ? document.exitFullscreen() : video.parentElement.requestFullscreen();
  expand.hidden = true;
  const network = navigator.connection;
  const names = typeof Intl.DisplayNames === "function" && new Intl.DisplayNames(["en"], {type:"language"});
  let item, preference = "auto", audioChoice = "", subChoice = "", manualSubs = false;
  let alt, context, gain, paint, subtitleRequest, timedText, poll;
  const message = text => {status.textContent = text;};

  function recommend(choices) {
    const narrow = network?.saveData || ["slow-2g","2g"].includes(network?.effectiveType);
    if (narrow) return choices.at(-1);
    let budget = network?.downlink ? network.downlink * 700000 : Infinity;
    if (network?.effectiveType === "3g") budget = Math.min(budget, 1200000);
    const width = (video.clientWidth || innerWidth) * Math.min(devicePixelRatio || 1, 2);
    const fit = choices.filter(q => q.bps <= budget);
    return fit.find(q => q.width <= width * 1.35) || fit.at(-1) || choices.at(-1);
  }
  async function play() {
    const current = item;
    try { await video.play(); }
    catch (err) {
      if (item !== current || err.name !== "NotAllowedError") return;
      video.muted = true;
      try { await video.play(); } catch { message("Press play to start."); }
    }
  }
  sound.onclick = () => { video.muted = false; if (!video.volume) video.volume = 1; play(); };
  function volume() {
    sound.hidden = !video.muted;
    if (alt) { alt.volume = video.volume; alt.muted = video.muted; }
  }
  video.addEventListener("volumechange", volume);

  function switchTo(id) {
    if (item.current === id) return;
    const first = !item.current;
    const position = first ? 0 : (item.seek ?? video.currentTime);
    const resume = first || !video.paused;
    const rate = video.playbackRate;
    item.current = id;
    item.seek = position;
    alt?.pause();
    // A paused switch still needs metadata to restore the playhead.
    video.preload = "auto";
    video.src = item.choices ? item.base + "quality/" + id : item.url;
    video.playbackRate = rate;
    if (resume) play();
  }
  video.addEventListener("loadedmetadata", () => {
    if (!item) return;
    if (item.seek) video.currentTime = Math.min(item.seek, video.duration);
    item.seek = null;
    if (timedText) timedText.track.mode = "showing";
  });
  video.addEventListener("error", () => {
    if (item?.current && item.current !== "full") {
      preference = "full";
      refreshQuality();
      play();
    }
  });
  function refreshQuality() {
    if (!item?.choices?.length) return;
    const choices = item.choices;
    const auto = recommend(choices);
    const selected = choices.find(q => q.id === preference) || auto;
    quality.replaceChildren(new Option("Auto · " + auto.label, "auto"));
    for (const q of choices) {
      const suffix = q.id === "full" ? "Full" : q.id === "saver" ? "Saver" : "Light";
      quality.add(new Option(q.label + " · " + suffix, q.id));
    }
    quality.value = preference === "auto" || selected.id !== preference ? "auto" : preference;
    switchTo(selected.id);
  }
  quality.onchange = () => {preference = quality.value; refreshQuality();};
  network?.addEventListener?.("change", () => { if (preference === "auto") refreshQuality(); });

  // Switch just the soundtrack. Keep the original video, seek position and native volume control.
  function mainAudio() {
    if (gain) gain.gain.value = 1;
    if (alt) {
      alt.onerror = null;
      alt.pause();
      alt.removeAttribute("src");
      alt.load();
      alt = null;
    }
  }
  function audioError() {
    mainAudio();
    audio.value = "main";
    message("Alternate audio unavailable. Playing main audio.");
  }
  function sync() {
    paint?.(video.currentTime);
    if (!alt || !alt.readyState) return;
    if (Math.abs(alt.currentTime - video.currentTime) > .22) alt.currentTime = video.currentTime;
    alt.playbackRate = video.playbackRate;
    if (!video.paused && !video.seeking && video.readyState >= 3 && alt.paused) {
      const playing = alt;
      alt.play().catch(err => {
        if (playing === alt && err.name !== "AbortError") audioError();
      });
    }
  }
  for (const event of ["timeupdate","playing","seeked","ratechange"]) video.addEventListener(event, sync);
  for (const event of ["pause","waiting","seeking","ended"]) video.addEventListener(event, () => alt?.pause());
  function chooseAudio() {
    mainAudio();
    if (audio.value !== "main" && audio.value) {
      try {
        if (!context) {
          context = new AudioContext();
          gain = context.createGain();
          context.createMediaElementSource(video).connect(gain).connect(context.destination);
        }
        context.resume();
        alt = new Audio(item.base + audio.value);
        alt.onloadedmetadata = sync;
        alt.oncanplay = sync;
        alt.onerror = audioError;
        gain.gain.value = 0;
        volume();
        sync();
      } catch { audioError(); }
    }
    if (!manualSubs) defaultSubs();
  }
  audio.onchange = () => {
    audioChoice = item.tracks.audio.find(t => t.id === audio.value)?.lang || "";
    chooseAudio();
  };

  function clearSubs() {
    subtitleRequest?.abort();
    paint = null;
    canvas.width = 0;
    expand.hidden = true;
    if (timedText) {
      timedText.track.mode = "disabled";
      timedText.remove();
      timedText = null;
    }
  }
  function subError() {
    clearSubs();
    subs.value = "";
    message("This subtitle track could not be loaded.");
  }
  async function showSubs() {
    clearSubs();
    if (!subs.value) return;
    const path = item.base + subs.value;
    if (path.endsWith(".sup")) {
      subtitleRequest = new AbortController();
      const {signal} = subtitleRequest;
      try {
        const response = await fetch(path, {signal});
        if (!response.ok) throw Error();
        const data = await response.arrayBuffer();
        if (!signal.aborted) {
          paint = window.parsePGS(data, canvas);
          expand.hidden = !document.fullscreenEnabled;
          sync();
        }
      } catch { if (!signal.aborted) subError(); }
    } else {
      const track = document.createElement("track");
      timedText = track;
      track.kind = "subtitles";
      track.label = subs.selectedOptions[0].text;
      track.src = path;
      track.onerror = () => { if (timedText === track) subError(); };
      video.append(track);
      track.track.mode = "showing";
    }
  }
  function defaultSubs() {
    const english = item.tracks.audio.find(t => t.id === audio.value)?.lang === "en";
    const lang = manualSubs ? subChoice : english ? "" : "en";
    const matches = item.tracks.subs.filter(t => t.lang === lang);
    subs.value = (matches.find(t => !t.note) || matches.find(t => t.note === "SDH") || matches[0])?.id || "";
    showSubs();
  }
  subs.onchange = () => {
    manualSubs = true;
    subChoice = item.tracks.subs.find(t => t.id === subs.value)?.lang || "";
    showSubs();
  };
  function populate(select, tracks, fallback) {
    select.replaceChildren();
    if (fallback) select.add(new Option(fallback, ""));
    const counts = new Map();
    for (const t of tracks) {
      let name = t.lang === "und" ? "Unknown" : (names ? names.of(t.lang) : t.lang);
      if (t.note) name += " · " + t.note;
      counts.set(name, (counts.get(name) || 0) + 1);
      const n = counts.get(name);
      select.add(new Option(name + (n > 1 ? " " + n : ""), t.id));
    }
    select.disabled = select.options.length < 2;
  }
  async function update(current) {
    try {
      const response = await fetch(current.base + "options", {cache:"no-store"});
      if (current !== item) return;
      if (response.status === 404) {
        stop();
        video.removeAttribute("src");
        video.load();
        message("This video is unavailable.");
        return;
      }
      if (!response.ok) throw Error();
      const data = await response.json();
      if (current !== item) return;
      item.choices = data.choices;
      refreshQuality();
      if (data.tracks && !item.tracks) {
        item.tracks = data.tracks;
        const t = item.tracks;
        populate(audio, t.audio, t.audio.length ? "" : "No audio");
        populate(subs, t.subs, "Off");
        audio.value = t.audio.find(a => a.lang === audioChoice)?.id || "main";
        chooseAudio();
        if (manualSubs) defaultSubs();
      }
      if (data.pending) {
        message(item.tracks ? "Preparing data saver…" : "Preparing playback options…");
        poll = setTimeout(() => update(current), 4000);
      } else message("");
    } catch {
      if (item === current) {
        if (!item.current) switchTo("full");
        message("Playback options unavailable.");
      }
    }
  }
  function stop() {
    clearTimeout(poll);
    item = null;
    video.pause();
    mainAudio();
    clearSubs();
  }
  function load(url, key) {
    stop();
    item = {url, base:"/watch/" + tools.dataset.token + "/" + key + "/"};
    populate(audio, [], "Main");
    populate(subs, [], "Off");
    message("");
    update(item);
  }
  window.watchPlayer = {load, stop};
  if (video.hasAttribute("src")) load(video.getAttribute("src"), "main");
})();
