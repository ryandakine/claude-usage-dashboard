import { chromium } from 'playwright-core';
import fs from 'node:fs';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';

const out = fs.mkdtempSync(join(tmpdir(), 'waiting-'));
const LOG = join(out, 'actions.jsonl');
const statusFile = join(out, 'status');
const fixture = resolve('dashboard/tests/fixtures/waiting-large.json');
const board = JSON.parse(fs.readFileSync(fixture));
const ok = (condition, message) => {
  console.log((condition ? 'PASS ' : 'FAIL ') + message.replace(/\s+/g, ' '));
  if (!condition) process.exitCode = 1;
};
const server = spawn(process.env.PYTHON || 'python3', ['dashboard/tests/serve_waiting_page.py'], {
  env: {
    ...process.env,
    TMPDIR: out,
    WAITING_PORT: '0',
    WAITING_FIXTURE: fixture,
    WAITING_ACTION_LOG: LOG,
    WAITING_ACTION_STATUS_FILE: statusFile,
    WAITING_STATUS: '200',
    WAITING_ACTION_STATE: '',
    WAITING_ACTION_STATUS: '200',
  },
  stdio: ['ignore', 'pipe', 'inherit'],
});
const stopped = once(server, 'close');
let browser;
try {
  const lines = createInterface({ input: server.stdout });
  const { value: url } = await lines[Symbol.asyncIterator]().next();
  if (!url) throw new Error('Fixture server failed to start');
  browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || '/usr/bin/google-chrome',
    headless: true,
  });
  await check(browser, new URL(url).origin);
} catch (error) {
  ok(false, error.message);
  console.error(error.stack);
} finally {
  server.kill('SIGINT');
  await browser?.close();
  await stopped;
  fs.rmSync(out, { recursive: true, force: true });
}

async function check(b, U) {
  const posts = () =>
    fs.existsSync(LOG)
      ? fs
          .readFileSync(LOG, 'utf8')
          .trim()
          .split('\n')
          .filter(Boolean)
          .map((l) => JSON.parse(l))
      : [];
  const snap = (p) =>
    p.evaluate(() => {
      const panel = document.getElementById('tasks-heading').closest('section');
      const vis = (e) => !!(e.offsetParent || e.getClientRects().length);
      return {
        panelH: Math.round(panel.getBoundingClientRect().height),
        groups: [...document.querySelectorAll('[data-group]')].map((g) => ({
          k: g.dataset.group,
          vis: [...g.querySelectorAll('[data-item]')].filter(vis).length,
          text: (g.querySelector('[data-role=group-toggle]')?.innerText || g.innerText)
            .slice(0, 50)
            .replace(/\n/g, ' '),
        })),
        btns: [...document.querySelectorAll('[data-act]')].filter(vis).length,
        small: [...panel.querySelectorAll('[data-act],[data-role]')]
          .filter(vis)
          .filter((e) => e.getBoundingClientRect().height < 43.5 || parseFloat(getComputedStyle(e).fontSize) < 18)
          .map(
            (e) =>
              (e.dataset.role || e.dataset.act) +
              ':' +
              Math.round(e.getBoundingClientRect().height) +
              'px/' +
              getComputedStyle(e).fontSize,
          )
          .slice(0, 12),
        noise: /[0-9a-f]{8} ·|claimed \d|via handoff/.test(
          [...panel.querySelectorAll('*')]
            .filter((e) => vis(e) && e.children.length === 0)
            .map((e) => e.innerText)
            .join(' '),
        ),
      };
    });
  const finishUndo = async (page) => {
    await page.clock.runFor(9000);
    await page.waitForTimeout(300);
  };
  const open = async (w, h, keys = true) => {
    const ctx = await b.newContext({ viewport: { width: w, height: h } });
    const p = await ctx.newPage();
    await p.clock.install();
    await p.goto(U, { waitUntil: 'load' });
    await p.fill('#tasks-key', 'read-key-test');
    if (keys) await p.fill('#tasks-action-key', 'action-key-test');
    await p.click('.tasks-key-save');
    await p.waitForTimeout(1000);
    return p;
  };
  const reload = async (p) => {
    await p.reload({ waitUntil: 'load' });
    await p.waitForTimeout(900);
    const sa = p.locator('[data-group="needs-you"] [data-role="show-all"]');
    if (await sa.count()) await sa.click();
  };
  for (const [name, w, h, maxH] of [
    ['wide', 1720, 1300, 2600],
    ['phone', 400, 860, 4500],
  ]) {
    const ctx = await b.newContext({ viewport: { width: w, height: h } });
    const p = await ctx.newPage();
    await p.clock.install();
    const errs = [];
    p.on('pageerror', (e) => errs.push(String(e)));
    p.on('console', (m) => {
      if (m.type() === 'error') errs.push(m.text());
    });
    await p.goto(U, { waitUntil: 'load' });
    await p.fill('#tasks-key', 'read-key-test');
    await p.fill('#tasks-action-key', 'action-key-test');
    await p.click('.tasks-key-save');
    await p.waitForTimeout(1200);
    const s = await snap(p);
    const titles = await p.locator('[data-group="needs-you"] [data-role=title]:visible').allTextContents();
    ok(
      JSON.stringify(titles) === JSON.stringify(board.groups['needs-you'].slice(0, 5).map((r) => r.title)),
      name + ' first five titles',
    );
    const headers = await p
      .locator('[data-group] > :first-child:visible')
      .evaluateAll((els) =>
        Object.fromEntries(els.map((e) => [e.parentElement.dataset.group, Number(e.innerText.split(' ').pop())])),
      );
    ok(
      Object.entries(board.counts).every(
        ([k, n]) => k === 'ready' || headers[k] === n + (k === 'needs-you' ? board.counts.ready : 0),
      ),
      name + ' group counts',
    );
    ok(s.panelH < maxH, `${name} panel height ${s.panelH} < ${maxH}`);
    const need = s.groups.find((g) => g.k === 'needs-you');
    ok(need && need.vis === 5, `${name} waiting shows 5 cards (${need?.vis})`);
    ok(
      s.groups.filter((g) => !['needs-you'].includes(g.k)).every((g) => g.vis === 0),
      `${name} other groups closed`,
    );
    ok(!s.noise, `${name} no session/host noise visible`);
    ok(errs.length === 0, `${name} no console errors ${errs.slice(0, 2)}`);

    if (name === 'wide') {
      // group toggle persists
      await p.click('[data-group="later"] [data-role="group-toggle"]');
      let s2 = await snap(p);
      ok(s2.groups.find((g) => g.k === 'later').vis > 0, 'later opens on click');
      await p.reload({ waitUntil: 'load' });
      await p.waitForTimeout(800);
      s2 = await snap(p);
      ok(s2.groups.find((g) => g.k === 'later').vis > 0, 'later stays open after reload');
      await p.click('[data-group="later"] [data-role="group-toggle"]');
      ok((await snap(p)).groups.find((g) => g.k === 'later').vis === 0, 'later closes on click');
      // show all
      await p.click('[data-group="needs-you"] [data-role="show-all"]');
      s2 = await snap(p);
      ok(
        s2.groups.find((g) => g.k === 'needs-you').vis > 5,
        'show all reveals more: ' + s2.groups.find((g) => g.k === 'needs-you').vis,
      );
      await p.click('[data-role="show-fewer"]');
      const visibleCards = p.locator('[data-group="needs-you"] [data-item]:visible');
      ok((await visibleCards.count()) === 5, 'show fewer returns to five cards');
      await p.reload({ waitUntil: 'load' });
      await p.waitForTimeout(1000);
      ok((await visibleCards.count()) === 5, 'show fewer persists across reload');
      // title click shows detail
      const card = p
        .locator('[data-group="needs-you"] [data-item]')
        .filter({ has: p.locator('[data-role="title"]') })
        .first();
      const before = (await card.innerText()).length;
      await card.locator('[data-role="title"]').click();
      const after = (await card.innerText()).length;
      ok(after > before, `title click opens detail (${before} -> ${after})`);
      await card.locator('[data-role="title"]').click();
      ok((await card.innerText()).length === before, 'second click closes detail');
      // buttons: undo
      const n0 = posts().length;
      const id2 = await p
        .locator('[data-group="needs-you"] [data-item]')
        .filter({ has: p.locator('[data-act="later"]') })
        .first()
        .getAttribute('data-item');
      const c2 = p.locator('[data-item="' + id2 + '"]');
      await c2.locator('[data-act="later"]').click();
      await p.waitForTimeout(500);
      ok((await c2.locator('[data-role="undo"]').count()) === 1, 'undo shown after tap');
      await c2.locator('[data-role="undo"]').click();
      await finishUndo(p);
      ok(posts().length === n0, 'undo sends nothing');
      // old group buttons
      await p.click('[data-group="old"] [data-role="group-toggle"]');
      const acts = await p
        .locator('[data-group="old"] [data-item]')
        .first()
        .locator('[data-act]')
        .evaluateAll((els) => els.map((e) => e.dataset.act));
      ok(JSON.stringify(acts.sort()) === JSON.stringify(['done', 'file', 'keep']), 'old card buttons: ' + acts);

      for (const group of ['working', 'ideas', 'blocked', 'look', 'needs-work', 'later', 'done-ish']) {
        await p.click('[data-group="' + group + '"] [data-role="group-toggle"]');
        ok((await p.locator('[data-group="' + group + '"] [data-act]').count()) === 0, 'no actions in ' + group);
      }
    } else {
      const xs = await p
        .locator('[data-group="needs-you"] [data-item]')
        .first()
        .locator('[data-act]')
        .evaluateAll((els) =>
          els.map(
            (e) => Math.round(e.getBoundingClientRect().x) + ':' + Math.round(e.getBoundingClientRect().width),
          ),
        );
    }
    await ctx.close();
  }
  {
    const a = await open(1720, 1300);
    const other = await a.context().newPage();
    await other.goto(U, { waitUntil: 'load' });
    await other.waitForSelector('[data-group="needs-you"]');
    const later = a.locator('[data-group="needs-you"] [data-act="later"]').first();
    const before = posts().length;
    await later.click();
    await other.waitForSelector('[data-role="undo"]', { timeout: 3000 });
    await a.click('[data-role="undo"]');
    await a.waitForTimeout(9000);
    ok(posts().length === before, 'undo cancels in both tabs');
    await later.click();
    await other.waitForSelector('[data-role="undo"]', { timeout: 3000 });
    await a.waitForTimeout(9000);
    ok(posts().length === before + 1, 'two tabs send one POST total');
    // The sending tab clears its claim with the entry: no tab keeps an unsent tap behind.
    for (const [name, tab] of [['sending', a], ['other', other]]) {
      const left = await tab.evaluate(() =>
        Object.values(JSON.parse(localStorage.getItem('usage-dashboard-waiting-pending') || '{}')),
      );
      ok(left.every((e) => !e.body) && left.some((e) => e.sent), name + ' tab: tap marked sent, none left queued');
    }
    ok((await other.locator('[data-role="undo"]').count()) === 0, 'other tab: no undo left after the send');
    if (posts().length > before)
      await a.request.get(U + '/api/waiting/actions/seen?id=' + posts()[before].body.id + '&state=failed');
    await a.context().close();
  }
  {
    const a = await open(1720, 1300);
    const before = posts().length;
    await a.locator('[data-group="needs-you"] [data-act="later"]').first().click();
    await a.click('#tasks-forget');
    await finishUndo(a);
    ok(posts().length === before, 'forget keys cancels pending POST');
    ok(!(await a.locator('[data-item]:visible, [data-role="title"]:visible').count()) &&
      !(await a.locator('body').innerText()).includes(board.groups['needs-you'][0].title),
      'forget keys keeps card text hidden');
    ok(await a.evaluate(() => !Object.keys(JSON.parse(localStorage.getItem('usage-dashboard-waiting-pending') || '{}')).length),
      'forget keys clears pending storage');
    await a.context().close();
  }
  // no action key -> no buttons
  {
    const ctx = await b.newContext({ viewport: { width: 1720, height: 1300 } });
    const p = await ctx.newPage();
    await p.clock.install();
    await p.goto(U, { waitUntil: 'load' });
    await p.fill('#tasks-key', 'read-key-test');
    await p.click('.tasks-key-save');
    await p.waitForTimeout(1200);
    ok((await p.locator('[data-act]').count()) === 0, 'no buttons without action key');
    await ctx.close();
  }
  const p = await open(1720, 1300);
  await p.click('[data-group="needs-you"] [data-role="show-all"]');
  const ids = await p
    .locator('[data-group="needs-you"] [data-item]')
    .filter({ has: p.locator('[data-act="reply"]') })
    .evaluateAll((els) => els.map((e) => e.dataset.item));
  const card = (id) => p.locator(`[data-item="${id}"]`);
  const txt = async (id) => (await card(id).innerText()).replace(/\n+/g, ' | ');
  const liveBtns = (id) => card(id).locator('[data-act]:visible:enabled').count();
  // A: double tap -> one POST, disabled while queued, Sent state, survives reload, failed returns buttons
  const A = ids[0];
  let n0 = posts().length;
  await card(A).locator('[data-act="done"]').first().dblclick();
  await p.waitForTimeout(500);
  ok(/Queued/.test(await txt(A)), 'A queued text after double tap: ' + (await txt(A)).slice(-70));
  ok((await liveBtns(A)) === 0, 'A buttons disabled while queued');
  await finishUndo(p);
  let ps = posts().slice(n0);
  ok(
    ps.length === 1 && ps[0].body.action === 'done' && ps[0].body.note === '',
    `A exactly one POST (${ps.length}) ${JSON.stringify(ps.map((x) => x.body)).slice(0, 160)}`,
  );
  ok(
    /Sent\. Applies within 5 minutes/.test(await txt(A)) && (await liveBtns(A)) === 0,
    'A Sent text, buttons hidden',
  );
  await reload(p);
  ok(/Sent\. Applies/.test(await txt(A)), 'A Sent survives reload');
  await p.waitForTimeout(1500);
  ok(posts().slice(n0).length === 1, 'A no extra POSTs after reload (' + posts().slice(n0).length + ')');
  await p.request.get(
    `${U}/api/waiting/actions/seen?id=${ps[0].body.id}&state=failed&result=a%20conversation%20is%20working%20on%20this`,
  );
  await reload(p);
  ok(
    /a conversation is working on this/.test(await txt(A)) && (await liveBtns(A)) > 0,
    'A failed: message + buttons back: ' + (await txt(A)).slice(-110),
  );
  // B: reply -> applied
  const B = ids[1];
  n0 = posts().length;
  await card(B).locator('[data-act="reply"]').first().click();
  await card(B).locator('[data-role="reply-input"]').fill('call them Monday');
  const tag = await card(B)
    .locator('[data-role="reply-input"]')
    .evaluate((e) => e.tagName + ':' + e.rows)
    .catch(() => 'gone');
  await card(B).locator('[data-role="reply-send"]').click();
  await finishUndo(p);
  ps = posts().slice(n0);
  ok(
    ps.length === 1 && ps[0].body.note === 'call them Monday' && ps[0].body.action === 'reply',
    'B reply POST carries note',
  );
  await p.request.get(`${U}/api/waiting/actions/seen?id=${ps[0].body.id}&state=applied`);
  await reload(p);
  ok(
    /Answer sent/.test(await txt(B)) && (await liveBtns(B)) === 0,
    'B applied: Answer sent, no buttons: ' + (await txt(B)).slice(-80),
  );
  // C: expired
  const C = ids[2];
  n0 = posts().length;
  await card(C).locator('[data-act="later"]').first().click();
  await finishUndo(p);
  ps = posts().slice(n0);
  await p.request.get(`${U}/api/waiting/actions/seen?id=${ps[0].body.id}&state=expired`);
  await reload(p);
  ok(
    /Not applied/.test(await txt(C)) && (await liveBtns(C)) > 0,
    'C expired: text + buttons back: ' + (await txt(C)).slice(-90),
  );
  // D: undo
  const D = ids[3];
  n0 = posts().length;
  await card(D).locator('[data-act="yes"]').first().click();
  await p.waitForTimeout(900);
  await card(D).locator('[data-role="undo"]').click();
  await finishUndo(p);
  ok(posts().length === n0 && (await liveBtns(D)) > 0, 'D undo sends nothing, buttons back');
  // E: reload during the 8 s keeps the same id
  const E = ids[4];
  n0 = posts().length;
  await card(E).locator('[data-act="no"]').first().click();
  await p.waitForTimeout(600);
  const pend = await p.evaluate(() => localStorage.getItem('usage-dashboard-waiting-pending'));
  const eid = Object.values(JSON.parse(pend)).find((x) => x.body && x.body.action === 'no').id;
  await reload(p);
  await finishUndo(p);
  ps = posts().slice(n0);
  ok(ps.length === 1 && ps[0].body.id === eid, `E reload mid-wait sends same id once (${ps.length})`);
  // sizes
  const small = await p.evaluate(() =>
    [
      ...document.querySelectorAll(
        '#tasks-groups button, #tasks-groups a, #tasks-board-details button, #tasks-groups textarea, #tasks-groups input',
      ),
    ]
      .filter((e) => e.offsetParent)
      .filter((e) => e.getBoundingClientRect().height < 43.5 || parseFloat(getComputedStyle(e).fontSize) < 18)
      .map(
        (e) =>
          (e.dataset.role || e.dataset.act || e.className) +
          ':' +
          Math.round(e.getBoundingClientRect().height) +
          'px/' +
          getComputedStyle(e).fontSize,
      )
      .slice(0, 10),
  );
  ok(small.length === 0, 'wide tappables >=44px/18px: ' + small.join(', '));
  ok(tag.startsWith('TEXTAREA'), 'reply box is a multi-line box: ' + tag);
  // phone
  const q = await open(400, 860);
  const fid = await q
    .locator('[data-group="needs-you"] [data-item]')
    .filter({ has: q.locator('[data-act="yes"]') })
    .first()
    .getAttribute('data-item');
  const xs = await q
    .locator(`[data-item="${fid}"] [data-act]:visible`)
    .evaluateAll((els) =>
      els.map((e) => Math.round(e.getBoundingClientRect().x) + ':' + Math.round(e.getBoundingClientRect().width)),
    );
  ok(
    xs.length >= 5 && new Set(xs).size === 1 && +xs[0].split(':')[1] > 300,
    'phone buttons stacked full width: ' + xs.join(' '),
  );
  const ov = await q.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  ok(!ov, 'phone no sideways scroll');
  await q.close();

  // Exercise each remaining applied label with a real POST.
  await p.click('[data-group="old"] [data-role="group-toggle"]');
  const old = await p
    .locator('[data-group="old"] [data-item]')
    .evaluateAll((els) => els.map((e) => e.dataset.item));
  const cases = [
    [ids[5], 'done', 'Marked done'],
    [ids[6], 'yes', 'Answered yes'],
    [ids[7], 'no', 'Answered no'],
    [ids[8], 'later', 'Moved to Later'],
    [old[0], 'keep', 'Kept: asks again in 60 days'],
    [old[1], 'file', 'Filed'],
  ];
  n0 = posts().length;
  for (const [id, act] of cases)
    await card(id)
      .locator('[data-act="' + act + '"]')
      .click();
  await p.clock.runFor(9000);
  for (const [id] of cases) await card(id).getByText('Sent. Applies').waitFor();
  for (const { body } of posts().slice(n0))
    await p.request.get(U + '/api/waiting/actions/seen?id=' + body.id + '&state=applied');
  await reload(p);
  for (const [id, , label] of cases)
    ok((await txt(id)).includes(label) && (await liveBtns(id)) === 0, label + ' with no buttons');

  const pending = () => p.evaluate(() => JSON.parse(localStorage.getItem('usage-dashboard-waiting-pending')));
  const setStatus = (status) => fs.writeFileSync(statusFile, String(status));
  const actionResponse = () => p.waitForResponse((r) => r.url() === U + '/api/waiting/action', { timeout: 5000 });
  const tap = async (id) => {
    await card(id).locator('[data-act="done"]').click();
    const saved = (await pending())[id + ':done'];
    const response = actionResponse();
    await p.clock.fastForward(8100);
    await response;
    return saved;
  };
  const F = ids[9];
  setStatus(503);
  let fetches = 0;
  p.on('response', (r) => {
    if (r.url() === U + '/api/waiting' && r.status() === 200) fetches++;
  });
  await reload(p);
  fetches = 0;
  const saved = await tap(F);
  const attempts = () => posts().filter((x) => x.body.item_id === F);
  await p.clock.runFor(20000);
  await p.clock.runFor(3000); // Cross the normal 30-second poll.
  await p.waitForTimeout(500);

  ok(
    fetches > 0 &&
      attempts().length === 1 + fetches &&
      attempts().every((x) => x.status === 503 && JSON.stringify(x.body) === JSON.stringify(saved.body)),
    '503 sends once plus one per successful fetch (' + attempts().length + ' attempts, ' + fetches + ' fetches)',
  );
  setStatus(200);
  await reload(p);
  const accepted = attempts().filter((x) => x.status === 200);
  ok(
    accepted.length === 1 && accepted[0].body.id === saved.id && (await txt(F)).includes('Sent. Applies'),
    'recovery accepts same id once and shows Sent',
  );

  // Abort the first POST. A failed board fetch must leave the saved body alone.
  const J = ids[14];
  let aborted = 0;
  await p.route('**/api/waiting/action', (route) => {
    aborted++;
    return route.abort();
  });
  await card(J).locator('[data-act="done"]').click();
  const original = (await pending())[J + ':done'];
  await finishUndo(p);
  await p.route('**/api/waiting', (route) => route.fulfill({ status: 503 }), { times: 1 });
  await p.reload({ waitUntil: 'load' });
  await p.waitForTimeout(1200);
  ok(
    aborted === 1 && (await pending())[J + ':done'].id === original.id,
    'network failure waits through unsuccessful board fetch',
  );
  await p.unroute('**/api/waiting/action');
  await reload(p);
  const retried = posts().filter((x) => x.body.item_id === J);
  ok(
    retried.length === 1 && JSON.stringify(retried[0].body) === JSON.stringify(original.body),
    'network retry keeps original body',
  );

  const G = ids[10];
  setStatus(429);
  await tap(G);
  await card(G).getByText('too many actions').waitFor();
  ok(
    (await txt(G)).includes('too many actions, try again shortly') && (await liveBtns(G)) > 0,
    '429 message and buttons back',
  );

  const H = ids[11];
  setStatus(503);
  await tap(H);
  await p.evaluate(() => {
    const k = 'usage-dashboard-waiting-pending';
    const entries = JSON.parse(localStorage.getItem(k));
    for (const e of Object.values(entries)) if (e.body) e.at -= 86400000;
    localStorage.setItem(k, JSON.stringify(entries));
  });
  await reload(p);
  ok(
    (await txt(H)).includes('Not sent: try again') && (await liveBtns(H)) > 0 && !(await pending())[H + ':done'],
    '24-hour failure drops and restores buttons',
  );

  const I = ids[12];
  n0 = posts().length;
  await p.evaluate(() => {
    const write = Storage.prototype.setItem;
    Storage.prototype.setItem = function (k, v) {
      if (k === 'usage-dashboard-waiting-pending') throw new Error('full');
      return write.call(this, k, v);
    };
  });
  await card(I).locator('[data-act="done"]').click();
  await p.clock.runFor(9000);
  ok(
    (await txt(I)).includes('Could not save this tap: try again') &&
      (await liveBtns(I)) > 0 &&
      posts().length === n0,
    'storage failure restores buttons without POST',
  );
  await reload(p);
  setStatus(401);
  await tap(ids[13]);
  await p.getByText('Action key was not accepted').waitFor({ timeout: 5000 });
  ok(
    (await p.evaluate(() => !localStorage.getItem('usage-dashboard-action-key'))) &&
      (await p.innerText('#tasks-status')).includes('has been cleared'),
    '401 clears action key and explains',
  );
}
