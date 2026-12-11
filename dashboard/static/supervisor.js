import {connectAudio, element as el, node, request} from './call-media.js';

const buttons = {
  lock: el('lock-button'), sound: el('alert-button'), talk: el('talk'), resume: el('resume-audio'),
};
const fmt = new Intl.DateTimeFormat('en-IN', {
  timeZone: 'Asia/Kolkata', hour: 'numeric', minute: '2-digit',
});
const visitFmt = new Intl.DateTimeFormat('en-IN', {
  timeZone: 'Asia/Kolkata', dateStyle: 'medium', timeStyle: 'short',
});
let key, staffName, data, timer, fingerprint, callConnection, audioStarting = false, audioEpoch = 0;
let view = 'live', filter = 'all', layout = 'grid', selectedId, detailEpoch = 0;
let alertContext, alerts = false, toastTimer;
let seenIncoming = new Set(), seenHandoffs = new Set();

function api(path, options = {}) {
  return request(path, {key, ...options});
}

function button(text, action, tone = '') {
  const control = node('button', text, 'button ' + tone);
  control.type = 'button';
  control.addEventListener('click', () => void action());
  return control;
}

function showToast(title, text, call) {
  el('toast-title').textContent = title;
  el('toast-text').textContent = text;
  el('toast-call').hidden = !call;
  el('toast-call').onclick = call ? () => openDetails(call) : null;
  el('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(hideToast, 8500);
}

function hideToast() {
  el('toast').hidden = true;
}

function connection(state, text) {
  el('connection').className = 'connection ' + state;
  el('connection-text').textContent = text;
}

function dateOf(stamp) {
  return new Date(stamp && /(?:Z|[+-]\d\d:\d\d)$/.test(stamp) ? stamp : stamp + '+05:30');
}

function visitDate(stamp) {
  return stamp && !Number.isNaN(dateOf(stamp).valueOf()) ? visitFmt.format(dateOf(stamp)) : '';
}

function duration(start, end) {
  const seconds = Math.max(0, Math.floor(((end ? dateOf(end) : Date.now()) - dateOf(start)) / 1000));
  if (!Number.isFinite(seconds)) return '';
  return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
}

function updateClock() {
  el('desk-clock').textContent = fmt.format(new Date()) + ' IST';
  document.querySelectorAll('[data-started]').forEach(label => {
    label.textContent = duration(label.dataset.started, label.dataset.ended);
  });
}

const needsHandoff = call => !call.ended_at &&
  (['requested', 'disconnected', 'accepted'].includes(call.handoff) || (call.escalated && call.handoff !== 'connected'));
const handling = call => !call.ended_at && !!call.room && !needsHandoff(call) && call.handoff !== 'connected';

function stateLabel(call) {
  if (call.ended_at) return 'Call ended';
  if (call.handoff === 'connected') return 'Staff on the line';
  if (call.handoff === 'accepted') return 'Staff joining';
  if (call.handoff === 'disconnected') return 'Staff disconnected';
  if (needsHandoff(call)) return call.urgency === 'EMERGENCY' ? 'Emergency handoff' : 'Nurse handoff requested';
  if (call.incoming || !call.room) return 'Incoming call';
  return call.phase === 'listening' ? 'Caller speaking' : 'AI handling';
}

function callReason(call) {
  if (!needsHandoff(call)) return '';
  return data?.tasks.find(task => task.journey_id === call.journey &&
    ['escalation', 'transfer'].includes(task.kind))?.reason || '';
}

function callCard(call) {
  const type = call.ended_at ? 'ended' : needsHandoff(call) ? 'handoff' : call.incoming || !call.room ? 'incoming' : '';
  const card = node('article', null, 'call-card ' + type);
  const kind = node('div', null, 'call-kind');
  kind.append(node('i'), node('span', stateLabel(call)));
  const content = node('div', null, 'call-content');
  const identity = node('div', null, 'identity');
  const subtitle = call.verified ? 'Patient ' + call.patient_id : call.incoming ? 'Connecting to Sahay' : 'Caller ' + call.id;
  const elapsed = node('span', duration(call.started_at, call.ended_at), 'duration');
  elapsed.dataset.started = call.started_at;
  if (call.ended_at) elapsed.dataset.ended = call.ended_at;
  identity.append(node('h3', subtitle), elapsed);
  content.append(identity);
  const meta = [call.verified ? 'Identity verified' : call.incoming || call.ended_at ? '' : 'Identity unverified',
    call.staff_name, (call.urgency && call.urgency !== 'ROUTINE') ? call.urgency.toLowerCase() : ''].filter(Boolean);
  if (meta.length) content.append(node('p', meta.join(' · '), 'call-meta'));
  const reason = callReason(call);
  if (reason) content.append(node('p', reason, 'call-reason'));
  if (call.write_status === 'unknown') content.append(node('p', 'Booking outcome needs review.', 'call-reason'));
  if (!call.incoming) {
    const actions = node('div', null, 'call-actions');
    if (!call.ended_at && call.room) {
      if (['requested', 'disconnected'].includes(call.handoff)) {
        const accept = button('Accept handoff', () => openAudio(call, 'staff'), 'urgent');
        accept.disabled = audioStarting;
        actions.append(accept);
      } else if (call.handoff === 'none') {
        const takeover = button('Take over', () => openAudio(call, 'staff'));
        takeover.disabled = audioStarting;
        actions.append(takeover);
      }
      const listen = button('Listen live', () => openAudio(call, 'monitor'));
      listen.disabled = audioStarting;
      actions.append(listen);
    }
    actions.append(button('Details', () => openDetails(call)));
    content.append(actions);
  }
  card.append(kind, content);
  return card;
}

function renderBoard() {
  if (!data) return;
  const live = data.calls.filter(call => !call.ended_at);
  const incoming = data.incoming.map(call => ({...call, incoming: true}));
  const handoffs = live.filter(needsHandoff);
  el('active-count').textContent = live.length;
  el('handoff-count').textContent = handoffs.length;
  el('incoming-count').textContent = incoming.length;
  el('staff-count').textContent = live.filter(call => call.handoff === 'connected').length;
  el('nav-handoffs').textContent = handoffs.length;
  el('nav-handoffs').hidden = handoffs.length === 0;
  el('view-title').textContent = {live: 'Live call monitor', handoffs: 'Nurse handoffs', recent: 'Recent calls'}[view];
  el('board-description').textContent = {
    live: 'Watch calls and join when a caller needs help.',
    handoffs: 'Review calls waiting for staff and reconnect dropped handoffs.',
    recent: 'Review completed calls and their audit trails.',
  }[view];
  el('tabs').hidden = view !== 'live';
  const calls = {
    live: {
      all: [...handoffs, ...incoming, ...live.filter(call => !needsHandoff(call))],
      handoff: handoffs, ai: live.filter(handling), incoming,
    }[filter],
    handoffs,
    recent: data.calls.filter(call => call.ended_at),
  }[view];
  const search = el('call-search').value.trim().toLowerCase();
  const visible = calls.filter(call => !search || [call.id, call.patient_id, call.staff_name, stateLabel(call), callReason(call)]
    .some(value => value?.toLowerCase().includes(search)));
  el('calls').classList.toggle('list', layout === 'list');
  el('calls').replaceChildren(...visible.map(callCard));
  if (!visible.length) {
    const empty = node('div', null, 'empty');
    const headline = search ? 'No matching calls' : view === 'recent' ? 'No completed calls' :
      view === 'handoffs' || filter === 'handoff' ? 'No handoffs waiting' : 'No calls in this view';
    empty.append(node('strong', headline));
    if (view === 'live' && filter === 'all' && !search) {
      empty.append(node('p', 'Calls appear here when a patient calls Sahay.'));
    }
    el('calls').append(empty);
  }
}

async function beep() {
  if (!alerts || !alertContext) return;
  try {
    await alertContext.resume();
    const now = alertContext.currentTime;
    const oscillator = alertContext.createOscillator();
    const gain = alertContext.createGain();
    oscillator.frequency.value = 590;
    gain.gain.setValueAtTime(.0001, now);
    gain.gain.exponentialRampToValueAtTime(.12, now + .04);
    gain.gain.exponentialRampToValueAtTime(.0001, now + .26);
    oscillator.connect(gain).connect(alertContext.destination);
    oscillator.start(now);
    oscillator.stop(now + .28);
  } catch { /* The visible handoff alert remains available. */ }
}

function updateBoard(board, announce = true) {
  const live = board.calls.filter(call => !call.ended_at);
  const pending = live.filter(call => needsHandoff(call) && call.handoff !== 'accepted');
  const newHandoff = pending.find(call => !seenHandoffs.has(call.id));
  const newIncoming = board.incoming.find(call => !seenIncoming.has(call.id));
  if (announce && newHandoff) {
    showToast('Nurse handoff', 'A caller needs a staff member.', newHandoff);
    void beep();
  } else if (announce && newIncoming) {
    showToast('Incoming call', 'A caller is connecting to Sahay.');
  }
  seenIncoming = new Set(board.incoming.map(call => call.id));
  seenHandoffs = new Set(pending.map(call => call.id));
  const next = JSON.stringify(board);
  if (fingerprint === next) return;
  fingerprint = next;
  data = board;
  const selected = board.calls.find(call => call.id === selectedId);
  if (selectedId && (!selected || selected.ended_at || !selected.verified)) {
    if (!el('view-history').disabled) {
      detailEpoch += 1;
      el('detail-content').replaceChildren(node('p', 'This session no longer has available verified history.'));
    }
    el('view-history').disabled = true;
  } else if (selected) {
    el('details-meta').textContent = stateLabel(selected);
    el('view-history').disabled = false;
  }
  renderBoard();
}

async function poll() {
  const owner = key;
  if (!owner) return;
  try {
    const board = await api('supervisor/board', {signal: AbortSignal.timeout(9000)});
    if (key !== owner) return;
    connection('live', 'Call board connected');
    updateBoard(board);
  } catch (error) {
    if (key !== owner) return;
    if (error.status === 403) {
      await lock();
      el('login-error').textContent = 'Your supervisor key is no longer valid.';
    } else {
      connection('offline', 'Connection interrupted');
    }
  } finally {
    if (key === owner) timer = setTimeout(poll, 1600);
  }
}

el('login-form').addEventListener('submit', async event => {
  event.preventDefault();
  const entered = el('staff-key').value;
  el('unlock').disabled = true;
  el('login-error').textContent = '';
  try {
    const board = await request('supervisor/board', {key: entered, signal: AbortSignal.timeout(9500)});
    key = entered;
    staffName = el('staff-name').value.trim();
    el('staff-key').value = '';
    el('login').hidden = true;
    el('workspace').hidden = false;
    buttons.lock.hidden = false;
    connection('live', 'Call board connected');
    updateBoard(board, false);
    timer = setTimeout(poll, 1600);
  } catch (error) {
    el('login-error').textContent = error.status === 403 ? 'Enter a valid supervisor key.' : 'The call board could not be reached.';
  } finally { el('unlock').disabled = false; }
});

async function lock() {
  clearTimeout(timer);
  void leaveAudio();
  key = data = fingerprint = undefined;
  closeDetails();
  hideToast();
  el('calls').replaceChildren();
  el('workspace').hidden = true;
  buttons.lock.hidden = true;
  el('login').hidden = false;
  connection('', 'Awaiting sign-in');
}
buttons.lock.addEventListener('click', () => void lock());
buttons.sound.addEventListener('click', async () => {
  alerts = !alerts;
  el('alert-text').textContent = alerts ? 'Alert sound on' : 'Alert sound off';
  buttons.sound.setAttribute('aria-pressed', String(alerts));
  if (alerts) {
    alertContext ??= new AudioContext();
    await beep();
  }
});

document.querySelectorAll('[data-view]').forEach(control => control.addEventListener('click', () => {
  view = control.dataset.view;
  for (const item of document.querySelectorAll('[data-view]')) item.removeAttribute('aria-current');
  control.setAttribute('aria-current', 'page');
  renderBoard();
}));
document.querySelectorAll('[data-filter], [data-layout]').forEach(control => control.addEventListener('click', () => {
  if (control.dataset.filter) filter = control.dataset.filter;
  else layout = control.dataset.layout;
  for (const item of control.parentElement.children) item.setAttribute('aria-pressed', String(item === control));
  renderBoard();
}));
el('call-search').addEventListener('input', renderBoard);
el('close-toast').onclick = hideToast;
setInterval(updateClock, 1000);
updateClock();

function openDetails(call) {
  detailEpoch += 1;
  selectedId = call.id;
  el('details-title').textContent = call.verified ? 'Patient ' + call.patient_id : 'Call ' + call.id;
  el('details-meta').textContent = stateLabel(call);
  el('view-history').disabled = call.ended_at || !call.verified;
  el('detail-content').replaceChildren(node('p', call.verified
    ? 'Patient history is available for this verified session.'
    : 'Patient history becomes available after the caller verifies their identity.'));
  if (!el('details').open) el('details').showModal();
}

function closeDetails() {
  detailEpoch += 1;
  selectedId = undefined;
  el('detail-content').replaceChildren();
  if (el('details').open) el('details').close();
}

el('close-details').onclick = closeDetails;
el('details').addEventListener('close', closeDetails);

async function loadDetails(kind, offset = 0) {
  const call = data?.calls.find(item => item.id === selectedId);
  if (!call || (kind === 'history' && !call.verified)) return;
  const epoch = ++detailEpoch;
  const content = el('detail-content');
  content.replaceChildren(node('p', 'Loading…'));
  const limit = 8;
  try {
    const detail = await api(kind === 'history'
      ? 'staff/sessions/' + encodeURIComponent(call.id) + '/patient-history?limit=' + limit + '&offset=' + offset
      : 'audit/' + encodeURIComponent(call.journey), {signal: AbortSignal.timeout(12000)});
    if (epoch !== detailEpoch) return;
    content.replaceChildren();
    if (kind === 'audit') {
      content.append(node('h3', detail.chain.ok ? 'Audit chain verified' : 'Audit verification failed'));
      recordList(content, detail.events.slice().reverse(), event => [
        event.type.replaceAll('_', ' '),
        [visitDate(event.ts), event.actor, event.detail.kind, event.detail.cue?.replaceAll('_', ' '),
          event.detail.flag?.replaceAll('_', ' '), event.detail.status, event.detail.source].filter(Boolean).join(' · '),
      ]);
      return;
    }
    const {patient} = detail;
    content.append(node('h3', patient.name?.[0]?.text || 'Verified patient'),
      node('p', [patient.id, patient.birthDate && ('Born ' + patient.birthDate)].filter(Boolean).join(' · '), 'call-meta'));
    for (const [property, title, describe] of [
      ['visits', 'Completed visits', item => [item.doctor, [item.department, visitDate(item.start)].join(' · ')]],
      ['appointments', 'Appointments', item => [item.doctor, [visitDate(item.start), item.status].join(' · ')]],
      ['encounters', 'Encounter notes', item => [item.summary, visitDate(item.occurred_at)]],
      ['reports', 'Report status', item => [item.code.text, [item.status, visitDate(item.ordered)].join(' · ')]],
      ['invoices', 'Invoices', item => [item.description, [item.status, item.totalGross.value + ' ' + item.totalGross.currency].join(' · ')]],
    ]) {
      content.append(node('h3', title));
      recordList(content, detail[property]?.items || [], describe);
    }
    if (offset || Object.values(detail).some(section => section.has_more)) {
      const pages = node('div', null, 'pager');
      const previous = button('Previous', () => loadDetails('history', Math.max(0, offset - limit)));
      const next = button('Next', () => loadDetails('history', offset + limit));
      previous.disabled = !offset;
      next.disabled = !Object.values(detail).some(section => section.has_more);
      pages.append(previous, node('span', 'Page ' + (offset / limit + 1)), next);
      content.append(pages);
    }
  } catch (error) {
    if (epoch === detailEpoch) content.replaceChildren(node('p', error.message));
  }
}

function recordList(content, rows, describe) {
  if (!rows.length) {
    content.append(node('p', 'No records on this page.', 'call-meta'));
    return;
  }
  const list = node('ul');
  for (const item of rows) {
    const [title, subtitle] = describe(item);
    const entry = node('li');
    entry.append(node('strong', title), node('small', subtitle));
    list.append(entry);
  }
  content.append(list);
}

el('view-history').onclick = () => void loadDetails('history');
el('view-audit').onclick = () => void loadDetails('audit');

async function leaveAudio() {
  audioEpoch += 1;
  const active = callConnection;
  callConnection = undefined;
  el('audio-dock').hidden = true;
  if (!active) return;
  await active.connection.disconnect().catch(() => {});
  await release(active);
}

async function release(active) {
  if (active.role !== 'staff' || active.released) return;
  active.released = true;
  await request('staff/room/' + active.grant.room + '/release', {
    key: active.owner, method: 'POST', body: {identity: active.grant.identity},
  }).catch(() => {});
}

async function openAudio(call, role) {
  if (audioStarting || !key) return;
  audioStarting = true;
  await leaveAudio();
  const epoch = audioEpoch;
  const owner = key;
  if (!owner) { audioStarting = false; return; }
  const active = {owner, role, mic: false};
  el('audio-title').textContent = role === 'staff' ? 'Staff handoff' : 'Live monitor';
  el('audio-status').textContent = 'Connecting to caller…';
  el('audio-level').value = 0;
  el('audio-dock').hidden = false;
  buttons.talk.hidden = buttons.resume.hidden = true;
  renderBoard();
  try {
    const path = 'staff/room/' + call.room;
    active.grant = await request(path + (role === 'monitor' ? '/monitor' : ''), {
      key: owner, method: 'POST', body: role === 'staff' ? {name: staffName, takeover: call.handoff === 'none'} : undefined,
    });
    if (epoch !== audioEpoch) { await release(active); return; }
    active.connection = await connectAudio(active.grant, {
      role,
      onPlayback: playable => {
        if (epoch === audioEpoch) buttons.resume.hidden = playable;
      },
      onBriefing: playing => {
        if (epoch !== audioEpoch) return;
        active.briefing = playing;
        if (playing) {
          active.mic = false;
        buttons.talk.textContent = 'Talk to caller';
        }
        buttons.talk.disabled = playing;
        el('audio-status').textContent = playing ? 'Private briefing · microphone muted' : 'Microphone muted';
      },
      onReceipt: handoff => {
        if (handoff === 'connected' && epoch === audioEpoch) el('audio-status').textContent = 'Both audio tracks connected';
      },
      onLevel: level => {
        if (epoch === audioEpoch) el('audio-level').value = level;
      },
      onDisconnect: () => {
        if (epoch !== audioEpoch || callConnection !== active) return;
        callConnection = undefined;
        el('audio-dock').hidden = true;
        void release(active);
        showToast('Call audio ended', 'The live audio connection closed.');
      },
    });
    if (epoch !== audioEpoch) { await active.connection.disconnect(); await release(active); return; }
    callConnection = active;
    buttons.talk.hidden = role !== 'staff';
    buttons.talk.textContent = 'Talk to caller';
    if (role === 'monitor') el('audio-status').textContent = 'Listening only';
    else if (!active.briefing) el('audio-status').textContent = 'Microphone muted';
  } catch (error) {
    if (active.grant) await release(active);
    if (epoch === audioEpoch) {
      el('audio-dock').hidden = true;
      showToast('Could not connect audio', error.message);
    }
  } finally {
    audioStarting = false;
    renderBoard();
  }
}

el('leave').addEventListener('click', () => void leaveAudio());
buttons.resume.addEventListener('click', () => {
  void callConnection?.connection.resume().catch(() => showToast('Audio blocked', 'Check this tab’s sound settings.'));
});
buttons.talk.addEventListener('click', async () => {
  const active = callConnection;
  if (!active || active.role !== 'staff' || active.briefing) return;
  buttons.talk.disabled = true;
  try {
    active.mic = await active.connection.setMic(!active.mic);
    if (active === callConnection) {
      buttons.talk.textContent = active.mic ? 'Mute microphone' : 'Talk to caller';
      el('audio-status').textContent = active.mic ? 'Microphone on' : 'Microphone muted';
    }
  } catch {
    showToast('Microphone unavailable', 'Allow access to your microphone and try again.');
  } finally {
    if (active === callConnection) buttons.talk.disabled = !!active.briefing;
  }
});
