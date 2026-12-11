import {connectAudio, element, request} from './call-media.js';

const button = element('call');
const status = element('call-status');
const resume = element('resume-audio');
const reviewPage = new URLSearchParams(location.search).get('mode') === 'review';
let review;
let connection, grant, ready = false, busy = false;

function render(message) {
  button.disabled = busy || !ready || (reviewPage && !review && !connection);
  button.textContent = connection ? 'End call' : 'Call Sahay';
  button.classList.toggle('hang-up', !!connection);
  if (message) status.textContent = message;
}

function armReview() {
  const token = new URLSearchParams(location.hash.slice(1)).get('review');
  if (!token || busy || connection) return;
  review = token;
  history.replaceState(null, '', location.pathname + location.search);
  render('Voice review · Sahay’s replies will be saved for this test call.');
}

armReview();
window.addEventListener('hashchange', armReview);

function closeRoom(currentGrant) {
  if (!currentGrant) return;
  return request('voice/room/' + currentGrant.room + '/hangup', {
    method: 'POST', body: {receipt: currentGrant.receipt},
  });
}

button.addEventListener('click', async () => {
  if (busy) return;
  busy = true;
  if (connection) {
    render('Ending call…');
    const current = connection, currentGrant = grant;
    connection = grant = undefined;
    resume.hidden = true;
    try {
      await current.disconnect();
      await closeRoom(currentGrant);
      render('Call ended.');
    } catch {
      render('Disconnected from call audio.');
    } finally { busy = false; render(); }
    return;
  }

  render('Connecting your microphone…');
  let ticket;
  try {
    ticket = await request('voice/patient', {method: 'POST', review});
    review = null;
    grant = ticket;
    const connected = await connectAudio(ticket, {
      role: 'caller',
      onPlayback: playable => { resume.hidden = playable; },
      onStaff: joined => render(joined ? 'A staff member is on the line.' : 'Connected. Speak after the greeting.'),
      onDisconnect: () => {
        if (grant !== ticket) return;
        connection = grant = undefined;
        resume.hidden = true;
        render('Call disconnected.');
        void closeRoom(ticket).catch(() => {});
      },
    });
    if (grant === ticket) connection = connected;
  } catch (error) {
    if (ticket) void closeRoom(ticket).catch(() => {});
    grant = undefined;
    resume.hidden = true;
    render(error.name === 'NotAllowedError' ? 'Allow microphone access, then try again.' : error.message);
  } finally {
    busy = false;
    render();
  }
});

resume.addEventListener('click', () => {
  void connection?.resume().catch(() => render('Audio is blocked. Check this tab’s sound settings.'));
});

request('config').then(config => {
  ready = config.live_voice_configured;
  if (!ready) render('Live calling is currently unavailable.');
  else if (review) render('Voice review · Sahay’s replies will be saved for this test call.');
  else if (reviewPage) render('Open your original voice review link to start the test.');
  else render('Your microphone will be used for the call.');
}).catch(() => render('Could not reach the call service. Reload to try again.'));
