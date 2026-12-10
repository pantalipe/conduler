// Execute the shipped UI JavaScript with synthetic DOM/fetch; no browser/network.
// node test_youtube_ui.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

(async () => {
  const html = fs.readFileSync(path.join(__dirname, 'ui/index.html'), 'utf8');
  const elements = new Map([...html.matchAll(/id="([^"]+)"/g)].map((match) => [match[1], {
    value: '', textContent: '', style: {}, appendChild() {}, classList: { add() {}, remove() {} },
  }]));
  const requests = [];
  let reply = { candidates: [], files: [], folder: '/fake' };
  let ok = true;
  const context = vm.createContext({
    document: {
      querySelectorAll: () => [],
      createElement: () => ({value:'', textContent:'', disabled:false}),
      getElementById: (id) => { assert(elements.has(id), `Missing real UI element: ${id}`); return elements.get(id); },
    },
    fetch: async (url, options) => { requests.push({ url, options }); return { ok, json: async () => reply }; },
    setTimeout: () => 0,
  });
  vm.runInContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], context);
  await Promise.resolve();
  await Promise.resolve();
  requests.length = 0;

  for (const channel of ['pandapoints', 'bitcoinfacil', 'novelasdatoca']) {
    assert(html.includes(`onclick="connectPlatform('youtube', '${channel}')"`));
    await context.connectPlatform('youtube', channel);
    assert.equal(requests.at(-1).url, `http://127.0.0.1:7071/api/auth/youtube/${channel}`);
    assert.equal(requests.at(-1).options.method, 'POST');
  }
  ok = false;
  reply = { error: 'Expected channel ID required' };
  await context.connectPlatform('youtube', 'pandapoints');
  assert.equal(elements.get('toast').textContent, reply.error);
  ok = true;

  reply = { instagram: false, tiktok: false, youtube: {
    pandapoints: { configured: false, authorized: false, state: 'configuration_pending', expected_channel_id: '' },
    bitcoinfacil: { configured: true, authorized: true, state: 'saved_verification_required', expected_channel_id: 'UC-fake' },
    novelasdatoca: { configured: true, authorized: false, state: 'not_connected', expected_channel_id: 'UC-novelas' },
  } };
  await context.loadAuthStatus();
  assert.equal(elements.get('btn-youtube-pandapoints').disabled, true);
  assert.match(elements.get('status-youtube-pandapoints').textContent, /ID required/);
  assert.equal(elements.get('btn-youtube-bitcoinfacil').disabled, false);
  assert.match(elements.get('status-youtube-bitcoinfacil').textContent, /checked before every upload/);

  for (const [id, value] of Object.entries({
    'sched-file': 'candidate-1', 'sched-title': 'Offline private', 'sched-channel': 'bitcoinfacil',
    'sched-desc': '', 'sched-tags': '', 'sched-datetime': '2099-01-01T12:00', 'sched-youtube-privacy': 'private',
  })) elements.get(id).value = value;
  assert(html.includes('<option value="private">Private (YouTube only)</option>'));
  context.togglePlat({ dataset: { plat: 'youtube' } });
  const candidate = {id:'candidate-1', channel:'bitcoinfacil', title:'Offline private', description:'',
    tags:['literal,comma', '  preserved  '], cta:'', video_path:'/fake/bitcoinfacil_video.mp4',
    status:'awaiting_review', fingerprint:{sha256:'a'.repeat(64), identity:[1,2,3,4,5]}};
  vm.runInContext('reviewCandidates = ' + JSON.stringify([candidate]), context);
  requests.length = 0;
  await context.createJob();
  assert.equal(requests.length, 0, 'No job before explicit approval');
  elements.get('approval-key').value = 'fake-human-key';
  elements.get('approval-confirm').checked = false;
  await context.approveVersion();
  assert.equal(requests.length, 0, 'Key alone is not explicit human confirmation');
  elements.get('approval-confirm').checked = true;
  reply = {error:'Invalid local approval key'};
  ok = false;
  await context.approveVersion();
  assert.equal(elements.get('approval-state').textContent, reply.error);
  assert.equal(elements.get('schedule-approved').disabled, true);
  assert.equal(elements.get('approval-key').value, '');
  assert.equal(elements.get('approve-version').disabled, false);
  requests.length = 0;
  elements.get('approval-key').value = 'fake-human-key';
  ok = true;
  reply = {approval_id:'approved-1'};
  await context.approveVersion();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, 'http://127.0.0.1:7071/api/candidates/candidate-1/approve');
  assert.equal(requests[0].options.headers['X-Approval-Key'], 'fake-human-key');
  assert.equal(elements.get('approval-key').value, '', 'Never retain the approval key');
  assert.equal(elements.get('schedule-approved').disabled, false);
  const approval = JSON.parse(requests[0].options.body);
  assert.equal(approval.confirmation, 'Felipe approves this version and destination');
  assert.equal(approval.fingerprint.sha256, candidate.fingerprint.sha256);
  assert.deepEqual(approval.platforms, ['youtube']);
  assert.equal(approval.youtube_privacy, 'private');
  reply = { id: 'fake-job-123' };
  requests.length = 0;
  await context.createJob();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, 'http://127.0.0.1:7071/api/jobs');
  const job = JSON.parse(requests[0].options.body);
  assert.equal(job.channel, 'bitcoinfacil');
  assert.equal(job.youtube_privacy, 'private');
  assert.equal(job.approval_id, 'approved-1');
  assert.deepEqual(job.platforms, ['youtube']);
  assert.deepEqual(job.tags, candidate.tags, 'Preserve exact reviewed metadata');
  assert.equal(context.escapeHTML('<img onerror="bad">'), '&lt;img onerror=&quot;bad&quot;&gt;');
  context.togglePlat({ dataset: { plat: 'tiktok' } });
  requests.length = 0;
  await context.createJob();
  assert.equal(requests.length, 0);
  assert.equal(elements.get('toast').textContent, 'Private uploads require YouTube only.');
  context.togglePlat({dataset: {plat: 'tiktok'}});
  const novelas = {...candidate, id: 'novelas-1', channel: 'novelasdatoca'};
  vm.runInContext('reviewCandidates = ' + JSON.stringify([novelas]), context);
  elements.get('sched-file').value = novelas.id;
  context.selectCandidate();
  assert.equal(elements.get('sched-youtube-privacy').value, 'private');
  assert.equal(elements.get('sched-datetime').disabled, true);
  elements.get('sched-youtube-privacy').value = 'public';
  context.clearApproval();
  assert.equal(elements.get('schedule-approved').textContent, 'Publish publicly now');
  await context.createJob();
  assert.equal(requests.length, 0, 'Public requires a fresh approval');
  elements.get('approval-key').value = 'fake-human-key';
  elements.get('approval-confirm').checked = true;
  reply = {approval_id: 'novelas-public-approval'};
  await context.approveVersion();
  assert.equal(JSON.parse(requests[0].options.body).youtube_privacy, 'public');
  reply = {id: 'novelas-public-job'};
  await context.createJob();
  const publicJob = JSON.parse(requests[1].options.body);
  assert.equal(publicJob.channel, 'novelasdatoca');
  assert.equal(publicJob.youtube_privacy, 'public');
  assert.equal(publicJob.scheduled_at, null);
  assert.equal(publicJob.approval_id, 'novelas-public-approval');
  console.log('PASS: shipped UI auth routes/states, explicit version approval, one destination, no implicit approval, key clearing, exact tags and scheduling (offline)');
})().catch((error) => { console.error(error); process.exitCode = 1; });
