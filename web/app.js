"use strict";
const $ = (id) => document.getElementById(id);
const symbols = {
  brand: '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M9 8.5 15 12l-6 3.5z"/>',
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m15.5 15.5 4.5 4.5"/>',
  library: '<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M6 4h12M10 10l5 3.5-5 3.5z"/>',
  activity: '<path d="M3 12h4l3-6 4 12 3-6h4"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  lock: '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3m-4 4v3"/>',
  check: '<circle cx="12" cy="12" r="8"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
  clock: '<circle cx="12" cy="12" r="8"/><path d="M12 7v5l3 2"/>',
  alert: '<circle cx="12" cy="12" r="8"/><path d="M12 8v5m0 3h.01"/>',
  play: '<path d="m8 5 12 7-12 7z" fill="currentColor" stroke="none"/>',
};
function icon(node, name) {
  node.dataset.icon = name;
  node.setAttribute("aria-hidden", "true");
  node.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' + symbols[name] + '</svg>';
  return node;
}
document.querySelectorAll("[data-icon]").forEach((node) => icon(node, node.dataset.icon));

const video = $("video");
const player = $("playerDialog");
let library = null;
let librarySignature = "";
let active = null;
let playOffset = 0;
let clipBusy = false;
let toastTimer;
let refreshBusy = false;
let previewWaiting = false;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
function feedback(id, text, error = false) {
  $(id).textContent = text || "";
  $(id).classList.toggle("error", Boolean(error));
}
function toast(message) {
  $("toast").textContent = message;
  $("toast").classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").classList.add("hidden"), 4500);
}
async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: {
      "Content-Type": "application/json",
      "X-VideoFinder-Token": library?.token || "",
    }, body: JSON.stringify(body),
  };
  const response = await fetch("/api/" + path, options);
  const data = await response.json();
  if (!response.ok) {
    throw Error(typeof data.detail === "string" ? data.detail : "操作未完成，请检查输入。");
  }
  return data;
}
function timeLabel(seconds) {
  const value = Math.max(0, Math.floor(Number(seconds) || 0));
  const mm = String(Math.floor(value / 60) % 60).padStart(2, "0");
  const ss = String(value % 60).padStart(2, "0");
  return value >= 3600 ? Math.floor(value / 3600) + ":" + mm + ":" + ss : mm + ":" + ss;
}
function mediaUrl(id, type, at) {
  return "/api/videos/" + encodeURIComponent(id) + "/" + type
    + (at === undefined ? "" : "?at=" + encodeURIComponent(at.toFixed(3)));
}
function card(item, hit = false) {
  const at = hit ? Number(item.timestamp) : Number(item.thumbnail_at ?? 0);
  const id = hit ? item.video_id : item.id;
  const button = el("button", "card");
  button.type = "button";
  const poster = el("div", "poster");
  const fallback = el("span", "fallback", "缩略图暂不可用");
  poster.append(fallback);
  if (item.available !== false && item.connected !== false && item.present !== 0 && !item.stale) {
    const image = el("img");
    image.alt = "";
    image.loading = "lazy";
    image.addEventListener("load", () => fallback.remove(), { once: true });
    image.addEventListener("error", () => image.remove(), { once: true });
    image.src = mediaUrl(id, "thumbnail", at);
    poster.append(image);
  }
  poster.append(icon(el("span", "play-mark"), "play"));
  poster.append(el("span", "timestamp", timeLabel(hit ? at : item.duration)));
  const info = el("div", "card-info");
  const title = el("strong", "", item.name);
  title.title = item.name;
  info.append(title);
  const notes = hit
    ? (item.subtitle ? [timeLabel(at) + "–" + timeLabel(item.end), item.subtitle]
       : ["匹配 " + timeLabel(at), "相似度 " + Number(item.cosine_similarity).toFixed(4)])
    : [(item.name.split(".").pop() || "").toUpperCase(),
       item.status === "complete" ? "已索引" : statusName(item.status)];
  if (item.stale) notes.push("旧索引");
  if (item.connected === false) notes.push("存储卷已断开");
  else if (item.available === false || item.present === 0) notes.push("原视频不可用");
  info.append(el("span", "", notes.join(" · ")));
  button.append(poster, info);
  button.addEventListener("click", () => {
    if (item.available === false || item.connected === false || item.present === 0) {
      toast("原视频不可用，请重新连接原存储卷。");
      return;
    }
    const details = library?.videos.find((entry) => entry.id === id);
    openPlayer(id, item.name, hit ? at : 0, Number(details?.duration || item.duration || 0));
  });
  return button;
}
function statusName(status) {
  return { complete:"已完成", running:"分析中", pending:"待分析", failed:"失败",
    offline:"设备不可用", paused:"已暂停", superseded:"已替换" }[status] || "待分析";
}
function renderTasks(data) {
  const progress = data.work.event;
  $("taskList").replaceChildren(...data.videos.map((item) => {
    const activeTask = data.work.running && progress?.event === "progress" && progress.video_id === item.id;
    const completed = activeTask ? progress.completed : item.completed || 0;
    const total = activeTask ? progress.total : item.total || 0;
    const row = el("div", "task");
    const name = el("div", "task-name");
    name.append(el("span", "", item.name), el("span", "",
      (activeTask ? "分析中" : statusName(item.status)) + " · " + completed + "/" + total + " 帧"));
    const bar = el("progress");
    bar.value = completed;
    bar.max = total || 1;
    bar.setAttribute("aria-label", item.name + "分析进度");
    row.append(name, bar);
    if (item.connected === false)
      row.append(el("div", "task-error", "原存储卷未连接，历史索引仍保留。"));
    else if (item.scan_error || item.error) row.append(el("div", "task-error", item.scan_error || item.error));
    return row;
  }));
  if (!data.videos.length) $("taskList").append(el("p", "empty", "添加视频目录后可开始分析。"));
  const busy = data.work.running;
  const eligible = data.videos.filter(v => v.present && v.connected !== false && !v.scan_error);
  const remaining = eligible.filter(v => ["pending", "running", "paused"].includes(v.status))
    .reduce((sum, v) => sum + Math.max(0, v.total - v.completed), 0);
  const done = eligible.reduce((sum, v) => sum + (v.completed || 0), 0);
  const progressBar = $("analysisProgress");
  progressBar.max = done + remaining || 1;
  progressBar.value = done;
  const analyzing = busy && data.work.kind === "analysis";
  const written = data.work.written || 0;
  const seconds = written >= 3 && data.work.elapsed ? remaining * data.work.elapsed / written : null;
  const duration = seconds < 60 ? Math.ceil(seconds) + " 秒" : Math.ceil(seconds / 60) + " 分钟";
  $("analysisEstimate").textContent = analyzing && remaining
    ? (seconds === null ? "正在估算剩余时间…" : "预计剩余约 " + duration)
    : (!busy && (progress?.paused || eligible.some(v => v.status === "paused")) ? "已暂停" : "");
  $("analysisProgressText").textContent = done + " 帧已处理 · " + remaining + " 帧待处理"
    + (data.totals.failed ? " · " + data.totals.failed + " 个失败或不可用视频" : "");
  const actionable = eligible.some(v => ["pending", "running", "paused", "offline", "failed"].includes(v.status));
  $("begin").disabled = $("resume").disabled = busy || !actionable || !data.key_configured;
  $("pause").disabled = !busy || data.work.kind !== "analysis";
  $("managerResume").disabled = $("resume").disabled;
  $("managerPause").disabled = $("pause").disabled;
  $("addFolder").disabled = busy;
  $("pickStorageFolder").disabled = busy || !folderSelection?.relative_path;
  $("volumeList").querySelectorAll("button").forEach((button) => {
    button.disabled = busy || button.dataset.offline === "true";
  });
  if (data.work.error) feedback("taskFeedback", data.work.error, true);
  else if (busy && data.work.kind === "scan") feedback("taskFeedback", "正在读取所选目录…");
  else if (busy) feedback("taskFeedback",
    progress?.event === "progress" ? "当前视频 " + progress.completed + " / " + progress.total + " 帧" : "正在分析…");
  else if (progress?.event === "scan") feedback("taskFeedback",
    "扫描完成 · 新增 " + progress.new + " · 更新 " + progress.modified + " · 入队 "
      + progress.queued + " · 错误 " + (progress.errors || 0), Boolean(progress.errors));
  else if (progress?.event === "analysis_stopped") feedback("taskFeedback",
    "本轮已结束 · 图片请求 " + progress.image_requests + " · 错误 " + progress.errors);
  else feedback("taskFeedback", !data.key_configured ? data.key_message : "");
}
function renderLibrary(data) {
  library = data;
  const picker = $("activeLibrary");
  const libraryNames = JSON.stringify(data.libraries);
  if (picker.dataset.names !== libraryNames) {
    picker.replaceChildren(...data.libraries.map(entry => {
      const option = el("option", "", entry.name);
      option.value = entry.id;
      return option;
    }));
    picker.dataset.names = libraryNames;
  }
  picker.value = data.library_id;
  const badge = $("connection");
  const keyLabels = { verified: "百炼已连接", configured: "百炼 Key 已配置 · 待验证",
    invalid: "百炼 Key 配置有误", missing: "未配置百炼 Key" };
  badge.replaceChildren(el("i"), document.createTextNode(keyLabels[data.key_status] || "本地服务已连接"));
  badge.classList.toggle("limited", !data.key_configured);
  feedback("keyFeedback", searchMode === "image" && !data.key_configured ? data.key_message : "",
    searchMode === "image" && !data.key_configured);
  for (const [id,key] of [["total","videos"],["complete","complete"],["pending","pending"],["failed","failed"]])
    $(id).textContent = data.totals[key];
  $("libraryMeta").textContent = data.sources.length + " 个目录 · " + data.frames + " 个已索引画面";
  const signature = JSON.stringify([data.sources, data.videos.map(
    (v) => [v.id, v.status, v.active_task, v.present, v.connected, v.name, v.thumbnail_at])]);
  if (signature !== librarySignature) {
    librarySignature = signature;
    $("sources").replaceChildren(...data.sources.map((source) => {
      const row = el("div", "source-row");
      const currentPath = source.current_directory || source.directory;
      row.title = currentPath + (source.connected ? "（已连接）" : "（未连接）");
      const name = currentPath.replaceAll(String.fromCharCode(92), "/").split("/").filter(Boolean).pop();
      row.append(icon(el("span"), "folder"), el("span", "", name === "Desktop" ? "桌面" : name),
        el("small", "", source.connected ? source.videos : "离线"));
      return row;
    }));
    $("libraryCards").replaceChildren(...data.videos.map((item) => card(item)));
    if (!data.videos.length) $("libraryCards").append(el("p", "empty", "选择一个视频目录开始。"));
  }
  if (!data.export.running && !clipBusy) $("exportButton").disabled = false;
  if (data.export.running) feedback("exportFeedback", "正在导出片段…");
  else if (data.export.error) feedback("exportFeedback", data.export.error, true);
  else if (data.export.saved) feedback("exportFeedback", "已保存到 " + data.export.saved);
  renderTasks(data);
}
let currentLibrary = Number(localStorage.getItem("vf-active-library")) || 1;
const libraryRoute = (id = currentLibrary) => "library?library_id=" + id;
function activateLibrary(id) {
  currentLibrary = id;
  localStorage.setItem("vf-active-library", String(id));
  $("results").classList.add("hidden");
  $("resultsCards").replaceChildren();
  $("libraryCards").replaceChildren();
  librarySignature = "";
  lastImageScope = null;
  refresh();
}
$("activeLibrary").addEventListener("change", (event) => activateLibrary(Number(event.target.value)));
$("newLibrary").addEventListener("click", () => {
  $("libraryName").value = "";
  feedback("libraryFeedback", "");
  $("createLibraryDialog").showModal();
});
$("createLibraryForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const created = await api("libraries", {name: $("libraryName").value.trim()});
    $("createLibraryDialog").close();
    activateLibrary(created.id);
  } catch (error) { feedback("libraryFeedback", error.message, true); }
});
async function refresh() {
  if (refreshBusy) return;
  refreshBusy = true;
  const requested = currentLibrary;
  try {
    const data = await api(libraryRoute(requested));
    if (requested === currentLibrary) renderLibrary(data);
  }
  catch (error) { feedback("analysisProgressText", "无法更新分析状态：" + error.message, true); }
  finally { refreshBusy = false; if (requested !== currentLibrary) refresh(); }
}
let searchMode = "image";
let searching = false;
const searchModes = {
  image: {button: "搜索画面", placeholder: "例如：舞台上歌手正在唱歌", route: "search", status: "正在比较画面索引…"},
  subtitle: {button: "搜索字幕", placeholder: "输入记得的字幕或关键词", route: "subtitles/search", status: "正在查找本地字幕…"},
  speech: {button: "搜索台词", placeholder: "输入记得的台词或相近意思", route: "speech/search", status: "正在查找原话和语义相近的台词…"},
  lyrics: {button: "搜索歌词", placeholder: "输入记得的歌词（至少四个汉字）", route: "lyrics/search", status: "正在本机比较歌词发音…"},
};
function setSearchMode(mode) {
  if (searching) return;
  searchMode = mode;
  for (const [id, value] of [["imageMode", "image"], ["subtitleMode", "subtitle"], ["speechMode", "speech"], ["lyricsMode", "lyrics"]]) {
    $(id).className = mode === value ? "primary" : "quiet";
    $(id).setAttribute("aria-pressed", String(mode === value));
  }
  $("query").placeholder = searchModes[mode].placeholder;
  $("searchButton").textContent = searchModes[mode].button;
  const copy = {
    image: ["描述画面，找到那一刻", "用一句中文搜索本地视频，定位到匹配画面。"],
    subtitle: ["记得字幕，就能找到视频", "输入字幕或关键词，定位文字出现的时间。"],
    speech: ["记得一句台词，就能找到视频", "输入原话或相近的意思，定位到说话的片段。"],
    lyrics: ["记得一句歌词，就能找到现场", "用歌词发音在当前素材库里找相近的演唱片段。需先完成台词分析。"],
  };
  $("searchHeading").textContent = copy[mode][0];
  $("searchDescription").textContent = copy[mode][1];
  feedback("keyFeedback", mode === "image" && !library?.key_configured ? library?.key_message : "",
    mode === "image" && !library?.key_configured);
  $("results").classList.add("hidden");
  feedback("searchFeedback", "");
}
$("imageMode").addEventListener("click", () => setSearchMode("image"));
$("subtitleMode").addEventListener("click", () => setSearchMode("subtitle"));
$("speechMode").addEventListener("click", () => setSearchMode("speech"));
$("lyricsMode").addEventListener("click", () => setSearchMode("lyrics"));
$("openSubtitles").addEventListener("click", () => {
  setSearchMode("subtitle"); $("search").scrollIntoView(); $("query").focus();
});
$("searchForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = $("query").value.trim();
  if (!text || searching) return;
  searching = true;
  const library_id = currentLibrary;
  $("searchButton").disabled = true;
  $("searchButton").textContent = "搜索中…";
  $("results").classList.add("hidden");
  feedback("searchFeedback", searchModes[searchMode].status);
  try {
    const data = await api(searchModes[searchMode].route, { text, library_id });
    if (library_id !== currentLibrary) return;
    $("resultsCards").replaceChildren(...data.results.map((item) => card(searchMode === "image"
      ? item : {...item, timestamp: item.start, subtitle: searchMode === "lyrics"
        ? "发音匹配 " + Math.round(item.score*100) + " / 100 · " + item.text
        : searchMode === "speech" ? (item.exact ? "原文匹配 · " : "语义匹配 · ") + item.text : item.text}, true)));
    $("resultsMeta").textContent = "“" + text + "” · " + data.results.length + " 个匹配"
      + (data.search_seconds === undefined ? "" : " · " + Number(data.search_seconds).toFixed(2) + " 秒");
    if (!data.results.length) $("resultsCards").append(el("p", "empty", data.message || "没有匹配结果。"));
    $("results").classList.remove("hidden");
    feedback("searchFeedback", "");
    $("results").scrollIntoView({ block: "nearest", behavior: "smooth" });
  } catch (error) { feedback("searchFeedback", error.message, true); }
  finally {
    searching = false;
    $("searchButton").disabled = false;
    $("searchButton").textContent = searchModes[searchMode].button;
  }
});
$("clearResults").addEventListener("click", () => $("results").classList.add("hidden"));
function showTasks() {
  $("tasksDialog").showModal();
  refresh();
}
$("openTasks").addEventListener("click", showTasks);
$("manageTasks").addEventListener("click", showTasks);
document.querySelectorAll("[data-close]").forEach((button) =>
  button.addEventListener("click", () => button.closest("dialog").close()));

function sampleInterval() {
  return Number($("sampleInterval").value);
}

async function selectStorage(path, body) {
  if (!$("sampleInterval").reportValidity()) return;
  try {
    const library_id = currentLibrary;
    const result = await api(path, { interval: sampleInterval(), ...body, library_id });
    if (result.started) {
      if ($("storageDialog").open) $("storageDialog").close();
      toast("正在扫描所选目录。");
      await offerAfterScan(library_id);
    }
  } catch (error) {
    if ($("storageDialog").open) feedback("storageFeedback", error.message, true);
    else toast(error.message);
  }
  finally { await refresh(); }
}
let folderSelection = null;
let browsingFolder = false;
async function browseFolder(volume_id, relative_path = "") {
  if (browsingFolder) return;
  browsingFolder = true;
  feedback("storageFeedback", "正在读取目录列表…");
  try {
    const data = await api("folders/browse", {volume_id, relative_path});
    folderSelection = {volume_id, relative_path: data.relative_path};
    $("pickStorageFolder").classList.remove("hidden");
    $("pickStorageFolder").disabled = !data.relative_path || Boolean(library?.work.running);
    const up = el("button", "quiet", data.parent === null ? "返回磁盘列表" : "返回上一级");
    up.addEventListener("click", () => data.parent === null ? refreshVolumes() : browseFolder(volume_id, data.parent));
    const entries = data.directories.map(dir => {
      const button = el("button", "quiet", dir.name);
      button.addEventListener("click", () => browseFolder(volume_id, dir.relative_path));
      return button;
    });
    $("volumeList").replaceChildren(el("p", "feedback", data.path), up, ...entries);
    feedback("storageFeedback", data.relative_path ? "确认后只扫描当前文件夹及其子目录。" : "请选择磁盘里的具体文件夹。");
  } catch (error) { feedback("storageFeedback", error.message, true); }
  finally { browsingFolder = false; }
}
$("addFolder").addEventListener("click", () => $("openStorage").click());
$("pickStorageFolder").addEventListener("click", () => {
  if (folderSelection?.relative_path && !browsingFolder) selectStorage("folders", folderSelection);
});

function diskSize(bytes) {
  return (bytes / (1024 ** 3)).toFixed(1) + " GiB";
}
async function refreshVolumes() {
  if (browsingFolder) return;
  folderSelection = null;
  $("pickStorageFolder").classList.add("hidden");
  feedback("storageFeedback", "正在获取 Windows 存储卷…");
  try {
    const data = await api("volumes");
    const nodes = data.volumes.map((volume) => {
      const row = el("div", "task");
      const heading = el("div", "task-name");
      const name = [volume.root, volume.label || "未命名", volume.bus || volume.kind].join(" · ");
      const button = el("button", "quiet", "选择文件夹");
      button.disabled = Boolean(library?.work.running);
      button.addEventListener("click", () => browseFolder(volume.id));
      heading.append(el("span", "", name), button);
      row.append(heading, el("div", "feedback", "容量 " + diskSize(volume.capacity_bytes)
        + " · 可用 " + diskSize(volume.free_bytes) + (volume.filesystem ? " · " + volume.filesystem : "")));
      if (volume.guid) row.append(el("div", "feedback", volume.guid));
      return row;
    });
    for (const source of library?.sources || []) {
      const row = el("div", "task");
      const heading = el("div", "task-name");
      const button = el("button", "quiet", "复扫目录");
      button.dataset.offline = String(!source.connected);
      button.disabled = !source.connected || Boolean(library?.work.running);
      button.addEventListener("click", () => selectStorage("sources/" + source.id + "/scan", {}));
      heading.append(el("span", "", source.current_directory || source.directory), button);
      row.append(heading, el("div", "feedback", source.connected ? "已连接目录" : "原卷未连接 · 历史索引保留"));
      nodes.push(row);
    }
    $("volumeList").replaceChildren(...nodes);
    feedback("storageFeedback", nodes.length ? "" : "没有可用的本地存储卷。");
  } catch (error) { feedback("storageFeedback", error.message, true); }
}
$("openStorage").addEventListener("click", () => {
  $("storageDialog").showModal();
  refreshVolumes();
});
$("refreshVolumes").addEventListener("click", refreshVolumes);

let analysisAction = "analyze";
let analysisScope = null;
let lastImageScope = null;
async function offerAfterScan(libraryId) {
  while (true) {
    const data = await api(libraryRoute(libraryId));
    if (!data.work.running) {
      const event = data.work.event;
      if (libraryId !== currentLibrary) return;
      if (event?.event === "scan" && event.source_id) showAnalysisChoice(data.sources, event.source_id);
      else toast(data.work.error || "扫描未完成，请查看分析任务。");
      return;
    }
    await new Promise(resolve => setTimeout(resolve, 800));
  }
}
function showAnalysisChoice(sources, sourceId) {
  if ($("tasksDialog").open) $("tasksDialog").close();
  const select = $("analysisSource");
  select.replaceChildren(...sources.filter(s => s.connected && s.videos).map(s => {
    const option = el("option", "", s.current_directory || s.directory);
    option.value = s.id;
    return option;
  }));
  if (!select.options.length) { toast("该目录没有可分析的视频。"); return; }
  if (sourceId && !Array.from(select.options).some(o => Number(o.value) === sourceId)) {
    toast("该目录没有可分析的视频。"); return;
  }
  if (sourceId) select.value = sourceId;
  $("analysisChoice").showModal();
}
$("chooseFolderAnalysis").addEventListener("click", () => showAnalysisChoice(library?.sources || []));
for (const [id, mode] of [["chooseImage", "image"], ["chooseSubtitle", "subtitle"], ["chooseSpeech", "speech"], ["chooseBoth", "both"]]) {
  $(id).addEventListener("click", async () => {
    const source_id = Number($("analysisSource").value);
    $("analysisChoice").close();
    if (mode === "image" || mode === "both") {
      askConsent("analyze", {source_id, subtitles_after: mode === "both", speech_after: mode === "both"});
      return;
    }
    try {
      await api(mode === "speech" ? "speech/start" : "subtitles/start", {source_id});
      showTasks();
    }
    catch (error) { toast(error.message); }
  });
}
function askConsent(action, scope = action === "resume" ? lastImageScope : null) {
  if (!library) { toast("尚未读取任务状态，请刷新页面后重试。"); return; }
  if ($("tasksDialog").open) $("tasksDialog").close();
  analysisAction = action;
  analysisScope = scope;
  $("consentDialog").returnValue = "cancel";
  $("consentDialog").showModal();
}
$("begin").addEventListener("click", () => askConsent("analyze"));
$("resume").addEventListener("click", () => askConsent("resume"));
$("managerResume").addEventListener("click", () => askConsent("resume"));
$("consentDialog").addEventListener("close", async () => {
  if ($("consentDialog").returnValue !== "confirm") return;
  try {
    await api("analysis", { action: analysisAction, consent: true, ...analysisScope, library_id: currentLibrary });
    lastImageScope = analysisScope;
    toast("已提交分析，正在从保存的进度继续。");
    await refresh();
  } catch (error) { toast(error.message); }
});
async function pauseAnalysis() {
  try { await api("pause", {}); toast("将在当前帧处理结束后暂停。"); }
  catch (error) { toast(error.message); }
}
$("pause").addEventListener("click", pauseAnalysis);
$("managerPause").addEventListener("click", pauseAnalysis);

function openPlayer(id, name, at, duration) {
  active = { id, duration };
  $("playerName").textContent = name;
  $("playerMeta").textContent = "播放位置 " + timeLabel(at);
  $("duration").textContent = timeLabel(duration);
  $("seek").max = Math.max(0, duration - .15);
  $("clipStart").value = at.toFixed(3);
  $("clipEnd").value = (duration ? Math.min(duration, at + 10) : at + 10).toFixed(3);
  $("clipStart").max = $("clipEnd").max = duration || "";
  feedback("exportFeedback", "");
  player.showModal();
  seekTo(at);
}
function seekTo(at) {
  if (!active) return;
  const ceiling = active.duration > 0 ? Math.max(0, active.duration - .15) : at;
  playOffset = Math.max(0, Math.min(ceiling, at));
  $("playTime").textContent = timeLabel(playOffset);
  $("seek").value = playOffset;
  $("playerMeta").textContent = "播放位置 " + timeLabel(playOffset);
  previewWaiting = true;
  feedback("playerFeedback", "正在从原视频读取预览…");
  video.src = mediaUrl(active.id, "preview", playOffset);
  video.play().catch((error) => {
    if (error.name === "NotAllowedError") feedback("playerFeedback", "点击播放器的播放按钮继续。");
  });
}
$("seek").addEventListener("input", () => { $("playTime").textContent = timeLabel($("seek").value); });
$("seek").addEventListener("change", () => seekTo(Number($("seek").value)));
video.addEventListener("timeupdate", () => {
  if (!active || previewWaiting || $("seek").matches(":active")) return;
  const value = playOffset + video.currentTime;
  $("seek").value = value;
  $("playTime").textContent = timeLabel(value);
});
video.addEventListener("playing", () => { previewWaiting = false; feedback("playerFeedback", ""); });
video.addEventListener("loadeddata", () => { if (active) feedback("playerFeedback", ""); });
video.addEventListener("error", () => { if (active) feedback("playerFeedback", "无法播放预览，请确认原视频仍可读取。", true); });
player.addEventListener("close", () => {
  active = null;
  video.pause();
  video.removeAttribute("src");
  video.load();
});
$("exportForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!active || clipBusy) return;
  const start = Number($("clipStart").value);
  const end = Number($("clipEnd").value);
  if (!(end > start)) { feedback("exportFeedback", "结束时间必须大于开始时间。", true); return; }
  clipBusy = true;
  $("exportButton").disabled = true;
  feedback("exportFeedback", "请在 Windows 对话框选择 MP4 保存位置。");
  try {
    const result = await api("videos/" + active.id + "/export", { start, end });
    if (result.cancelled) feedback("exportFeedback", "已取消保存。");
    if (result.started) feedback("exportFeedback", "正在导出片段…");
  } catch (error) { feedback("exportFeedback", error.message, true); }
  finally {
    clipBusy = false;
    if (!library?.export.running) $("exportButton").disabled = false;
    refresh();
  }
});

refresh();
setInterval(refresh, 2200);
