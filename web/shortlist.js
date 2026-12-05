(() => {
  const pane = el("shortlist"), body = el("list-body"), notice = el("list-notice");
  let scope = "", data = null, draft = null, generation = 0, reading = false, saving = false, started = false;
  const storeKey = "workspace-shortlist";

  function projectScopes() {
    return snapshot.projects.map(p => ({id:"project:" + p.project_id, name:p.name || p.filename || "项目"}));
  }
  function showError(error) {
    notice.replaceChildren(document.createTextNode(error.message + " "), button("刷新名单", () => open(scope)));
  }
  async function read() {
    if (!scope || reading || saving || draft || pane.hidden) return;
    const token = generation;
    reading = true;
    try {
      const res = await fetch("/workspace/shortlist?scope=" + encodeURIComponent(scope), {cache:"no-store"});
      const result = await res.json();
      if (token !== generation || draft || saving) return;
      if (!res.ok) throw Error(result.error || "读取名单失败。");
      if (JSON.stringify(result) !== JSON.stringify(data)) {
        data = result;
        if (!data.revision) edit();
        else renderList();
      }
      notice.textContent = "";
    } catch (error) { if (token === generation) showError(error); }
    finally { if (token === generation) reading = false; }
  }
  async function open(requested) {
    started = true;
    const founder = snapshot.participant_role === "founder";
    const projects = projectScopes();
    generation++; reading = saving = false; data = draft = null;
    const preferred = requested || localStorage.getItem(storeKey);
    scope = founder ? (projects.find(p => p.id === preferred)?.id || projects[0]?.id || "") : "investor";
    localStorage.setItem(storeKey, scope || "project");
    pane.hidden = false; el("chat-pane").hidden = true; el("sidebar").classList.remove("open");
    el("list-title").textContent = founder ? "投资人名单" : "项目名单";
    el("list-project-label").hidden = !founder || !projects.length;
    const select = el("list-project");
    select.replaceChildren(...projects.map(p => new Option(p.name, p.id))); select.value = scope;
    notice.textContent = ""; body.replaceChildren();
    if (!scope) {
      body.append(node("p", "先建一个项目，再为它选择投资人。"), button("上传项目 BP", () => el("edit-bp").click(), "action"));
      return;
    }
    notice.textContent = "正在读取名单…";
    await read();
  }
  function close() {
    generation++; scope = ""; data = draft = null; saving = reading = false;
    pane.hidden = true; el("chat-pane").hidden = false;
    localStorage.setItem(storeKey, "chat");
  }
  window.openShortlist = open;
  window.closeShortlist = close;
  window.syncShortlistView = () => {
    const role = snapshot.participant_role;
    if (!role) { if (!pane.hidden) close(); return; }
    if (!started) {
      started = true;
      const last = localStorage.getItem(storeKey);
      if (last !== "chat" && (last || selected === "new")) open();
    } else if (!pane.hidden) {
      if ((role === "investor") !== (scope === "investor")) open();
      else if (!document.querySelector("dialog[open]")) read();
    }
  };
  el("open-shortlist").onclick = () => open();
  el("list-close").onclick = close;
  el("list-project").onchange = event => open(event.target.value);
  function edit() {
    generation++; reading = false;
    draft = {required:[...data.required], priorities:[...data.priorities]};
    renderEditor();
  }
  function move(array, i, distance) {
    const result = [...array];
    [result[i], result[i+distance]] = [result[i+distance], result[i]];
    return result;
  }
  function arrows(label, i, count, onMove) {
    const controls = node("div", "", "list-arrows");
    for (const [step, symbol, word] of [[-1,"↑","上移"],[1,"↓","下移"]]) {
      const b = button(symbol, () => onMove(step));
      b.disabled = i+step < 0 || i+step >= count;
      b.setAttribute("aria-label", word + label); b.title = word + label; controls.append(b);
    }
    return controls;
  }
  function toggle(group, key) {
    const list = draft[group];
    if (list.includes(key)) draft[group] = list.filter(item => item !== key);
    else list.push(key);
    renderEditor();
  }
  function question(group, title, primaryFields) {
    const box = node("fieldset", "", "list-question");
    box.append(node("legend", title));
    const chosen = draft[group];
    const other = group === "required" ? draft.priorities : draft.required;
    const chips = node("div","","list-chips");
    const extra = document.createElement("select");
    extra.setAttribute("aria-label", "添加其他" + (group === "required" ? "必备条件" : "优先事项"));
    extra.add(new Option("添加其他条件…", ""));
    for (const [key, label] of Object.entries(data.options)) {
      if (other.includes(key)) continue;
      const on = chosen.includes(key);
      if (!primaryFields.includes(key.split(":")[0]) && !on) {
        extra.add(new Option(label, key)); continue;
      }
      const chip = button(label, () => toggle(group,key), "list-chip");
      chip.setAttribute("aria-pressed", String(on)); chips.append(chip);
    }
    box.append(chips);
    if (extra.options.length > 1) {
      extra.onchange = () => { if (extra.value) toggle(group, extra.value); }; box.append(extra);
    }
    if (group === "priorities" && chosen.length) {
      const order = node("ol", "", "list-priorities");
      chosen.forEach((key, i) => {
        const li = node("li"), label = data.options[key];
        li.append(node("span", (i+1) + ". " + label), arrows(label, i, chosen.length, step => {
          draft.priorities = move(chosen,i,step); renderEditor();
        })); order.append(li);
      });
      box.append(order);
    }
    return box;
  }
  function renderEditor() {
    body.replaceChildren(question("required", "什么条件必须有？", ["stages","sectors"]),
      question("priorities", "你现在最需要什么？", scope === "investor" ? ["progress"] : ["support","cases"]));
    const actions = node("div", "", "controls");
    actions.append(button("记住并查看名单", () => save(draft), "solid"));
    if (data.revision) actions.append(button("取消修改", () => { draft = null; renderList(); }));
    body.append(actions);
  }
  async function save(changes) {
    if (saving) return;
    const token = ++generation;
    reading = false; saving = true;
    for (const control of body.querySelectorAll("button,select")) control.disabled = true;
    try {
      const result = await post("shortlist", {scope, revision:data.revision, ...changes});
      if (token !== generation) return;
      data = result; draft = null; notice.textContent = ""; renderList();
    } catch (error) {
      if (token === generation) { if (draft) renderEditor(); else renderList(); showError(error); }
    } finally { if (token === generation) saving = false; }
  }
  function candidate(row, i, eligible) {
    const li = node("li", "", "list-candidate");
    const line = node("div", "", "list-candidate-head");
    if (eligible) line.append(node("span", String(i+1), "list-place"));
    line.append(node("h3", row.name));
    if (scope === "investor") line.append(researchAvatar("card/" + row.id));
    if (eligible && data.eligible.length > 1) line.append(arrows(row.name, i, data.eligible.length, step => {
      const previous = data.eligible.map(item => item.id);
      save({manual:move(previous, i, step), previous});
    }));
    li.append(line);
    if (row.manual) li.append(node("p", "已按你的手动调整排列", "discovery-hint"));
    li.append(node("p", row.reason, "list-reason"));
    const details = node("details");
    details.append(node("summary", "查看资料"));
    if (row.required.length) details.append(node("p", "符合：" + row.required.join("、")));
    if (scope === "investor") details.append(node("p", "发布人：" + row.owner));
    if (row.summary) details.append(node("p", row.summary));
    if (row.funding !== row.reason) details.append(node("p", row.funding));
    li.append(details); return li;
  }
  function renderList() {
    const opened = new Set([...body.querySelectorAll("details[open][data-key]")].map(el => el.dataset.key));
    const actions = node("div", "", "list-actions");
    actions.append(button("调整条件和优先顺序", edit, "action"));
    if (data.manual.length) actions.append(button("恢复推荐顺序", () => save({manual:[]})));
    body.replaceChildren(actions);
    if (data.required.length) body.append(node("p", "必须满足 · " + data.required.map(k => data.options[k]).join("、"), "list-brief"));
    if (data.priorities.length) body.append(node("p", "优先顺序 · " + data.priorities.map(k => data.options[k]).join(" → "), "list-brief"));
    if (!data.configured || data.sync_error || !data.synced)
      body.append(node("p", !data.configured ? "尚未连接共享目录。" : data.sync_error || "正在同步共享目录。", "discovery-hint"));
    const ranked = node("ol", "", "list-ranked");
    for (const [i, row] of data.eligible.entries()) {
      const item = candidate(row, i, true);
      item.querySelector("details").dataset.key = row.id;
      ranked.append(item);
    }
    if (data.eligible.length) body.append(ranked);
    else body.append(node("p", "目前没有确认满足必备条件的" + (scope === "investor" ? "项目。" : "投资人。"), "list-empty"));
    for (const [key, label] of [["pending","必备条件待确认"],["outside","超出必备范围"]]) {
      if (!data[key].length) continue;
      const group = node("details", "", "list-group");
      group.dataset.key = key; group.append(node("summary", label + "（" + data[key].length + "）"));
      const list = node("ul", "", "list-ranked");
      data[key].forEach((row,i) => list.append(candidate(row,i,false))); group.append(list); body.append(group);
    }
    for (const detail of body.querySelectorAll("details[data-key]")) detail.open = opened.has(detail.dataset.key);
  }
})();
