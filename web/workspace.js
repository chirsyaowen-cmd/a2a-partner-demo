const el = id => document.getElementById(id);
let tab = "inbox";
let snapshot;
let draftId;
let loadSequence = 0;
function node(tag, text, className) {
  const item = document.createElement(tag);
  item.textContent = text;
  item.className = className || "";
  return item;
}
function notice(text, error = false) {
  el("notice").textContent = text;
  el("notice").classList.toggle("error", error);
}
async function load() {
  const sequence = ++loadSequence;
  const res = await fetch("/workspace", {cache:"no-store"});
  if (!res.ok) throw Error("暂时无法读取工作台。");
  const latest = await res.json();
  if (sequence !== loadSequence) return;
  snapshot = latest;
  document.title = snapshot.name + " · 合伙人来信";
  el("owner").textContent = snapshot.name + "的工作台";
  el("peer").textContent = snapshot.peer;
  el("use").hidden = !snapshot.conditions;
  render();
}
function render() {
  if (!snapshot) return;
  el("received").setAttribute("aria-pressed", String(tab === "inbox"));
  el("sent").setAttribute("aria-pressed", String(tab === "sent"));
  el("received").querySelector("b").textContent = snapshot.inbox.length;
  el("sent").querySelector("b").textContent = snapshot.sent.length;
  const list = el("list");
  list.replaceChildren();
  if (!snapshot[tab].length) {
    const empty = node("div", "", "empty");
    empty.append(node("i","✉"), node("p", tab === "inbox" ? "还没有收到合作邀约" : "你还没有发出合作邀约"));
    list.append(empty);
  }
  for (const row of snapshot[tab]) {
    const letter = node("article", "", "letter");
    const header = node("div", "", "rowhead");
    header.append(node("strong",(tab === "inbox" ? "来自 " : "发给 ") + row.person), node("span",row.state,"state"));
    const controls = node("div","","controls");
    const add = (label, op, choice) => {
      const btn = node("button",label,"action" + (choice === "接受" ? " accept" : ""));
      btn.onclick = () => act(op,{id:row.id,choice},btn);
      controls.append(btn);
    };
    if (tab === "inbox" && row.state === "等待答复") {
      add("接受","reply","接受"); add("拒绝","reply","拒绝");
    } else if (tab === "sent" && row.state === "等待答复") {
      add("查看答复","refresh");
    } else if (tab === "sent" && !row.task) {
      add("重新投递","retry");
    }
    letter.append(header,node("p",row.body,"msg"),controls);
    list.append(letter);
  }
}
async function act(op, payload, btn) {
  btn.disabled = true;
  if (op === "send") el("body").readOnly = true;
  try {
    const res = await fetch("/workspace/"+op,{method:"POST", headers:{"Content-Type":"application/json","X-Workspace-Action":"1"},body:JSON.stringify(payload)});
    const data = await res.json();
    if (op === "send" && (res.ok || res.status === 502)) tab = "sent";
    if (!res.ok) throw Error(data.error || "操作失败，请重试。");
    if (op === "send") { el("body").value=""; draftId=null; count(); }
    notice(data.message);
  } catch (e) { notice(e.message, true); }
  finally {
    try { await load(); } catch (e) { notice(e.message,true); }
    btn.disabled = false;
    if (op === "send") el("body").readOnly = false;
  }
}
function count() { el("length").textContent = el("body").value.length+" / 2000"; }
el("body").oninput = () => { draftId=null; count(); };
el("use").onclick = () => {
  el("body").value = "你好，我正在找合伙人。我的条件是"+snapshot.conditions+"。愿意聊聊吗？";
  el("body").oninput();
};
el("form").onsubmit = event => {
  event.preventDefault();
  if (!el("body").value.trim()) { el("body").focus(); return; }
  draftId ||= crypto.randomUUID();
  act("send",{id:draftId,body:el("body").value.trim()},el("submit"));
};
el("received").onclick = () => {tab="inbox"; load().catch(e=>notice(e.message,true));};
el("sent").onclick = () => {tab="sent"; load().catch(e=>notice(e.message,true));};
el("reload").onclick = () => load().catch(e=>notice(e.message,true));
load().catch(e=>notice(e.message,true));

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) load().catch(e => notice(e.message, true));
});
