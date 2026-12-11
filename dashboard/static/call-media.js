export const element = id => document.getElementById(id);

export function node(tag, text, className) {
  const item = document.createElement(tag);
  if (text != null) item.textContent = text;
  if (className) item.className = className;
  return item;
}

export async function request(path, {method = 'GET', body, key, signal, review} = {}) {
  const headers = key ? {'X-Staff-Key': key} : {};
  if (review) headers['X-Voice-Review'] = review;
  if (body) headers['Content-Type'] = 'application/json';
  const response = await fetch('/console/api/' + path, {
    method, headers, signal, cache: 'no-store', body: body && JSON.stringify(body),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(typeof result.detail === 'string' ? result.detail : 'The request could not be completed.');
    error.status = response.status;
    throw error;
  }
  return result;
}

export async function connectAudio(grant, {
  role, onDisconnect, onPlayback, onStaff, onBriefing, onReceipt, onLevel,
}) {
  const {Room, RoomEvent, Track} = await import('https://cdn.jsdelivr.net/npm/livekit-client@2.18.0/dist/livekit-client.esm.mjs');
  const room = new Room();
  const tracks = new Map();
  const receipts = new Set();
  const media = element('call-media');
  let mic = false, briefing = role === 'staff', briefingTimer;
  const isBriefing = participant => participant.identity.startsWith('briefing-');

  function setBriefing(value) {
    if (briefingTimer) clearTimeout(briefingTimer);
    briefing = value;
    onBriefing?.(value);
  }

  async function report(trackSid) {
    const entry = tracks.get(trackSid);
    if (!entry || !mic || entry.source !== Track.Source.Microphone) return;
    const peer = entry.identity;
    if (role === 'staff' ? peer !== grant.peer : role !== 'caller' || !peer.startsWith('staff-')) return;
    if (receipts.has(peer)) return;
    receipts.add(peer);
    try {
      await entry.audio.play();
      if (!tracks.has(trackSid) || !mic) {
        receipts.delete(peer);
        return;
      }
      const result = await request('voice/room/' + grant.room + '/media', {
        method: 'POST', body: {receipt: grant.receipt, peer},
      });
      onReceipt?.(result.handoff);
    } catch {
      receipts.delete(peer);
      onPlayback?.(false);
    }
  }

  async function resume() {
    await room.startAudio();
    onPlayback?.(room.canPlaybackAudio);
    await Promise.all([...tracks.keys()].map(report));
  }

  async function setMic(enabled) {
    if (role === 'monitor' || (enabled && briefing)) return mic;
    await room.localParticipant.setMicrophoneEnabled(enabled);
    mic = enabled;
    if (mic) await resume();
    return mic;
  }

  room.on(RoomEvent.TrackSubscribed, (track, publication, participant) => {
    if (track.kind !== Track.Kind.Audio || (isBriefing(participant) && role !== 'staff')) return;
    const audio = track.attach();
    tracks.set(publication.trackSid, {audio, identity: participant.identity, source: publication.source});
    media.append(audio);
    if (isBriefing(participant)) {
      setBriefing(true);
      if (mic) void setMic(false).catch(() => room.disconnect());
    }
    void report(publication.trackSid);
  }).on(RoomEvent.TrackUnsubscribed, (track, publication, participant) => {
    receipts.delete(participant.identity);
    track.detach().forEach(audio => audio.remove());
    tracks.delete(publication.trackSid);
    if (isBriefing(participant)) setBriefing(false);
  }).on(RoomEvent.AudioPlaybackStatusChanged, () => {
    onPlayback?.(room.canPlaybackAudio);
  }).on(RoomEvent.ParticipantConnected, participant => {
    if (participant.identity.startsWith('staff-')) onStaff?.(true);
  }).on(RoomEvent.ParticipantDisconnected, participant => {
    if (participant.identity.startsWith('staff-')) onStaff?.(
      [...room.remoteParticipants.values()].some(person => person.identity.startsWith('staff-')),
    );
  }).on(RoomEvent.ActiveSpeakersChanged, speakers => {
    const remote = speakers.filter(person => person !== room.localParticipant && !isBriefing(person));
    onLevel?.(Math.max(0, ...remote.map(person => person.audioLevel)));
  }).on(RoomEvent.Disconnected, () => {
    clearTimeout(briefingTimer);
    tracks.forEach(({audio}) => audio.remove());
    tracks.clear();
    onLevel?.(0);
    onDisconnect?.();
  });

  try {
    await room.connect(grant.url, grant.token);
    if (role === 'caller') {
      await setMic(true);
      onStaff?.([...room.remoteParticipants.values()].some(person => person.identity.startsWith('staff-')));
    } else {
      if (role === 'staff' && briefing && ![...tracks.values()].some(entry => entry.identity.startsWith('briefing-'))) {
        onBriefing?.(true);
        briefingTimer = setTimeout(() => setBriefing(false), 12_000);
      }
      await resume().catch(() => onPlayback?.(false));
    }
    return {setMic, resume, disconnect: () => room.disconnect()};
  } catch (error) {
    await room.disconnect();
    throw error;
  }
}
