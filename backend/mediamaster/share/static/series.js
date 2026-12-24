(() => {
  "use strict";
  const el = id => document.getElementById(id);
  const video = el("video"), season = el("season"), auto = el("auto");
  const base = document.body.dataset.base;
  let { episodes, status } = JSON.parse(el("playlist").textContent);
  let current = -1, waiting = false;
  const groups = [...new Set(episodes.map(e => e.section))];
  if (groups.length > 1) {
    season.hidden = false;
    season.add(new Option("All seasons", ""));
    groups.forEach((name, i) => season.add(new Option(name || "Other videos", String(i))));
  }
  const clock = seconds => {
    const n = Math.round(seconds);
    return Math.floor(n / 60) + ":" + String(n % 60).padStart(2, "0");
  };
  const label = i => "Episode " + (i + 1) + " of " + episodes.length;
  const next = () => episodes.findIndex((e, i) => i > current && e.status !== "error");
  const pending = () => status === "queued" || status === "processing";
  function renderList() {
    const list = el("episodes"), rows = document.createDocumentFragment();
    episodes.forEach((episode, i) => {
      if (season.value && groups[Number(season.value)] !== episode.section) return;
      const li = document.createElement("li"), button = document.createElement("button");
      const name = document.createElement("strong"), details = document.createElement("small");
      const preview = document.createElement("span"), info = document.createElement("span");
      button.type = "button";
      button.disabled = episode.status !== "ready";
      button.setAttribute("aria-current", i === current ? "true" : "false");
      preview.className = "preview";
      if (episode.thumb) {
        const img = document.createElement("img");
        img.src = base + "/" + i + ".jpg";
        img.alt = "";
        img.loading = "lazy";
        preview.append(img);
      } else preview.textContent = String(i + 1).padStart(2, "0");
      name.textContent = episode.title;
      const detail = episode.status === "error" ? "Unavailable" : button.disabled ? "Preparing…" :
        (episode.duration ? clock(episode.duration) : "Play");
      details.textContent = [i === current ? "Selected" : episode.section, detail].filter(Boolean).join(" · ");
      info.append(name, details);
      button.append(preview, info);
      button.addEventListener("click", () => select(i, true));
      li.append(button);
      rows.append(li);
    });
    const top = list.scrollTop;
    list.replaceChildren(rows);
    list.scrollTop = top;
    el("next").disabled = current < 0 || next() < 0;
  }
  function select(i, play) {
    const item = episodes[i];
    if (!item || item.status !== "ready") return;
    current = i;
    waiting = false;
    if (season.value) season.value = String(groups.indexOf(item.section));
    el("position").textContent = label(i);
    el("now").textContent = item.title;
    el("notice").textContent = "";
    video.classList.toggle("show-poster", !!item.thumb);
    video.poster = item.thumb ? base + "/" + i + ".jpg" : "";
    video.src = base + "/" + i + ".mp4";
    if (play) video.play().catch(() => {
      if (current === i && video.paused && !video.error) el("notice").textContent = "Press play to continue.";
    });
    renderList();
    const active = el("episodes").querySelector('[aria-current="true"]');
    if (active) {
      const list = el("episodes");
      const y = active.offsetTop;
      if (y < list.scrollTop || y + active.offsetHeight > list.scrollTop + list.clientHeight)
        list.scrollTop = Math.max(0, y - 6);
    }
  }
  function advance() {
    const i = next();
    if (i < 0) {
      waiting = false;
      el("notice").textContent = "End of series";
    } else if (episodes[i].status === "ready") select(i, true);
    else {
      waiting = pending();
      el("notice").textContent = waiting ? "The next episode will start when it’s ready." : "Next episode unavailable.";
    }
  }
  function update() {
    if (waiting) {
      renderList();
      advance();
    } else if (current < 0 && next() >= 0 && episodes[next()].status === "ready") select(next(), false);
    else {
      renderList();
      if (current < 0 && !pending()) el("now").textContent = "No playable episodes are available.";
    }
    if (pending()) setTimeout(refresh, 4000);
  }
  async function refresh() {
    try {
      const response = await fetch(base + "/items", {cache: "no-store"});
      if (response.status === 404) {
        video.pause();
        video.removeAttribute("src");
        video.load();
        el("episodes").replaceChildren();
        el("now").textContent = "This link has expired or was removed.";
        el("next").disabled = true;
        el("notice").textContent = "";
        return;
      }
      if (!response.ok) throw Error();
      const fresh = await response.json();
      if (fresh.status === status && fresh.episodes.length === episodes.length &&
          fresh.episodes.every((e, i) => e.status === episodes[i].status)) {
        setTimeout(refresh, 4000);
        return;
      }
      ({ episodes, status } = fresh);
      update();
    } catch {
      el("notice").textContent = "Reconnecting…";
      setTimeout(refresh, 8000);
    }
  }
  season.addEventListener("change", () => { renderList(); el("episodes").scrollTop = 0; });
  video.addEventListener("ended", () => { if (auto.checked) advance(); });
  video.addEventListener("playing", () => video.classList.remove("show-poster"));
  video.addEventListener("play", () => { waiting = false; el("notice").textContent = ""; });
  video.addEventListener("error", () => {
    if (video.hasAttribute("src")) el("notice").textContent = "This video is unavailable. Try another episode.";
  });
  auto.addEventListener("change", () => {
    if (waiting && !auto.checked) { waiting = false; el("notice").textContent = ""; }
  });
  el("next").addEventListener("click", advance);
  update();
})();
