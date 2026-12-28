// v7 好友卡（零自有服务器路线 A）：口令互加 + MC 原生 Server List Ping 实时看好友开没开服。
// 分层职责：本文件只管好友状态、接口与 DOM 结构；视觉样式全部在 css/v7/09-pcl-clean.css 的 .vfr-* 区块；
// 图标统一通过 icon() 引用 web/js/icons/icons.js 的 sprite，不在本文件内写 SVG 图形。
import { apiGet, apiPost, esc, toast, icon } from './01-core-state.js';
import { mountIconSprite } from '../icons/icons.js';
import { askConfirm } from './08-dialogs.js';
import { animateFold } from './22-smooth-folds.js';

const DEFAULT_HINT = '把朋友发的整段话直接粘进来也能认出地址 · 只有局域网地址的好友，需要你在同一 Wi-Fi 下才能连';

const F = {
  bound: false,
  loaded: false,
  friends: [],
  my: null,
  states: {},
  whiteList: false,
  serverRunning: false,
  addOpen: false, addBusy: false, addErr: '',
  myOpen: false, myCopyBusy: false, mySaveBusy: false, myErr: '',
  editingId: '', wlOpenId: '', wlBusyId: '',
  editDraft: {}, wlDraft: {},
  rowMap: new Map(),          // fid -> 持久行 DOM（轮询与状态变化不替换行节点）
  probing: false,
  lastProbeAt: 0,
  timer: null,
};

const el = (id) => document.getElementById(id);

async function copyText(text) {
  if (!text) return false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) await navigator.clipboard.writeText(text);
    else {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.cssText = 'position:fixed;opacity:0;pointer-events:none';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    return true;
  } catch (_) {
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.cssText = 'position:fixed;opacity:0;pointer-events:none';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      ta.remove();
      return ok;
    } catch (__) { return false; }
  }
}

function onInvitePage() {
  const v = el('view-invite');
  return !!(v && v.classList.contains('is-active')) && !document.hidden;
}

export function initFriendsCard() {
  if (!ensureBound()) return;
  refreshMyCodeSilent();
  if (!F.timer) {
    F.timer = setInterval(() => {
      if (!onInvitePage()) return;
      const now = Date.now();
      if (now - F.lastProbeAt > 15000) probeNow(false);
      if (now - (F.lastSnapAt || 0) > 12000) refreshSnapshot();
    }, 3000);
    document.addEventListener('visibilitychange', () => {
      if (onInvitePage() && Date.now() - F.lastProbeAt > 8000) probeNow(false);
    });
  }
}

export function syncFriendsCard(force = false) {
  if (!ensureBound()) return;
  refreshSnapshot();
  if (force) {
    probeNow(false);
    refreshMyCodeSilent();
  }
}

// 静默获取已选樱花隧道的云端固定地址：只更新横条文字，绝不碰剪贴板与 toast
let _myCodeInflight = null;
function refreshMyCodeSilent() {
  if (F.myCopyBusy) return;
  if (_myCodeInflight) return _myCodeInflight;
  if (Date.now() - (F.myCodeAt || 0) < 8000) return;
  _myCodeInflight = (async () => {
    try {
      const r = await apiPost('/api/friends/my-code', {});
      if (r && r.ok && r.my) {
        F.my = r.my;
        F.myCodeAt = Date.now();
        renderMyBar();
      }
    } catch (_) {
      // 静默失败：保留快照里的当前地址，不打扰用户
    } finally {
      _myCodeInflight = null;
    }
  })();
  return _myCodeInflight;
}

async function refreshSnapshot() {
  try {
    const snap = await apiGet('/api/friends');
    if (snap && snap.ok) { F.lastSnapAt = Date.now(); applySnapshot(snap); }
  } catch (_) {
    // 后端短暂繁忙不弹报错打扰用户，下一次轮询自愈
  }
}

function mergeStates(states) {
  if (!states || typeof states !== 'object') return;
  for (const [fid, st] of Object.entries(states)) {
    if (!st) continue;
    // 已有更完整的实时结果时，不拿快照里「尚未探测 pending」覆盖掉在线状态造成闪烁
    const cur = F.states[fid];
    if (st.pending && cur && typeof cur.online === 'boolean') continue;
    F.states[fid] = st;
  }
}

function applySnapshot(snap) {
  F.loaded = true;
  F.friends = Array.isArray(snap.friends) ? snap.friends : [];
  // 若刚拿到更新的 /my-code 结果，8 秒内不被较早发出的普通快照覆盖回去，防地址闪跳
  if (!(F.my && Date.now() - (F.myCodeAt || 0) < 8000)) F.my = snap.my || null;
  F.whiteList = !!snap.white_list;
  F.serverRunning = !!snap.server_running;
  mergeStates(snap.states);
  renderSub();
  renderMyBar();
  renderAddFoldVisual();
  renderMyFoldVisual();
  reconcileRows();
  updateAllRowStatuses();
}

function renderSub() {
  const sub = el('vfr-sub');
  if (!sub) return;
  const n = F.friends.length;
  const txt = n
    ? `已加 ${n} 位好友 · 打开本页每 15 秒自动看一次谁在开服，不用服务器`
    : '加一次口令互加好友，之后谁在开服、几个人在线一眼看到（不用服务器）';
  if (sub.textContent !== txt) sub.textContent = txt;
}

// ---------------------------------------------------------------------------
// 我的名片横条与编辑折叠（只改文字与按钮 disabled，绝不替换节点）
// ---------------------------------------------------------------------------

function renderMyBar() {
  const nameEl = el('vfr-my-name');
  const addrEl = el('vfr-my-addr');
  const hintEl = el('vfr-my-hint');
  const btn = el('vfr-btn-copy-my');
  const my = F.my || {};
  if (!nameEl || !addrEl || !hintEl || !btn) return;

  const nm = my.nickname || '我的服务器';
  if (nameEl.textContent !== nm) nameEl.textContent = nm;
  const addr = my.address || '';
  if (addrEl.hidden !== !addr) addrEl.hidden = !addr;
  if (addr && addrEl.textContent !== addr) addrEl.textContent = addr;

  let hint = my.source_label || '';
  let cls = 'vfr-my-hint';
  if (!addr) {
    hint = '先在上方登录樱花或开启隧道，再点「复制我的口令」';
    cls += ' is-warn';
  } else if (my.scope === 'lan') {
    hint = '局域网地址 · 仅同一 Wi-Fi 的朋友可连（异地请先开上方隧道）';
    cls += ' is-lan';
  } else if (my.tunnel_running) {
    cls += ' is-ok';
  } else {
    cls += ' is-muted';
  }
  if (hintEl.className !== cls) hintEl.className = cls;
  if (hintEl.textContent !== hint) hintEl.textContent = hint;
  btn.disabled = !!F.myCopyBusy;
  btn.title = addr ? '复制带地址的 PSL 好友口令，发给朋友即可互加' : '登录樱花或开启隧道后即可复制';
}

function setMyOpen(open, focus = false) {
  F.myOpen = !!open;
  F.myErr = '';
  renderMyFoldVisual();
  const prefill = () => {
    const nick = el('vfr-my-nick');
    const mid = el('vfr-my-mcid');
    if (nick) nick.value = (F.my && F.my.nickname) || '';
    if (mid) mid.value = (F.my && F.my.mc_id) || '';
  };
  if (F.myOpen) prefill();
  animateFold(el('vfr-my-fold'), F.myOpen, (F.myOpen && focus) ? { onDone: () => { const i = el('vfr-my-nick'); if (i) i.focus(); } } : {});
}

function renderMyFoldVisual() {
  const btn = el('vfr-btn-edit-my');
  if (btn) {
    btn.classList.toggle('is-active', F.myOpen);
    btn.setAttribute('aria-expanded', F.myOpen ? 'true' : 'false');
  }
  const err = el('vfr-my-err');
  if (err && err.textContent !== F.myErr) err.textContent = F.myErr;
}

async function doCopyMyCode() {
  if (F.myCopyBusy) return;
  F.myCopyBusy = true;
  renderMyBar();
  try {
    // 点击时强制从云端刷新一次已选樱花隧道的固定地址（隧道没开也能拿到固定公网地址）
    const r = await apiPost('/api/friends/my-code', {});
    const my = r && r.my;
    if (my) { F.my = my; renderMyBar(); }
    if (!my || !my.code) {
      toast('还没有可分享的地址：先在上方登录樱花（隧道没开也能取固定地址）或开启隧道', 'warn');
      return;
    }
    const msg = buildMyShareText(my);
    const ok = await copyText(msg);
    if (ok) toast('我的口令已复制，直接发给朋友粘进他的「好友」页就能互加', 'ok', 3600);
    else toast('自动复制失败，请手动复制：' + my.code, 'error');
  } catch (e) {
    toast('获取我的口令失败：' + ((e && e.message) || e), 'error');
  } finally {
    F.myCopyBusy = false;
    renderMyBar();
  }
}

function buildMyShareText(my) {
  const addr = my.address || '';
  const head = my.scope === 'lan'
    ? `来和我一起 MC！同一 Wi-Fi 地址：${addr}`
    : `来和我一起 MC！服务器地址：${addr}`;
  return `${head}\n如果你也装了 PSL，打开「邀请联机 → 好友」点「加好友」，把这段话整段粘进去就能加我为好友：\n${my.code}`;
}

async function saveMyProfile() {
  if (F.mySaveBusy) return;
  const nick = (el('vfr-my-nick')?.value || '').trim();
  const mid = (el('vfr-my-mcid')?.value || '').trim();
  F.mySaveBusy = true;
  try {
    const r = await apiPost('/api/friends/profile', { nickname: nick, mc_id: mid });
    if (!r || !r.ok) {
      F.myErr = (r && r.error) || '保存失败';
      renderMyFoldVisual();
      return;
    }
    F.my = r.my || F.my;
    F.myErr = '';
    renderMyBar();
    setMyOpen(false);
    toast(r.message || '我的名片已保存', 'ok');
  } catch (e) {
    F.myErr = (e && e.message) || '保存失败';
    renderMyFoldVisual();
  } finally {
    F.mySaveBusy = false;
  }
}

// ---------------------------------------------------------------------------
// 加好友折叠（一个输入框通吃口令 / 地址 / 整段文字）
// ---------------------------------------------------------------------------

function setAddOpen(open, focus = false) {
  F.addOpen = !!open;
  if (!open) {
    F.addErr = '';
  }
  renderAddFoldVisual();
  animateFold(el('vfr-add-fold'), F.addOpen, (F.addOpen && focus) ? { onDone: () => { const i = el('vfr-add-input'); if (i) i.focus(); } } : {});
}

function renderAddFoldVisual() {
  const btn = el('vfr-btn-add');
  if (btn) {
    btn.classList.toggle('is-active', F.addOpen);
    btn.setAttribute('aria-expanded', F.addOpen ? 'true' : 'false');
  }
  const hint = el('vfr-add-hint');
  if (hint) {
    const txt = F.addErr || DEFAULT_HINT;
    if (hint.textContent !== txt) hint.textContent = txt;
    hint.classList.toggle('is-err', !!F.addErr);
  }
  const submit = el('vfr-btn-do-add');
  if (submit) submit.disabled = F.addBusy;
}

async function doAddFriend() {
  if (F.addBusy) return;
  const inp = el('vfr-add-input');
  const text = (inp?.value || '').trim();
  if (!text) {
    F.addErr = '先粘贴朋友发给你的好友口令或地址';
    renderAddFoldVisual();
    inp?.focus();
    return;
  }
  F.addBusy = true;
  F.addErr = '';
  renderAddFoldVisual();
  try {
    const r = await apiPost('/api/friends/add', { text });
    if (!r || !r.ok) {
      F.addErr = (r && r.error) || '没认出这串内容，请让对方点「复制我的口令」重新发一次';
      renderAddFoldVisual();
      inp?.focus();
      inp?.select();
      return;
    }
    if (inp) inp.value = '';
    F.addErr = '';
    setAddOpen(false);
    if (r.snapshot) applySnapshot(r.snapshot);
    toast(r.message || '已添加好友', 'ok');
    probeNow(false);
  } catch (e) {
    F.addErr = (e && e.message) || '添加失败，请稍后重试';
    renderAddFoldVisual();
    inp?.focus();
  } finally {
    F.addBusy = false;
    renderAddFoldVisual();
  }
}

// ---------------------------------------------------------------------------
// 好友列表：行节点按结构签名复用，轮询只原地改状态文字
// ---------------------------------------------------------------------------

function rowSig(f) {
  return JSON.stringify([f.id, f.name, f.mc_id, f.address, f.scope, F.whiteList]);
}

function avatarText(f) {
  const name = String(f.name || '').trim();
  const host = String(f.host || '').replace(/^\[|\]$/g, '');
  const addr = String(f.address || '').trim();
  const unnamed = !name || name === addr || name === host || name === `${host}:${f.port}`;
  if (unnamed) {
    if (/^\d+\.\d+\.\d+\.\d+$/.test(host) || host.includes(':')) return 'IP';
    return (host.split('.')[0] || '友').slice(0, 1).toUpperCase();
  }
  return name.slice(0, 1);
}

function buildRow(f) {
  const row = document.createElement('div');
  row.className = 'vfr-row';
  row.dataset.fid = f.id;
  row.__sig = rowSig(f);
  const fid = esc(f.id);
  const avTxt = avatarText(f);
  const wlBtn = `<button type="button" class="vfr-btn-sm vfr-wl-btn" data-vfr-act="wl" data-fid="${fid}"${F.whiteList ? '' : ' hidden'} title="${f.mc_id ? '把 ' + esc(f.mc_id) + ' 加入本服白名单' : '输入他的游戏 ID 加入白名单'}">加白</button>`;
  row.innerHTML = `
    <div class="vfr-row-top">
      <div class="vfr-avatar${avTxt.length > 1 ? ' av-sm' : ''}" aria-hidden="true">${esc(avTxt)}</div>
      <div class="vfr-rmain">
        <div class="vfr-rline1">
          <span class="vfr-rname" title="${esc(f.name)}">${esc(f.name)}</span>
          <span class="vfr-status is-pending" data-role="status">查询中</span>
        </div>
        <div class="vfr-rline2">
          <span class="vfr-raddr">${esc(f.address)}</span>
          <span class="vfr-rmeta" data-role="meta"></span>
        </div>
      </div>
      <div class="vfr-racts">
        <button type="button" class="vfr-btn-sm" data-vfr-act="copy-faddr" data-fid="${fid}" title="复制地址，到 MC 多人游戏粘贴">复制地址</button>
        ${wlBtn}
        <button type="button" class="vfr-icon-btn-sm" data-vfr-act="toggle-edit" data-fid="${fid}" title="改备注 / 游戏 ID" aria-label="改备注或游戏 ID">${icon('edit', 'gf-icon')}</button>
        <button type="button" class="vfr-icon-btn-sm is-danger" data-vfr-act="remove" data-fid="${fid}" title="移除好友" aria-label="移除好友">${icon('trash', 'gf-icon')}</button>
      </div>
    </div>
    <div class="vfr-subfold" data-role="edit-fold" data-fold-open="0" style="height:0px;overflow:hidden" inert>
      <div class="vfr-subfold-inner">
        <div class="vfr-sub-form">
          <input type="text" class="vfr-input vfr-input-sm" data-role="edit-name" maxlength="24" placeholder="备注昵称" value="${esc(f.name)}" autocomplete="off" />
          <input type="text" class="vfr-input vfr-input-sm" data-role="edit-mcid" maxlength="16" placeholder="游戏 ID（选填，加白用）" value="${esc(f.mc_id)}" autocomplete="off" spellcheck="false" />
          <button type="button" class="vfr-btn-sm" data-vfr-act="edit-save" data-fid="${fid}">保存</button>
          <button type="button" class="vfr-btn-ghost-sm" data-vfr-act="edit-cancel" data-fid="${fid}">取消</button>
        </div>
        <div class="vfr-inline-err" data-role="edit-err"></div>
      </div>
    </div>
    <div class="vfr-subfold" data-role="wl-fold" data-fold-open="0" style="height:0px;overflow:hidden" inert>
      <div class="vfr-subfold-inner">
        <div class="vfr-sub-form">
          <input type="text" class="vfr-input vfr-input-sm" data-role="wl-name" maxlength="16" placeholder="填他的 MC 游戏 ID（加白名单用）" autocomplete="off" spellcheck="false" />
          <button type="button" class="vfr-btn-sm vfr-btn-sm-primary" data-vfr-act="wl-submit" data-fid="${fid}">确认加白</button>
          <button type="button" class="vfr-btn-ghost-sm" data-vfr-act="wl-cancel" data-fid="${fid}">取消</button>
        </div>
        <div class="vfr-inline-err" data-role="wl-err"></div>
      </div>
    </div>`;
  return row;
}

function reconcileRows() {
  const list = el('vfr-list');
  if (!list) return;

  if (!F.friends.length) {
    F.rowMap.clear();
    if (!list.querySelector('.vfr-empty')) {
      list.innerHTML = `<div class="vfr-empty">还没有好友。点上方「复制我的口令」发给朋友互加，或点右上「+ 加好友」粘贴他的口令。</div>`;
    }
    return;
  }
  const empty = list.querySelector('.vfr-empty');
  if (empty) empty.remove();

  const wanted = new Set(F.friends.map((f) => f.id));
  for (const [fid, row] of Array.from(F.rowMap.entries())) {
    if (!wanted.has(fid)) {
      row.remove();
      F.rowMap.delete(fid);
    }
  }

  F.friends.forEach((f, idx) => {
    let row = F.rowMap.get(f.id);
    if (!row) {
      row = buildRow(f);
      F.rowMap.set(f.id, row);
    } else {
      // 行节点终身复用：昵称、地址、mc_id 或白名单开关变化都只原地更新文字与属性，绝不替换行节点
      row.__sig = rowSig(f);
      const av = row.querySelector('.vfr-avatar');
      const avTxt = avatarText(f);
      if (av) {
        if (av.textContent !== avTxt) av.textContent = avTxt;
        av.classList.toggle('av-sm', avTxt.length > 1);
      }
      const nm = row.querySelector('.vfr-rname');
      if (nm) {
        if (nm.textContent !== f.name) nm.textContent = f.name;
        if (nm.title !== f.name) nm.title = f.name;
      }
      const ad = row.querySelector('.vfr-raddr');
      if (ad && ad.textContent !== f.address) ad.textContent = f.address;
      const wb = row.querySelector('.vfr-wl-btn');
      if (wb) {
        if (wb.hidden !== !F.whiteList) wb.hidden = !F.whiteList;
        const wt = f.mc_id ? `把 ${f.mc_id} 加入本服白名单` : '输入他的游戏 ID 加入白名单';
        if (wb.title !== wt) wb.title = wt;
      }
    }
    const cur = list.children[idx];
    if (cur !== row) list.insertBefore(row, cur || null);
  });
}

function updateRowStatus(f, row) {
  const badge = row.querySelector('[data-role="status"]');
  const meta = row.querySelector('[data-role="meta"]');
  if (!badge || !meta) return;
  const st = F.states[f.id];
  let cls = 'vfr-status is-pending';
  let txt = '查询中';
  let tip = '';
  let metaTxt = '';

  if (st && st.online === true) {
    cls = 'vfr-status is-ok';
    txt = (st.players_max > 0) ? `在线 ${st.players_online}/${st.players_max} 人` : '在线';
    tip = [st.version, st.motd].filter(Boolean).join(' · ');
    const parts = [];
    if (st.latency_ms) parts.push(`延迟 ${st.latency_ms}ms`);
    if (st.version) parts.push(String(st.version).replace(/^Minecraft\s*/i, ''));
    if (Array.isArray(st.sample) && st.sample.length) parts.push('在玩：' + st.sample.slice(0, 3).join('、'));
    metaTxt = parts.length ? '· ' + parts.join(' · ') : '';
  } else if (st && st.online === false) {
    cls = 'vfr-status is-off';
    txt = '未开服';
    tip = st.reason || '对方服务器当前未开启';
    if (f.scope === 'lan') metaTxt = '· 仅同一 Wi-Fi 可连';
  } else if (st && st.reason && f.scope === 'lan') {
    metaTxt = '· 仅同一 Wi-Fi 可连';
  }

  if (badge.className !== cls) badge.className = cls;
  if (badge.textContent !== txt) badge.textContent = txt;
  if (badge.title !== tip) badge.title = tip;
  if (meta.textContent !== metaTxt) meta.textContent = metaTxt;
}

function updateAllRowStatuses() {
  for (const f of F.friends) {
    const row = F.rowMap.get(f.id);
    if (row) updateRowStatus(f, row);
  }
}

// ---------------------------------------------------------------------------
// 状态探测（手动强制 / 进入页面与定时缓存探测）
// ---------------------------------------------------------------------------

async function probeNow(force) {
  // 若已有探测在途，合并为「结束后立刻补跑一轮」的请求，绝不丢弃新好友首次状态查询
  if (F.probing) {
    F.probeQueued = true;
    F.probeQueuedForce = !!F.probeQueuedForce || !!force;
    return F.currentProbePromise;
  }
  const run = (async () => {
    F.probing = true;
    F.lastProbeAt = Date.now();
    const btn = el('vfr-btn-refresh');
    if (btn) { btn.classList.add('is-spinning'); btn.disabled = true; }
    try {
      const r = await apiPost('/api/friends/probe', { force: !!force });
      if (r && r.states) {
        mergeStates(r.states);
        updateAllRowStatuses();
      }
    } catch (_) {
      // 探测失败保留上一次状态，不闪红
    } finally {
      F.probing = false;
      F.currentProbePromise = null;
      if (btn) { btn.classList.remove('is-spinning'); btn.disabled = false; }
      if (F.probeQueued) {
        const nextForce = !!F.probeQueuedForce;
        F.probeQueued = false;
        F.probeQueuedForce = false;
        probeNow(nextForce);
      }
    }
  })();
  F.currentProbePromise = run;
  return run;
}

// ---------------------------------------------------------------------------
// 行内编辑、加白与删除
// ---------------------------------------------------------------------------

function closeOtherSubfolds(exceptFid, keepKind) {
  for (const [fid, row] of F.rowMap.entries()) {
    const isKeep = (fid === exceptFid);
    if (!isKeep || keepKind !== 'edit') {
      const ef = row.querySelector('[data-role="edit-fold"]');
      if (ef && ef.dataset.foldOpen === '1') animateFold(ef, false);
    }
    if (!isKeep || keepKind !== 'wl') {
      const wf = row.querySelector('[data-role="wl-fold"]');
      if (wf && wf.dataset.foldOpen === '1') animateFold(wf, false);
    }
  }
  if (!exceptFid || keepKind !== 'edit') F.editingId = '';
  if (!exceptFid || keepKind !== 'wl') F.wlOpenId = '';
}

function toggleRowEdit(fid) {
  const row = F.rowMap.get(fid);
  const f = F.friends.find((x) => x.id === fid);
  if (!row || !f) return;
  const fold = row.querySelector('[data-role="edit-fold"]');
  const willOpen = !(fold && fold.dataset.foldOpen === '1');
  closeOtherSubfolds(willOpen ? fid : '', willOpen ? 'edit' : '');
  if (willOpen) {
    F.editingId = fid;
    const nm = row.querySelector('[data-role="edit-name"]');
    const mid = row.querySelector('[data-role="edit-mcid"]');
    delete F.editDraft[fid];
    if (nm) nm.value = f.name || '';
    if (mid) mid.value = f.mc_id || '';
    animateFold(fold, true, { onDone: () => { if (row.isConnected && F.editingId === fid) { const i = row.querySelector('[data-role="edit-name"]'); if (i) i.focus(); } } });
  } else {
    F.editingId = '';
    animateFold(fold, false);
  }
}

async function saveRowEdit(fid) {
  const row = F.rowMap.get(fid);
  if (!row) return;
  const name = row.querySelector('[data-role="edit-name"]')?.value || '';
  const mc_id = row.querySelector('[data-role="edit-mcid"]')?.value || '';
  const errEl = row.querySelector('[data-role="edit-err"]');
  try {
    const r = await apiPost('/api/friends/update', { id: fid, name, mc_id });
    if (!r || !r.ok) {
      if (errEl) errEl.textContent = (r && r.error) || '保存失败';
      return;
    }
    delete F.editDraft[fid];
    F.editingId = '';
    if (r.snapshot) applySnapshot(r.snapshot);
    animateFold(row.querySelector('[data-role="edit-fold"]'), false);
    toast(r.message || '已保存', 'ok');
  } catch (e) {
    if (errEl) errEl.textContent = (e && e.message) || '保存失败';
  }
}

async function doWhitelist(fid, typedName) {
  const f = F.friends.find((x) => x.id === fid);
  if (!f || F.wlBusyId) return;
  F.wlBusyId = fid;
  try {
    const name = (typedName || f.mc_id || '').trim();
    const r = await apiPost('/api/players/whitelist', { name });
    if (!r || !r.ok) {
      const msg = (r && r.error) || '加白失败';
      if (r && r.already) toast(msg, 'warn');
      else {
        const errEl = F.rowMap.get(fid)?.querySelector('[data-role="wl-err"]');
        if (errEl && F.wlOpenId === fid) errEl.textContent = msg;
        else toast(msg, 'error');
      }
      return;
    }
    toast(r.msg || '已加入白名单', 'ok', 3800);
    // 若这次手工填了游戏 ID，顺手记到好友名片里，下次一键加白不用再填（行节点原地更新不替换）
    if (!f.mc_id && name) {
      try {
        const ur = await apiPost('/api/friends/update', { id: f.id, name: f.name, mc_id: name });
        if (ur && ur.ok && ur.snapshot) applySnapshot(ur.snapshot);
      } catch (_) {}
    }
    closeRowWl(fid);
  } catch (e) {
    toast('加白失败：' + ((e && e.message) || e), 'error');
  } finally {
    F.wlBusyId = '';
  }
}

function closeRowWl(fid) {
  const row = F.rowMap.get(fid);
  const fold = row?.querySelector('[data-role="wl-fold"]');
  if (fold) animateFold(fold, false);
  if (F.wlOpenId === fid) F.wlOpenId = '';
}

function handleWlAction(fid) {
  const f = F.friends.find((x) => x.id === fid);
  const row = F.rowMap.get(fid);
  if (!f || !row) return;
  if (f.mc_id) { doWhitelist(fid, f.mc_id); return; }
  const fold = row.querySelector('[data-role="wl-fold"]');
  const willOpen = !(fold && fold.dataset.foldOpen === '1');
  closeOtherSubfolds(willOpen ? fid : '', willOpen ? 'wl' : '');
  if (willOpen) {
    F.wlOpenId = fid;
    const inp = row.querySelector('[data-role="wl-name"]');
    delete F.wlDraft[fid];
    if (inp) inp.value = '';
    const errEl = row.querySelector('[data-role="wl-err"]');
    if (errEl) errEl.textContent = '';
    animateFold(fold, true, { onDone: () => { if (row.isConnected && F.wlOpenId === fid) { const i = row.querySelector('[data-role="wl-name"]'); if (i) i.focus(); } } });
  } else {
    F.wlOpenId = '';
    animateFold(fold, false);
  }
}

async function confirmRemove(fid) {
  const f = F.friends.find((x) => x.id === fid);
  if (!f) return;
  const ok = await askConfirm({
    title: '移除这位好友？',
    message: `将把「${f.name}」从你的好友列表移除。只删你自己电脑里的记录，对方不会收到通知。\n\n好友地址：${f.address}`,
    okText: '移除好友',
    cancelText: '保留',
    tone: 'danger',
  });
  if (!ok) return;
  try {
    const r = await apiPost('/api/friends/remove', { id: fid });
    if (r && r.ok) {
      if (F.editingId === fid) F.editingId = '';
      if (F.wlOpenId === fid) F.wlOpenId = '';
      if (r.snapshot) applySnapshot(r.snapshot);
      toast(r.message || '已移除好友', 'ok');
    }
  } catch (e) {
    toast('移除失败：' + ((e && e.message) || e), 'error');
  }
}

// ---------------------------------------------------------------------------
// 事件绑定（只绑在 #vfr-card 自身一次，委托冒泡，不碰 document 级导航委托）
// ---------------------------------------------------------------------------

function ensureBound() {
  mountIconSprite();
  const card = el('vfr-card');
  if (!card) return false;
  if (F.bound) return true;
  F.bound = true;

  card.addEventListener('click', (e) => {
    const t = e.target;
    if (!t || !t.closest) return;
    if (t.closest('#vfr-btn-add')) { setAddOpen(!F.addOpen, true); return; }
    if (t.closest('#vfr-btn-do-add')) { doAddFriend(); return; }
    if (t.closest('#vfr-btn-refresh')) { probeNow(true); return; }
    if (t.closest('#vfr-btn-copy-my')) { doCopyMyCode(); return; }
    if (t.closest('#vfr-btn-edit-my')) { setMyOpen(!F.myOpen, true); return; }

    const btn = t.closest('[data-vfr-act]');
    if (!btn) return;
    const act = btn.dataset.vfrAct;
    const fid = btn.dataset.fid || '';
    if (act === 'cancel-my') { setMyOpen(false); }
    else if (act === 'save-my') { saveMyProfile(); }
    else if (act === 'copy-faddr') {
      const f = F.friends.find((x) => x.id === fid);
      if (!f) return;
      copyText(f.address).then((ok) => {
        if (ok) toast(`已复制 ${f.address}，到 MC 多人游戏 → 直接连接粘贴`, 'ok', 3600);
        else toast('复制失败，地址是：' + f.address, 'error');
      });
    } else if (act === 'toggle-edit') { toggleRowEdit(fid); }
    else if (act === 'edit-save') { saveRowEdit(fid); }
    else if (act === 'edit-cancel') {
      const row = F.rowMap.get(fid);
      const fold = row?.querySelector('[data-role="edit-fold"]');
      if (fold) animateFold(fold, false);
      if (F.editingId === fid) F.editingId = '';
    } else if (act === 'wl') { handleWlAction(fid); }
    else if (act === 'wl-submit') {
      const inp = F.rowMap.get(fid)?.querySelector('[data-role="wl-name"]');
      doWhitelist(fid, inp ? inp.value : '');
    } else if (act === 'wl-cancel') { closeRowWl(fid); }
    else if (act === 'remove') { confirmRemove(fid); }
  });

  card.addEventListener('input', (e) => {
    const t = e.target;
    if (!t) return;
    if (t.id === 'vfr-add-input' && F.addErr) {
      F.addErr = '';
      renderAddFoldVisual();
    }
    if (t.id === 'vfr-my-nick' || t.id === 'vfr-my-mcid') {
      if (F.myErr) { F.myErr = ''; renderMyFoldVisual(); }
    }
    const row = t.closest?.('.vfr-row');
    const fid = row?.dataset?.fid;
    if (!fid) return;
    if (t.dataset.role === 'edit-name' || t.dataset.role === 'edit-mcid') {
      const nm = row.querySelector('[data-role="edit-name"]')?.value || '';
      const mid = row.querySelector('[data-role="edit-mcid"]')?.value || '';
      F.editDraft[fid] = { name: nm, mc_id: mid };
      const errEl = row.querySelector('[data-role="edit-err"]');
      if (errEl && errEl.textContent) errEl.textContent = '';
    } else if (t.dataset.role === 'wl-name') {
      F.wlDraft[fid] = t.value || '';
      const errEl = row.querySelector('[data-role="wl-err"]');
      if (errEl && errEl.textContent) errEl.textContent = '';
    }
  });

  card.addEventListener('keydown', (e) => {
    const t = e.target;
    if (!t || !t.id && !t.dataset) return;
    if (e.key === 'Enter' && !e.shiftKey) {
      if (t.id === 'vfr-add-input') { e.preventDefault(); doAddFriend(); }
      else if (t.id === 'vfr-my-nick' || t.id === 'vfr-my-mcid') { e.preventDefault(); saveMyProfile(); }
      else if (t.dataset.role === 'edit-name' || t.dataset.role === 'edit-mcid') {
        e.preventDefault();
        const fid = t.closest('.vfr-row')?.dataset?.fid;
        if (fid) saveRowEdit(fid);
      } else if (t.dataset.role === 'wl-name') {
        e.preventDefault();
        const fid = t.closest('.vfr-row')?.dataset?.fid;
        if (fid) doWhitelist(fid, t.value || '');
      }
    } else if (e.key === 'Escape') {
      if (t.id === 'vfr-add-input') { setAddOpen(false); el('vfr-btn-add')?.focus(); }
      else if (t.id === 'vfr-my-nick' || t.id === 'vfr-my-mcid') { setMyOpen(false); el('vfr-btn-edit-my')?.focus(); }
      else {
        const fid = t.closest?.('.vfr-row')?.dataset?.fid;
        if (fid) {
          toggleCloseBothFor(fid);
          F.rowMap.get(fid)?.querySelector('[data-vfr-act="toggle-edit"]')?.focus();
        }
      }
    }
  });

  // 初始折叠态初始化（inert 与高度一致）
  animateFold(el('vfr-add-fold'), false, { immediate: true });
  animateFold(el('vfr-my-fold'), false, { immediate: true });
  return true;
}

function toggleCloseBothFor(fid) {
  const row = F.rowMap.get(fid);
  if (!row) return;
  const ef = row.querySelector('[data-role="edit-fold"]');
  const wf = row.querySelector('[data-role="wl-fold"]');
  if (ef && ef.dataset.foldOpen === '1') animateFold(ef, false);
  if (wf && wf.dataset.foldOpen === '1') animateFold(wf, false);
  if (F.editingId === fid) F.editingId = '';
  if (F.wlOpenId === fid) F.wlOpenId = '';
}

try { window.__vfrDebug = () => ({ friends: F.friends, states: F.states, my: F.my }); } catch (_) {}
