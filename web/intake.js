(() => {
  const dialog = el("intake-dialog");
  const panel = el("intake-panel");
  const status = el("intake-status");
  let session, generation = 0;

  const labels = {amount:"单笔金额", cases:"过往投资案例", targets:"优先考虑的投资经验",
    stages:"融资阶段", sectors:"行业", support:"资源帮助"};
  const questions = {
    amount:["你通常一笔投多少？可以给一个数或范围，记得带上币种。", "这个项目希望一位投资人出多少？可以给一个数或范围，记得带上币种。"],
    cases:["你投过哪些相关项目？可以说项目名，也可以只描述项目做什么。"],
    targets:["你优先找投过哪些方向的投资人？如果更看重别的条件，可以选「不限」。"],
    stages:["你通常投哪些阶段的项目？", "这个项目在什么融资阶段？"],
    sectors:["你关注哪些行业？", "这个项目属于什么行业？"],
    support:["除了资金，你能给项目哪些帮助？", "除了资金，你希望投资人提供哪些帮助？"]
  };
  const examples = {amount:"例如：人民币 100–300 万", cases:"例如：一家果园传感器公司（农业科技）",
    targets:"例如：农业科技", sectors:"例如：农业科技", stages:"例如：种子轮", support:"例如：引荐试点客户"};
  const currencies = {CNY:"人民币",USD:"美元",HKD:"港元",EUR:"欧元"};
  function describe(key, value) {
    if (value == null) return "待确认";
    if (key === "amount") {
      const n = x => x >= 10000 ? (x / 10000) + " 万" : String(x);
      return currencies[value.currency] + " " + n(value.min) +
        (value.max === value.min ? "" : " 至 " + n(value.max)) + (value.strict ? "（硬性范围）" : "（通常范围，可商量）");
    }
    if (!value.length) return key === "cases" ? "暂无案例" : "不限";
    return key === "cases" ? value.map(c => c.name + "（" + c.sector + "）").join("、") : value.join("、");
  }
  function next() {
    const key = session.topics.find(k => !(k in session.answers));
    if (key) ask(key);
    else review();
  }
  function ask(key) {
    const current = session;
    const founder = current.scope !== "investor";
    const prompt = questions[key];
    const form = node("form");
    const label = node("label", founder && prompt[1] ? prompt[1] : prompt[0]);
    const input = node("textarea");
    input.rows = 3; input.maxLength = 2000; input.placeholder = examples[key];
    label.append(input); form.append(label);
    if (current.answers[key] != null) form.append(node("p", "已记录 · " + describe(key, current.answers[key]), "discovery-hint"));
    const controls = node("div", "", "controls");
    const submit = node("button", "继续", "solid");
    function accept(value) {
      current.answers[key] = value;
      delete current.suggestions[key];
      current.shared = current.shared.filter(item => item !== key);
      status.textContent = "";
      next();
    }
    controls.append(button("待确认", () => accept(null)));
    if (key !== "amount") controls.append(button(key === "cases" ? "暂无案例" : "不限", () => accept([])));
    if (key in current.answers) controls.append(button("保留原回答", next));
    controls.append(submit); form.append(controls);
    form.onsubmit = async event => {
      event.preventDefault();
      if (!input.value.trim()) { status.textContent = "写下你的回答，或选「待确认」。"; input.focus(); return; }
      for (const item of form.elements) item.disabled = true;
      status.textContent = "Agent 正在整理你的回答…";
      try {
        const result = await post("intake-interpret", {scope:current.scope, topic:key, answer:input.value});
        if (session === current) accept(result.value);
      } catch (error) {
        if (session === current) status.textContent = error.message;
        for (const item of form.elements) item.disabled = false;
      }
    };
    panel.replaceChildren(form); input.focus();
  }
  function checkbox(label, checked, change) {
    const wrap = node("label", label, "discovery-hint");
    const input = node("input"); input.type = "checkbox"; input.checked = checked;
    input.onchange = () => change(input.checked);
    wrap.prepend(input, " "); return wrap;
  }
  function review() {
    panel.replaceChildren(node("p", "这是我理解的委托，请核对后再记住。"));
    const current = session;
    for (const key of current.topics) {
      const value = current.answers[key];
      const card = node("div", "", "discovery-card");
      const heading = node("div", "", "discovery-card-head");
      heading.append(node("strong", labels[key]), button("修改", () => { status.textContent = ""; ask(key); }));
      card.append(heading);
      const description = node("p", describe(key, value)); card.append(description);
      if (current.suggestions[key]) card.append(node("p", "已有资料原文 · " + current.suggestions[key].quote, "discovery-hint"));
      if (key === "amount" && value) card.append(checkbox("超出这个范围就不考虑", value.strict, checked => {
        value.strict = checked; description.textContent = describe(key, value);
      }));
      if ((key === "amount" || key === "cases") && value && (!Array.isArray(value) || value.length))
        card.append(checkbox("允许随公开介绍发布这项资料", current.shared.includes(key), checked => {
          current.shared = current.shared.filter(item => item !== key);
          if (checked) current.shared.push(key);
        }));
      panel.append(card);
    }
    panel.append(node("p", current.published ? "当前介绍已公开。确认后，阶段、行业、资源帮助及勾选的资料会同步到目录。" :
      "当前介绍尚未公开。以后发布时，阶段、行业、资源帮助及勾选的资料会随介绍展示。", "discovery-hint"));
    const save = button("确认并记住", async () => {
      for (const control of panel.querySelectorAll("button,input")) control.disabled = true;
      el("intake-close").disabled = true;
      status.textContent = "正在保存…";
      try {
        await post("intake-confirm", {scope:current.scope, answers:current.answers, shared:current.shared, revision:current.revision});
        dialog.close(); notice("你的 Agent 已记住这份委托。");
        window.applyIntakeFields?.(current.scope, current.answers);
        await window.refreshDiscovery?.(true);
        if (el("memories-dialog").open) await window.refreshIntakeMemories?.();
      } catch (error) {
        status.textContent = error.message;
        for (const control of panel.querySelectorAll("button,input")) control.disabled = false;
      } finally { el("intake-close").disabled = false; }
    }, "solid");
    const controls = node("div", "", "controls"); controls.append(save); panel.append(controls);
  }
  window.openIntake = async (scope, onlyNew = false, pendingFields = {}) => {
    if (!scope || dialog.open) return;
    const token = ++generation;
    status.textContent = "Agent 正在查看已有资料…"; panel.replaceChildren();
    const project = snapshot.projects?.find(p => "project:" + p.project_id === scope);
    el("intake-title").textContent = scope === "investor" ? "我的投资委托" : (project?.name || project?.filename || "本项目") + "的融资委托";
    dialog.showModal();
    try {
      const result = await post("intake-start", {scope});
      if (generation !== token || !dialog.open) return;
      if (onlyNew && result.topics.every(k => k in result.answers)) { dialog.close(); return; }
      session = {...result, scope};
      for (const [key, proposal] of Object.entries(result.suggestions)) session.answers[key] = proposal.value;
      for (const [key, values] of Object.entries(pendingFields)) {
        session.answers[key] = values.length ? values : null;
        delete session.suggestions[key];
      }
      status.textContent = "";
      next();
    } catch (error) { if (generation === token) status.textContent = error.message; }
  };
  el("intake-close").onclick = () => dialog.close();
  dialog.oncancel = event => { if (el("intake-close").disabled) event.preventDefault(); };
  dialog.onclose = () => { generation++; session = null; panel.replaceChildren(); };
})();
