"use strict";
let speechSignature = "";
async function refreshSpeech() {
  try {
    const {videos, running, error} = await api("speech/status");
    const select = $("speechSource");
    const sources = (library?.sources || []).filter(s => s.connected && s.videos);
    const signature = JSON.stringify(sources.map(s => [s.id,s.current_directory,s.directory]));
    if (signature !== speechSignature) {
      const prior = select.value;
      select.replaceChildren(...sources.map(s => {
        const option = el("option", "", s.current_directory || s.directory);
        option.value = s.id;
        return option;
      }));
      if ([...select.options].some(o => o.value === prior)) select.value = prior;
      speechSignature = signature;
    }
    const ids = new Set((library?.videos || []).map(v => v.id));
    const jobs = videos.filter(v => ids.has(v.id) && v.status !== "pending");
    $("speechStart").disabled = running || !select.value;
    $("speechPause").disabled = !running;
    feedback("speechFeedback", error || (running ? "正在本地识别音轨…" : ""), Boolean(error));
    $("speechTasks").replaceChildren(...jobs.map(job => {
      const row = el("div", "task");
      const name = el("div", "task-name");
      name.append(el("span", "", job.name), el("span", "", statusName(job.status) + " · " + job.completed + "/" + job.total + " 段"));
      const bar = el("progress");
      bar.max = job.total || 1;
      bar.value = job.completed;
      row.append(name, bar);
      if (job.error) row.append(el("div", "task-error", job.error));
      return row;
    }));
  } catch (error) { feedback("speechFeedback", error.message, true); }
}
setInterval(() => { if ($("tasksDialog").open) refreshSpeech(); }, 2200);
$("speechStart").addEventListener("click", async () => {
  try { await api("speech/start", {source_id: Number($("speechSource").value)}); await refreshSpeech(); }
  catch (error) { toast(error.message); }
});
$("speechPause").addEventListener("click", async () => {
  try { await api("speech/pause", {}); toast("当前音频段处理完成后暂停。"); }
  catch (error) { toast(error.message); }
});
