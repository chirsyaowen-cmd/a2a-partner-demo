// 第三桌的私聊只从当前投资人实例读取和保存。
class DeskResearch {
  constructor() {
    this.project = "demo/mech-mind";
    this.messages = [];
    this.state = "idle";
    this.error = "";
    this.pending = "";
    this.calls = [];
  }

  async request(action, body) {
    const response = await fetch("/workspace/" + action, {
      method: "POST", headers: {"Content-Type":"application/json", "X-Workspace-Action":"1"},
      body: JSON.stringify(body)
    });
    const result = await response.json();
    if (!response.ok) {
      if (response.status === 403) {
        this.messages = [];
        this.state = "role";
      }
      throw Error(result.error || "请求失败，请重试。");
    }
    return result;
  }

  async open(switchRole = false) {
    if (this.state === "sending" || this.state === "loading") return;
    this.error = "";
    this.state = "loading";
    this.messages = [];
    if (location.protocol === "file:" || !location.pathname.startsWith("/assets/venue/")) {
      this.state = "offline";
      return;
    }
    try {
      if (switchRole) await this.request("role", {participant_role:"investor"});
      const room = await this.request("research-open", {context:this.project});
      this.messages = room.messages;
      this.state = "ready";
    } catch (error) {
      if (this.state !== "role") this.state = "error";
      this.error = error.message || "暂时无法读取项目私聊。";
    }
  }

  async send(text, id, render) {
    if (this.state !== "ready") return false;
    this.state = "sending";
    this.pending = text;
    this.calls = [];
    this.error = "";
    const stop = observeResearch(this.project, id, calls => {
      this.calls = calls;
      render();
    });
    try {
      const {report} = await this.request("research", {id, body:text, project:this.project});
      this.messages.push({id, text, report, at:new Date().toISOString()});
      return true;
    } catch (error) {
      this.error = error.message || "暂时无法完成搜索，原消息可以重试。";
      return false;
    } finally {
      stop();
      this.pending = "";
      if (this.state === "sending") this.state = "ready";
    }
  }
}

function showDeskEvidence(fact) {
  const panel = document.getElementById("research-source");
  for (const section of panel.parentElement.querySelectorAll("section")) section.hidden = section !== panel;
  panel.replaceChildren();
  const heading = document.createElement("h3");
  heading.textContent = fact.title;
  const status = document.createElement("p");
  status.className = "meta";
  status.textContent = fact.verified ? "已核对原页" : "搜索摘录";
  const excerpt = document.createElement("blockquote");
  excerpt.textContent = fact.quote;
  const link = document.createElement("a");
  link.href = fact.url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.textContent = (fact.site_name || "来源网站") + " · 查看原页";
  panel.append(heading, status, excerpt, link);
  document.getElementById("panel-title").textContent = "引用来源";
  document.getElementById("panel").hidden = false;
  document.getElementById("panel-title").focus();
}

function appendDeskReport(bubble, report, openSource, ending) {
  for (const [label, fact] of [["项目公开资料", report.project], ["同场景竞品", report.competitor]]) {
    if (!fact) continue;
    const heading = document.createElement("strong");
    heading.textContent = fact.name ? label + " · " + fact.name : label;
    const summary = document.createElement("p");
    summary.textContent = fact.summary || fact.quote;
    const source = document.createElement("button");
    source.type = "button";
    source.className = "ref";
    source.textContent = "↗ " + (fact.verified ? "已核对原页" : "搜索摘录");
    source.onclick = () => openSource(fact, source);
    bubble.append(heading, summary, source);
  }
  if (report.question) {
    const heading = document.createElement("strong");
    heading.textContent = "建议问创始人";
    const question = document.createElement("p");
    question.append(ending || report.question);
    bubble.append(heading, question);
  }
  if (report.note) {
    const note = document.createElement("p");
    note.append((!report.question && ending) || report.note);
    bubble.append(note);
  }
}
