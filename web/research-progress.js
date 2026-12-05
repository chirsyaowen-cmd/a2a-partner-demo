// 只在这条研究请求进行期间订阅它的调用。最终报告仍由原请求交付。
function observeResearch(project, id, receive) {
  const controller = new AbortController();
  const url = "/workspace/research-progress?" + new URLSearchParams({project,id});
  let timer, previous = "";
  async function poll() {
    try {
      const response = await fetch(url, {signal:controller.signal, cache:"no-store"});
      if (!response.ok) return;
      const {calls} = await response.json();
      const signature = JSON.stringify(calls);
      if (!controller.signal.aborted && calls?.length && signature !== previous) {
        previous = signature;
        receive(calls);
      }
    } catch {
      // 进度连接可重试，研究请求和最终结果独立于轮询。
    }
    if (!controller.signal.aborted) timer = setTimeout(poll, 750);
  }
  timer = setTimeout(poll, 350);
  return () => { clearTimeout(timer); controller.abort(); };
}
