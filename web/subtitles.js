"use strict";

const subtitleSelected = new Set();
let subtitleJobs = [];
let subtitleBusy = false;
let subtitleSignature = "";

async function refreshSubtitles() {
  try {
    const results = await api("subtitles/status");
    const currentIds = new Set((library?.videos || []).map(v => v.id));
    subtitleJobs = results.videos.filter(v => currentIds.has(v.id));
    subtitleBusy = results.running;
    $("subtitleStart").disabled = subtitleBusy;
    $("subtitlePause").disabled = !subtitleBusy;
    feedback("subtitleJob", results.error || (subtitleBusy ? "正在本地识别字幕…" : ""), Boolean(results.error));
    const signature = JSON.stringify(subtitleJobs);
    if (signature === subtitleSignature) return;
    subtitleSignature = signature;
    $("subtitleVideos").replaceChildren(...subtitleJobs.map((job) => {
      const label = el("label", "task");
      const header = el("span", "task-name");
      const select = el("input");
      select.type = "checkbox";
      select.checked = subtitleSelected.has(job.id);
      select.disabled = !job.connected || job.status === "complete";
      select.addEventListener("change", () => select.checked ? subtitleSelected.add(job.id) : subtitleSelected.delete(job.id));
      header.append(select, el("span", "", job.name), el("span", "",
        (job.connected ? statusName(job.status) : "设备不可用") + " · " + job.completed + "/" + job.total));
      const bar = el("progress");
      bar.max = job.total || 1;
      bar.value = job.completed;
      label.append(header, bar);
      if (job.error || job.skipped) label.append(el("span", "task-error", job.error || "跳过无法识别的帧：" + job.skipped));
      return label;
    }));
  } catch (error) { feedback("subtitleJob", error.message, true); }
}

setInterval(() => { if ($("tasksDialog").open) refreshSubtitles(); }, 2300);
$("subtitleAll").addEventListener("click", () => {
  for (const job of subtitleJobs) if (job.connected && job.status !== "complete") subtitleSelected.add(job.id);
  subtitleSignature = "";
  refreshSubtitles();
});
$("subtitleStart").addEventListener("click", async () => {
  if (subtitleBusy) return;
  try {
    await api("subtitles/start", { video_ids: subtitleJobs.filter(job => subtitleSelected.has(job.id)).map(job => job.id) });
    await refreshSubtitles();
  } catch (error) { feedback("subtitleJob", error.message, true); }
});
$("subtitlePause").addEventListener("click", async () => {
  try { await api("subtitles/pause", {}); feedback("subtitleJob", "当前帧处理后暂停。"); }
  catch (error) { feedback("subtitleJob", error.message, true); }
});
