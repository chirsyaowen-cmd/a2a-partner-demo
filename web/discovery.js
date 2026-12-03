(() => {
  const get = id => document.getElementById(id);
  const dialog = get("discovery-dialog");
  const memoriesDialog = get("memories-dialog");
  const answerDrafts = new Map();
  const fields = ["stages", "sectors", "support"];
  let data = null, loading = false, dirty = false, scope = "", editing = false;

  function line(tag, text, className = "") {
    const element = document.createElement(tag);
    element.textContent = text || "";
    element.className = className;
    return element;
  }
  function action(text, fn, className = "action") {
    const element = line("button", text, className);
    element.type = "button";
    element.onclick = fn;
    return element;
  }
  function message(text, error = false) {
    const target = get(memoriesDialog.open ? "memories-notice" : dialog.open ? "discovery-notice" : "notice");
    target.textContent = text || "";
    target.classList.toggle("error", error);
  }
  function currentScope() { return (data?.scopes || []).find(item => item.scope === scope); }
  function scopeName(value) {
    if (value === "investor") return "我的投资偏好";
    const project = snapshot.projects?.find(item => "project:" + item.project_id === value);
    return project?.filename || "项目";
  }
  function showSettings() {
    const item = currentScope() || {};
    get("discovery-support-label").textContent = scope === "investor" ? "可以提供的帮助" : "希望获得的帮助";
    get("discovery-summary").value = item.summary || "";
    get("directory-project-info").hidden = !scope.startsWith("project:");
    get("directory-project-title").value = item.project_info?.title || "";
    const progress = item.project_info?.progress || [];
    const boxes = [...document.querySelectorAll("[name=directory-progress]")];
    for (const box of boxes) box.checked = progress.includes(box.value);
    get("directory-other-progress").value = progress.filter(v => !boxes.some(box => box.value === v)).join("、");
    get("discovery-enabled").checked = Boolean(item.enabled);
    get("discovery-published").checked = Boolean(item.published);
    for (const field of fields) {
      const values = item.fields?.[field] || [];
      get("discovery-" + field).value = Array.isArray(values) ? values.join("，") : values;
    }
    dirty = false;
  }
  async function operate(op, payload) {
    try {
      const result = await post(op, payload);
      message(result.message || "已保存。");
      if (memoriesDialog.open) await refreshMemories();
      else await refresh(true);
      return true;
    } catch (error) { message(error.message, true); return false; }
  }
  function renderQuestions() {
    const container = get("discovery-questions");
    container.replaceChildren();
    const questions = [...(data.questions || []), ...(data.paused_questions || [])].filter(item => item.scope === scope);
    if (!questions.length) container.append(line("p", "暂时没有需要你回答的问题。", "discovery-hint"));
    for (const question of questions) {
      const card = line("article", "", "discovery-card");
      const paused = ["deferred", "declined", "needs_information"].includes(question.status);
      const content = paused ? document.createElement("details") : card;
      if (paused) {
        content.append(line("summary", "本题已暂停，可主动补充"));
        card.append(content);
      }
      content.append(line("strong", (question.peer_name || "对方") + "想了解"), line("p", question.question));
      const form = document.createElement("form");
      const answer = document.createElement("textarea");
      answer.rows = 2; answer.maxLength = 2000; answer.required = true;
      answer.setAttribute("aria-label", "回答" + question.question);
      answer.placeholder = "写下你的回答";
      answer.value = answerDrafts.get(question.id) || "";
      answer.oninput = () => answerDrafts.set(question.id, answer.value);
      const send = line("button", "发送回答", "solid");
      form.append(answer, send);
      form.onsubmit = async event => {
        event.preventDefault();
        send.disabled = true;
        const text = answer.value.trim();
        answerDrafts.delete(question.id);
        const ok = await operate("discovery-answer", {question_id: question.id, text});
        if (!ok) { answerDrafts.set(question.id, text); send.disabled = false; }
      };
      content.append(form); container.append(card);
    }
  }
  function historyLines(item) {
    if (typeof item === "string") return [item];
    if (item.question || item.answer) return [item.question && "提问：" + item.question,
      item.answer && "回答：" + item.answer].filter(Boolean);
    const text = item.text || item.body || "";
    return text ? [[item.speaker || item.author, text].filter(Boolean).join("：")] : [];
  }
  function renderMatches() {
    const container = get("discovery-matches");
    const expanded = new Set([...container.querySelectorAll("details[open]")].map(item => item.dataset.match));
    container.replaceChildren();
    const room = active();
    if (room?.side !== "agent") return;
    const matches = (data.matches || []).filter(item => item.scope === room.scope);
    matches.sort((a, b) => a.peer_name.localeCompare(b.peer_name, "zh-CN"));
    if (!matches.length) container.append(line("p", "还没有发现人选。开启后，有新进展会显示在这里。", "discovery-hint"));
    const labels = {fit:"可能合适", mismatch:"暂不合适", unknown:"还需了解", ask:"正在了解", needs_owner:"需要你回答", waiting_owner:"等待回答", unavailable:"暂时无法联系", pending:"正在了解", queued:"正在处理", waiting_verification:"等待核验", budget:"等待额度", budget_exhausted:"等待额度", deferred:"等待额度", ignored:"已忽略"};
    for (const match of matches) {
      const card = line("article", "", "discovery-card");
      const heading = line("div", "", "discovery-card-head");
      heading.append(line("strong", match.peer_name || "对方"), line("span", labels[match.status] || match.status || "正在了解", "status"));
      card.append(heading);
      if (match.summary) card.append(line("p", match.summary));
      if (match.reason) card.append(line("p", match.reason));
      if (match.funding_reason) card.append(line("p", match.funding_reason));
      const history = [...(match.history || []), ...(match.questions || [])];
      if (history.length) {
        const details = document.createElement("details");
        details.dataset.match = match.id;
        details.open = expanded.has(match.id);
        details.append(line("summary", "查看双方 Agent 的交流"));
        for (const item of history) {
          for (const text of historyLines(item)) details.append(line("p", text));
        }
        card.append(details);
      }
      const controls = line("div", "", "controls");
      if (match.status !== "ignored") {
        const invite = action("写邀约", () => window.writeDiscoveryInvitation(match), "solid");
        if (match.status === "waiting_verification") {
          invite.disabled = true;
          card.append(line("p", "对方的最新状态还未核验，恢复连接后可继续。", "discovery-hint"));
        }
        controls.append(invite);
        controls.append(action("暂不考虑", () => operate("discovery-ignore", {match_id:match.id}), "quiet"));
      }
      if (["unavailable", "unknown", "ignored"].includes(match.status))
        controls.append(action("再试一次", () => operate("discovery-retry", {match_id:match.id})));
      card.append(controls); container.append(card);
    }
  }
  function renderMemories(container, memories, all = false) {
    container.replaceChildren();
    if (!memories.length) container.append(line("p", "还没有来自邀约或发现追问的回答。", "discovery-hint"));
    for (const fact of memories) {
      const card = line("article", "", "discovery-card");
      card.append(line("strong", fact.topic || fact.question || "我的回答"), line("p", fact.text));
      const today = new Intl.DateTimeFormat("en-CA", {timeZone:"Asia/Shanghai", year:"numeric", month:"2-digit", day:"2-digit"}).format(new Date());
      const expired = fact.expires_on && fact.expires_on <= today;
      const state = fact.state === "pending" ? "正在检查，暂未用于回答" : fact.state === "rejected" ? "原始记录" :
        fact.retracted ? "已撤回" : expired ? "已失效" : fact.shared ? "可分享" : "仅自己使用";
      const label = fact.scope_label || (fact.scope === "general" ? "通用" : fact.scope === "investor" ? "投资偏好" : fact.scope?.startsWith("invitation:") ? "邀约专属" : scopeName(fact.scope));
      card.append(line("p", (all ? label + " · " : "") + state + (fact.expires_on ? " · 失效日期 " + fact.expires_on : ""), "discovery-hint"));
      if (fact.retracted) { container.append(card); continue; }
      const controls = line("div", "", "controls");
      controls.append(action("修改", () => {
        editing = true;
        const form = document.createElement("form");
        const input = document.createElement("textarea");
        input.value = fact.text; input.maxLength = 2000; input.required = true;
        input.setAttribute("aria-label", "修改记住的内容");
        const sharedLabel = line("label", "允许对外分享");
        const shared = document.createElement("input"); shared.type = "checkbox"; shared.checked = Boolean(fact.shared);
        sharedLabel.prepend(shared, " ");
        const expiryLabel = line("label", "失效日期（当天起停止使用）");
        const expiry = document.createElement("input"); expiry.type = "date"; expiry.value = fact.expires_on || ""; expiryLabel.append(expiry);
        const buttons = line("div", "", "controls");
        const save = line("button", "保存", "solid");
        buttons.append(action("取消", () => { editing = false; if (all) refreshMemories(); else renderMemories(get("discovery-memories"), (data.memories || []).filter(item => item.scope === scope || item.scope === "general")); }, "quiet"), save);
        form.append(input, sharedLabel, expiryLabel, buttons);
        form.onsubmit = async event => {
          event.preventDefault(); save.disabled = true;
          editing = false;
          const ok = await operate("memory-edit", {id:fact.id, revision:fact.revision, text:input.value.trim(), shared:shared.checked, expires_on:expiry.value || null});
          if (!ok) { editing = true; save.disabled = false; }
        };
        card.replaceChildren(form); input.focus();
      }));
      controls.append(action("撤回", async () => {
        if (!confirm("撤回后，你的 Agent 将不再使用这条内容。已发送给对方的内容无法收回。确定撤回吗？")) return;
        await operate("memory-retract", {id:fact.id, revision:fact.revision});
      }, "quiet"));
      card.append(controls); container.append(card);
    }
  }
  function render() {
    const available = data.scopes || [];
    const select = get("discovery-scope");
    const validScopes = available.filter(item => snapshot.participant_role === "investor" ? item.scope === "investor" : item.scope.startsWith("project:"));
    if (!validScopes.some(item => item.scope === scope)) scope = validScopes[0]?.scope || "";
    select.replaceChildren(...validScopes.map(item => new Option(scopeName(item.scope), item.scope)));
    select.value = scope;
    select.parentElement.hidden = !scope;
    get("discovery-empty").hidden = Boolean(scope);
    get("discovery-form").hidden = !scope;
    get("edit-intake").hidden = !scope;
    get("discovery-agent").hidden = !scope;
    if (!dirty) showSettings();
    renderQuestions();
    renderMemories(get("discovery-memories"), (data.memories || []).filter(item => item.scope === scope || item.scope === "general"));
    const usage = data.usage || {};
    get("discovery-status").textContent = data.error ? "连接暂不可用：" + data.error : data.configured === false ? "尚未连接发现目录。" : "连接正常" + (data.last_sync ? " · 最近同步：" + data.last_sync : "，等待首次同步。");
    get("discovery-usage").textContent = "今日实际用量：输入 " + (usage.input_tokens || 0) + "、输出 " + (usage.output_tokens || 0) + " token；自动任务额度：" + (usage.automatic_used_tokens || 0) + (usage.budget != null ? " / " + usage.budget : "") + " token" + (usage.reserved_tokens ? "（待确认 " + usage.reserved_tokens + " token）" : "");
  }
  async function refresh(force = false) {
    if ((!dialog.open && !get("agent-progress").open) || loading || (!force && (editing || dialog.contains(document.activeElement) && ["INPUT", "TEXTAREA"].includes(document.activeElement.tagName)))) return;
    loading = true;
    try {
      const response = await fetch("/workspace/discovery", {cache:"no-store"});
      const result = await response.json();
      if (!response.ok) throw Error(result.error || "无法读取发现状态。");
      data = result;
      if (dialog.open) render();
      if (get("agent-progress").open) renderMatches();
    } catch (error) { message(error.message, true); }
    finally { loading = false; }
  }
  async function refreshMemories() {
    try {
      const response = await fetch("/workspace/memories", {cache:"no-store"});
      const result = await response.json();
      if (!response.ok) throw Error(result.error || "无法读取记忆。");
      const mandates = get("mandate-memories");
      mandates.replaceChildren();
      for (const item of result.mandates || []) {
        const card = line("article", "", "discovery-card");
        card.append(line("strong", scopeName(item.scope)), line("p", item.text),
          action("和 Agent 核对委托", () => window.openIntake(item.scope)));
        mandates.append(card);
      }
      renderMemories(get("all-memories"), result.memories || [], true);
    } catch (error) { message(error.message, true); }
  }
  get("open-memories").onclick = () => { memoriesDialog.showModal(); message(""); refreshMemories(); };
  get("close-memories").onclick = () => memoriesDialog.close();
  memoriesDialog.onclose = () => { editing = false; };
  get("agent-progress").ontoggle = () => {
    if (get("agent-progress").open) {
      get("discovery-matches").replaceChildren();
      refresh(true);
    }
  };
  window.refreshDiscovery = refresh;
  window.refreshIntakeMemories = refreshMemories;
  get("edit-intake").onclick = () => {
    const pending = {};
    if (dirty) for (const key of fields) {
      const values = get("discovery-" + key).value.split(/[,，、\n]/).map(s => s.trim()).filter(Boolean);
      if (JSON.stringify(values) !== JSON.stringify(currentScope().fields[key])) pending[key] = values;
    }
    window.openIntake(scope, false, pending);
  };
  window.applyIntakeFields = (savedScope, answers) => {
    if (dialog.open && dirty && savedScope === scope)
      for (const key of fields) get("discovery-" + key).value = (answers[key] || []).join("，");
  };
  get("open-discovery").onclick = async () => {
    message(""); dialog.showModal(); await refresh(true);
  };
  get("discovery-agent").onclick = () => { dialog.close(); openAgentChat(scope); };
  get("close-discovery").onclick = () => dialog.close();
  dialog.onclose = () => { dirty = false; editing = false; };
  get("discovery-scope").onchange = () => {
    if (dirty && !confirm("切换范围会放弃尚未保存的设置，继续吗？")) { get("discovery-scope").value = scope; return; }
    scope = get("discovery-scope").value; dirty = false; editing = false; render();
  };
  get("discovery-form").oninput = () => { dirty = true; };
  get("discovery-form").onsubmit = async event => {
    event.preventDefault();
    const payload = {scope, enabled:get("discovery-enabled").checked, published:get("discovery-published").checked,
      summary:get("discovery-summary").value.trim(),
      fields:Object.fromEntries(fields.map(field => [field, get("discovery-" + field).value.split(/[,，、\n]/).map(x => x.trim()).filter(Boolean)]))};
    if (scope.startsWith("project:")) payload.project_info = {
      title:get("directory-project-title").value.trim(),
      progress:[...Array.from(document.querySelectorAll("[name=directory-progress]:checked"), box => box.value),
                ...get("directory-other-progress").value.split(/[,，、\n]/).map(x => x.trim()).filter(Boolean)]
    };
    const button = event.submitter; button.disabled = true;
    dirty = false;
    if (!await operate("discovery-configure", payload)) dirty = true;
    button.disabled = false;
  };
})();
