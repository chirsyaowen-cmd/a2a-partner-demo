import {PreferenceCall} from "./preference-call.js";

const el = id => document.getElementById(id);
const investorIntro = {title: el("title").textContent, description: el("description").textContent,
  label: el("interviewer").textContent, example: el("draft").placeholder};
const founderIntro = {title: "你想找什么样的投资人？", description: "聊聊你希望投资人给项目带来哪些经验或帮助。",
  label: "融资对接代理", example: "例如，我希望对方有制造业经验，能帮我们找到第一家试点工厂。"};
const localKey = () => "venue:preference-draft:" + (context.role || "guest");
let context, call, interval, previewUrl, startedAt;
let view = "idle";
const meter = new Uint8Array(256);
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");

function show(next) {
  view = next;
  document.body.dataset.view = next;
  el("start-controls").hidden = next !== "idle";
  el("call-controls").hidden = next !== "call";
  el("review").hidden = next !== "review";
  el("lines").hidden = next !== "call" || !el("lines").childElementCount;
  el("notice").textContent = "";
  const intro = context?.role === "founder" ? founderIntro : investorIntro;
  el("interviewer").textContent = intro.label;
  el("draft").placeholder = intro.example;
  el("title").textContent = {idle: intro.title, call: "正在打开麦克风…", review: "这样记，准确吗？"}[next];
  el("description").textContent = {
    idle: intro.description,
    call: "请允许此页面使用麦克风。",
    review: "可以直接修改下面的文字，再确认保存。"
  }[next];
}
function releasePreview() {
  el("playback").pause();
  el("playback").removeAttribute("src");
  el("playback").load();
  el("playback").hidden = true;
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = null;
}
function review(utterances = [], recording) {
  show("review");
  releasePreview();
  if (recording?.size) {
    previewUrl = URL.createObjectURL(recording);
    el("playback").src = previewUrl;
    el("playback").hidden = false;
    el("description").textContent = "可以回听刚才的本地录音，把要记住的条件写在下面。";
  }
  el("draft").value = [context.preference, ...utterances].filter(Boolean).join("\n");
  el("destination").textContent = "保存到" + context.label + (context.screening_enabled ? "。当前已授权 Agent 按投资偏好对外初筛。" : "。");
  el("save").textContent = context.scope ? "确认并记住" : "保存草稿";
  el("draft").focus();
}
function renderLine(row, self) {
  if (!row.text) return;
  if (!row.element) {
    row.element = document.createElement("li");
    row.element.classList.toggle("self", self);
    const label = document.createElement("small");
    label.textContent = self ? "你" : "我的代理";
    row.content = document.createElement("span");
    row.element.append(label, row.content);
    el("lines").append(row.element);
  }
  row.content.textContent = row.text;
  el("lines").hidden = false;
  el("lines").scrollTop = el("lines").scrollHeight;
}
function stopMeter() {
  clearInterval(interval);
  el("voice-level").style.removeProperty("--level-scale");
}
function tick() {
  const elapsed = Math.floor((Date.now() - startedAt) / 1000);
  el("clock").textContent = [Math.floor(elapsed / 60), elapsed % 60].map(n => String(n).padStart(2, "0")).join(":");
  if (!call?.analyser || reducedMotion.matches) return;
  call.analyser.getByteTimeDomainData(meter);
  let squareSum = 0;
  for (const sample of meter) squareSum += ((sample - 128) / 128) ** 2;
  const level = Math.sqrt(squareSum / meter.length);
  el("voice-level").style.setProperty("--level-scale", 1 + Math.min(level * .8, .18));
}
function userError(error) {
  if (error.name === "NotAllowedError") return "浏览器没有获得麦克风权限。可以在地址栏允许麦克风后重试，也可以用文字叮嘱。";
  if (error.name === "NotFoundError") return "没有找到麦克风。连接麦克风后可以重试，也可以用文字叮嘱。";
  if (error.name === "NotReadableError") return "麦克风暂时不可用，请检查系统录音权限或其他正在录音的应用。";
  return error.message || "暂时无法打开语音，请重试。";
}
async function start() {
  if (call || !context) return;
  releasePreview();
  el("lines").replaceChildren();
  show("call");
  el("clock").textContent = "00:00";
  el("finish").disabled = false;
  el("finish").lastChild.textContent = "取消";
  const session = new PreferenceCall(context.live, {
    line: renderLine,
    ready() {
      if (call !== session) return;
      el("title").textContent = context.live ? (context.role === "founder" ? "我在听，你说。" : "聊聊你的投资偏好") : "听听你的声音";
      el("description").textContent = context.live ? "可以随时打断我，补充或改口都可以。" : "本地试听中。结束后可以回听，接入豆包后即可实时交谈。";
      el("finish").lastChild.textContent = "结束并核对";
      startedAt = Date.now();
      interval = setInterval(tick, 90);
    },
    error(message) {
      if (call !== session) return;
      call = null;
      session.close();
      stopMeter();
      const turns = session.userTurns.map(t => t.text).filter(Boolean);
      if (turns.length) review(turns); else show("idle");
      el("notice").textContent = message || "语音暂时不可用，请重试。";
      if (!turns.length) el("start").focus();
    },
  });
  call = session;
  try { await session.start(); }
  catch (error) { session.handlers.error(userError(error)); }
}
el("finish").onclick = async () => {
  const session = call;
  if (!session) return;
  el("finish").disabled = true;
  stopMeter();
  if (!session.ready && !session.recorder) {
    call = null;
    session.close();
    show("idle");
    el("start").focus();
    return;
  }
  el("description").textContent = "正在结束本次语音…";
  try {
    const audio = await session.finish();
    if (call !== session) return;
    call = null;
    review(session.userTurns.map(t => t.text).filter(Boolean), audio);
  } catch (error) { session.handlers.error(userError(error)); }
};
el("cancel").onclick = () => { releasePreview(); show("idle"); el("start").focus(); };
el("write").onclick = () => review();
el("start").onclick = start;
async function load() {
  el("reload").hidden = true;
  try {
    const response = await fetch("/workspace/preference-context", {cache: "no-store"});
    if (!response.ok) throw new Error("无法读取工作台，请检查登录状态后重试。");
    context = await response.json();
    show("idle");
    if (!context.scope) context.preference = localStorage.getItem(localKey());
    el("service-state").textContent = context.live ? "实时语音 · 豆包 Seeduplex" : "本地试听 · 实时语音待接入";
    el("start").disabled = el("write").disabled = false;
    el("notice").textContent = "";
  } catch (error) {
    el("service-state").textContent = "工作台未连接";
    el("notice").textContent = userError(error);
    el("reload").hidden = false;
  }
}
el("reload").onclick = load;
el("review").onsubmit = async event => {
  event.preventDefault();
  const preference = el("draft").value.trim();
  if (!preference || preference.length > 2000) {
    el("notice").textContent = "需要填写 1 至 2000 字，请核对后保存。";
    el("draft").focus();
    return;
  }
  el("save").disabled = el("cancel").disabled = el("draft").disabled = true;
  try {
    if (context.scope) {
      const investor = context.scope === "investor";
      const op = investor ? "confirm-investor-preference" : "discovery-configure";
      const payload = investor ? {preference, previous: context.preference, screening_enabled: context.screening_enabled,
        previous_enabled: context.screening_enabled} : {scope: context.scope, criteria: preference, previous_criteria: context.preference};
      const response = await fetch("/workspace/" + op, {method: "POST",
        headers: {"Content-Type": "application/json", "X-Workspace-Action": "1"}, body: JSON.stringify(payload)});
      if (!response.ok) throw new Error((await response.json()).error || "保存失败。");
    } else {
      if (localStorage.getItem(localKey()) !== context.preference) throw new Error("另一页修改了草稿，请刷新后核对。");
      localStorage.setItem(localKey(), preference);
    }
    context.preference = preference;
    releasePreview();
    show("idle");
    el("notice").textContent = "已保存到" + context.label + "。";
    el("start").focus();
  } catch (error) { el("notice").textContent = userError(error); }
  finally { el("save").disabled = el("cancel").disabled = el("draft").disabled = false; }
};
window.addEventListener("pagehide", () => {
  call?.close();
  call = null;
  stopMeter();
  releasePreview();
});
window.addEventListener("pageshow", e => { if (e.persisted) { show("idle"); load(); } });
load();
