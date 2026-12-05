const el = id => document.getElementById(id);
const chatOutput = new ChatReplyOutput(el("feed"));
const chatSteps = new ChatThoughtLog();
let snapshot, selected, filter = "all", busy = false, sequence = 0;
let sending = null, syncInFlight = false, feedSignature = "";
let researchEntry = new URLSearchParams(location.search).get("research"), researchSelection = 0;
let promptedForResearchRole = false;
const drafts = new Map();

function node(tag, text = "", className = "") {
  const item = document.createElement(tag);
  item.textContent = text;
  item.className = className;
  return item;
}
function button(text, action, style = "quiet") {
  const btn = node("button", text, style);
  btn.type = "button";
  btn.onclick = action;
  return btn;
}
function notice(text, error = false) {
  el("notice").textContent = text;
  el("notice").classList.toggle("error", error);
}
function allRooms() {
  const invitations = ["sent","inbox"].flatMap(side => snapshot[side].map(row =>
    ({...row, side, key: side + "/" + row.id})));
  const recommendations = (snapshot.recommendations || []).map(room => ({
    side:"agent", key:"agent/" + room.scope, person:"我的 Agent",
    title:room.project ? room.project + " · 人选推荐" : "人选推荐",
    body:room.messages.at(-1).text, messages:room.messages
  }));
  const cards = (snapshot.disclosure_cards || []).map(card => {
    const project = snapshot.projects.find(p => p.project_id === card.project_id);
    return {...card, draftKey:JSON.stringify([card.id, card.project_id, project?.revision, project?.pilot_sharing.version])};
  });
  const pending = cards.filter(card => !card.decision).length;
  const approvals = cards.length ? [{side:"agent", key:"agent/disclosures", person:"我的 Agent",
    title:"客户名授权", body:pending ? pending + " 条待你决定" : "已处理的授权",
    messages:[], cards}] : [];
  const research = (snapshot.participant_role === "investor" ? snapshot.research_threads || [] : [])
    .filter(room => room.id !== "demo/mech-mind").map(room => ({
    side:"agent", key:"agent/research/" + room.id, research:room.id, person:"我的 Agent",
    title:room.name + " · 项目研究", body:room.messages.at(-1)?.report.question || "查公开资料",
    messages:room.messages
  }));
  return [...approvals, ...recommendations, ...invitations, ...research];
}
function active() { return allRooms().find(row => row.key === selected); }
function projectById(id) { return snapshot.assignment_projects.find(p => p.id === id); }
function draft() {
  if (!drafts.has(selected)) drafts.set(selected, {text:"", id:crypto.randomUUID(), mode:null});
  return drafts.get(selected);
}
function selectRoom(key) {
  researchSelection++;
  window.closeShortlist?.();
  selected = key;
  localStorage.setItem("invitation-room", key);
  el("sidebar").classList.remove("open");
  el("body").value = draft().text;
  notice("");
  render();
}
function initials(name) { return Array.from(name || "我").slice(-1).join(""); }
function avatar(name, role) {
  const a = node("span", role === "agent" ? "AI" : initials(name), "avatar " + role);
  a.setAttribute("aria-hidden","true");
  return a;
}
function researchAvatar(context, label="我的 Agent") {
  const trigger = button("", () => openResearch(context), "quiet research-avatar");
  trigger.append(avatar("我的 Agent", "agent"), document.createTextNode(label));
  trigger.setAttribute("aria-label", label + "，打开当前项目的私聊");
  return trigger;
}
async function openResearch(context, publicName) {
  const token = ++researchSelection;
  try {
    const result = await post("research-open", {context, public_name:publicName});
    if (token !== researchSelection) return;
    if (result.needs_name) {
      const dialog = el("research-name-dialog");
      dialog.dataset.context = context;
      el("research-name").value = "";
      dialog.showModal();
      return;
    }
    await load();
    if (token !== researchSelection || snapshot.participant_role !== "investor") return;
    selectRoom("agent/research/" + result.project);
    el("body").focus();
  } catch (error) {
    if (token === researchSelection) {
      if (el("shortlist").hidden) notice(error.message,true);
      else el("list-notice").textContent = error.message;
    }
  }
}
el("research-name-cancel").onclick = () => el("research-name-dialog").close();
el("research-name-form").onsubmit = event => {
  event.preventDefault();
  const dialog = el("research-name-dialog");
  const publicName = el("research-name").value.trim();
  if (publicName) { dialog.close(); openResearch(dialog.dataset.context, publicName); }
};
async function load() {
  const token = ++sequence;
  const response = await fetch("/workspace", {cache:"no-store"});
  if (!response.ok) throw Error("无法读取工作台，请刷新重试。");
  const latest = await response.json();
  if (token !== sequence) return;
  snapshot = latest;
  if (selected === undefined || (selected.startsWith("agent/") && !active())) {
    const rooms = allRooms();
    const requested = selected === undefined && new URLSearchParams(location.search).get("room");
    const saved = requested || localStorage.getItem("invitation-room");
    if (requested && !rooms.some(r => r.key === requested)) {
      location.replace("/");
      return;
    }
    selected = rooms.some(r => r.key === saved) ? saved :
      (rooms.find(r => r.state === "等待答复") || rooms[0])?.key || "new";
  }
  document.title = snapshot.name + " · 合伙人来信";
  el("owner").textContent = snapshot.name + "的工作台";
  updateRoleButton();
  render();
  window.refreshDiscovery?.();
  window.syncShortlistView?.();
  if (researchEntry && snapshot.participant_role === "investor") {
    const context = researchEntry;
    researchEntry = null;
    await openResearch(context);
  } else if (researchEntry && !promptedForResearchRole) {
    promptedForResearchRole = true;
    el("edit-role").click();
    el("role-notice").textContent = "选择投资人身份即可进入项目研究私聊。";
  }
}
function updateRoleButton() {
  const labels = {investor: "投资人", founder: "创业者"};
  const label = labels[snapshot.participant_role];
  const trigger = el("edit-role");
  trigger.textContent = label || "选择身份";
  trigger.setAttribute("aria-label", label ? "修改身份，当前为" + label : "选择身份");
  trigger.disabled = false;
  const founder = snapshot.participant_role === "founder";
  el("find-investors").hidden = !founder;
  el("open-discovery").hidden = !snapshot.participant_role;
  el("open-shortlist").hidden = !snapshot.participant_role;
  el("open-shortlist").textContent = founder ? "投资人名单" : "项目名单";
  if (!founder && el("investor-dialog").open) el("investor-dialog").close();
  el("edit-bp").hidden = !founder;
  el("edit-bp").textContent = snapshot.bp ? "我的 BP" : snapshot.projects.length ? "项目资料" : "上传 BP";
  if (!founder && el("bp-dialog").open) el("bp-dialog").close();
  el("edit-preference").hidden = snapshot.participant_role !== "investor";
  if (el("edit-preference").hidden && el("preference-dialog").open) el("preference-dialog").close();
}
let editingProject = null, savingProject = false;

const searchFields = ["stages", "sectors", "support"];
let searchVersion = 0;

function clearSearch() {
  ++searchVersion;
  el("investor-results").replaceChildren();
  el("search-notice").textContent = "";
}
function searchProject() {
  return snapshot.projects.find(p => p.project_id === el("search-project").value && p.status === "confirmed");
}
function resetCriteria() {
  clearSearch();
  for (const field of searchFields) el("search-" + field).value = "";
  el("extract-criteria").disabled = !searchProject();
}
el("find-investors").onclick = () => {
  const select = el("search-project");
  select.replaceChildren();
  for (const p of snapshot.projects.filter(p => p.status === "confirmed"))
    select.add(new Option(p.filename, p.project_id));
  select.add(new Option("直接填写条件", ""));
  for (const field of searchFields) {
    el("options-" + field).replaceChildren(...(snapshot.investor_options[field] || []).map(v => new Option(v, v)));
  }
  resetCriteria();
  el("investor-dialog").showModal();
};
el("search-project").onchange = resetCriteria;
el("investor-form").oninput = clearSearch;
el("close-investors").onclick = () => el("investor-dialog").close();
el("investor-dialog").onclose = clearSearch;
el("extract-criteria").onclick = async () => {
  const project = searchProject();
  if (!project) return;
  clearSearch();
  const version = searchVersion;
  el("search-notice").textContent = "正在读取项目介绍…";
  try {
    const values = await post("investor-criteria", {project_id: project.project_id, revision: project.revision});
    if (version !== searchVersion) return;
    for (const field of searchFields) el("search-" + field).value = values[field];
    el("search-notice").textContent = "请核对条件后查找人选。";
  } catch (error) {
    if (version === searchVersion) el("search-notice").textContent = error.message;
  }
};
el("investor-form").onsubmit = event => {
  event.preventDefault();
  findInvestors(false);
};
el("show-directory").onclick = () => findInvestors(true);
async function findInvestors(directory) {
  clearSearch();
  const version = searchVersion;
  const criteria = Object.fromEntries(searchFields.map(f => [f, el("search-" + f).value.trim()]));
  const project = searchProject();
  const introduction = project?.introduction || "";
  el("search-notice").textContent = "正在匹配…";
  try {
    const {matches} = await post(directory ? "investor-directory" : "find-investors", {criteria});
    if (version !== searchVersion) return;
    el("search-notice").textContent = matches.length ? (directory ? "投资人能力目录：" : "匹配的模拟投资人：") + matches.length + " 位" :
      "没有符合全部条件的投资人。可以调整或清空一项条件。";
    for (const person of matches) {
      const card = node("section", "", "investor-result");
      card.append(node("h3", person.name));
      if (person.reasons.length) card.append(node("p", "符合我的条件：" + person.reasons.join("；")));
      card.append(node("p", "资料中的投资人原话：" + person.preference));
      if (person.can_screen) {
        const panel = node("div");
        card.append(button("先问问", () => screeningPanel(panel, person, introduction), "solid"), panel);
      } else if (person.reachable) {
        card.append(node("small", person.card_unavailable ? "暂时无法读取能力卡" : "对方尚未开放融资初筛"));
      }
      if (person.reachable) card.append(button("给" + person.name + "写邀约", () => {
        el("investor-dialog").close();
        const key = ["new", person.id, project?.project_id, project?.revision].join("/");
        if (!drafts.has(key)) drafts.set(key, {id:crypto.randomUUID(), text:introduction, investor:person, project_id:project?.project_id});
        selectRoom(key);
        el("body").focus();
      }, "action"));
      else card.append(node("small", "尚未配置此投资人的邀约地址"));
      el("investor-results").append(card);
    }
  } catch (error) {
    if (version === searchVersion) el("search-notice").textContent = error.message;
  }
}

function screeningPanel(panel, person, introduction) {
  if (panel.childElementCount) return;
  const id = crypto.randomUUID();
  const summary = node("textarea");
  summary.maxLength = 2000;
  summary.rows = 4;
  summary.value = introduction;
  const label = node("label", "发给" + person.name + "的项目摘要和诉求");
  label.append(summary);
  const history = node("div");
  const status = node("p");
  status.setAttribute("role", "status");
  const answer = node("textarea");
  answer.maxLength = 2000;
  const supplement = node("label", "你的补充答复");
  supplement.append(answer);
  supplement.hidden = true;
  let question = "";
  const send = button("确认分享并初筛", async () => {
    const payload = {id, investor_id: person.id, summary: summary.value.trim()};
    if (!payload.summary) return summary.focus();
    if (question) {
      if (!answer.value.trim()) return answer.focus();
      Object.assign(payload, {question, answer: answer.value.trim()});
    }
    send.disabled = true;
    summary.readOnly = answer.readOnly = true;
    status.textContent = "正在询问" + person.name + "的 Agent…";
    try {
      const result = await post("screen", payload);
      if (result.quote) history.append(node("p", "对方追问：" + result.question),
                                       node("p", "我的 Agent 引用摘要：" + result.quote));
      if (result.status === "ask") {
        question = result.text;
        history.append(node("p", person.name + "的 Agent：" + question));
        answer.value = result.proposed_reply || "";
        status.textContent = result.proposed_reply ? "请确认这段原话能否发给" + person.name + "。" :
          "已分享的摘要没有明确答案，你可以补充后发送。";
        supplement.hidden = false;
        answer.readOnly = false;
        send.textContent = "确认发送补充答复";
        answer.focus();
      } else {
        const labels = {fit:"符合当前委托", mismatch:"当前不合适", unknown:"还需本人确认", unavailable:"暂未完成初筛"};
        status.textContent = person.name + "的 Agent：" + labels[result.status] + " · " + result.text;
        send.hidden = result.status !== "unavailable";
        if (!send.hidden) send.textContent = "重试初筛";
      }
    } catch (error) {
      status.textContent = error.message;
    } finally {
      send.disabled = false;
      if (!send.hidden) {
        summary.readOnly = Boolean(question);
        answer.readOnly = false;
      }
    }
  }, "action");
  panel.append(label, history, supplement, status, send);
  summary.focus();
}

function showProject(id) {
  editingProject = snapshot.projects.find(project => project.project_id === id);
  const project = editingProject;
  el("project-shortlist").hidden = !project;
  el("bp-project").value = project?.project_id || "new";
  el("bp-form").reset();
  el("bp-notice").textContent = "";
  el("bp-current").textContent = project?.filename ? "更新此项目的 BP：" + project.filename : "";
  el("pilot-form").hidden = !project;
  el("pilot-count").value = project?.pilot_sharing.pilot_count ?? "";
  el("pilot-industry").value = project?.pilot_sharing.industry || "";
  el("pilot-names").value = project?.pilot_sharing.customer_names || "";
  el("pilot-status").textContent = "";
  el("intro-panel").hidden = !project?.filename;
  if (!project?.filename) return;
  const hasDraft = Boolean(project.introduction);
  el("intro-state").textContent = project.status === "confirmed" ? "已确认的项目介绍" : "项目介绍草稿";
  el("intro-editor").hidden = el("confirm-intro").hidden = el("intro-sources").hidden = !hasDraft;
  el("generate-intro").hidden = hasDraft;
  el("intro-text").value = project.introduction;
  el("edit-intro-answer").hidden = !hasDraft || !project.answer;
  el("intro-answer").value = project.answer;
  el("intro-followup").hidden = !hasDraft || !project.question || Boolean(project.answer);
  el("intro-question").textContent = project.question;
  const facts = el("intro-facts");
  facts.replaceChildren();
  for (const fact of project.facts) {
    const label = fact.kind === "preference" ? "投资人偏好" : "项目事实";
    facts.append(node("li", label + " · BP 第" + fact.page + "页：" + fact.quote));
  }
  for (const turn of project.fa_history) {
    facts.append(node("li", "创始人回答「" + turn.question + "」：" + turn.answer));
  }
  if (project.answer) {
    if (project.preference) facts.append(node("li", "投资人偏好 · " + project.preference));
    facts.append(node("li", "创始人回答「" + project.question + "」：" + project.answer));
  }
}

el("pilot-form").onsubmit = async event => {
  event.preventDefault();
  const project = editingProject;
  if (!project || savingProject) return;
  savingProject = true;
  try {
    const count = el("pilot-count").value;
    await post("pilot-sharing", {id:project.project_id,version:project.pilot_sharing.version,
      pilot_count:count === "" ? null : Number(count),industry:el("pilot-industry").value,
      customer_names:el("pilot-names").value});
    await load();
    showProject(project.project_id);
    el("pilot-status").textContent = "试点分享设置已保存。";
  } catch (error) { el("pilot-status").textContent = error.message; }
  finally { savingProject = false; }
};

function projectOptions(id) {
  const select = el("bp-project");
  select.replaceChildren();
  for (const project of snapshot.projects)
    select.add(new Option((project.name || project.filename) + (project.active ? "（当前 BP）" : ""), project.project_id));
  select.add(new Option("新建项目", "new"));
  showProject(id);
}

el("edit-bp").onclick = () => {
  projectOptions((snapshot.projects.find(project => project.active) || snapshot.projects[0])?.project_id);
  el("bp-dialog").showModal();
};
el("bp-project").onchange = () => showProject(el("bp-project").value);
el("project-shortlist").onclick = () => {
  el("bp-dialog").close();
  window.openShortlist("project:" + editingProject.project_id);
};
el("close-bp").onclick = () => el("bp-dialog").close();
el("bp-dialog").oncancel = event => {
  if (savingProject) event.preventDefault();
};

async function saveProject(work, message) {
  if (savingProject) return;
  savingProject = true;
  const controls = el("bp-dialog").querySelectorAll("button, input, select, textarea");
  for (const control of controls) control.disabled = true;
  el("bp-notice").textContent = message;
  try {
    const result = await work();
    await load();
    projectOptions(result.id || snapshot.projects.find(project => project.active)?.project_id);
    el("bp-notice").textContent = editingProject?.introduction ? result.message :
      "BP 已保存。暂未取得介绍，请检查模型配置后点击「生成介绍草稿」。";
    return result.id;
  } catch (error) {
    el("bp-notice").textContent = error.message;
  } finally {
    savingProject = false;
    for (const control of controls) control.disabled = false;
  }
}

function changeIntro(action, payload) {
  const {project_id: id, revision} = editingProject;
  return saveProject(async () => {
    await post("intro-" + action, {id, revision, ...payload});
    return {id, message: action === "confirm" ? "已确认，可以在新邀约中使用。" : "草稿已更新。"};
  }, "正在保存项目介绍…");
}
el("generate-intro").onclick = () => changeIntro("generate", {});
el("edit-intro-answer").onclick = () => {
  el("edit-intro-answer").hidden = true;
  el("intro-followup").hidden = false;
  el("intro-answer").focus();
};
el("answer-intro").onclick = () => changeIntro("answer", {
  answer: el("intro-answer").value, introduction: el("intro-text").value
});
el("confirm-intro").onclick = async () => {
  const id = await changeIntro("confirm", {introduction: el("intro-text").value});
  if (id) el("project-shortlist").click();
};

el("bp-form").onsubmit = async event => {
  event.preventDefault();
  const file = el("bp-file").files[0];
  if (!file) return;
  if (file.size > 10 * 1024 * 1024) {
    el("bp-notice").textContent = "PDF 须在 10 MB 以内。";
    return;
  }
  const query = new URLSearchParams({name: file.name, project: editingProject?.project_id || "new"});
  if (editingProject) query.set("revision", editingProject.revision);
  const id = await saveProject(async () => {
    const response = await fetch("/workspace/bp?" + query, {
      method: "POST", headers: {"Content-Type":"application/pdf", "X-Workspace-Action":"1"}, body: file
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw Error(error.error || "上传未完成，请重试。");
    }
    return {id: response.headers.get("X-Project-Id"), message: "已根据 BP 生成介绍草稿。"};
  }, "正在读取 PDF 并生成介绍…");
  if (id) el("project-shortlist").click();
};
el("edit-role").onclick = () => {
  const form = el("role-form");
  form.reset();
  if (snapshot.participant_role) form.elements.participant_role.value = snapshot.participant_role;
  el("role-notice").textContent = "";
  el("role-dialog").showModal();
};
el("cancel-role").onclick = () => el("role-dialog").close();
el("role-dialog").oncancel = event => {
  if (el("save-role").disabled) event.preventDefault();
};
let projectTask;
function openProjectDialog(row) {
  projectTask = row.id;
  const choice = el("project-choice");
  choice.replaceChildren(new Option("未分配项目", ""));
  for (const p of snapshot.assignment_projects) choice.add(new Option(p.name, p.id));
  choice.add(new Option("＋ 新建项目", "new"));
  choice.value = row.project_id || (snapshot.assignment_projects.length ? "" : "new");
  el("project-name").value = "";
  el("project-notice").textContent = "";
  choice.onchange();
  el("project-dialog").showModal();
}
el("edit-project").onclick = () => openProjectDialog(active());
el("project-choice").onchange = () => {
  const creating = el("project-choice").value === "new";
  el("new-project-label").hidden = !creating;
  el("project-name").required = creating;
};
el("cancel-project").onclick = () => el("project-dialog").close();
el("project-dialog").oncancel = event => {
  if (el("save-project").disabled) event.preventDefault();
};
el("project-form").onsubmit = async event => {
  event.preventDefault();
  if (el("save-project").disabled) return;
  const choice = el("project-choice").value;
  const selection = choice === "new" ? {name:el("project-name").value.trim()} : {project_id:choice || null};
  el("save-project").disabled = el("cancel-project").disabled = true;
  try {
    const {project} = await post("assign-project", {id:projectTask, ...selection});
    ++sequence;
    if (project && !projectById(project.id)) snapshot.assignment_projects.push(project);
    const room = snapshot.inbox.find(row => row.id === projectTask);
    if (room) room.project_id = project?.id || null;
    render();
    el("project-dialog").close();
  } catch (error) {
    el("project-notice").textContent = error.message;
  } finally {
    el("save-project").disabled = el("cancel-project").disabled = false;
  }
};
el("role-form").onsubmit = async event => {
  event.preventDefault();
  const role = event.currentTarget.elements.participant_role.value;
  if (!role || el("save-role").disabled) return;
  el("role-options").disabled = el("save-role").disabled = el("cancel-role").disabled = true;
  el("role-notice").textContent = "";
  try {
    const result = await post("role", {participant_role: role});
    ++sequence; // 忽略保存前已经发出的工作台快照。
    if (snapshot.participant_role !== result.participant_role) snapshot.investor_preference = null;
    snapshot.participant_role = result.participant_role;
    updateRoleButton();
    render();
    el("role-dialog").close();
    await load().catch(e => notice(e.message, true));
    if (!active()?.research) window.openShortlist();
  } catch {
    el("role-notice").textContent = "未能确认保存结果，请重试。";
  } finally {
    el("role-options").disabled = el("save-role").disabled = el("cancel-role").disabled = false;
  }
};
let previousPreference, previousScreening;
function reviewPreference(review) {
  const input = el("preference-text");
  input.readOnly = review;
  el("allow-screening").disabled = review;
  el("preference-label").textContent = review ? "请确认要记住以下投资偏好" : "你想看什么样的项目？";
  el("revise-preference").hidden = !review;
  el("submit-preference").textContent = review ? "确认并记住" : "核对偏好";
  el("preference-notice").textContent = "";
  (review ? el("submit-preference") : input).focus();
}
el("edit-preference").onclick = () => {
  previousPreference = snapshot.investor_preference;
  previousScreening = Boolean(snapshot.screening_enabled);
  el("allow-screening").checked = previousScreening;
  el("preference-text").value = previousPreference || "";
  el("preference-dialog").showModal();
  reviewPreference(false);
};
el("cancel-preference").onclick = () => el("preference-dialog").close();
el("revise-preference").onclick = () => reviewPreference(false);
el("preference-dialog").oncancel = event => {
  if (el("cancel-preference").disabled) event.preventDefault();
};
el("preference-form").onsubmit = async event => {
  event.preventDefault();
  const input = el("preference-text");
  const preference = input.value.trim();
  if (!preference) {
    el("preference-notice").textContent = "请先填写投资偏好。";
    input.focus();
    return;
  }
  if (!input.readOnly) {
    input.value = preference;
    reviewPreference(true);
    return;
  }
  const buttons = event.currentTarget.querySelectorAll("button");
  if (el("submit-preference").disabled) return;
  for (const btn of buttons) btn.disabled = true;
  try {
    const result = await post("confirm-investor-preference", {preference, previous:previousPreference,
      screening_enabled: el("allow-screening").checked, previous_enabled: previousScreening});
    ++sequence;
    snapshot.investor_preference = result.investor_preference;
    snapshot.screening_enabled = result.screening_enabled;
    el("preference-dialog").close();
    render();
    notice("已记住投资偏好。");
    window.openShortlist("investor");
  } catch (error) {
    el("preference-notice").textContent = error.message;
    await load().catch(e => notice(e.message, true));
  } finally {
    for (const btn of buttons) btn.disabled = false;
  }
};
function renderRooms() {
  const list = el("rooms");
  list.replaceChildren();
  const rooms = allRooms().filter(r => filter === "all" || filter === r.side || (filter === "inbox" && r.side === "agent"));
  for (const btn of document.querySelectorAll("[data-filter]"))
    btn.setAttribute("aria-pressed", String(btn.dataset.filter === filter));
  for (const room of rooms) {
    const item = button("", () => selectRoom(room.key), "room");
    item.setAttribute("aria-current", String(room.key === selected));
    const info = node("span","","room-info");
    const heading = node("span","","room-name");
    const privateRoom = room.side === "agent";
    heading.append(node("strong",room.person), node("small",privateRoom ? room.title : room.side === "sent" ? "我发出" : "我收到"));
    info.append(heading,node("span",room.body,"preview"));
    item.append(avatar(room.person,privateRoom ? "agent" : room.side === "sent" ? "self" : "person"),info);
    list.append(item);
  }
  if (!rooms.length) list.append(node("p","暂无会话","side-empty"));
}
function legacyEvents(room) {
  // 旧版发件缓存缺少统一的时间线，首次同步前也能阅读原有记录。
  const events = [];
  const add = (speaker,text,event) => events.push({speaker,text,event});
  for (const t of room.reception || []) {
    if (t.id !== "opening") add("sender",t.body,"turn:"+t.id+":input");
    add(["ask","quote","handoff","approval"].includes(t.kind) ? "agent" : "system",
      t.text || "正在确认送达…","turn:"+t.id+":reply");
  }
  for (const q of room.questions || []) {
    add("sender",q.question,"question:"+q.id);
    if (q.author === "owner" || q.author === "agent")
      add(q.author === "owner" ? "owner" : "agent",q.answer,"answer:"+q.id);
    else if (q.author === "handoff") add("agent","这个问题需要本人确认，我已帮你转达。","handoff:"+q.id);
  }
  return events;
}
function bubble(feed, name, role, text, mine, at, researchContext, messageKey) {
  const group = node("div","","message " + (mine ? "mine " : "") + role);
  const content = node("div","","content");
  const by = node("div","","byline");
  by.append(node("strong",name),node("span",role === "agent" ? "AI 代理人" : "真人","badge " + role));
  if (at) by.append(node("time",new Date(at).toLocaleTimeString("zh-CN",{hour:"2-digit", minute:"2-digit"})));
  const body = node("div","","bubble");
  body.append(role === "agent" && messageKey != null ? chatOutput.text({seq:messageKey,text},true) : text);
  content.append(by,body);
  group.append(researchContext ? researchAvatar(researchContext, "我的 Agent") : avatar(name,role),content);
  feed.append(group);
}
const approvalDrafts = new Map();
function drawApproval(feed, card) {
  const box = node("section", "", "approval-card");
  const project = projectById(card.project_id)?.name || "未分配项目";
  box.append(node("small", project), node("h3", card.peer + "问：“" + card.question + "”"));
  if (card.decision) {
    box.append(node("p", (card.awaiting_delivery ? "已记录，等待同步：" :
      card.decision === "approve" ? "已同意并回复：" : "已回复：") + card.reply));
    if (card.awaiting_delivery) {
      const status = node("p");
      box.append(button("重试同步", async () => {
        try {
          await post("disclosure-decision", {id:card.id, project_id:card.project_id, decision:card.decision, text:card.reply});
          await load();
        } catch (error) { status.textContent = error.message; }
      }), status);
    }
  } else {
    const label = node("label", "仅发给" + card.peer + "的本次回复");
    const reply = node("textarea");
    const draftKey = card.draftKey;
    let draft = approvalDrafts.get(draftKey);
    const firstOpen = !draft;
    if (firstOpen) {
      draft = {text:card.proposed_reply || "", statement:"", checkedStatement:"", version:null, checking:false, sending:false, status:""};
      approvalDrafts.set(draftKey, draft);
    }
    reply.maxLength = 2000;
    reply.value = draft.text;
    reply.placeholder = "请填写这次允许发送的原话";
    label.append(reply);
    const status = node("p");
    status.setAttribute("role","status");
    const actions = node("div", "", "controls");
    const extra = node("details");
    const statementLabel = node("label", "创始人原话");
    const statement = node("textarea");
    statement.maxLength = 2000;
    statement.value = draft.statement;
    statement.oninput = () => { draft.statement = statement.value; update(); };
    statementLabel.append(statement);
    extra.append(node("summary", "补充客户情况"), statementLabel);
    async function check() {
      if (draft.checking || draft.sending) return;
      draft.checking = true;
      draft.status = "正在逐家核对客户和 BP 页码…";
      update();
      try {
        const result = await post("disclosure-draft", {id:card.id, project_id:card.project_id, statement:draft.statement});
        draft.text = result.text;
        draft.version = result.evidence_version;
        draft.checkedStatement = draft.statement;
        draft.status = result.text ? "" : "没有找到能回答这次提问的客户资料，可补充原话后再核对。";
      } catch (error) {
        draft.status = error.message;
      } finally {
        draft.checking = false;
        feedSignature = "";
        render();
      }
    }
    async function decide(decision) {
      if (approve.disabled && decision === "approve") return;
      draft.sending = true;
      update();
      try {
        await post("disclosure-decision", {id:card.id, project_id:card.project_id, decision,
          text:draft.text, evidence_version:draft.version});
        approvalDrafts.delete(draftKey);
        await load();
      } catch (error) {
        draft.sending = false;
        draft.status = error.message;
        feedSignature = "";
        render();
      }
    }
    const approve = button("同意并发送", () => decide("approve"), "solid");
    const decline = button("暂不透露", () => decide("decline"), "action");
    const recheck = button("重新核对", check);
    function update() {
      status.textContent = draft.status;
      const locked = draft.checking || draft.sending;
      recheck.disabled = reply.disabled = statement.disabled = locked;
      decline.disabled = draft.sending;
      approve.disabled = locked || !draft.text.trim() || draft.statement !== draft.checkedStatement;
    }
    reply.oninput = () => { draft.text = reply.value; update(); };
    box.append(label,extra);
    actions.append(approve,decline,recheck);
    box.append(actions,status);
    update();
    if (firstOpen && !card.proposed_reply) check();
  }
  feed.append(box);
}

function drawMeetingAgenda(feed, agenda) {
  const card = node("section", "", "meeting-agenda");
  card.append(node("h3", "首次会谈议程"));
  const items = node("ol");
  for (const item of agenda) {
    const step = node("li");
    step.append(node("strong", item.minutes + " 分钟"), document.createTextNode(item.topic));
    if (item.quote) {
      const quote = node("blockquote", item.quote);
      if (item.quote.length > 120) {
        const details = node("details");
        details.append(node("summary", "查看会话原文"), quote);
        step.append(details);
      } else {
        step.append(quote);
      }
    }
    items.append(step);
  }
  card.append(items);
  feed.append(card);
}

function drawResearch(feed, message, title) {
  bubble(feed, snapshot.name, "human", message.text, true, message.at);
  const report = message.report;
  const card = node("section", "", "meeting-agenda research-report");
  if (report.calls?.length) card.append(chatSteps.panel(message.id,report.calls,false));
  card.append(node("h3", title.replace(/ · 项目研究$/, "") + " · 公开资料报告"));
  for (const [label, fact] of [["项目公开资料", report.project], ["同场景竞品", report.competitor]]) {
    if (!fact) continue;
    card.append(node("h4", fact.name ? label + " · " + fact.name : label));
    if (fact.summary) {
      card.append(node("p", fact.summary));
      const details = node("details");
      details.append(node("summary", "查看引用原文"), node("blockquote", fact.quote));
      card.append(details);
    } else card.append(node("blockquote", fact.quote));
    const link = node("a", (fact.site_name || new URL(fact.url).hostname) + " · 查看来源");
    link.title = fact.title;
    link.href = fact.url; link.target = "_blank"; link.rel = "noopener noreferrer";
    card.append(node("small", fact.verified ? "已核对原页 · " : "搜索摘录 · "), link);
  }
  const ending = report.question || report.note;
  if (ending) {
    if (report.question) card.append(node("h4", "建议问创始人"));
    const paragraph = node("p");
    paragraph.append(chatOutput.text({seq:message.id,text:ending},true));
    card.append(paragraph);
    if (report.question && report.note) card.append(node("p", report.note));
  }
  feed.append(card);
}

function drawFeed(room, sender, owner) {
  const feed = el("feed");
  const events = room?.cards ? [] : room ? (room.messages?.length ? [...room.messages] : legacyEvents(room)) : [];
  if (room?.messages?.length) {
    for (const q of room.questions || []) {
      if (["failed","unconfirmed"].includes(q.author) && !events.some(e => e.event === "question:"+q.id))
        events.push({speaker:"sender",text:q.question},{speaker:"system",text:q.author === "failed" ? "问题未送达" : "问题送达待确认"});
    }
    for (const t of room.reception || []) {
      if (["failed","unconfirmed"].includes(t.kind) && !events.some(e => e.event === "turn:"+t.id+":input"))
        events.push({speaker:"sender",text:t.body},{speaker:"system",text:t.text || "消息送达待确认"});
    }
  }
  const pending = sending?.room === selected ? sending : null;
  const signature = JSON.stringify([selected,owner,snapshot.participant_role,events,room?.state,room?.body,room?.cards,room?.screening,room?.agenda,pending]);
  if (signature === feedSignature) return;
  const switching = feed.dataset.room !== selected;
  if (switching) { chatOutput.reset(); chatSteps.reset(); }
  const stick = switching || feed.scrollHeight - feed.scrollTop - feed.clientHeight < 90;
  feedSignature = signature;
  feed.dataset.room = selected;
  feed.replaceChildren();
  if (room?.cards) {
    for (const card of room.cards) drawApproval(feed,card);
  } else if (room?.research) {
    for (const message of events) drawResearch(feed, message, room.title);
    if (!events.length && !pending) feed.append(node("p","发一句“帮我查”，查看这个项目和竞品的公开资料。","system"));
  } else if (room?.side === "agent") {
    events.forEach((message,i) => bubble(feed,room.person,"agent",message.text,false,message.at,null,i));
  } else if (room) {
    bubble(feed,sender,"human",room.body,room.side === "sent");
    for (const e of events) {
      if (e.speaker === "system") { feed.append(node("div",e.text,"system")); continue; }
      const isAI = e.speaker === "agent" || e.speaker === "sender_agent";
      const name = ["sender","sender_agent"].includes(e.speaker) ? sender : owner;
      const mine = !isAI && (e.speaker === "sender" ? room.side === "sent" : room.side === "inbox");
      const ownAgent = snapshot.participant_role === "investor" &&
        (room.side === "inbox" ? e.speaker === "agent" : e.speaker === "sender_agent");
      bubble(feed,isAI ? name + "的代理人" : name,isAI ? "agent" : "human",e.text,mine,e.at,
             ownAgent ? room.key : null, e.event ?? e.seq);
      if (room.side === "inbox" && e.event?.startsWith("answer:")) {
        const memory = room.questions.find(q => "answer:"+q.id === e.event)?.memory;
        if (memory) {
          const scope = memory.scope === "project" ? "项目「"+projectById(memory.project_id).name+"」" :
            memory.scope === "invitation" ? "仅此次邀约" : "通用";
          feed.append(node("div","仅自己可见 · 授权记忆："+memory.fact+"（"+scope+"，"+
            (memory.expires_on ? memory.expires_on+" 起停用" : "长期有效")+"）","system"));
        }
      }
    }
    if (room.screening) {
      const labels = {fit:"建议见面", mismatch:"建议暂缓", ask:"待确认", unknown:"待确认", unavailable:"初筛暂未完成"};
      const detail = room.screening.status === "ask" ? "正在核实：" + room.screening.reason : room.screening.reason;
      feed.append(node("div", "仅自己可见 · " + labels[room.screening.status] + "。"+ detail, "system"));
    }
    if (["已接受","已拒绝"].includes(room.state))
      feed.append(node("div",owner+"（真人）"+room.state+"邀约","system"));
    if (room.agenda) drawMeetingAgenda(feed, room.agenda);
  } else if (!pending) {
    const empty = node("div","","empty");
    if (owner) empty.append(avatar(owner,"person"), node("h3","向"+owner+"发起邀约"));
    else empty.append(node("p", snapshot.participant_role ?
      "打开「持续发现」查看人选，选择后可以写邀约。" : "请先选择身份。"));
    feed.append(empty);
  }
  if (pending) {
    if (pending.text) bubble(feed,snapshot.name,"human",pending.text,true);
    if (pending.request) feed.append(chatSteps.panel(pending.id,pending.calls||[{kind:"request",label:pending.request}],true,pending.status));
    else feed.append(node("div",pending.status,"system"));
  }
  chatOutput.seenSnapshot = true;
  if (room?.cards && switching) feed.scrollTop = 0;
  else if (!room?.cards && (stick || pending)) feed.scrollTop = feed.scrollHeight;
}
function route(row) {
  if (row?.research) return {op:"research", label:"私聊我的 Agent · 查当前项目"};
  if (row?.side === "agent") return null;
  if (!row) {
    if (draft().investor && snapshot.participant_role !== "founder") return null;
    return draft().discovery_match_id || draft().investor || snapshot.peer ? {op:"send", label:"新邀约"} : null;
  }
  const custom = draft().mode;
  if (row.side === "inbox") {
    const waiting = (row.questions || []).filter(q=>q.author === "handoff");
    const q = waiting.find(q=>q.id === custom) || waiting[0];
    if (q && (custom !== "note" || row.state !== "等待答复")) return {op:"answer",qid:q.id,label:"回复："+q.question};
    return row.state === "等待答复" ? {op:"say",label:"以"+snapshot.name+"本人身份发言"} : null;
  }
  if (!row.task || row.state !== "等待答复") return null;
  const last = row.reception?.at(-1);
  if (last?.kind === "ask" && custom !== "ask")
    return {op:"chat",reply_to:last.id,label:"回复"+row.person+"的 AI 代理人"};
  return {op:"ask",label:"向"+row.person+"提问"};
}
function render() {
  if (!snapshot) return;
  renderRooms();
  const row = active();
  const owner = row?.side === "inbox" ? snapshot.name : row?.person || draft().discovery_name || draft().investor?.name || snapshot.peer;
  const sender = row?.side === "inbox" ? row.person : snapshot.name;
  const privateRoom = row?.side === "agent";
  const roomAgent = el("room-agent");
  roomAgent.replaceChildren();
  if (snapshot.participant_role === "investor" && ["inbox","sent"].includes(row?.side))
    roomAgent.append(researchAvatar(row.key));
  el("room-title").textContent = row?.title || (row ? row.body : "新邀约");
  el("room-state").hidden = !row || privateRoom;
  el("room-state").textContent = row?.state || "";
  el("members").textContent = privateRoom ? snapshot.name + " · 我的 Agent（仅自己可见）" :
    owner ? sender+"（真人） · "+owner+"（真人） · "+owner+"的 AI 代理人" : "";
  const project = projectById(row?.project_id);
  el("edit-project").hidden = row?.side !== "inbox";
  el("edit-project").textContent = project ? "所属项目 · "+project.name : "选择所属项目";
  el("edit-project").disabled = busy;
  drawFeed(row, sender, owner);
  el("form").parentElement.hidden = privateRoom && !row.research;
  if (privateRoom && !row.research) return;
  const tools = el("tools");
  tools.replaceChildren();
  const add = (label, op, payload, style) => tools.append(button(label,
    () => runAction(op,{id:row.id,...payload}),style));
  if (row?.side === "inbox" && row.state === "等待答复") {
    if (row.screening?.status === "unavailable") add("重试初筛","retry-invitation-screening",{});
    add("接受邀约","reply",{choice:"接受"},"accent");
    add("拒绝邀约","reply",{choice:"拒绝"});
  }
  if (row?.side === "sent" && !row.task) add("重新投递","retry");
  if (row?.side === "sent" && row.task && row.state === "等待答复") {
    const last = row.reception?.at(-1);
    if (!last) add("获取代理人回复","opening");
    else if (["unavailable","unconfirmed"].includes(last.kind) &&
             !row.messages?.some(e => e.speaker === "sender_agent" && e.event === "turn:"+last.id+":input"))
      add("重试代理人回复",last.id === "opening" ? "opening" : "chat",
        {qid:last.id,question:last.body,reply_to:last.reply_to});
    if (last?.kind === "ask")
      tools.append(button(draft().mode === "ask" ? "回复代理人" : "另问一件事",() => {
        draft().mode = draft().mode === "ask" ? null : "ask"; render(); el("body").focus();
      }));
  }
  for (const q of row?.questions || []) {
    if (q.author === "unconfirmed" && row.side === "sent") add("重试："+q.question,"ask",{qid:q.id,question:q.question});
    if (q.author === "handoff" && row.side === "inbox" && row.questions.filter(x=>x.author==="handoff").length>1)
      tools.append(button("回复："+q.question,()=>{ draft().mode=q.id; render(); }));
  }
  if (row?.side === "inbox" && row.state === "等待答复" && row.questions?.some(q=>q.author==="handoff"))
    tools.append(button(draft().mode === "note" ? "回答待答问题" : "单独发言", () => {
      draft().mode = draft().mode === "note" ? null : "note"; render(); el("body").focus();
    }));
  if (!row && snapshot.participant_role === "founder") {
    for (const project of snapshot.projects.filter(p => p.status === "confirmed" &&
         (!draft().discovery_match_id || "project:"+p.project_id === draft().scope)))
      tools.append(button("使用项目介绍 · " + project.filename, () => {
        draft().project_id = project.project_id;
        el("body").value = project.introduction;
        el("body").oninput();
        render();
        el("body").focus();
      }));
  }
  if (!row && snapshot.conditions) tools.append(button("使用已保存条件",()=>{
    el("body").value="你好，我正在找合伙人。我的条件是"+snapshot.conditions+"。愿意聊聊吗？";
    el("body").oninput();
  }));
  if (!row && snapshot.participant_role === "investor" && snapshot.investor_preference) {
    tools.append(button("引用投资偏好", () => {
      const body = el("body");
      const text = [body.value.trimEnd(), snapshot.investor_preference].filter(Boolean).join("\n");
      if (text.length > body.maxLength) return notice("加入偏好后超过 2000 字，请先缩短邀约。", true);
      body.value = text;
      body.oninput();
      body.focus();
    }));
  }
  const target = route(row);
  const draftProject = target?.op === "send" && snapshot.projects.find(p =>
    p.project_id === draft().project_id || "project:"+p.project_id === draft().scope);
  el("target").textContent = draftProject ? "新邀约 · 代答可引用 " + draftProject.filename :
    target?.label || (row?.agenda ? "双方已同意见面" : row?.task || row?.side === "inbox" ? "本次邀约已结束" : "等待投递");
  el("body").disabled = busy || !target;
  el("submit").disabled = busy || !target;
  el("form").classList.toggle("closed",!target);
  for (const b of tools.querySelectorAll("button")) b.disabled=busy;
}
async function post(op,payload) {
  const res = await fetch("/workspace/"+op,{method:"POST",headers:{"Content-Type":"application/json","X-Workspace-Action":"1"},body:JSON.stringify(payload)});
  const data = await res.json();
  if (!res.ok) throw Error(data.error || "操作未完成，请重试。");
  return data;
}
async function runAction(op,payload, displayText="") {
  if (busy) return false;
  const origin = selected;
  const originalDraft = draft();
  busy = true;
  notice("");
  const request = {research:"项目与竞品研究",send:"投递邀约",chat:"代理会谈",ask:"邀约追问",
    opening:"获取代理回复","retry-invitation-screening":"重新初筛"}[op];
  if (displayText || request) sending={room:origin,text:displayText,request,id:payload.qid || payload.id,
    status:op==="research"?"正在查询公开资料":request?"正在联系对方代理":"发送中…"};
  const stopProgress = op === "research" ? observeResearch(payload.project, payload.id, calls => {
    sending.calls = calls;
    if (selected === origin) render();
  }) : null;
  render();
  let ok = false;
  try {
    const result = await post(op,payload);
    ok = true;
    if (displayText) drafts.delete(origin);
    if (op === "send" && selected === origin) {
      selected = "sent/"+payload.id; filter = "all"; localStorage.setItem("invitation-room",selected);
    }
    if (displayText && (selected === origin || selected === "sent/"+payload.id)) el("body").value="";
    if (selected === origin || op === "send") notice(result.message || "");
  } catch (error) {
    if (selected === origin) notice(error.message,true);
    if (selected === origin) drafts.set(origin,originalDraft);
  } finally {
    stopProgress?.();
    busy = false; sending = null;
    try { await load(); } catch (e) { notice(e.message,true); render(); }
  }
  return ok;
}
async function sync(manual = false) {
  if (busy || savingProject || syncInFlight || document.hidden) return;
  syncInFlight = true;
  try {
    const row = snapshot && active();
    if (row?.side === "sent" && row.task && (manual || row.state === "等待答复" || row.questions?.some(q=>q.author==="handoff")))
      await post("refresh",{id:row.id});
    await load();
  } catch (e) { if (manual) notice(e.message,true); }
  finally { syncInFlight = false; }
}
el("new").onclick = () => { selectRoom("new"); el("body").focus(); };
el("show-list").onclick = () => el("sidebar").classList.toggle("open");
el("reload").onclick = () => sync(true);
for (const b of document.querySelectorAll("[data-filter]")) b.onclick=()=>{
  filter=b.dataset.filter; renderRooms();
};
el("body").oninput = () => {draft().text=el("body").value; draft().id=crypto.randomUUID();};
el("form").onsubmit = event => {
  event.preventDefault();
  const text=el("body").value.trim();
  const row=active(), target=route(row);
  if (!text || !target || busy) return;
  const payload={id:row?.id || draft().id, body:text};
  if (target.op === "research") payload.project = row.research;
  if (target.op === "send" && draft().investor) payload.investor_id = draft().investor.id;
  if (target.op === "send" && draft().discovery_match_id) payload.discovery_match_id = draft().discovery_match_id;
  if (target.op === "send" && draft().project_id && !draft().discovery_match_id) payload.project_id = draft().project_id;
  if (target.op === "answer") Object.assign(payload,{qid:target.qid,answer:text});
  if (target.op === "say" || target.op === "ask" || target.op === "chat")
    Object.assign(payload,{qid:draft().id,question:text,reply_to:target.reply_to});
  runAction(target.op,payload,text);
};
el("body").onkeydown = event => {
  if (event.key==="Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault(); el("form").requestSubmit();
  }
};
document.addEventListener("visibilitychange",()=>{if(!document.hidden)sync();});
load().catch(e=>notice(e.message,true));
setInterval(()=>sync(),5000);

window.writeDiscoveryInvitation = match => {
  const key = "discovery/" + match.id;
  if (!drafts.has(key)) drafts.set(key, {id:crypto.randomUUID(), text:"", discovery_match_id:match.id,
                                         discovery_name:match.peer_name, scope:match.scope});
  el("discovery-dialog").close();
  selectRoom(key);
  el("body").focus();
};
