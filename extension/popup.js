const el = (id) => document.getElementById(id);
const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
const send = (op, extra = {}) =>
  chrome.runtime.sendMessage({ op, tabId: tab?.id, ...extra });
let supported = false;
function busy(value) {
  for (const b of document.querySelectorAll("button")) {
    b.disabled = value || (!supported && b.id !== "desktop");
  }
}
function paintLearning(s) {
  el("connection").textContent = s.service;
  const label = el("learning");
  label.title = "";
  if (s.service !== "本地服务已连接") {
    label.textContent = "等待自动重连";
  } else if (s.cloud && s.learningIssue) {
    const when = new Date(s.retryAt * 1000);
    const retry = when.getTime() > Date.now()
      ? when.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false }) + " 重试"
      : "正在重试";
    label.textContent = "云端学习暂缓 · " + retry;
    label.title = s.learningIssue;
  } else {
    label.textContent = s.cloud ? "自主学习已开启" : "云端学习未开启";
  }
}
chrome.runtime.onMessage.addListener((message, sender) => {
  if (message.op === "learningStatus" && sender.id === chrome.runtime.id && !sender.tab && supported)
    paintLearning(message);
});
async function paint() {
  const s = await send("state");
  if (s.error) throw Error(s.error);
  supported = true;
  const paused = s.paused || s.sitePaused;
  document.body.dataset.mode = paused ? "paused" : "protected";
  el("site").textContent = s.site;
  el("site").title = s.site;
  el("mode").textContent = paused ? "已暂停" : "保护中";
  el("count").textContent = new Intl.NumberFormat("zh-CN", {
    notation: s.count > 9999 ? "compact" : "standard",
  }).format(s.count);
  el("summary").setAttribute(
    "aria-label",
    "本页近两分钟拦截 " + s.count + " 次",
  );
  el("page").querySelector("span").textContent = s.paused
    ? "恢复此页面"
    : "在此页面暂停";
  el("website").querySelector("span").textContent = s.sitePaused
    ? s.sitePaused === s.site
      ? "恢复此网站"
      : "恢复 " + s.sitePaused
    : "在此网站暂停";
  paintLearning(s);
  el("confirm").hidden = !s.trial;
}
function unavailable(message) {
  supported = false;
  document.body.dataset.mode = "unavailable";
  el("mode").textContent = "不可用";
  el("connection").textContent = "本页状态不可用";
  el("learning").textContent = "";
  el("count").textContent = "—";
  el("note").textContent = message;
}
async function act(op, extra) {
  busy(true);
  el("note").textContent =
    op === "report" ? "正在根据近期命中和页面状态诊断…" : "";
  try {
    const r = await send(op, extra);
    el("note").textContent = r.error || r.note || "";
    if (op !== "desktop") await paint();
  } catch (e) {
    el("note").textContent = e.message;
  } finally {
    busy(false);
  }
}
el("desktop").onclick = () => act("desktop");
el("report").onclick = () => act("report");
el("confirm").onclick = () => act("confirm");
el("page").onclick = () => act("pause", { scope: "page" });
el("website").onclick = () => act("pause", { scope: "site" });
busy(true);
try {
  await paint();
} catch (e) {
  unavailable(e.message);
}
busy(false);
