'use strict';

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
const output = new ChatReplyOutput(el('log'));
const thoughts = new ChatThoughtLog();
const complete = q => ['sent','declined'].includes(q.phase);
const privateRoom = () => room?.is_owner && location.hash === '#private';
const sharedFile = '家庭第 30 天回访对照表';
const names = {founder:'拾页 · 创业者 Agent', investor:'栖木 · 投资人 Agent', self:'栖木 · 投资人', owner:'拾页 · 创始人'};
const groups = {both:'首次改写故事、只看成品', edited:'首次改写故事', finished:'只看成品'};
let announced = '', lastView = '';

function message(role, content) {
  const row = element('li', '', role === 'self' ? 'line self' : 'line');
  const body = element('div', '', 'message-body');
  body.append(element('div', names[role], 'author'));
  if (typeof content === 'string') body.append(element('div', content, 'bubble'));
  else body.append(content);
  const face = element('span', '', 'avatar' + (role === 'self' ? ' self-face' : role === 'investor' ? ' investor' : ''));
  face.setAttribute('aria-hidden','true');
  row.append(face, body);
  return row;
}

function evidence(groups) {
  const details = element('details', '', 'evidence');
  const heading = document.createElement('summary');
  const icon = element('span', '', 'file-icon sheet-icon');
  icon.setAttribute('aria-hidden','true');
  heading.append(icon, element('span', sharedFile, 'evidence-title'),
    element('span', '查看', 'evidence-open'), element('span', '收起', 'evidence-close'));
  details.append(heading);
  const table = document.createElement('table');
  const head = table.createTHead().insertRow();
  for (const name of ['首次使用','家庭数','回访数','回访率']) head.append(element('th', name));
  const body = table.createTBody();
  for (const group of groups) {
    const line = body.insertRow();
    for (const value of [group.group,group.households,group.returned,group.rate + '%']) line.insertCell().textContent = value;
  }
  table.setAttribute('aria-label', sharedFile);
  details.append(table);
  return details;
}

function retryNotice(q, legacy = false) {
  const notice = element('li', q.error + ' ', 'notice');
  const retry = element('button', '重试', 'retry');
  retry.onclick = () => mutate('retry', {seq:q.seq, legacy});
  retry.disabled = busy;
  notice.append(retry);
  return notice;
}

function authorization(q) {
  const card = el('authorization').content.firstElementChild.cloneNode(true);
  card.querySelector('[data-question]').textContent = '栖木问：“' + q.text + '”';
  card.querySelector('[data-reason]').textContent = q.reason;
  card.querySelector('[data-range]').textContent = '首次使用分组：' + groups[q.group];
  const pending = q.phase === 'pending';
  card.querySelector('.actions').hidden = !pending;
  card.querySelector('.receipt').hidden = pending;
  card.querySelector('.receipt span').textContent = q.phase === 'declined' ? '本次暂不分享' :
    q.phase === 'sent' ? '已分享给栖木资本' : '已批准本次查询与分享';
  for (const [slot, decision] of [['allow-once','approved'],['deny','declined']]) {
    const button = card.querySelector('[data-slot="approval-card-' + slot + '"]');
    button.disabled = busy;
    button.onclick = () => mutate('decide', {seq:q.seq, decision});
  }
  return card;
}

function privateLines() {
  const lines = [];
  for (const q of room.questions.filter(q => q.group)) {
    lines.push(message('founder', authorization(q)));
    if (['retrieve','compose','sent'].includes(q.phase)) {
      const calls = [{kind:'search',label:'绘本家庭使用台账 · ' + groups[q.group]}];
      if (q.phase !== 'retrieve') calls.push({kind:'read',label:sharedFile},
        {tool:'DeepSeek',label:'将匿名统计整理为答复',error:q.error});
      if (q.phase === 'sent') calls.push({kind:'receipt',label:'栖木资本 · Agent 群聊'});
      if (q.error) calls.at(-1).error = q.error;
      lines.push(message('founder', thoughts.panel('share-' + q.seq, calls, q.phase !== 'sent' && !q.error,
        q.error ? '本次处理未完成' : q.phase === 'sent' ? '资料已送达' : '正在处理获准资料')));
      if (q.error) lines.push(retryNotice(q));
    }
  }
  return lines.length ? lines : [element('li','暂无授权请求','notice')];
}

function tableLines() {
  const lines = room.opening.map(m => message(m.role, m.text));
  const old = room.legacy;
  if (old) {
    lines.push(message('investor', old.question));
    if (old.summary) lines.push(message('founder', evidence(old.summary)));
    if (old.decision === 'declined') lines.push(element('li','创始人本次暂不分享回访数据。','notice'));
    for (const turn of old.turns) {
      if (turn.founder) lines.push(message('owner', turn.founder));
      if (turn.investor) lines.push(message('investor', turn.investor));
      if (turn.error && room.is_owner) lines.push(retryNotice(turn, true));
    }
  }
  for (const q of room.questions) {
    lines.push(message(q.opening ? 'investor' : 'self', q.text));
    if (q.phase === 'sent') {
      const bubble = element('div', '', 'bubble');
      bubble.append(output.text({seq:q.seq, text:q.answer}, q === room.questions.at(-1)));
      const content = document.createDocumentFragment();
      content.append(bubble);
      if (q.summary) content.append(evidence(q.summary));
      lines.push(message('founder', content));
    } else if (q.phase === 'declined') {
      lines.push(message('founder', '本次暂不分享回访数据。'));
    } else if (q.phase === 'assess') {
      lines.push(message('founder', thoughts.panel('assess-' + q.seq,
        [{tool:'DeepSeek',label:'核对问题与可申请的资料',error:q.error}], !q.error, q.error ? '资料判断未完成' : '正在判断需要哪些证据')));
      if (q.error) lines.push(retryNotice(q));
    } else {
      const notice = element('li', q.phase === 'pending' ? '已向创始人申请本次授权。' : '等待创业者 Agent 答复。', 'notice');
      if (q.error && room.is_owner) {
        const link = element('a', '前往私聊重试');
        link.href = '#private';
        notice.replaceChildren('资料处理未完成。', link);
      }
      lines.push(notice);
    }
  }
  output.seenSnapshot = true;
  return lines;
}

function unread(view, events, current) {
  const key = 'desk-two:' + session + ':' + view;
  const latest = events.at(-1)?.seq || 0;
  let seen = Number(localStorage.getItem(key) || 0);
  if (current && !document.hidden && latest > seen) {
    seen = latest;
    localStorage.setItem(key, String(seen));
  }
  const count = events.filter(q => q.seq > seen).length;
  const badge = el(view + '-unread');
  badge.hidden = !count;
  badge.textContent = count;
  badge.setAttribute('aria-label', count + ' 条未读');
  return count ? key + ':' + latest : '';
}

function draw() {
  if (!room) return;
  const privateView = privateRoom(), view = privateView ? 'private' : 'table';
  const last = room.questions.at(-1);
  const log = el('log');
  const follow = lastView !== view || log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  lastView = view;
  el('heading').textContent = privateView ? '创业者 Agent' : 'Agent 群聊';
  el('subtitle').textContent = privateView ? '拾页工作室 · 创始人私聊' : '拾页工作室 × 栖木资本';
  el('head-face').className = privateView ? 'avatar' : 'pair';
  for (const child of el('head-face').children) child.hidden = privateView;
  for (const button of document.querySelectorAll('[data-room]')) {
    button.hidden = button.dataset.room === 'private' && !room.is_owner;
    button.setAttribute('aria-current', String(button.dataset.room === view));
  }
  el('private-preview').textContent = room.questions.some(q=>q.phase === 'pending') ? '飞书 · 待处理的资料授权' : '创始人私聊';
  el('table-preview').textContent = last?.answer || last?.text || '拾页工作室 × 栖木资本';
  if (room.is_owner) {
    const privateAlert = unread('private', room.questions.filter(q => q.group), privateView);
    const groupAlert = unread('table', room.questions.filter(complete), !privateView);
    const alert = privateAlert || groupAlert;
    if (alert && announced !== alert && !document.hidden) {
      setNav(true);
      notificationNavOpen = true;
    }
    if (!document.hidden) announced = alert;
  }
  el('messages').replaceChildren(...(privateView ? privateLines() : tableLines()));
  el('next').hidden = !room.is_owner || (!last && !room.legacy) || (last && !complete(last));
  el('next').disabled = busy;
  el('composer').hidden = !room.is_owner || privateView;
  el('draft').disabled = !!last && !complete(last);
  el('send').disabled = busy || el('draft').disabled || !el('draft').value.trim();
  if (follow) log.scrollTop = log.scrollHeight;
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
  el('error').textContent = message;
  el('error-box').hidden = !message;
}
function schedule() {
  clearTimeout(timer);
  const working = room?.questions.some(q => ['assess','retrieve','compose','waiting'].includes(q.phase) && !q.error);
  if (!document.hidden && session && !busy) timer = setTimeout(load, working ? 750 : 4500);
}
function accept(result, view) {
  const changing = result.id !== session;
  if (changing && session) {
    el('draft').value = '';
    pendingMessage = null;
    output.reset();
    thoughts.reset();
    lastView = '';
  }
  session = result.id;
  const url = new URL(location.href);
  url.searchParams.delete('entry');
  url.searchParams.set('session', session);
  if (view) url.hash = view;
  if (!result.is_owner && url.hash === '#private') url.hash = 'table';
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
    if (revision === version) { el('loading').hidden = true; schedule(); }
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
for (const button of document.querySelectorAll('[data-room]')) {
  button.onclick = () => {
    setNav(false, true);
    location.hash = button.dataset.room;
  };
}
el('next').onclick = () => mutate('next', {}, 'table');
el('reconnect').onclick = load;
let beamTimer;
el('draft').oninput = () => {
  const draft = el('draft');
  el('send').disabled = busy || draft.disabled || !draft.value.trim();
  draft.style.height = 'auto';
  draft.style.height = Math.min(144, draft.scrollHeight) + 'px';
  el('typing-beam').dataset.state = 'running';
  clearTimeout(beamTimer);
  beamTimer = setTimeout(() => delete el('typing-beam').dataset.state, 700);
};
el('draft').onkeydown = event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    if (!el('send').disabled) el('composer').requestSubmit();
  }
};
el('composer').onsubmit = async event => {
  event.preventDefault();
  const draft = el('draft'), text = draft.value.trim();
  if (!text || busy || draft.disabled) return;
  if (pendingMessage?.text !== text) pendingMessage = {text, request_id:crypto.randomUUID()};
  if (await mutate('send', pendingMessage, 'table')) {
    if (draft.value.trim() === text) draft.value = '';
    pendingMessage = null;
    draft.style.height = '';
    el('send').disabled = true;
  }
};
window.addEventListener('hashchange', draw);
if (location.protocol === 'file:') {
  el('home').href = './index.html';
  el('loading').textContent = '进入工作台，向拾页提问并查看资料授权。';
  const link = element('a', '进入本机工作台的第二桌');
  link.href = 'http://127.0.0.1:18794/venue/desk-2';
  el('loading').after(link);
} else if (!session && !params.get('entry')) {
  location.replace('/venue/desk-2' + location.hash);
} else {
  document.addEventListener('visibilitychange', () => {
    clearTimeout(timer);
    if (!document.hidden) { draw(); load(); }
  });
  load();
}
