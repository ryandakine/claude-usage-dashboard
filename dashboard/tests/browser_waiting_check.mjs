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
    // A tap is saved after the page takes the cross-tab lock, a moment after the click.
    await page.waitForTimeout(150);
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
        Object.values(JSON.parse(localStorage.getItem('usage-dashboard-waiting-pending-v2') || '{}')),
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
    ok(await a.evaluate(() => !Object.keys(JSON.parse(localStorage.getItem('usage-dashboard-waiting-pending-v2') || '{}')).length),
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
  const pend = await p.evaluate(() => localStorage.getItem('usage-dashboard-waiting-pending-v2'));
  const eid = Object.values(JSON.parse(pend)).find((x) => x.body && x.body.action === 'no').id;
  await reload(p);
  await finishUndo(p);
  ps = posts().slice(n0);
  ok(ps.length === 1 && ps[0].body.id === eid, `E reload mid-wait sends same id once (${ps.length})`);
  // End E's fast polling window before the independent retry cases.
  await p.request.get(U + '/api/waiting/actions/seen?id=' + eid + '&state=applied');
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
  await p.waitForTimeout(150);
  await p.clock.runFor(9000);
  for (const [id] of cases) await card(id).getByText('Sent. Applies').waitFor();
  for (const { body } of posts().slice(n0))
    await p.request.get(U + '/api/waiting/actions/seen?id=' + body.id + '&state=applied');
  await reload(p);
  for (const [id, , label] of cases)
    ok((await txt(id)).includes(label) && (await liveBtns(id)) === 0, label + ' with no buttons');

  const pending = () => p.evaluate(() => JSON.parse(localStorage.getItem('usage-dashboard-waiting-pending-v2')));
  const setStatus = (status) => fs.writeFileSync(statusFile, String(status));
  const actionResponse = () => p.waitForResponse((r) => r.url() === U + '/api/waiting/action', { timeout: 5000 });
  const tap = async (id) => {
    await card(id).locator('[data-act="done"]').click();
    await card(id).locator('[data-role="undo"]').waitFor();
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
  // Even during Undo, F can trigger a successful poll and hence a retry.
  let failedBoards = 0;
  await p.route('**/api/waiting', (route) => {
    failedBoards++;
    return route.fulfill({ status: 503 });
  });
  await card(J).locator('[data-act="done"]').click();
  await card(J).locator('[data-role="undo"]').waitFor();
  const original = (await pending())[J + ':done'];
  await finishUndo(p);
  const beforeReload = failedBoards;
  await p.reload({ waitUntil: 'load' });
  await p.waitForTimeout(1200);
  ok(
    failedBoards > beforeReload && aborted === 1 &&
      JSON.stringify((await pending())[J + ':done'].body) === JSON.stringify(original.body),
    'network failure waits through unsuccessful board fetch',
  );
  await p.unroute('**/api/waiting');
  await p.unroute('**/api/waiting/action');
  await reload(p);
  const retried = posts().filter((x) => x.body.item_id === J);
  ok(
    retried.length === 1 && JSON.stringify(retried[0].body) === JSON.stringify(original.body),
    'network retry keeps original body',
  );

  // Finish both successful sends so they cannot trigger another retry
  // between a controlled POST response and the next reload.
  for (const id of [saved.id, original.id])
    await p.request.get(U + '/api/waiting/actions/seen?id=' + id + '&state=applied');
  await reload(p);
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
  const failed = await tap(H);
  // Response headers can arrive before the 503 handler releases its claim.
  await p.waitForFunction((key) => {
    const entry = JSON.parse(localStorage.getItem('usage-dashboard-waiting-pending-v2'))[key];
    return entry && !entry.due && !entry.sending;
  }, H + ':done');
  await p.evaluate(() => {
    const k = 'usage-dashboard-waiting-pending-v2';
    const entries = JSON.parse(localStorage.getItem(k));
    for (const e of Object.values(entries)) if (e.body) e.at -= 86400000;
    localStorage.setItem(k, JSON.stringify(entries));
  });
  await reload(p);
  ok(
    posts().filter((x) => x.body.id === failed.id).length === 1 &&
    (await txt(H)).includes('Not sent: try again') && (await liveBtns(H)) > 0 && !(await pending())[H + ':done'],
    '24-hour failure drops and restores buttons',
  );

  const I = ids[12];
  n0 = posts().length;
  await p.evaluate(() => {
    const write = Storage.prototype.setItem;
    Storage.prototype.setItem = function (k, v) {
      if (k === 'usage-dashboard-waiting-pending-v2') throw new Error('full');
      return write.call(this, k, v);
    };
  });
  await card(I).locator('[data-act="done"]').click();
  await p.waitForTimeout(150);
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
  await p.locator('[data-group="old"] [data-role="group-toggle"]').click();
  ok(
    (await p.evaluate(() => !localStorage.getItem('usage-dashboard-action-key'))) &&
      (await p.innerText('#tasks-status')).includes('has been cleared'),
    '401 clears action key and explains',
  );
  // 13, first part: an old server answer carries no history, so no group.
  ok((await p.locator('[data-group="changed"]').count()) === 0, '13 no Changed today group without history');
  await p.context().close();
  setStatus(200);

  // 12. One scheduler: about every 5 s after a send, back to 30 s once the
  // server reports the action applied and once the 2-minute window passes.
  {
    const r = await open(1720, 1300);
    const seen = [];
    r.on('response', (resp) => {
      if (resp.url() === U + '/api/waiting' && resp.status() === 200) seen.push(resp);
    });
    // Give each real HTTP response time to re-arm the fake clock's timer.
    const countFetches = async (ms) => {
      const start = seen.length;
      for (let left = ms; left > 0; left -= 1000) {
        await r.clock.runFor(Math.min(left, 1000));
        await r.waitForTimeout(40);
      }
      return seen.length - start;
    };
    const quiet = await countFetches(20000);
    ok(quiet === 0 && (await countFetches(12000)) === 1, '12 idle board polls once near 30 s');
    const row = r.locator(`[data-item="${D}"]`);
    const before = posts().length;
    await row.locator('[data-act="done"]').click();
    await finishUndo(r);
    const sent = posts().slice(before);
    ok(
      sent.length === 1 && sent[0].status === 200 && (await row.innerText()).includes('Sent. Applies within 5 minutes.'),
      '12 old server answer keeps the old Sent text',
    );
    await r.evaluate(() => {
      const original = window.fetch;
      window.boardTimes = [];
      window.fetch = function (url, ...args) {
        if (url === '/api/waiting') window.boardTimes.push(Date.now());
        return original.call(this, url, ...args);
      };
    });
    const fast = await countFetches(20000);
    const times = await r.evaluate(() => window.boardTimes);
    const gaps = times.slice(1).map((time, i) => time - times[i]);
    ok(fast >= 3 && fast <= 4 && times.length === fast && gaps.every((ms) => ms >= 4000 && ms <= 6500), '12 board fetched about every 5 s (' + fast + ' in 20 s)');
    await r.request.get(U + '/api/waiting/actions/seen?id=' + sent[0].body.id + '&state=applied');
    await countFetches(6000);
    await row.getByText('Marked done').waitFor({ timeout: 5000 });
    const settled = await countFetches(20000);
    ok(settled === 0 && (await countFetches(12000)) === 1, '12 polling slows once the server reports applied (' + settled + ' in 20 s)');

    const other = r.locator(`[data-item="${C}"]`);
    await other.locator('[data-act="later"]').click();
    await finishUndo(r);
    await other.getByText('Sent. Applies').waitFor({ timeout: 5000 });
    const aged = await countFetches(20000);
    ok(aged >= 3 && aged <= 4, '12 a fresh send polls fast again (' + aged + ' in 20 s)');
    await r.clock.fastForward(60000);
    await r.waitForTimeout(400);
    await r.reload({ waitUntil: 'load' });
    await other.getByText('Sent. Applies').waitFor({ timeout: 5000 });
    const kept = await countFetches(20000);
    ok(kept >= 3 && kept <= 4, '12 a reload inside the window stays fast (' + kept + ' in 20 s)');
    await countFetches(25000);
    const slow = await countFetches(35000);
    ok(slow === 1, '12 back to 30 s after the original deadline (' + slow + ' in 35 s)');
    await r.context().close();
  }

  // The fast wording only while the server reports a fast worker.
  {
    const ctx = await b.newContext({ viewport: { width: 1720, height: 1300 } });
    const r = await ctx.newPage();
    await r.clock.install();
    await r.route('**/api/waiting', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ ...board, fast_apply: true }),
      }),
    );
    await r.goto(U, { waitUntil: 'load' });
    await r.fill('#tasks-key', 'read-key-test');
    await r.fill('#tasks-action-key', 'action-key-test');
    await r.click('.tasks-key-save');
    await r.waitForTimeout(1000);
    const card = r.locator(`[data-item="${D}"]`);
    await card.locator('[data-act="done"]').click();
    await r.waitForTimeout(150);
    await r.clock.runFor(9000);
    await r.waitForTimeout(500);
    ok(
      (await card.innerText()).includes('Sent. Usually applies within a minute.'),
      '12 "Usually applies within a minute" only with fast_apply',
    );
    await ctx.close();
  }

  // 13. "Changed today": folded with its count, and a Put back that posts
  // exactly one restore with the right undo id.
  const filed = posts().find(({ body }) => body.item_id === old[1] && body.action === 'file').body;
  const history = [
    { id: 'undo-done', item_id: '00000000000000000000000010', action: 'done', title: 'the finished task', done_at: Math.floor(Date.now() / 1000) - 600, restorable: true, restore: null },
    { id: filed.id, item_id: filed.item_id, action: 'file', title: 'the filed note', done_at: 1765840000, restorable: true, restore: null },
    { id: 'undo-no', item_id: '00000000000000000000000012', action: 'no', title: 'the refused ask', done_at: 1765830000, restorable: false, restore: null },
    { id: 'undo-queued', item_id: '00000000000000000000000013', action: 'later', title: 'moving back', done_at: 1765820000, restorable: true, restore: { state: 'queued', result: '' } },
    { id: 'undo-applied', item_id: '00000000000000000000000014', action: 'done', title: 'already back', done_at: 1765810000, restorable: true, restore: { state: 'applied', result: '' } },
    { id: 'undo-failed', item_id: '00000000000000000000000015', action: 'done', title: 'could not', done_at: 1765800000, restorable: true, restore: { state: 'failed', result: 'a conversation is working on this' } },
  ];
  const histBody = JSON.stringify({ ...board, history, history_more: 3, can_restore: true });
  {
    const first = await open(1720, 1300);
    const ctx = first.context();
    const sent = { id: 'sent-a', item_id: A, action: 'done', state: 'applied' };
    const requests = [];
    await ctx.route('**/api/waiting/action', (route) => {
      requests.push(route.request().postDataJSON());
      return route.fulfill({ json: {} });
    });
    await ctx.route('**/api/waiting', (route) => route.fulfill({ json: { ...board, history, can_restore: true, actions: [] } }));
    await first.evaluate((item) => {
      const at = Date.now();
      localStorage.setItem('usage-dashboard-waiting-pending-v2', JSON.stringify({
        ['sent:' + item]: { sent: true, id: 'sent-a', item, action: 'done', at },
        'restore:undo-done': { id: 'x', at, tapped: at - 1000, due: at + 15000,
          body: { id: 'x', item_id: '00000000000000000000000010', action: 'restore', undo_id: 'undo-done' } },
      }));
    }, A);
    await first.reload();
    await first.locator('[data-group="changed"] [data-role="group-toggle"]').click();
    const other = await ctx.newPage();
    await other.addInitScript(() => window.addEventListener('storage', (event) => event.stopImmediatePropagation(), true));
    await other.goto(U);
    const cardA = other.locator('[data-group="needs-you"] [data-item]').first();
    await cardA.getByText('Sent. Applies').waitFor();
    await other.locator('[data-undo="undo-done"] [data-role="undo"]').waitFor();
    await first.locator('[data-undo="undo-done"] [data-role="undo"]').click();
    await first.locator('[data-undo="undo-done"] [data-act="restore"]').waitFor();
    await other.route('**/api/waiting', (route) => route.fulfill({ json: { ...board, history, can_restore: true, actions: [sent] } }));
    await other.clock.runFor(6000);
    await cardA.getByText('Marked done').waitFor();
    const keys = () => other.evaluate(() => Object.keys(JSON.parse(localStorage.getItem('usage-dashboard-waiting-pending-v2') || '{}')));
    const pruned = await keys();
    await other.clock.runFor(16000);
    await other.waitForTimeout(300);
    ok(!pruned.includes('sent:' + A) && ![...pruned, ...await keys()].some((k) => k.startsWith('restore:')) &&
      !requests.some((body) => body.action === 'restore'), '13 stale tab pruning a sent action cannot revive a canceled Put back');
    await ctx.close();
  }
  {
    const page = await open(1720, 1300);
    const requests = [];
    await page.route('**/api/waiting/action', (route) => {
      requests.push(route.request().postDataJSON());
      return route.fulfill({ json: {} });
    });
    await page.evaluate((item_id) => {
      localStorage.setItem('usage-dashboard-waiting-pending', JSON.stringify({
        [item_id + ':done']: { id: 'legacy', at: Date.now(), due: Date.now() - 1,
          body: { id: 'legacy', item_id, action: 'done', note: '' } },
      }));
    }, A);
    await page.reload();
    await page.waitForSelector('[data-group="needs-you"]');
    await finishUndo(page);
    ok(requests.length === 0, '13 the new page ignores pending actions under the old storage name');
    await page.context().close();
  }
  const hctx = await b.newContext({ viewport: { width: 1720, height: 1300 } });
  const h = await hctx.newPage();
  await h.clock.install();
  await h.route('**/api/waiting', async (route) => {
    // Keep the fixture's actual actions. Add history as a newer server would.
    const response = await route.fetch();
    const data = await response.json();
    const restore = posts().find((x) => x.status === 200 && x.body.undo_id === filed.id);
    const rows = history.map((row) => row.id === filed.id && restore
      ? { ...row, restore: { state: restore.state, result: '' } } : row);
    await route.fulfill({ response, json: { ...data, history: rows, history_more: 3, can_restore: true } });
  });
  await h.goto(U, { waitUntil: 'load' });
  await h.fill('#tasks-key', 'read-key-test');
  await h.fill('#tasks-action-key', 'action-key-test');
  await h.click('.tasks-key-save');
  await h.waitForTimeout(1000);
  await h.locator('[data-group="old"] [data-role="group-toggle"]').click();
  const filedCard = h.locator(`[data-item="${filed.item_id}"]`);
  ok((await filedCard.innerText()).includes('Filed') && !(await filedCard.locator('[data-act]').count()),
    '13 the filed card starts without actions');
  const changed = h.locator('[data-group="changed"]');
  ok((await changed.locator('[data-role="group-toggle"]').innerText()) === 'Changed today 6', '13 folded header shows the count');
  ok((await changed.locator('[data-role="history-row"]').count()) === 0, '13 the group starts folded');
  await changed.locator('[data-role="group-toggle"]').click();
  const hrow = (undo) => changed.locator('[data-undo="' + undo + '"]');
  const htext = async (undo) => (await hrow(undo).innerText()).replace(/\n+/g, ' | ');
  ok(
    (await htext('undo-done')).includes('the finished task') &&
      (await htext('undo-done')).includes('Marked done') &&
      (await hrow('undo-done').locator('.tasks-age').innerText()) === '10 min ago',
    '13 a row shows its title, action and age',
  );
  ok((await htext(filed.id)).includes('Filed'), '13 Filed');
  ok((await htext('undo-no')).includes('Answered no'), '13 Answered no');
  ok((await hrow('undo-done').locator('[data-act="restore"]').count()) === 1, '13 Put back on a restorable row');
  ok((await hrow('undo-no').locator('[data-act="restore"]').count()) === 0, '13 no Put back on a row that cannot be restored');
  ok((await htext('undo-queued')).includes('Putting back...') && (await hrow('undo-queued').locator('[data-act]').count()) === 0, '13 a queued restore says Putting back');
  ok((await htext('undo-applied')).includes('Put back') && (await hrow('undo-applied').locator('[data-act]').count()) === 0, '13 an applied restore says Put back, no button');
  ok((await htext('undo-failed')).includes('a conversation is working on this') && (await hrow('undo-failed').locator('[data-act]').count()) === 0, '13 a failed restore shows the message, no button');
  ok((await changed.innerText()).includes('3 older changes not shown'), '13 history_more is shown');
  const n13 = posts().length;
  await hrow('undo-done').locator('[data-act="restore"]').click();
  await h.clock.runFor(4000);
  await hrow('undo-done').locator('[data-role="undo"]').click();
  await h.waitForTimeout(150);
  await h.clock.runFor(9000);
  await h.waitForTimeout(300);
  ok(posts().length === n13, '13 Undo within 8 s sends nothing');
  await hrow(filed.id).locator('[data-act="restore"]').click();
  await hrow(filed.id).locator('[data-role="undo"]').waitFor();
  const restoreKey = 'restore:' + filed.id;
  const savedRestore = await h.evaluate((key) =>
    JSON.parse(localStorage.getItem('usage-dashboard-waiting-pending-v2'))[key], restoreKey);
  await finishUndo(h);
  const restores = posts().slice(n13);
  ok(
    restores.length === 1 && restores[0].status === 200 && restores[0].body.action === 'restore' &&
      restores[0].body.undo_id === filed.id && restores[0].body.item_id === filed.item_id &&
      restores[0].body.id === savedRestore?.id,
    '13 one POST with action restore and the right undo id',
  );
  const sentRestore = () => h.evaluate((key) =>
    JSON.parse(localStorage.getItem('usage-dashboard-waiting-pending-v2'))['sent:' + key], restoreKey);
  ok((await sentRestore())?.id === savedRestore?.id && (await htext(filed.id)).includes('Putting back...'),
    '13 accepted restore keeps the same id while waiting for history');
  await reload(h);
  ok((await hrow(filed.id).locator('.tasks-result').allInnerTexts()).join('') === 'Putting back...' &&
    !(await filedCard.locator('[data-act]').count()), '13 queued restore keeps the card closed');
  await h.request.get(U + '/api/waiting/actions/seen?id=' + restores[0].body.id + '&state=applied');
  await h.clock.runFor(5500);
  await filedCard.locator('[data-act="file"]:enabled').waitFor({ timeout: 5000 });
  ok((await hrow(filed.id).locator('.tasks-result').allInnerTexts()).join('') === 'Put back' &&
    !(await sentRestore()) && !(await hrow(filed.id).locator('[data-act]').count()) && posts().length === n13 + 1 &&
    (await filedCard.locator('[data-act="keep"]:enabled').isVisible()),
    '13 applied restore clears Putting back and returns the card buttons without reposting');
  await hctx.close();

  // No action key: the group still lists the changes, but with no buttons.
  {
    const ctx = await b.newContext({ viewport: { width: 1720, height: 1300 } });
    const r = await ctx.newPage();
    await r.clock.install();
    await r.route('**/api/waiting', (route) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: histBody }),
    );
    await r.goto(U, { waitUntil: 'load' });
    await r.fill('#tasks-key', 'read-key-test');
    await r.click('.tasks-key-save');
    await r.waitForTimeout(1000);
    await r.locator('[data-group="changed"] [data-role="group-toggle"]').click();
    ok((await r.locator('[data-group="changed"] [data-role="history-row"]').count()) === history.length &&
      (await r.locator('[data-group="changed"] [data-act]').count()) === 0, '13 no action key means no buttons');
    await ctx.close();
  }

  // A 409 from the server shows its message on the row.
  {
    const ctx = await b.newContext({ viewport: { width: 1720, height: 1300 } });
    const r = await ctx.newPage();
    await r.clock.install();
    await r.route('**/api/waiting', (route) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: histBody }),
    );
    await r.route('**/api/waiting/action', (route) =>
      route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ error: 'changed again since: not put back' }) }),
    );
    await r.goto(U, { waitUntil: 'load' });
    await r.fill('#tasks-key', 'read-key-test');
    await r.fill('#tasks-action-key', 'action-key-test');
    await r.click('.tasks-key-save');
    await r.waitForTimeout(1000);
    await r.locator('[data-group="changed"] [data-role="group-toggle"]').click();
    const refused = r.locator('[data-undo="undo-done"]');
    await refused.locator('[data-act="restore"]').click();
    await r.waitForTimeout(150);
    await r.clock.runFor(9000);
    await r.waitForTimeout(500);
    ok((await refused.innerText()).includes('changed again since: not put back'), '13 a 409 shows the server message on the row');
    await ctx.close();
  }

  // 14. "Do next" ledger rows show the "You:" line and the card's buttons, and
  // a tap in one place shows on the other. Git rows have no buttons.
  {
    const d = await open(1720, 1300);
    const strip = d.locator('#tasks-next-list .tasks-next-item');
    ok((await strip.count()) === 2, '14 Do next lists the ledger row and the git row');
    const ledger = strip.filter({ hasText: 'pay the invoice' });
    const git = strip.filter({ hasText: 'ready pr 1' });
    ok((await ledger.locator('.tasks-next-line').innerText()) === 'You: ' + board.groups['needs-you'][0].next, '14 the ledger row shows its You: line');
    const stripActs = await ledger.locator('[data-act]:visible:enabled').evaluateAll((els) => els.map((e) => e.dataset.act).sort());
    const cardActs = await d
      .locator('[data-group="needs-you"] [data-item]')
      .first()
      .locator('[data-act]:visible:enabled')
      .evaluateAll((els) => els.map((e) => e.dataset.act).sort());
    ok(stripActs.length > 0 && JSON.stringify(stripActs) === JSON.stringify(cardActs), '14 Do next shows the same buttons as the card');
    ok((await git.count()) === 1 && (await git.locator('[data-act]').count()) === 0 && (await git.locator('.tasks-next-line').count()) === 0, '14 a git row has no buttons and no You: line');
    const item = d.locator('[data-group="needs-you"] [data-item]').first();
    await ledger.locator('[data-act="done"]').click();
    await item.locator('[data-role="undo"]').waitFor();
    ok((await item.innerText()).includes('Queued: done'), '14 a tap in Do next shows the queued state on the card');
    await item.locator('[data-role="undo"]').click();
    await d.waitForTimeout(150);
    await d.clock.runFor(9000);
    await item.locator('[data-act="later"]').click();
    await ledger.locator('[data-role="undo"]').waitFor();
    ok((await ledger.innerText()).includes('Queued: later'), '14 a tap on the card shows the queued state in Do next');
    await d.context().close();
  }

  for (const fromTop of [true, false]) {
    const page = await open(1720, 1300);
    const replies = [];
    await page.route('**/api/waiting/action', (route) => {
      replies.push(route.request().postDataJSON());
      return route.fulfill({ json: {} });
    });
    const top = page.locator('#tasks-next-list .tasks-next-item').filter({ hasText: 'pay the invoice' });
    const card = page.locator('[data-group="needs-you"] [data-item]').first();
    const [source, dest] = fromTop ? [top, card] : [card, top];
    await dest.locator('[data-act="reply"]:visible').click();
    await source.locator('[data-act="reply"]:visible').click();
    await dest.locator('textarea').fill('Monday');
    await source.locator('textarea').fill('Tuesday');
    const mirrored = await dest.locator('textarea').inputValue();
    await dest.locator('[data-role="reply-send"]').click();
    await dest.locator('[data-role="undo"]').waitFor();
    await finishUndo(page);
    ok(mirrored === 'Tuesday' && replies.length === 1 && replies[0].action === 'reply' &&
      replies[0].item_id === A && replies[0].note === 'Tuesday',
      '14 latest Reply from ' + (fromTop ? 'Do next sent by card' : 'card sent by Do next'));
    await page.context().close();
  }

  // 15. Sizes: the new buttons and text clear the floors, and a phone wraps
  // them without scrolling sideways.
  {
    const s = await open(1720, 1300);
    await s.route('**/api/waiting', (route) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: histBody }),
    );
    await s.reload({ waitUntil: 'load' });
    await s.waitForTimeout(900);
    await s.locator('[data-group="changed"] [data-role="group-toggle"]').click();
    for (const width of [1720, 400]) {
      await s.setViewportSize({ width, height: 860 });
      const sizes = await s.evaluate(() => {
        const changed = document.querySelector('[data-group="changed"]');
        const next = document.querySelector('#tasks-next-list');
        const buttons = [...changed.querySelectorAll('button'), ...next.querySelectorAll('button')].filter((el) => !el.hidden);
        const labels = [...changed.querySelectorAll('.tasks-title,.tasks-age,p'), ...next.querySelectorAll('.tasks-next-line,.tasks-next-label')];
        return {
          height: Math.min(...buttons.map((el) => el.getBoundingClientRect().height)),
          font: Math.min(...buttons.concat(labels).map((el) => parseFloat(getComputedStyle(el).fontSize))),
          restore: changed.querySelectorAll('[data-act="restore"]').length,
          next: next.querySelectorAll('[data-act]').length,
        };
      });
      ok(sizes.restore === 2 && sizes.next > 0 && sizes.height >= 44 && sizes.font >= 18,
        '15 history and Do next at ' + width + ' px: ' + JSON.stringify(sizes));
    }
    const item = s.locator('#tasks-next-list .tasks-next-item').first();
    const placed = await item.evaluate((el) => {
      const nameEl = el.querySelector('.tasks-title');
      const buttonEl = el.querySelector('[data-act]');
      if (!nameEl || !buttonEl) {
        return { nameBottom: 0, buttonTop: 0, buttonH: 0 };
      }
      return {
        nameBottom: nameEl.getBoundingClientRect().bottom,
        buttonTop: buttonEl.getBoundingClientRect().top,
        buttonH: buttonEl.getBoundingClientRect().height,
      };
    });
    ok(
      placed.buttonH >= 44 && placed.buttonTop >= placed.nameBottom - 1,
      '15 at 400 px the buttons wrap under the name (' + placed.buttonTop + ' vs ' + placed.nameBottom + ', ' + placed.buttonH + ' px)',
    );
    const scroll = await s.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    ok(!scroll, '15 at 400 px nothing scrolls sideways');
    await s.context().close();
  }
}
