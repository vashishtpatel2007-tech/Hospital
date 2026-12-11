const el = id => document.getElementById(id);
const create = (tag, value, className) => {
  const item = document.createElement(tag);
  item.textContent = value;
  if (className) item.className = className;
  return item;
};
let config, session, room, staffRoom, suggestion, focus, staffKey, down = false, busy = false;
let noticeTimer, lastBoard;
let clipMode = false, clipPlayed = false, clipContext, clipOutput;
let dialogue;
function notify(message) {
  el('notice').textContent = message;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { el('notice').textContent = ''; }, 6500);
}
async function api(path, method = 'GET', body) {
  const headers = staffKey ? {'X-Staff-Key': staffKey} : {};
  if (body) headers['Content-Type'] = 'application/json';
  const response = await fetch('api/' + path, {method, headers, body: body ? JSON.stringify(body) : undefined});
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'The request could not be completed.');
  return data;
}
const safely = fn => async (...args) => {
  try { await fn(...args); } catch (error) { notify(error.message); }
};
function bubble(role, text) {
  const log = el('transcript');
  log.querySelector('.empty')?.remove();
  const node = create('div', '', 'bubble' + (role === 'You' ? ' you' : ''));
  node.append(create('small', role), document.createTextNode(text));
  log.append(node);
  log.scrollTop = log.scrollHeight;
}
function show(result) {
  bubble('Sahay', result.text);
  if (result.source) el('transcript').lastElementChild.append(create('small', 'Source · ' + result.source));
  el('phone-state').textContent = result.state.replaceAll('_', ' ');
  el('phone-state').className = 'pill ' + result.urgency.toLowerCase();
  suggestion = result.suggestion;
  el('suggestion').hidden = !suggestion;
  if (el('speak').checked && window.speechSynthesis) {
    speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(result.text);
    utterance.lang = 'en-IN';
    speechSynthesis.speak(utterance);
  }
}
function controls() {
  el('start').disabled = busy || !!session || !!room || !config?.rehearsal;
  el('live').disabled = busy || !!session || !!room || !config?.live_voice_configured;
  el('audio-demo').hidden = !config?.live_voice_configured;
  el('demo-start').hidden = !!room;
  el('demo-start').disabled = busy || !!session;
  for (const id of ['demo-calm', 'demo-breathless']) {
    el(id).hidden = !room || !clipMode || !!dialogue;
    el(id).disabled = busy || clipPlayed;
  }
  el('dialogue-demo').hidden = !config?.dialogue_demo_configured;
  for (const id of ['dialogue-qwen', 'dialogue-nemotron', 'dialogue-booking']) {
    el(id).hidden = !!room || (id === 'dialogue-qwen' && config?.model_provider === 'workflow');
    el(id).disabled = busy || !!session;
  }
  el('dialogue-play').hidden = !room || !dialogue;
  el('dialogue-play').disabled = busy || !dialogue?.ready || clipPlayed;
  el('dialogue-play').textContent = dialogue?.next ? 'Play next caller line' : 'Play synthetic question';
  el('hang').disabled = busy || !(session || room);
  el('send').disabled = el('utterance').disabled = busy || !session;
  el('suggestion').disabled = busy;
}
async function send(text) {
  if (!session || !text.trim() || busy) return;
  busy = true;
  controls();
  try {
    bubble('You', text.includes('My code is') ? 'I entered the demo code.' : text);
    show(await api('rehearsal/' + session + '/turn', 'POST', {text}));
    el('utterance').value = '';
  } finally { busy = false; controls(); }
  el('utterance').focus();
  await board();
}
el('composer').onsubmit = safely(async event => { event.preventDefault(); await send(el('utterance').value); });
el('suggestion').onclick = safely(() => send(suggestion));
el('start').onclick = safely(async () => {
  busy = true;
  controls();
  try {
    const result = await api('rehearsal/' + el('scenario').value, 'POST');
    session = result.session;
    el('transcript').replaceChildren();
    show(result);
  } finally { busy = false; controls(); }
  await board();
});
async function connect(grant, {clip = false, onDialogue} = {}) {
  const {Room, RoomEvent, Track} = await import('https://cdn.jsdelivr.net/npm/livekit-client@2.18.0/dist/livekit-client.esm.mjs');
  const connection = new Room();
  const audio = new Map();
  const receipts = new Set();
  let microphoneReady = false;
  let briefingPlaying = false;
  const isPrivate = participant => participant.identity.startsWith('briefing-');
  function staffMicButton() {
    el('talk-staff').disabled = briefingPlaying;
    el('talk-staff').textContent = microphoneReady ? 'Mute microphone' : 'Talk to caller';
  }
  async function setStaffMic(enabled) {
    await connection.localParticipant.setMicrophoneEnabled(enabled);
    microphoneReady = enabled;
    staffMicButton();
    if (enabled) await enableAudio();
  }
  async function reportTrack(node, participant, publication) {
    if (!microphoneReady || publication.source !== Track.Source.Microphone) return;
    const peer = participant.identity;
    if (grant.peer ? peer !== grant.peer : !peer.startsWith('staff-')) return;
    if (receipts.has(peer)) return;
    receipts.add(peer);
    try {
      await node.play();
      const result = await api('voice/room/' + grant.room + '/media', 'POST', {receipt: grant.receipt, peer});
      if (result.handoff === 'connected') notify('Both call audio tracks are connected.');
    } catch {
      receipts.delete(peer);
      el('resume-audio').hidden = false;
    }
  }
  async function enableAudio() {
    await connection.startAudio();
    await Promise.all([...audio].map(([node, [participant, publication]]) => reportTrack(node, participant, publication)));
  }
  if (onDialogue) connection.on(RoomEvent.DataReceived, (bytes, participant, _kind, topic) => {
    if (topic === 'dialogue-demo' && participant) onDialogue(JSON.parse(new TextDecoder().decode(bytes)));
  });
  connection.on(RoomEvent.TrackSubscribed, safely(async (track, publication, participant) => {
    if (track.kind === Track.Kind.Audio) {
      if (isPrivate(participant)) {
        if (!grant.peer) return;
        briefingPlaying = true;
        staffMicButton();
        if (microphoneReady) await setStaffMic(false);
        notify('Playing the private briefing. Your microphone is muted.');
      }
      const node = track.attach();
      audio.set(node, [participant, publication]);
      el('media').append(node);
      void reportTrack(node, participant, publication);
    }
  })).on(RoomEvent.TrackUnsubscribed, (track, _publication, participant) => {
    receipts.delete(participant.identity);
    track.detach().forEach(node => { node.remove(); audio.delete(node); });
    if (grant.peer && isPrivate(participant)) {
      briefingPlaying = false;
      staffMicButton();
    }
  }).on(RoomEvent.AudioPlaybackStatusChanged, () => {
    el('resume-audio').hidden = connection.canPlaybackAudio;
  }).on(RoomEvent.Disconnected, () => {
    audio.forEach((_track, node) => node.remove());
    if (room === connection) {
      if (clipContext) void clipContext.close();
      clipContext = undefined;
      clipOutput = undefined;
      dialogue = undefined;
      room = undefined; el('phone-state').textContent = 'Disconnected'; controls();
    }
    if (staffRoom === connection) {
      staffRoom = undefined; el('leave-staff').hidden = true;
      el('talk-staff').hidden = true;
      void api('staff/room/' + grant.room + '/release', 'POST', {identity: grant.identity}).catch(() => {});
    }
  });
  try {
    await connection.connect(grant.url, grant.token);
    if (grant.peer) {
      staffMicButton();
      el('talk-staff').onclick = safely(async () => {
        if (!briefingPlaying) await setStaffMic(!microphoneReady);
      });
      el('talk-staff').hidden = false;
    } else {
      if (!clip) await connection.localParticipant.setMicrophoneEnabled(true);
      microphoneReady = true;
    }
    el('resume-audio').onclick = safely(enableAudio);
    try { await enableAudio(); }
    catch { el('resume-audio').hidden = false; }
    return connection;
  } catch (error) { await connection.disconnect(); throw error; }
}
async function startLive(clip) {
  busy = true; controls();
  try {
    const grant = await api('voice/' + (clip ? 'comparison' : el('scenario').value), 'POST');
    room = await connect(grant, {clip});
    clipMode = clip;
    clipPlayed = false;
    el('transcript').replaceChildren();
    bubble('Sahay', clip ? 'Wait for the greeting, then play one synthetic clip. Start a fresh call for the other.'
      : 'Microphone connected. Speak when you hear the greeting.');
    el('phone-state').textContent = clip ? 'Audio comparison' : 'Live voice';
  } finally { busy = false; controls(); }
}
el('live').onclick = safely(() => startLive(false));
el('demo-start').onclick = safely(() => startLive(true));
async function startDialogue(scenario, label) {
  busy = true;
  controls();
  let grant;
  try {
    grant = await api('voice/' + scenario, 'POST');
    const demo = {grant, ready: false};
    el('transcript').replaceChildren();
    bubble('Sahay', 'Connecting to ' + label + ' for a synthetic call.');
    el('phone-state').textContent = 'Connecting';
    room = await connect(grant, {clip: true, onDialogue: packet => {
      if (packet.status === 'ready') {
        demo.next = demo.clip !== undefined;
        demo.clip = packet.clip ?? 'dialogue-demo';
        demo.question = packet.question ?? 'Could you help me find a female dermatologist?';
        demo.ready = true;
        clipPlayed = false;
        el('phone-state').textContent = 'Ready for test audio';
        controls();
      } else if (packet.status === 'answer') {
        demo.ready = false;
        bubble(label, packet.text);
        const provider = {nvidia: 'NVIDIA', openrouter: 'OpenRouter', ollama: 'Ollama'}[packet.backend] ?? label;
        el('phone-state').textContent = provider + ' · ' + (packet.model_ms / 1000).toFixed(2) + ' s model time';
      } else if (packet.status === 'unrecognized') {
        clipPlayed = false;
        el('phone-state').textContent = 'Question unclear';
        controls();
      } else if (packet.status === 'failed') {
        el('phone-state').textContent = 'Model unavailable';
        if (scenario === 'dialogue-booking') {
          demo.ready = true;
          clipPlayed = false;
          notify('Play this line again to retry.');
        } else notify('End the call before retrying the model.');
        controls();
      } else if (packet.status === 'complete') {
        el('phone-state').textContent = 'Demo appointment confirmed';
      }
    }});
    dialogue = demo;
    clipMode = true;
    clipPlayed = false;
  } catch (error) {
    if (grant) await closeDialogue(grant).catch(() => {});
    throw error;
  } finally { busy = false; controls(); }
}
function closeDialogue(grant) {
  return api('voice/room/' + grant.room + '/hangup', 'POST', {receipt: grant.receipt});
}
el('dialogue-qwen').onclick = safely(() => startDialogue('dialogue-qwen', 'Qwen'));
el('dialogue-nemotron').onclick = safely(() => startDialogue('dialogue-nemotron', 'Nemotron'));
el('dialogue-booking').onclick = safely(() => startDialogue('dialogue-booking', 'Nemotron'));
async function playClip(style) {
  if (!room || !clipMode || clipPlayed || busy) return;
  const target = room;
  const context = clipContext ??= new AudioContext();
  busy = true;
  controls();
  try {
    await context.resume();
    const response = await fetch('audio/' + style + '.wav');
    if (!response.ok) throw new Error('The demo audio could not load.');
    const clip = await context.decodeAudioData(await response.arrayBuffer());
    if (room !== target) return;
    if (!clipOutput) {
      const output = context.createMediaStreamDestination();
      await target.localParticipant.publishTrack(output.stream.getAudioTracks()[0], {
        source: 'microphone', dtx: false,
      });
      clipOutput = output;
    }
    const source = context.createBufferSource();
    source.buffer = clip;
    source.connect(clipOutput);
    source.start(context.currentTime + 0.35);
    clipPlayed = true;
    bubble('You', dialogue ? dialogue.question : 'Yes, I just want to book an appointment.');
  } catch (error) {
    if (!clipOutput && clipContext === context) {
      clipContext = undefined;
      if (context.state !== 'closed') await context.close();
    }
    throw error;
  } finally { busy = false; controls(); }
}
el('demo-calm').onclick = safely(() => playClip('calm'));
el('demo-breathless').onclick = safely(() => playClip('breathless'));
el('dialogue-play').onclick = safely(() => playClip(dialogue.clip));
el('hang').onclick = safely(async () => {
  if (session) { await api('rehearsal/' + session, 'DELETE'); session = undefined; }
  if (dialogue) await closeDialogue(dialogue.grant);
  if (room) { await room.disconnect(); room = undefined; }
  window.speechSynthesis?.cancel();
  el('phone-state').textContent = 'Ended';
  el('phone-state').className = 'pill';
  el('suggestion').hidden = true;
  controls();
  await board();
});
function row(title, subtitle, label, action) {
  const node = create('div', '', 'entry');
  const desc = create('div');
  desc.append(create('strong', title), create('small', subtitle));
  node.append(desc);
  if (label) { const button = create('button', label); button.onclick = safely(action); node.append(button); }
  return node;
}
async function audit(journey) {
  focus = journey;
  const data = await api('audit/' + journey);
  if (focus !== journey) return;
  el('audit-panel').hidden = false;
  el('chain').textContent = data.chain.ok ? 'Chain intact · ' + data.chain.events + ' events' : 'Verification failed · event ' + data.chain.first_bad_seq;
  el('events').replaceChildren(...data.events.slice().reverse().map(event =>
    create('li', [event.actor, event.type, ...Object.values(event.detail)].join(' · '))));
}
const nextStates = {BOOKED:'PREPARED', PREPARED:'ARRIVED', ARRIVED:'IN_QUEUE', IN_QUEUE:'CONSULTED', CONSULTED:'FOLLOW_UP'};
const labels = {PREPARED:'Mark prepared', ARRIVED:'Mark arrived', IN_QUEUE:'Join queue', CONSULTED:'Mark consulted', FOLLOW_UP:'Start follow-up'};
async function board() {
  let data;
  try { data = await api('board'); }
  catch (error) {
    el('board-status').textContent = config?.staff_key_required ? 'Locked' : 'Unavailable';
    return;
  }
  el('board-status').textContent = 'Connected';
  const fingerprint = JSON.stringify(data);
  if (lastBoard === fingerprint) return;
  lastBoard = fingerprint;
  const live = data.calls.filter(call => !call.ended_at);
  el('num-live').textContent = live.length;
  el('num-tasks').textContent = data.tasks.length;
  el('calls').replaceChildren(...data.calls.slice(0, 8).map(call => {
    const node = row(call.state.replaceAll('_', ' '), (call.ended_at ? 'Ended' : 'Active') + ' · ' + call.channel + ' · ' + call.id,
                     'Audit', () => audit(call.journey));
    node.append(create('span', call.urgency, 'pill ' + call.urgency.toLowerCase()));
    if (call.write_status === 'unknown') node.append(create('span', 'Booking outcome needs staff review', 'pill urgent'));
    if (call.handoff && call.handoff !== 'none') {
      const status = {requested:'Staff requested', accepted:'Accepted · audio pending',
                      connected:'Both audio tracks connected', disconnected:'Staff connection lost'}[call.handoff];
      const task = data.tasks.find(t => t.journey_id === call.journey && (t.kind === 'escalation' || t.kind === 'transfer'));
      const heading = call.handoff === 'requested' && task?.reason.startsWith('Audio cue:') ? 'Nurse requested from voice' : status;
      const brief = [heading, call.staff_name, task?.reason, call.write_status && ('Booking ' + call.write_status)]
        .filter(Boolean).join(' · ');
      node.append(create('small', brief, 'handoff-brief'));
    }
    if (call.room && ['requested', 'disconnected'].includes(call.handoff)) {
      const staff = create('button', 'Accept and join');
      staff.onclick = safely(async () => {
        if (room || staffRoom) throw new Error('Use a separate window for the staff call.');
        const name = el('staff-name').value.trim();
        if (name.length < 2) { el('staff-name').focus(); throw new Error('Enter your staff display name first.'); }
        staff.disabled = true;
        let grant;
        try {
          grant = await api('staff/room/' + call.room, 'POST', {name});
          await board();
          staffRoom = await connect(grant);
          el('leave-staff').hidden = false;
        } catch (error) {
          if (grant) await api('staff/room/' + call.room + '/release', 'POST', {identity: grant.identity}).catch(() => {});
          throw error;
        } finally { staff.disabled = false; }
      });
      node.append(staff);
    }
    if (nextStates[call.state] && !call.escalated) {
      const state = nextStates[call.state];
      const advance = create('button', labels[state]);
      advance.onclick = safely(async () => {
        await api('staff/' + call.journey + '/advance/' + state, 'POST', {note: labels[state] + ' in rehearsal'});
        await board();
      });
      node.append(advance);
    }
    return node;
  }));
  if (!data.calls.length) el('calls').append(create('p', 'Waiting for calls.', 'empty'));
  el('tasks').replaceChildren(...data.tasks.map(task => row(task.kind.replaceAll('_', ' ') + ' · ' + task.urgency,
    task.reason, 'Resolve', async () => {
      const note = prompt('Resolution note');
      if (!note?.trim()) return;
      if (task.kind === 'escalation') {
        await api('staff/' + task.journey_id + '/resolve', 'POST', {note});
      } else {
        await api('staff/tasks/' + task.id + '/resolve', 'POST', {note});
      }
      await audit(task.journey_id);
      await board();
    })));
  if (!data.tasks.length) el('tasks').append(create('p', 'No open tasks.', 'empty'));
}
el('unlock').onclick = safely(async () => { staffKey = el('staff-key').value; el('staff-key').value = ''; await board(); });
el('leave-staff').onclick = safely(async () => { await staffRoom?.disconnect(); staffRoom = undefined; el('leave-staff').hidden = true; el('talk-staff').hidden = true; });
el('outbox').onclick = safely(async () => {
  const [data, otp] = await Promise.all([api('messages'), api('demo-otp')]);
  el('messages').replaceChildren(...data.map(item => row(item.kind.replaceAll('_', ' '), item.appointment_id + ' · ' + item.visit_at)));
  if (otp.new_patient_code) el('messages').prepend(row('Synthetic registration OTP', otp.new_patient_code));
  if (!data.length && !otp.new_patient_code) el('messages').append(create('p', 'No simulated messages.', 'empty'));
});
el('clock').onclick = safely(async () => {
  const data = await api('clock/1440', 'POST');
  el('clock-result').textContent = 'Hospital clock · ' + data.now;
});
el('chaos').onclick = safely(async () => {
  const data = await api('chaos/' + !down, 'POST');
  down = data.his_down;
  el('chaos').textContent = down ? 'Restore hospital system' : 'Simulate hospital outage';
});
await safely(async () => {
  config = await api('config');
  el('environment').textContent = config.live_voice_configured ? 'Live voice configured' : 'Rehearsal · simulated services';
  el('credentials').hidden = !config.staff_key_required;
  el('staff-identity').hidden = !config.live_voice_configured;
  controls();
  await board();
  const policies = await api('policies');
  el('policies').replaceChildren(...policies.map(policy => row(policy.id + ' · ' + policy.title, policy.text)));
  setInterval(() => { void board(); }, 1800);
})();
