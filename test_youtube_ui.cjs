// Execute the shipped UI JavaScript with synthetic DOM/fetch; no browser/network.
// node test_youtube_ui.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

(async () => {
  const html = fs.readFileSync(path.join(__dirname, 'ui/index.html'), 'utf8');
  const elements = new Map([...html.matchAll(/id="([^"]+)"/g)].map((match) => [match[1], {
    value: '', textContent: '', style: {}, classList: { add() {}, remove() {} },
  }]));
  const requests = [];
  let reply = { files: [], folder: '/fake' };
  let ok = true;
  const context = vm.createContext({
    document: {
      querySelectorAll: () => [],
      getElementById: (id) => { assert(elements.has(id), `Missing real UI element: ${id}`); return elements.get(id); },
    },
    fetch: async (url, options) => { requests.push({ url, options }); return { ok, json: async () => reply }; },
    setTimeout: () => 0,
  });
  vm.runInContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], context);
  await Promise.resolve();
  await Promise.resolve();
  requests.length = 0;

  for (const channel of ['pandapoints', 'bitcoinfacil']) {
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
  } };
  await context.loadAuthStatus();
  assert.equal(elements.get('btn-youtube-pandapoints').disabled, true);
  assert.match(elements.get('status-youtube-pandapoints').textContent, /ID required/);
  assert.equal(elements.get('btn-youtube-bitcoinfacil').disabled, false);
  assert.match(elements.get('status-youtube-bitcoinfacil').textContent, /checked before every upload/);

  for (const [id, value] of Object.entries({
    'sched-file': '/fake/video.mp4', 'sched-title': 'Offline private', 'sched-channel': 'bitcoinfacil',
    'sched-desc': '', 'sched-tags': '', 'sched-datetime': '2099-01-01T12:00', 'sched-youtube-privacy': 'private',
  })) elements.get(id).value = value;
  assert(html.includes('<option value="private">Private (YouTube only)</option>'));
  context.togglePlat({ dataset: { plat: 'youtube' } });
  reply = { id: 'fake-job-123' };
  requests.length = 0;
  await context.createJob();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, 'http://127.0.0.1:7071/api/jobs');
  const job = JSON.parse(requests[0].options.body);
  assert.equal(job.channel, 'bitcoinfacil');
  assert.equal(job.youtube_privacy, 'private');
  assert.deepEqual(job.platforms, ['youtube']);
  context.togglePlat({ dataset: { plat: 'tiktok' } });
  requests.length = 0;
  await context.createJob();
  assert.equal(requests.length, 0);
  assert.equal(elements.get('toast').textContent, 'Private uploads require YouTube only.');
  console.log('PASS: shipped UI channel routes, pending/saved states, API errors, private payload and crosspost guard (offline)');
})().catch((error) => { console.error(error); process.exitCode = 1; });
