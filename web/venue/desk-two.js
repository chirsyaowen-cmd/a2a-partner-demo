'use strict';
const byId = id => document.getElementById(id);
const params = new URLSearchParams(location.search);
let session = params.get('session');
let room = null;
let busy = false;
let timer, version = 0, pendingMessage = null;

function element(tag, text, className) {
  const el = document.createElement(tag);
  el.textContent = text;
  if (className) el.className = className;
  return el;
}
function speech(author, text) {
  const row = document.createElement('li');
  row.append(element('span', author, 'author'), element('div', text, 'bubble'));
  return row;
}
function statsMessage(groups) {
  const row = document.createElement('li');
  row.append(element('span', '拾页 · 创业者 Agent', 'author'));
  const card = element('div', '', 'summary');
  const table = document.createElement('table');
  table.createCaption().textContent = byId('shared-file-title').textContent;
  const header = table.createTHead().insertRow();
  for (const label of ['首次使用', '家庭数', '回访数', '回访率']) header.append(element('th', label));
  const body = table.createTBody();
  for (const group of groups) {
    const line = body.insertRow();
    for (const value of [group.group, group.households, group.returned, group.rate + '%']) line.insertCell().textContent = value;
  }
  card.append(table, element('small', '拾页工作室 · 模拟使用记录 · 仅分享给本桌'));
  row.append(card);
  return row;
}
function drawTable() {
  const lines = [
    speech('拾页 · 创业者 Agent', '家长可以直接拿生成的绘本讲给孩子听，也有人会把孩子当天的经历写进故事里。我想知道，这些家庭是不是更常回来。'),
    speech('栖木 · 投资人 Agent', room.question)
  ];
  if (room.summary) lines.push(statsMessage(room.summary));
  if (room.decision === 'pending') lines.push(element('li', '等待创始人决定是否分享。', 'notice'));
  if (room.decision === 'declined') lines.push(element('li', '创始人本次暂不分享回访数据。', 'notice'));
  for (const turn of room.turns) {
    if (turn.founder) lines.push(speech('拾页 · 创始人', turn.founder));
    if (turn.investor) lines.push(speech('栖木 · 投资人 Agent', turn.investor));
    else if (turn.error) {
      const error = element('li', '投资人暂未回复。' + turn.error, 'notice');
      if (room.is_founder) {
        const retry = element('button', '重试投资人回复');
        retry.onclick = () => mutate('retry', {seq:turn.seq});
        error.append(retry);
      }
      lines.push(error);
    } else lines.push(element('li', '栖木的投资人 Agent 正在看桌上的统计…', 'notice'));
  }
  byId('messages').replaceChildren(...lines);
}
function draw() {
  if (!room) return;
  const privateView = location.hash === '#private' && room.is_founder;
  const pending = room.decision === 'pending';
  byId('heading').textContent = privateView ? '创始人私聊' : '桌上对话';
  byId('scope').textContent = privateView ? '仅自己可见' : '拾页工作室 × 栖木资本';
  byId('private').hidden = !privateView;
  byId('table').hidden = privateView;
  byId('choices').hidden = !pending;
  byId('receipt').hidden = pending;
  byId('receipt-text').textContent = room.decision === 'approved' ? '已分享给栖木资本' : '本次已选择暂不分享';
  byId('navigation').hidden = !room.is_founder;
  const link = byId('switch-view');
  link.href = privateView ? '#table' : '#private';
  link.textContent = privateView ? '返回桌上对话' : '查看创始人私聊';
  link.hidden = !privateView && pending;
  byId('private-invite').hidden = !room.is_founder || !pending;
  byId('next').hidden = pending;
  byId('composer').hidden = !(room.is_founder && room.turns.at(-1)?.investor);
  byId('send').disabled = busy || !byId('draft').value.trim();
  for (const id of ['approve','deny','next']) byId(id).disabled = busy;
  if (!privateView) drawTable();
}
async function request(path, payload) {
  const options = {cache:'no-store'};
  if (payload) Object.assign(options, {method:'POST', headers:{'Content-Type':'application/json','X-Workspace-Action':'1'},
    body:JSON.stringify(payload)});
  const response = await fetch('/workspace/cohort-' + path, options);
  if (!response.headers.get('content-type')?.includes('application/json')) throw Error('无法读取本工作台，请检查连接。');
  const result = await response.json();
  if (!response.ok) throw Error(result.error || '操作未完成。');
  return result;
}
function showError(message = '') {
  byId('error').textContent = message;
  byId('error').hidden = !message;
  byId('reconnect').hidden = !message;
}
function schedule() {
  clearTimeout(timer);
  if (!document.hidden && session && !busy) timer = setTimeout(load, room?.turns.at(-1)?.investor === null && !room.turns.at(-1).error ? 750 : 4500);
}
function accept(result, view) {
  const changing = result.id !== session;
  if (changing && session) {
    byId('draft').value = '';
    pendingMessage = null;
  }
  session = result.id;
  const url = new URL(location.href);
  url.searchParams.delete('entry');
  url.searchParams.set('session', session);
  if (view) url.hash = view;
  if (!result.is_founder && url.hash === '#private') url.hash = 'table';
  if (url.href !== location.href) history.replaceState(null, '', url);
  const changed = JSON.stringify(room) !== JSON.stringify(result);
  room = result;
  if (changed || view) draw();
}
async function load() {
  if (busy) return;
  const revision = ++version;
  try {
    const result = session ? await request('session?id=' + encodeURIComponent(session)) : await request('open', {entry:params.get('entry')});
    if (revision !== version) return;
    accept(result);
    showError();
  } catch (error) {
    if (revision === version) showError(error.message);
  } finally {
    if (revision === version) { byId('loading').hidden = true; schedule(); }
  }
}
async function mutate(op, fields, view) {
  if (!room || busy) return false;
  busy = true;
  version++;
  clearTimeout(timer);
  showError();
  draw();
  try {
    accept(await request(op, {id:session,...fields}), view);
    return true;
  } catch (error) {
    showError(error.message);
    return false;
  } finally {
    busy = false;
    draw();
    schedule();
  }
}
byId('approve').onclick = () => mutate('decide', {decision:'approved'}, 'table');
byId('deny').onclick = () => mutate('decide', {decision:'declined'}, 'private');
byId('to-private').onclick = () => { location.hash = 'private'; };
byId('to-table').onclick = () => { location.hash = 'table'; };
byId('next').onclick = () => mutate('next', {}, 'private');
byId('reconnect').onclick = load;
byId('draft').oninput = () => { byId('send').disabled = busy || !byId('draft').value.trim(); };
byId('composer').onsubmit = async event => {
  event.preventDefault();
  const draft = byId('draft'), text = draft.value.trim();
  if (!text) return;
  if (pendingMessage?.text !== text) pendingMessage = {text, request_id:crypto.randomUUID()};
  if (await mutate('send', pendingMessage, 'table')) {
    if (draft.value.trim() === text) draft.value = '';
    pendingMessage = null;
    byId('send').disabled = !draft.value.trim();
  }
};
window.addEventListener('hashchange', draw);
if (location.protocol === 'file:') {
  byId('home').href = './index.html';
  byId('loading').textContent = '第二桌由工作台查询数据并生成投资人的回复。';
  const link = element('a', '进入本机工作台的第二桌');
  link.href = 'http://127.0.0.1:18794/venue/desk-2';
  byId('loading').after(link);
} else if (!session && !params.get('entry')) {
  location.replace('/venue/desk-2' + location.hash);
} else {
  document.addEventListener('visibilitychange', () => {
    clearTimeout(timer);
    if (!document.hidden) load();
  });
  load();
}
