// 两个房间各有独立地址，消息与未完成的模型回合从工作台恢复。
class DeskHandoff {
  constructor(id, run, render) {
    this.id = id;
    this.run = run;
    this.room = null;
    this.render = render;
    this.error = "";
    this.sending = false;
    this.generation = 0;
    this.shown = 0;
  }

  navigate(target) {
    const url = new URL(location.href);
    if (target === "table") {
      const id = this.id || this.room?.child_id;
      if (!id) return;
      url.searchParams.delete("run");
      url.searchParams.set("session", id);
    } else {
      if (!this.room?.parent_id) return;
      url.searchParams.set("run", this.room.parent_id);
      url.searchParams.delete("session");
    }
    location.assign(url.href);
  }

  async request(path, payload) {
    const options = {cache:"no-store"};
    if (payload) Object.assign(options, {
      method:"POST", headers:{"Content-Type":"application/json", "X-Workspace-Action":"1"},
      body:JSON.stringify(payload)
    });
    const response = await fetch("/workspace/" + path, options);
    if (!response.headers.get("content-type")?.includes("application/json")) throw Error("工作台暂时无法连接。");
    const result = await response.json();
    if (!response.ok) throw Error(result.error || "请求失败，请重试。");
    return result;
  }

  update(room) {
    const changed = this.error || JSON.stringify(room) !== JSON.stringify(this.room);
    this.room = room;
    this.error = "";
    if (changed) this.render();
  }

  async load() {
    clearTimeout(this.timer);
    const generation = ++this.generation;
    try {
      let room;
      if (!this.room) {
        room = await this.request("desk-open", this.id ? {session:this.id,watch:!document.hidden} : (this.run ? {id:this.run} : {}));
      } else if (this.id && !document.hidden) {
        room = await this.request("desk-observe", {id:this.id,shown:this.shown});
      } else {
        room = await this.request("desk-session?session=" + encodeURIComponent(this.id || this.room.id));
      }
      if (generation !== this.generation) return;
      this.update(room);
      if (!this.id && !document.hidden && room.private_notice?.unread) {
        const seen = await this.request("desk-read", {id:room.id,revision:room.private_notice.revision});
        if (generation === this.generation) this.update(seen);
      }
    } catch (error) {
      if (generation === this.generation) {
        this.error = error.message;
        this.render();
      }
    } finally {
      if (generation === this.generation) this.poll();
    }
  }

  poll() {
    clearTimeout(this.timer);
    const busy = ["queued","working"].includes(this.room?.state) || this.room?.private_notice?.state === "thinking";
    const acknowledge = !document.hidden && this.shown && this.room?.awaiting_seq === this.shown;
    this.timer = setTimeout(() => this.load(), acknowledge ? 0 : busy ? 650 : 4000);
  }

  async mutate(path, payload) {
    if (this.sending) return false;
    this.sending = true;
    ++this.generation;
    clearTimeout(this.timer);
    try {
      const room = await this.request(path, payload);
      if (path === "desk-handoff") {
        this.room.child_id = room.id;
        this.navigate("table");
      } else if (room.id === this.room?.id) this.update(room);
      else await this.load();
      return true;
    } catch (error) {
      this.error = error.message;
      return false;
    } finally {
      this.sending = false;
      this.render();
      this.poll();
    }
  }
}
