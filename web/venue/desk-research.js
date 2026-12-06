// 第三桌的私聊只从当前投资人实例读取和保存。
class DeskResearch {
  constructor(run) {
    this.project = run ? "demo/mech-mind/" + run : "demo/mech-mind";
    this.name = "";
    this.messages = [];
    this.state = "idle";
    this.error = "";
    this.pending = null;
    this.failed = null;
    this.calls = [];
    this.readReceipts = new Set();
  }

  unreadReplies(view, ids, viewing) {
    const unread = [];
    for (const id of ids) {
      const key = this.project + ":read:" + view + ":" + id;
      if (this.readReceipts.has(key)) continue;
      try {
        if (localStorage.getItem(key)) { this.readReceipts.add(key); continue; }
      } catch {}
      if (viewing && !document.hidden) {
        this.readReceipts.add(key);
        try { localStorage.setItem(key, "1"); } catch {}
      } else unread.push(id);
    }
    return unread;
  }

  async request(action, body) {
    const response = await fetch("/workspace/" + action, {
      method: "POST", headers: {"Content-Type":"application/json", "X-Workspace-Action":"1"},
      body: JSON.stringify(body)
    });
    const result = await response.json();
    if (!response.ok) {
      if (Array.isArray(result.calls)) this.calls = result.calls;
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
    this.failed = null;
    this.state = "loading";
    this.messages = [];
    if (location.protocol === "file:" || !location.pathname.startsWith("/assets/venue/")) {
      this.state = "offline";
      return;
    }
    try {
      if (switchRole) await this.request("role", {participant_role:"investor"});
      const room = await this.request("research-open", {context:this.project});
      this.project = room.project;
      this.name = room.name;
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
    this.pending = {id, text};
    this.failed = null;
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
      this.failed = {id, text};
      return false;
    } finally {
      stop();
      this.pending = null;
      if (this.state === "sending") this.state = "ready";
    }
  }
}

function deskReportCard(report, projectName, time, openPanel) {
  const sources = [
    ["项目公开资料", report.project],
    ["同场景竞品", report.competitor]
  ].filter(([, fact]) => fact);
  if (!sources.length) return null;

  const title = projectName ? projectName + "研究报告" : "项目研究报告";
  const card = document.createElement("button");
  card.type = "button";
  card.className = "report-card";
  card.setAttribute("aria-controls", "panel");
  const icon = node("span", "document-icon");
  icon.setAttribute("aria-hidden", "true");
  const info = node("span", "report-file");
  info.append(node("strong", "", title), node("small", "", sources.length + " 条公开来源"));
  card.append(icon, info, node("span", "report-open", "打开"));
  card.onclick = () => {
    const paper = node("article", "report-paper");
    paper.append(node("h3", "", title), node("p", "report-date", time));
    for (const [label, fact] of sources) {
      const group = node("section", "report-section");
      const heading = fact.name ? label + " · " + fact.name : label;
      group.append(node("h4", "", heading), node("p", "", fact.summary || fact.quote));
      const source = node("details", "report-evidence");
      source.append(node("summary", "", fact.verified ? "已核对原页" : "搜索摘录"));
      source.append(node("blockquote", "", fact.quote));
      if (/^https?:\/\//i.test(fact.url)) {
        const link = node("a", "", fact.title || fact.site_name || "查看原页");
        link.href = fact.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        source.append(link);
      }
      group.append(source);
      paper.append(group);
    }
    if (report.question) {
      const question = node("section", "report-section");
      question.append(node("h4", "", "建议问创始人"), node("p", "", report.question));
      paper.append(question);
    }
    if (report.note) paper.append(node("p", "report-note", report.note));
    const reader = document.getElementById("desk-report");
    reader.replaceChildren(paper);
    openPanel("desk-report", card);
    document.getElementById("panel-title").textContent = title;
    reader.scrollTop = 0;
  };
  return card;
}
