// 只为本页新收到的代理正文出字。轮询重绘时复用同一个文本节点。
class ChatReplyOutput {
  constructor(log) {
    this.log = log;
    this.seenSnapshot = false;
    this.bodies = new Map();
    this.motion = matchMedia("(prefers-reduced-motion: reduce)");
    this.finish = null;
    this.active = null;
    this.onComplete = null;
    this.motion.addEventListener("change", () => { if (this.motion.matches) this.finish?.(); });
    document.addEventListener("visibilitychange", () => { if (document.hidden) this.finish?.(); });
  }

  displayed(turn) {
    return this.active !== turn.seq && this.bodies.get(turn.seq)?.text === turn.text;
  }

  reset() {
    this.finish?.();
    this.seenSnapshot = false;
    this.bodies.clear();
  }

  text(turn, latest) {
    const previous = this.bodies.get(turn.seq);
    if (previous?.text === turn.text) return previous.node;
    const node = document.createElement("span");
    node.className = "agent-output";
    this.bodies.set(turn.seq, {text:turn.text, node});
    if (!latest || !this.seenSnapshot || this.motion.matches || document.hidden) {
      node.textContent = turn.text;
      return node;
    }

    this.finish?.();
    const visual = document.createElement("span");
    visual.setAttribute("aria-hidden", "true");
    const spoken = document.createElement("span");
    spoken.className = "desk-sr-only";
    spoken.textContent = turn.text;
    node.append(visual, spoken);
    const letters = Array.from(turn.text);
    const duration = Math.min(1900, letters.length * 25);
    const start = performance.now();
    let frame, shown = 0;
    this.active = turn.seq;
    this.finish = () => {
      cancelAnimationFrame(frame);
      node.textContent = turn.text;
      this.active = null;
      this.finish = null;
      if (this.onComplete) queueMicrotask(this.onComplete);
    };
    const tick = now => {
      const follow = this.log.scrollHeight - this.log.scrollTop - this.log.clientHeight < 14;
      const count = Math.min(letters.length, Math.max(1, Math.ceil((now - start) / duration * letters.length)));
      if (count !== shown) {
        visual.append(letters.slice(shown, count).join(""));
        shown = count;
      }
      if (count === letters.length) this.finish();
      else frame = requestAnimationFrame(tick);
      if (follow) this.log.scrollTop = this.log.scrollHeight;
    };
    frame = requestAnimationFrame(tick);
    return node;
  }
}

// 同一轮从思考到出字复用折叠面板，刷新旧会话时只展开仍在执行的步骤。
class ChatThoughtLog {
  constructor() {
    this.panels = new Map();
  }

  reset() {
    this.panels.clear();
  }

  panel(event, calls, running, heading = "") {
    let panel = this.panels.get(event);
    if (!panel) {
      const details = document.createElement("details");
      details.className = "desk-thoughts";
      details.open = running;
      const summary = document.createElement("summary");
      const title = document.createElement("span");
      title.className = "thought-title";
      const dots = document.createElement("span");
      dots.className = "thought-dots";
      dots.setAttribute("aria-hidden", "true");
      dots.append(document.createElement("i"), document.createElement("i"), document.createElement("i"));
      const steps = document.createElement("ol");
      steps.className = "thought-steps";
      summary.append(title, dots);
      details.append(summary, steps);
      panel = {details, title, steps};
      this.panels.set(event, panel);
    }

    if (running && !panel.running) {
      panel.started = performance.now();
      panel.details.open = true;
    }
    panel.running = running;
    panel.details.classList.toggle("in-progress", running);
    if (running) {
      const elapsed = performance.now() - panel.started;
      panel.details.style.setProperty("--sweep-delay", (600 - elapsed) + "ms");
    }
    const signature = JSON.stringify([running, heading, calls]);
    if (signature !== panel.signature) {
      panel.signature = signature;
      panel.title.textContent = heading || (running ? (calls.length ? "正在思考" : "正在准备") : "思考记录 · " + calls.length + " 步");
      panel.steps.replaceChildren(...calls.map((call, i) => {
        const item = document.createElement("li");
        const kind = call.kind || (call.tool === "DeepSeek" ? "model" : "read");
        const active = running && i === calls.length - 1 && !call.error && !["read","receipt"].includes(kind);
        const icon = document.createElement("span");
        icon.className = "thought-icon " + (["model", "request"].includes(kind) ? "model" : "read");
        icon.setAttribute("aria-hidden", "true");
        const action = document.createElement("span");
        action.className = "thought-action";
        const target = document.createElement("span");
        target.className = "thought-target";
        if (kind === "model") {
          action.textContent = call.error ? "调用失败" : active ? "正在调用" : "已调用";
          target.textContent = call.tool + " · " + call.label;
        } else if (kind === "read") {
          action.textContent = "已读取";
          target.textContent = call.label.replace(/^(读取|查阅)/u, "");
        } else {
          const verb = {search:"搜索", verify:"核对", request:"请求", receipt:"送达"}[kind] || "执行";
          action.textContent = call.error ? verb + "失败" : (active ? "正在" : "已") + verb;
          target.textContent = call.label;
        }
        if (call.detail) target.textContent += " · " + call.detail;
        if (Number.isFinite(call.elapsed_ms)) target.textContent += " · " + (call.elapsed_ms / 1000).toFixed(1) + " 秒";
        item.append(icon, action, target);
        item.title = action.textContent + " " + target.textContent;
        if (Number.isInteger(call.output_tokens)) item.title += "（输入 " + call.input_tokens + " / 输出 " + call.output_tokens + " tokens）";
        if (call.response_id) item.title += "\n请求回执 " + call.response_id;
        if (call.error) item.title += "\n" + call.error;
        return item;
      }));
      panel.steps.hidden = calls.length === 0;
    }
    return panel.details;
  }
}
