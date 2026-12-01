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
    } else if (tab === "sent" && row.task && (row.state === "等待答复" || row.questions?.length)) {
      if (row.state === "等待答复") {
        const ask = node("button", "追问", "action");
        ask.onclick = () => openConversation(row);
        controls.append(ask);
      }
      add("查看答复","refresh");
    } else if (tab === "sent" && !row.task) {
      add("重新投递","retry");
    }
    letter.append(header,node("p",row.body,"msg"),controls);
    for (const q of row.questions || []) {
      const section = node("section", "", "clarification");
      const owner = tab === "inbox" ? snapshot.name : row.person;
      section.append(node("strong", "问 · " + q.question));
      if (q.author === "unconfirmed") {
        section.append(node("p", "正在确认问题是否送达。"));
        const retry = node("button", "重试此问题", "action");
        retry.onclick = () => act("ask", {id:row.id, qid:q.id, question:q.question}, retry);
        section.append(retry);
      } else if (q.author === "failed") {
        section.append(node("p", "对方未接收此问题。请查看最新邀约状态。"));
      } else if (q.author === "handoff") {
        section.append(node("p", tab === "sent" ? owner + "的 Agent：这个我得问问" + owner + "，已经转给本人了。" : "Agent 已转给你，等待你本人回答。"));
        if (tab === "inbox") {
          const answer = node("button", "回答问题", "action");
          answer.onclick = () => openConversation(row, q);
          section.append(answer);
        }
      } else {
        section.append(node("p", (q.author === "owner" ? owner + "本人" : owner + "的 Agent（获准转述）") + "：" + q.answer));
      }
      if (tab === "inbox" && q.memory) {
        const scope = q.memory.scope === "project" ? "仅本项目" : "通用于我的邀约";
        const expiry = q.memory.expires_on ? q.memory.expires_on + " 起停用" : "长期有效";
        section.append(node("small", "本次授权记忆：" + q.memory.fact + "（" + scope + "，" + expiry + "）"));
      }
      letter.append(section);
    }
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
    return true;
  } catch (e) { notice(e.message, true); return false; }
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

let conversation;
let draftSequence = 0;
function openConversation(row, question = null) {
  draftSequence++;
  conversation = {id:row.id, qid:question?.id || crypto.randomUUID(), answering:!!question};
  el("conversation-form").reset();
  el("dialog-title").textContent = question ? "回答问题" : "追问对方";
  el("dialog-question").textContent = question?.question || "这条问题会随原邀约一起送达。";
  el("words-label").textContent = question ? "我的原话" : "想问什么？";
  el("opt-in").hidden = !question;
  el("memory-fields").hidden = true;
  el("dialog-notice").textContent = "";
  el("send-words").disabled = false;
  el("conversation").showModal();
  el("words").focus();
}
el("close-dialog").onclick = () => el("conversation").close();
el("conversation").onclose = () => { draftSequence++; };
el("words").oninput = () => {
  if (el("remember").checked) {
    draftSequence++;
    el("remember").checked = false;
    el("memory-fields").hidden = true;
    el("send-words").disabled = false;
    el("dialog-notice").textContent = "答复已修改，如需记住请重新勾选。";
  }
};
el("remember").onchange = async () => {
  const seq = ++draftSequence;
  el("memory-fields").hidden = true;
  el("send-words").disabled = false;
  el("dialog-notice").textContent = "";
  if (!el("remember").checked) return;
  const answer = el("words").value.trim();
  if (!answer) {
    el("remember").checked = false;
    el("dialog-notice").textContent = "请先填写你的答复。";
    return;
  }
  el("send-words").disabled = true;
  el("dialog-notice").textContent = "正在整理记忆草稿…";
  try {
    const res = await fetch("/workspace/prepare-memory", {method:"POST", headers:{"Content-Type":"application/json","X-Workspace-Action":"1"},body:JSON.stringify({...conversation, answer})});
    const data = await res.json();
    if (seq !== draftSequence) return;
    if (!res.ok) throw Error(data.error || "草稿读取失败");
    const d = data.draft;
    el("memory-topic").value = d.topic;
    el("memory-fact").value = d.fact;
    el("memory-scope").value = d.scope;
    el("memory-scope").disabled = d.project_only;
    el("expiry").max = d.latest_expiry;
    el("expiry").value = d.expires_on;
    el("permanent").disabled = Boolean(d.latest_expiry);
    el("permanent").checked = false;
    el("expiry").disabled = false;
    el("memory-fields").hidden = false;
    el("dialog-notice").textContent = "请核对能转述的内容、范围和期限。";
  } catch (e) {
    if (seq !== draftSequence) return;
    el("remember").checked = false;
    el("dialog-notice").textContent = e.message;
  } finally {
    if (seq === draftSequence) el("send-words").disabled = false;
  }
};
el("permanent").onchange = () => { el("expiry").disabled = el("permanent").checked; };
el("conversation-form").onsubmit = async event => {
  event.preventDefault();
  const words = el("words").value.trim();
  if (!words) return;
  const {id, qid, answering} = conversation;
  const payload = answering ? {id, qid, answer:words} : {id, qid, question:words};
  if (answering && el("remember").checked) {
    const permanent = el("permanent").checked;
    payload.memory = {topic:el("memory-topic").value.trim(),fact:el("memory-fact").value.trim(),scope:el("memory-scope").value,
      expires_on:permanent ? "" : el("expiry").value,no_expiry:permanent};
    if (!payload.memory.fact || !payload.memory.topic || (!permanent && !payload.memory.expires_on)) {
      el("dialog-notice").textContent = "请补齐主题、可转述内容和有效期限。";
      return;
    }
  }
  const ok = await act(answering ? "answer" : "ask", payload, el("send-words"));
  if (ok) el("conversation").close();
  else el("dialog-notice").textContent = el("notice").textContent;
};
