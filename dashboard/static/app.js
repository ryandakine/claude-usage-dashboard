(() => {
  'use strict';

  const POLL_MS = 30000;
  const FETCH_TIMEOUT_MS = 10000;
  const TICK_MS = 1000;
  const RESIZE_DEBOUNCE_MS = 120;
  const SVG_NS = 'http://www.w3.org/2000/svg';

  const VALID_ZONES = new Set(['ok', 'cheaper', 'no-helpers', 'stop', 'unknown']);
  const DEFAULT_ZONE_LABELS = {
    'ok': 'OK',
    'cheaper': 'SWITCH TO CHEAPER MODELS',
    'no-helpers': 'NO NEW HELPERS',
    'stop': 'HARD STOP',
    'unknown': 'NO READING'
  };

  // High-luminance psychedelic colors (all >= 7:1 contrast against #06050b dark ink)
  const FAMILY_PALETTES = {
    opus: ['#ff55d8', '#ff85e8', '#ffa8f0'],
    sonnet: ['#00e5ff', '#5ceeff', '#99f5ff'],
    fable: ['#ffe033', '#fff066', '#ffbf3f'],
    haiku: ['#39ff88', '#7dffb0', '#b2ffd0'],
    other: ['#b58cff', '#d2b3ff', '#ff9e57']
  };

  const dom = {
    refreshStatus: document.getElementById('refresh-status'),
    unreachableBanner: document.getElementById('unreachable-banner'),
    unreachableDetail: document.getElementById('unreachable-detail'),
    weeklyPanel: document.getElementById('weekly-panel'),
    zoneBadge: document.getElementById('zone-badge'),
    staleBadge: document.getElementById('stale-badge'),
    weeklyPct: document.getElementById('weekly-pct'),
    weeklyAsOf: document.getElementById('weekly-as-of'),
    weeklyReset: document.getElementById('weekly-reset'),
    weeklyOffer: document.getElementById('weekly-offer'),
    projectionPrimary: document.getElementById('projection-primary'),
    projectionStop: document.getElementById('projection-stop'),
    thresholdsBar: document.getElementById('thresholds-bar'),
    fiveHourText: document.getElementById('five-hour-text'),
    fiveHourTrack: document.getElementById('five-hour-track'),
    fiveHourFill: document.getElementById('five-hour-fill'),
    climbDeltas: document.getElementById('climb-deltas'),
    sparklineWrap: document.getElementById('sparkline-wrap'),
    sparklineLegend: document.getElementById('sparkline-legend'),
    totalCost: document.getElementById('total-cost'),
    modelBar: document.getElementById('model-bar'),
    modelFamiliesSection: document.getElementById('model-families-section'),
    modelFamilies: document.getElementById('model-families'),
    modelExactHeading: document.getElementById('model-exact-heading'),
    modelLegend: document.getElementById('model-legend'),
    sessionsCount: document.getElementById('sessions-count'),
    sessionsList: document.getElementById('sessions-list'),
    hostsCount: document.getElementById('hosts-count'),
    hostsList: document.getElementById('hosts-list'),
    warningsPanel: document.getElementById('warnings-panel'),
    warningsList: document.getElementById('warnings-list'),
    accountsPanel: document.getElementById('accounts-panel'),
    accountsList: document.getElementById('accounts-list'),
    tasksPanel: document.getElementById('tasks-panel'),
    tasksForget: document.getElementById('tasks-forget'),
    tasksKeyForm: document.getElementById('tasks-key-form'),
    tasksKey: document.getElementById('tasks-key'),
    tasksActionKey: document.getElementById('tasks-action-key'),
    tasksBoardDetails: document.getElementById('tasks-board-details'),
    tasksStatus: document.getElementById('tasks-status'),
    tasksCounts: document.getElementById('tasks-counts'),
    tasksScans: document.getElementById('tasks-scans'),
    tasksWarnings: document.getElementById('tasks-warnings'),
    tasksNext: document.getElementById('tasks-next'),
    tasksNextList: document.getElementById('tasks-next-list'),
    tasksGroups: document.getElementById('tasks-groups')
  };

  const ACCOUNT_LABELS = {
    'ok': 'OK',
    'warn': 'GETTING FULL',
    'high': 'NEARLY OUT',
    'out': 'OUT',
    'unknown': 'NO READING',
    'cooling': 'COOLING OFF',
    'activity': 'NO METER'
  };

  const ACCOUNT_ERROR_REASONS = {
    'cli-missing': 'program not found',
    'timeout': 'no answer',
    'unreachable': 'host unreachable',
    'signed-out': 'signed out',
    'bad-output': 'unexpected answer',
    'failed': 'could not read',
    'log-missing': 'run log not found',
    'config': 'accounts config is invalid; run the collector with --dry-run'
  };

  const ACCOUNT_LEVELS = new Set(['ok', 'warn', 'high', 'out', 'unknown']);

  let lastData = null;
  let lastFetchMs = null;
  let isUnreachable = false;
  let fetchInFlight = false;
  let lastSparklineWidth = 0;
  let lastHeroAvailWidth = 0;
  let resizeTimerId = null;

  // The board has its own clock, its own failure and its own key. None of
  // these may change the Claude panels or the page-wide unreachable banner.
  const TASKS_KEY_NAME = 'usage-dashboard-waiting-key';
  const TASKS_ACTION_KEY_NAME = 'usage-dashboard-action-key';
  const TASKS_PENDING_NAME = 'usage-dashboard-waiting-pending-v2';
  const TASKS_OPEN_NAME = 'usage-dashboard-waiting-open';
  // "Waiting on you" shows this many cards before "Show all N" (plan U1).
  const TASKS_NEEDS_YOU_SHOWN = 5;
  // A tap shows "Queued" for this long; Undo in that window sends nothing (U4).
  const TASKS_UNDO_MS = 8000;
  // A second tap inside this window is the same tap landing on Undo. Ignore it.
  const TASKS_UNDO_ARM_MS = 600;
  // A "sent" record older than this is dropped even if the server never reports it.
  const TASKS_SENT_MAX_MS = 24 * 60 * 60 * 1000;
  // One scheduler for the board fetch (A5): fast while a send is still waiting
  // to be applied, the usual pace otherwise. The fast window is an absolute
  // deadline from the newest saved "sent" entry, so a reload keeps it.
  const TASKS_POLL_FAST_MS = 5000;
  const TASKS_POLL_MS = 30000;
  const TASKS_FAST_WINDOW_MS = 2 * 60 * 1000;
  const TASKS_NOTE_MAX = 280;
  // Buttons only in these two groups, and only these actions (U4).
  const TASKS_ACTIONS = {
    'needs-you': [
      { act: 'yes', label: 'Yes' }, { act: 'no', label: 'No' }, { act: 'done', label: 'Done' },
      { act: 'later', label: 'Later' }, { act: 'reply', label: 'Reply…' }
    ],
    'old': [
      { act: 'keep', label: 'Keep' }, { act: 'file', label: 'File' }, { act: 'done', label: 'Done' }
    ]
  };
  // What a card says after the POST (A5). The fast wording only while the
  // server reports a fast worker; an old answer without the key reads as today.
  function tasksSentText(board) {
    return board && board.fast_apply === true
      ? 'Sent. Usually applies within a minute.'
      : 'Sent. Applies within 5 minutes.';
  }

  // What a "Changed today" row says was done (B3). The same words the card
  // shows, plus the two it never needs to spell out.
  const TASKS_HISTORY_TEXT = {
    done: 'Marked done',
    no: 'Answered no',
    later: 'Moved to Later',
    file: 'Filed',
    yes: 'Answered yes',
    reply: 'Answer sent',
    keep: 'Kept'
  };

  const TASKS_RESULT_TEXT = {
    done: 'Marked done',
    yes: 'Answered yes: a Claude will pick it up',
    no: 'Answered no',
    later: 'Moved to Later',
    keep: 'Kept: asks again in 60 days',
    file: 'Filed',
    reply: 'Answer sent'
  };
  const TASKS_GROUPS = [
    { id: 'working', label: 'Working on it' },
    { id: 'needs-you', label: 'Waiting on you', with: 'ready' },
    { id: 'blocked', label: 'Blocked' },
    { id: 'look', label: 'Needs a look' },
    { id: 'needs-work', label: 'Needs work' },
    { id: 'ideas', label: 'Ideas and improvements' },
    { id: 'later', label: 'Later' },
    { id: 'old', label: 'Old: keep or file?' },
    { id: 'done-ish', label: 'Probably done' }
  ];
  const TASKS_KIND = {
    pr: 'PR', branch: 'branch', repo: 'repo', deploy: 'deploy',
    flagged: 'flagged', ledger: 'ledger'
  };
  const TASKS_STATE = {
    ahead: 'ahead', diverged: 'diverged', gone: 'upstream gone',
    'no-upstream': 'no upstream', detached: 'detached', 'no-remote': 'no remote'
  };
  // Improvements I1/I2: at most this many git rows per repo before "N more in <repo>".
  const TASKS_PER_REPO = 3;
  const TASKS_STALE_DAYS = 14;
  const TASKS_SOURCE = {
    github: 'GitHub', repos: 'repos', deploys: 'deploys', flagged: 'flagged', ledger: 'ledger'
  };
  let tasksLastBoard = null;
  let tasksInFlight = false;
  let tasksStopped = false;
  let actionKeyRejected = false;
  let tasksOpen = loadTasksOpen();
  // One entry per card+action: {id, body, due} while the 8 s Undo window is
  // open, {id, body} once the POST is due. Saved to localStorage before any
  // request, so a reload retries the same id (U4). A "sent" entry
  // ({id, item, action, at}) stays after a 200 until the server reports a row
  // for that id whose state is not queued, or for 24 h.
  let tasksPending = loadTasksPending();
  let tasksUndoTimer = null;
  // The one board-fetch timer (A5). Replaced, never stacked.
  let tasksPollTimer = null;
  let tasksGeneration = 0;
  const tasksCancelFailed = new Set();
  // A 4xx message kept on its card until the next tap replaces it (U4).
  const tasksNotice = {};

  function clearNode(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function createEl(tag, className, text) {
    const node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function createSvgEl(tag, attrs, text) {
    const node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      for (const [key, val] of Object.entries(attrs)) {
        node.setAttribute(key, String(val));
      }
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function safeZone(z) {
    return VALID_ZONES.has(z) ? z : 'unknown';
  }

  function zoneLabel(z, provided) {
    if (typeof provided === 'string' && provided.trim().length > 0) {
      return provided.trim();
    }
    return DEFAULT_ZONE_LABELS[safeZone(z)] || 'NO READING';
  }

  function isFiniteNum(v) {
    return typeof v === 'number' && Number.isFinite(v);
  }

  function formatPct(v, decimals) {
    if (!isFiniteNum(v)) {
      return '--';
    }
    if (typeof decimals === 'number') {
      return v.toFixed(decimals) + '%';
    }
    const rounded = Math.round(v * 10) / 10;
    return (Number.isInteger(rounded) ? rounded.toFixed(0) : rounded.toFixed(1)) + '%';
  }

  function formatSignedPct(v) {
    if (!isFiniteNum(v)) {
      return 'n/a';
    }
    const sign = v >= 0 ? '+' : '';
    const rounded = Math.round(v * 10) / 10;
    return sign + (Number.isInteger(rounded) ? rounded.toFixed(0) : rounded.toFixed(1)) + '%';
  }

  function formatUsd(v) {
    if (!isFiniteNum(v)) {
      return '$0.00';
    }
    return '$' + v.toFixed(2);
  }

  function formatAge(seconds) {
    if (!isFiniteNum(seconds)) {
      return 'unknown time ago';
    }
    const s = Math.max(0, Math.floor(seconds));
    if (s < 60) {
      return s + ' s ago';
    }
    const mins = Math.floor(s / 60);
    if (mins < 60) {
      return mins + ' min ago';
    }
    const hrs = Math.floor(mins / 60);
    const remMins = mins % 60;
    if (hrs < 24) {
      return remMins > 0 ? hrs + ' h ' + remMins + ' min ago' : hrs + ' h ago';
    }
    const days = Math.floor(hrs / 24);
    const remHrs = hrs % 24;
    return remHrs > 0 ? days + ' d ' + remHrs + ' h ago' : days + ' d ago';
  }

  function formatBytes(bytes) {
    if (!isFiniteNum(bytes) || bytes <= 0) {
      return '0 B';
    }
    if (bytes < 1024) {
      return Math.round(bytes) + ' B';
    }
    if (bytes < 1024 * 1024) {
      return (bytes / 1024).toFixed(1) + ' KB';
    }
    return (bytes / (1024 * 1024)).toFixed(2) + ' MB';
  }

  function formatTokens(n) {
    if (!isFiniteNum(n) || n <= 0) {
      return '0';
    }
    if (n >= 1000000) {
      return (n / 1000000).toFixed(1) + 'M';
    }
    if (n >= 1000) {
      return (n / 1000).toFixed(0) + 'K';
    }
    return String(Math.round(n));
  }

  function formatApproxDayHour(epochSec) {
    if (!isFiniteNum(epochSec)) {
      return 'unknown time';
    }
    const d = new Date(epochSec * 1000);
    const rounded = new Date(Math.round(d.getTime() / 3600000) * 3600000);
    const weekday = rounded.toLocaleDateString(undefined, { weekday: 'short' });
    const hourStr = rounded.toLocaleTimeString(undefined, { hour: 'numeric' });
    return weekday + ' about ' + hourStr;
  }

  // "5 PM", or "12:59 AM" when the time is not on the hour.
  function formatClockTime(d) {
    return d.toLocaleTimeString('en-US', d.getMinutes() ? { hour: 'numeric', minute: '2-digit' } : { hour: 'numeric' });
  }

  // Holiday offer labels. The server drops each part of data.offer when it expires; the clock check
  // here covers a page left open past that moment.
  function offerLabels(offer, nowSec) {
    const labels = [];
    if (!offer || typeof offer !== 'object') {
      return labels;
    }
    if (isFiniteNum(offer.double_until) && nowSec < offer.double_until) {
      const end = new Date(offer.double_until * 1000);
      labels.push('2x until ' + end.toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) +
        ', ' + formatClockTime(end));
    }
    const reset = offer.free_reset;
    if (reset && typeof reset === 'object' && isFiniteNum(reset.use_by) && nowSec < reset.use_by) {
      if (reset.state === 'used') {
        labels.push('Free reset: used');
      } else if (reset.state === 'unused') {
        const by = new Date(reset.use_by * 1000);
        labels.push('Free reset: use by ' + by.toLocaleDateString('en-US', { weekday: 'short' }) +
          ' ' + formatClockTime(by));
      }
    }
    return labels;
  }

  function formatFullDateTime(epochSec) {
    if (!isFiniteNum(epochSec)) {
      return 'unknown time';
    }
    const d = new Date(epochSec * 1000);
    return d.toLocaleString(undefined, {
      weekday: 'short',
      month: 'short',
      day: 'numeric',
      hour: 'numeric',
      minute: '2-digit'
    });
  }

  function formatShortTime(epochSec) {
    if (!isFiniteNum(epochSec)) {
      return 'unknown time';
    }
    const d = new Date(epochSec * 1000);
    return d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
  }

  function formatWeekdayTime(epochSec) {
    if (!isFiniteNum(epochSec)) {
      return '';
    }
    const d = new Date(epochSec * 1000);
    const weekday = d.toLocaleDateString(undefined, { weekday: 'short' });
    const clock = d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
    return weekday + ' ' + clock;
  }

  function elapsedSinceFetchSec() {
    if (lastFetchMs === null) {
      return 0;
    }
    return Math.max(0, Math.floor((Date.now() - lastFetchMs) / 1000));
  }

  function getThresholds(data) {
    const t = Array.isArray(data && data.thresholds) ? data.thresholds : [];
    const t0 = isFiniteNum(t[0]) ? t[0] : 70;
    const t1 = isFiniteNum(t[1]) ? t[1] : 90;
    const t2 = isFiniteNum(t[2]) ? t[2] : 93;
    return [t0, t1, t2];
  }

  function updateBodyZone(zone) {
    const z = safeZone(zone);
    for (const candidate of VALID_ZONES) {
      document.body.classList.remove('zone-' + candidate);
    }
    document.body.classList.add('zone-' + z);
  }

  function renderThresholdsBar(thresholds) {
    clearNode(dom.thresholdsBar);
    const items = [
      { dot: 'chip-dot-cheaper', text: thresholds[0] + '% Switch to cheaper models' },
      { dot: 'chip-dot-no-helpers', text: thresholds[1] + '% No new helper agents' },
      { dot: 'chip-dot-stop', text: thresholds[2] + '% Hard stop' }
    ];
    for (const item of items) {
      const chip = createEl('span', 'threshold-chip');
      chip.appendChild(createEl('span', 'chip-dot ' + item.dot));
      chip.appendChild(createEl('span', '', item.text));
      dom.thresholdsBar.appendChild(chip);
    }
  }

  function fitHeroPct() {
    const el = dom.weeklyPct;
    const parent = el && el.parentElement;
    if (!el || !parent) {
      return;
    }
    const avail = parent.clientWidth;
    lastHeroAvailWidth = avail;
    el.style.fontSize = '';
    if (avail <= 0) {
      return;
    }
    let curPx = parseFloat(window.getComputedStyle(el).fontSize);
    if (!isFiniteNum(curPx) || curPx <= 18) {
      return;
    }
    let width = Math.max(el.scrollWidth, el.getBoundingClientRect().width);
    if (width <= avail) {
      return;
    }
    for (let i = 0; i < 6 && width > avail && curPx > 18; i++) {
      const nextPx = Math.max(18, Math.floor(curPx * ((avail - 2) / width)));
      curPx = nextPx < curPx ? nextPx : curPx - 1;
      el.style.fontSize = curPx + 'px';
      width = Math.max(el.scrollWidth, el.getBoundingClientRect().width);
    }
  }

  function renderWeekly(data) {
    const weekly = (data && data.weekly) || {};
    const hosts = Array.isArray(data && data.hosts) ? data.hosts : [];
    const thresholds = getThresholds(data);
    const stopLine = thresholds[2];
    const expired = Boolean(weekly.expired);
    const stale = Boolean(weekly.stale);
    const hasPct = isFiniteNum(weekly.pct) && !expired;
    const z = expired ? 'unknown' : safeZone(weekly.zone);

    updateBodyZone(z);
    dom.weeklyPanel.classList.toggle('is-stale', stale && !expired);

    if (expired) {
      dom.zoneBadge.textContent = 'RESET PASSED';
    } else {
      dom.zoneBadge.textContent = zoneLabel(z, weekly.zone_label);
    }

    dom.staleBadge.hidden = !(stale && !expired);
    dom.weeklyPct.textContent = hasPct ? formatPct(weekly.pct) : '--';
    fitHeroPct();

    // Reading age + source host
    if (expired) {
      dom.weeklyAsOf.textContent = 'Reset passed, waiting for a new reading';
    } else if (!hasPct) {
      dom.weeklyAsOf.textContent = hosts.length === 0
        ? 'Waiting for the first reading'
        : 'No plan reading yet';
    } else {
      const ageSec = isFiniteNum(weekly.age_s) ? weekly.age_s + elapsedSinceFetchSec() : null;
      const hostSuffix = weekly.source_host ? ' from ' + weekly.source_host : '';
      dom.weeklyAsOf.textContent = 'As of ' + formatAge(ageSec) + hostSuffix;
    }

    if (isFiniteNum(weekly.resets_at)) {
      dom.weeklyReset.hidden = false;
      dom.weeklyReset.textContent = (expired ? 'Reset at ' : 'Resets ') + formatFullDateTime(weekly.resets_at);
    } else {
      dom.weeklyReset.hidden = true;
      dom.weeklyReset.textContent = '';
    }

    const offer = data && data.offer;
    const labels = offerLabels(offer, Date.now() / 1000);
    dom.weeklyOffer.hidden = labels.length === 0;
    dom.weeklyOffer.textContent = labels.join(' \u00b7 ');

    // Projection block
    clearNode(dom.projectionPrimary);
    dom.projectionStop.hidden = true;
    dom.projectionStop.textContent = '';

    const proj = weekly.projection || {};
    if (expired) {
      dom.projectionPrimary.textContent = 'Reset passed — waiting for a new reading from an interactive session.';
    } else if (!hasPct) {
      dom.projectionPrimary.textContent = hosts.length === 0
        ? 'Waiting for the first reading from a collector host.'
        : 'No plan reading yet — open an interactive Claude session to refresh the meter.';
    } else if (!proj.available) {
      // The forecast waits for 24 h of readings: from the week start, or from a used free reset. The
      // time itself tells which, so this still reads right after the free-reset label has expired.
      if (isFiniteNum(proj.available_at)) {
        const fromWeekStart = !isFiniteNum(weekly.window_start) ||
          Math.abs(proj.available_at - (weekly.window_start + 86400)) < 2;
        dom.projectionPrimary.textContent = 'Projection available ' +
          (fromWeekStart ? '24 h into the week' : '24 h after the free reset') +
          ' (around ' + formatApproxDayHour(proj.available_at) + ').';
      } else {
        dom.projectionPrimary.textContent =
          'No projection for the rest of this week: the free reset was used less than 24 h before the weekly reset.';
      }
    } else {
      const landingStr = formatPct(proj.landing_pct);
      const paceStr = isFiniteNum(proj.pace_per_hour)
        ? ' at +' + proj.pace_per_hour.toFixed(2) + '%/h'
        : '';
      dom.projectionPrimary.appendChild(
        document.createTextNode('Projected landing at reset: ' + landingStr + paceStr)
      );
      if (proj.landing_zone) {
        const lz = safeZone(proj.landing_zone);
        const pill = createEl(
          'span',
          'landing-pill landing-pill-' + lz,
          zoneLabel(lz)
        );
        dom.projectionPrimary.appendChild(pill);
      }

      dom.projectionStop.hidden = false;
      if (proj.stop_now) {
        dom.projectionStop.textContent =
          'Hard stop (' + stopLine + '%) reached now — stop starting new sessions.';
      } else if (proj.stop_maybe_passed) {
        const whenStr = isFiniteNum(proj.stop_at)
          ? ' around ' + formatApproxDayHour(proj.stop_at)
          : '';
        dom.projectionStop.textContent =
          'Reading is old — at that pace, ' + stopLine + '% may already have been crossed' + whenStr + '.';
      } else if (isFiniteNum(proj.stop_at)) {
        dom.projectionStop.textContent =
          'Hits ' + stopLine + '% ' + formatApproxDayHour(proj.stop_at) + ' at this pace.';
      } else {
        dom.projectionStop.textContent =
          'Won\u2019t reach ' + stopLine + '% before the reset at this pace.';
      }
    }

    renderThresholdsBar(thresholds);
  }

  function renderFiveHour(data) {
    const fh = (data && data.five_hour) || {};
    const thresholds = getThresholds(data);
    if (!isFiniteNum(fh.pct)) {
      dom.fiveHourText.textContent = 'No reading';
      dom.fiveHourTrack.hidden = true;
      return;
    }

    const clamped = Math.max(0, Math.min(100, fh.pct));
    const resetPart = isFiniteNum(fh.resets_at)
      ? ' · resets at ' + formatShortTime(fh.resets_at)
      : '';
    dom.fiveHourText.textContent = formatPct(fh.pct) + ' used' + resetPart;

    dom.fiveHourTrack.hidden = false;
    dom.fiveHourTrack.setAttribute('aria-valuenow', String(Math.round(clamped)));
    dom.fiveHourFill.style.width = clamped.toFixed(1) + '%';

    dom.fiveHourFill.classList.remove('fill-cheaper', 'fill-no-helpers', 'fill-stop');
    if (clamped >= thresholds[2]) {
      dom.fiveHourFill.classList.add('fill-stop');
    } else if (clamped >= thresholds[1]) {
      dom.fiveHourFill.classList.add('fill-no-helpers');
    } else if (clamped >= thresholds[0]) {
      dom.fiveHourFill.classList.add('fill-cheaper');
    }
  }

  function getSparklineDrawableWidth() {
    const wrap = dom.sparklineWrap;
    if (!wrap) {
      return 300;
    }
    const cs = window.getComputedStyle(wrap);
    const padL = parseFloat(cs.paddingLeft) || 0;
    const padR = parseFloat(cs.paddingRight) || 0;
    const inner = wrap.clientWidth - padL - padR;
    if (inner > 0) {
      return Math.max(200, Math.floor(inner));
    }
    return Math.max(200, Math.floor(window.innerWidth - 80));
  }

  function renderClimb(data) {
    const weekly = (data && data.weekly) || {};
    const climb = weekly.climb || {};
    const thresholds = getThresholds(data);
    const series = Array.isArray(weekly.series)
      ? weekly.series.filter((pt) => Array.isArray(pt) && pt.length >= 2 && isFiniteNum(pt[0]) && isFiniteNum(pt[1]))
      : [];

    const h1 = formatSignedPct(climb.last_1h);
    const h24 = formatSignedPct(climb.last_24h);
    dom.climbDeltas.textContent =
      (isFiniteNum(climb.last_1h) ? h1 + ' last\u00A0hour' : 'Last\u00A0hour: n/a') +
      ' · ' +
      (isFiniteNum(climb.last_24h) ? h24 + ' last\u00A024\u00A0h' : 'Last\u00A024\u00A0h: n/a');

    clearNode(dom.sparklineWrap);
    clearNode(dom.sparklineLegend);

    // Legend always visible in >= 18px text
    const legendItems = [
      { dot: 'chip-dot-cheaper', text: thresholds[0] + '% Cheaper models' },
      { dot: 'chip-dot-no-helpers', text: thresholds[1] + '% No new helpers' },
      { dot: 'chip-dot-stop', text: thresholds[2] + '% Hard stop' }
    ];
    for (const item of legendItems) {
      const chip = createEl('span', 'threshold-chip');
      chip.appendChild(createEl('span', 'chip-dot ' + item.dot));
      chip.appendChild(createEl('span', '', item.text));
      dom.sparklineLegend.appendChild(chip);
    }

    if (series.length === 0) {
      lastSparklineWidth = 0;
      dom.sparklineWrap.appendChild(createEl('p', 'empty-state', 'No weekly readings yet to plot.'));
      return;
    }

    const width = getSparklineDrawableWidth();
    lastSparklineWidth = width;
    const showThreshLabels = width >= 620;
    const height = showThreshLabels ? 340 : 280;
    const padLeft = showThreshLabels ? 74 : 66;
    const padRight = showThreshLabels ? 235 : 14;
    const padTop = showThreshLabels ? 32 : 26;
    const padBottom = 52;
    const plotW = Math.max(80, width - padLeft - padRight);
    const plotH = height - padTop - padBottom;

    let minT = isFiniteNum(weekly.window_start) ? weekly.window_start : series[0][0];
    let maxT = isFiniteNum(weekly.resets_at) ? weekly.resets_at : series[series.length - 1][0];
    if (maxT <= minT) {
      minT = series[0][0];
      maxT = series[series.length - 1][0];
    }
    if (maxT <= minT) {
      maxT = minT + 3600;
    }

    const xOf = (ts) => {
      const ratio = Math.max(0, Math.min(1, (ts - minT) / (maxT - minT)));
      return padLeft + ratio * plotW;
    };
    const yOf = (pct) => {
      const clamped = Math.max(0, Math.min(100, pct));
      return padTop + (1 - clamped / 100) * plotH;
    };

    const lastPt = series[series.length - 1];
    const ariaSummary =
      'Weekly usage sparkline from ' + formatPct(series[0][1]) +
      ' to ' + formatPct(lastPt[1]) +
      ' across ' + series.length + ' readings, with threshold lines at ' +
      thresholds[0] + '%, ' + thresholds[1] + '%, and ' + thresholds[2] + '%.';

    const svg = createSvgEl('svg', {
      viewBox: '0 0 ' + width + ' ' + height,
      class: 'sparkline-svg',
      role: 'img',
      'aria-label': ariaSummary
    });

    // Horizontal reference gridlines at 0, 25, 50, 100
    const yLabelOffset = showThreshLabels ? 12 : 10;
    for (const tick of [0, 25, 50, 100]) {
      const y = yOf(tick);
      svg.appendChild(createSvgEl('line', {
        x1: padLeft,
        y1: y.toFixed(1),
        x2: padLeft + plotW,
        y2: y.toFixed(1),
        class: 'svg-grid-line'
      }));
      svg.appendChild(createSvgEl('text', {
        x: padLeft - yLabelOffset,
        y: (y + 6).toFixed(1),
        'text-anchor': 'end',
        class: 'svg-axis-label'
      }, tick + '%'));
    }

    // X-axis start and end labels
    const startLabel = createSvgEl('text', {
      x: padLeft,
      y: height - 12,
      'text-anchor': 'start',
      class: 'svg-axis-label-x'
    }, 'Week start');
    svg.appendChild(startLabel);

    const endLabel = createSvgEl('text', {
      x: padLeft + plotW,
      y: height - 12,
      'text-anchor': 'end',
      class: 'svg-axis-label-x'
    }, 'Weekly reset');
    svg.appendChild(endLabel);

    // Three threshold lines + collision-free text labels on the right (wide widths only)
    const threshSpecs = [
      {
        pct: thresholds[2],
        lineClass: 'svg-thresh-stop',
        labelClass: 'svg-label-stop',
        label: thresholds[2] + '% Hard stop',
        labelY: yOf(thresholds[2]) - 8
      },
      {
        pct: thresholds[1],
        lineClass: 'svg-thresh-no-helpers',
        labelClass: 'svg-label-no-helpers',
        label: thresholds[1] + '% No helpers',
        labelY: yOf(thresholds[1]) + 16
      },
      {
        pct: thresholds[0],
        lineClass: 'svg-thresh-cheaper',
        labelClass: 'svg-label-cheaper',
        label: thresholds[0] + '% Cheaper',
        labelY: yOf(thresholds[0]) + 6
      }
    ];

    // Enforce minimum 26px vertical gap between adjacent threshold labels
    const minLabelGap = 26;
    for (let i = 1; i < threshSpecs.length; i++) {
      if (threshSpecs[i].labelY - threshSpecs[i - 1].labelY < minLabelGap) {
        threshSpecs[i].labelY = threshSpecs[i - 1].labelY + minLabelGap;
      }
    }

    for (const spec of threshSpecs) {
      const y = yOf(spec.pct);
      svg.appendChild(createSvgEl('line', {
        x1: padLeft,
        y1: y.toFixed(1),
        x2: padLeft + plotW,
        y2: y.toFixed(1),
        class: spec.lineClass
      }));
      if (showThreshLabels) {
        // Short leader tick connecting threshold line to its text label
        svg.appendChild(createSvgEl('line', {
          x1: padLeft + plotW + 2,
          y1: y.toFixed(1),
          x2: padLeft + plotW + 12,
          y2: (spec.labelY - 5).toFixed(1),
          class: spec.lineClass
        }));
        svg.appendChild(createSvgEl('text', {
          x: padLeft + plotW + 16,
          y: spec.labelY.toFixed(1),
          'text-anchor': 'start',
          class: spec.labelClass
        }, spec.label));
      }
    }

    // Series polyline (neon glow + crisp foreground stroke)
    const pointsAttr = series
      .map((pt) => xOf(pt[0]).toFixed(1) + ',' + yOf(pt[1]).toFixed(1))
      .join(' ');

    if (series.length >= 2) {
      svg.appendChild(createSvgEl('polyline', {
        points: pointsAttr,
        class: 'svg-series-glow'
      }));
      svg.appendChild(createSvgEl('polyline', {
        points: pointsAttr,
        class: 'svg-series-line'
      }));
    }

    // Highlight latest data point
    svg.appendChild(createSvgEl('circle', {
      cx: xOf(lastPt[0]).toFixed(1),
      cy: yOf(lastPt[1]).toFixed(1),
      r: 7,
      class: 'svg-series-dot'
    }));

    dom.sparklineWrap.appendChild(svg);

    // Keep "Week start" and "Weekly reset" from colliding on narrow widths
    try {
      const minGap = 14;
      let sb = startLabel.getBBox();
      let eb = endLabel.getBBox();
      if (sb.width > 0 && eb.width > 0 && sb.x + sb.width + minGap > eb.x) {
        const shiftedX = Math.max(2, Math.floor(eb.x - minGap - sb.width));
        startLabel.setAttribute('x', String(shiftedX));
        sb = startLabel.getBBox();
        if (sb.x + sb.width + minGap > eb.x) {
          const nextH = height + 24;
          startLabel.setAttribute('x', String(padLeft));
          endLabel.setAttribute('y', String(nextH - 10));
          svg.setAttribute('viewBox', '0 0 ' + width + ' ' + nextH);
        }
      }
    } catch (_e) {
      // Ignore if SVG is not laid out
    }
  }

  function normalizeFamily(family) {
    if (typeof family === 'string' && family.trim().length > 0) {
      return family.trim().toLowerCase();
    }
    return 'other';
  }

  function formatFamilyLabel(family) {
    const norm = normalizeFamily(family);
    return norm.charAt(0).toUpperCase() + norm.slice(1);
  }

  function colorForFamily(family) {
    const key = Object.prototype.hasOwnProperty.call(FAMILY_PALETTES, family) ? family : 'other';
    return FAMILY_PALETTES[key][0];
  }

  function colorForModel(family, familyCounters) {
    const norm = normalizeFamily(family);
    const key = Object.prototype.hasOwnProperty.call(FAMILY_PALETTES, norm) ? norm : 'other';
    const count = familyCounters[key] || 0;
    familyCounters[key] = count + 1;
    const palette = FAMILY_PALETTES[key];
    return palette[count % palette.length];
  }

  function renderModels(data) {
    const models = Array.isArray(data && data.by_model) ? data.by_model : [];
    const totalCost = isFiniteNum(data && data.total_cost) ? data.total_cost : 0;
    dom.totalCost.textContent = 'Total: ' + formatUsd(totalCost);

    clearNode(dom.modelBar);
    clearNode(dom.modelFamilies);
    clearNode(dom.modelLegend);

    if (models.length === 0) {
      dom.modelBar.hidden = true;
      dom.modelFamiliesSection.hidden = true;
      dom.modelExactHeading.hidden = true;
      dom.modelLegend.appendChild(
        createEl('p', 'empty-state', 'No model usage recorded in this window yet.')
      );
      return;
    }

    dom.modelBar.hidden = false;
    dom.modelFamiliesSection.hidden = false;
    dom.modelExactHeading.hidden = false;

    // Aggregate per-family cost and share from by_model[]
    const familyMap = new Map();
    for (const row of models) {
      const fam = normalizeFamily(row.family);
      let entry = familyMap.get(fam);
      if (!entry) {
        entry = { family: fam, cost: 0, share: 0, count: 0 };
        familyMap.set(fam, entry);
      }
      entry.cost += isFiniteNum(row.cost) ? Math.max(0, row.cost) : 0;
      entry.share += isFiniteNum(row.share) ? Math.max(0, row.share) : 0;
      entry.count += 1;
    }
    const families = Array.from(familyMap.values()).sort((a, b) => {
      if (b.cost !== a.cost) {
        return b.cost - a.cost;
      }
      if (b.share !== a.share) {
        return b.share - a.share;
      }
      return a.family.localeCompare(b.family);
    });

    for (const fam of families) {
      const famPct = Math.min(100, Math.max(0, fam.share * 100));
      const famColor = colorForFamily(fam.family);

      const card = createEl('div', 'family-card');
      const top = createEl('div', 'family-card-top');
      const idWrap = createEl('div', 'family-id-wrap');
      const swatch = createEl('span', 'model-swatch');
      swatch.style.backgroundColor = famColor;
      idWrap.appendChild(swatch);
      idWrap.appendChild(createEl('span', 'family-name', formatFamilyLabel(fam.family)));
      top.appendChild(idWrap);

      top.appendChild(
        createEl('span', 'model-numbers', famPct.toFixed(1) + '% · ' + formatUsd(fam.cost))
      );
      card.appendChild(top);

      const countLabel = fam.count === 1 ? '1 model' : fam.count + ' models';
      card.appendChild(createEl('div', 'family-sub', countLabel));
      dom.modelFamilies.appendChild(card);
    }

    const familyCounters = {};
    const ariaParts = [];

    for (const row of models) {
      const share = isFiniteNum(row.share) ? Math.max(0, row.share) : 0;
      const pct = share * 100;
      const familyName = normalizeFamily(row.family);
      const color = colorForModel(familyName, familyCounters);
      const modelName = row.model || 'unknown';

      ariaParts.push(modelName + ' ' + pct.toFixed(1) + '% (' + formatUsd(row.cost) + ')');

      // Stacked bar segment
      if (pct > 0) {
        const seg = createEl('div', 'stacked-seg');
        seg.style.width = pct.toFixed(2) + '%';
        seg.style.backgroundColor = color;
        seg.title = modelName + ': ' + pct.toFixed(1) + '% (' + formatUsd(row.cost) + ')';
        if (pct >= 12) {
          seg.textContent = Math.round(pct) + '%';
        }
        dom.modelBar.appendChild(seg);
      }

      // Legend card
      const card = createEl('div', 'model-card');
      const top = createEl('div', 'model-card-top');
      const idWrap = createEl('div', 'model-id-wrap');
      const swatch = createEl('span', 'model-swatch');
      swatch.style.backgroundColor = color;
      idWrap.appendChild(swatch);
      idWrap.appendChild(createEl('span', 'model-name', modelName));
      top.appendChild(idWrap);

      top.appendChild(
        createEl('span', 'model-numbers', pct.toFixed(1) + '% · ' + formatUsd(row.cost))
      );
      card.appendChild(top);

      const sub = createEl('div', 'model-sub');
      const tok = row.tokens || {};
      const tokenText =
        'Family: ' + formatFamilyLabel(familyName) +
        ' · In ' + formatTokens(tok.in) +
        ' · Out ' + formatTokens(tok.out) +
        ' · Cache read ' + formatTokens(tok.cache_read);
      sub.appendChild(document.createTextNode(tokenText));
      if (row.price_guessed) {
        sub.appendChild(createEl('span', 'guessed-tag', 'price guessed'));
      }
      card.appendChild(sub);

      dom.modelLegend.appendChild(card);
    }

    dom.modelBar.setAttribute('aria-label', 'Model usage split: ' + ariaParts.join(', '));
  }

  function renderSessions(data) {
    const sessions = Array.isArray(data && data.sessions_now) ? data.sessions_now : [];
    const generatedAt = isFiniteNum(data && data.generated_at) ? data.generated_at : null;
    dom.sessionsCount.textContent = sessions.length + ' active';
    clearNode(dom.sessionsList);

    if (sessions.length === 0) {
      dom.sessionsList.appendChild(
        createEl('p', 'empty-state', 'No active sessions in the last hour.')
      );
      return;
    }

    for (const s of sessions) {
      const card = createEl('article', 'item-card');

      const topRow = createEl('div', 'item-card-row');
      const titleWrap = createEl('div', 'item-title');
      titleWrap.appendChild(createEl('span', 'item-host-tag', s.host || 'unknown'));
      titleWrap.appendChild(document.createTextNode(s.project || '(unknown)'));
      topRow.appendChild(titleWrap);
      topRow.appendChild(createEl('span', 'item-metric', formatUsd(s.cost)));
      card.appendChild(topRow);

      const meta = createEl('div', 'item-meta');
      const modelList = Array.isArray(s.models) && s.models.length > 0
        ? s.models.join(', ')
        : 'unknown model';
      meta.appendChild(createEl('span', '', 'Models: ' + modelList));

      const helperPct = isFiniteNum(s.helper_share)
        ? Math.round(s.helper_share * 100) + '%'
        : '0%';
      meta.appendChild(createEl('span', '', 'Helper share: ' + helperPct));

      if (isFiniteNum(s.last) && generatedAt !== null) {
        const lastAge = Math.max(0, generatedAt - s.last) + elapsedSinceFetchSec();
        meta.appendChild(createEl('span', '', 'Active ' + formatAge(lastAge)));
      }
      card.appendChild(meta);

      dom.sessionsList.appendChild(card);
    }
  }

  function renderHosts(data) {
    const hosts = Array.isArray(data && data.hosts) ? data.hosts : [];
    dom.hostsCount.textContent = hosts.length + ' reporting';
    clearNode(dom.hostsList);

    if (hosts.length === 0) {
      dom.hostsList.appendChild(
        createEl('p', 'empty-state', 'No machines have reported yet.')
      );
      return;
    }

    const extra = elapsedSinceFetchSec();
    for (const h of hosts) {
      const card = createEl('article', 'item-card');

      const topRow = createEl('div', 'item-card-row');
      topRow.appendChild(createEl('span', 'item-title', h.name || 'unknown'));
      const checkInAge = isFiniteNum(h.age_s) ? h.age_s + extra : null;
      topRow.appendChild(
        createEl('span', 'item-metric', 'Last check-in ' + formatAge(checkInAge))
      );
      card.appendChild(topRow);

      const meta = createEl('div', 'item-meta');
      const meterStr = isFiniteNum(h.meter_age_s)
        ? 'Meter ' + formatAge(h.meter_age_s + extra)
        : 'Meter: none';
      meta.appendChild(createEl('span', '', meterStr));

      if (h.prices_version) {
        meta.appendChild(createEl('span', '', 'Prices: ' + h.prices_version));
      }

      const st = h.stats || {};
      const statsText =
        'Files: ' + (isFiniteNum(st.files_read) ? st.files_read : 0) +
        ' (' + formatBytes(st.bytes_read) + ')' +
        ' · Run: ' + (isFiniteNum(st.run_ms) ? st.run_ms + ' ms' : 'n/a');
      meta.appendChild(createEl('span', '', statsText));

      const bad = isFiniteNum(st.lines_bad) ? st.lines_bad : 0;
      const skipped = isFiniteNum(st.lines_skipped_no_key) ? st.lines_skipped_no_key : 0;
      if (bad > 0 || skipped > 0) {
        meta.appendChild(
          createEl(
            'span',
            'parse-alert',
            'Parse issues: ' + bad + ' bad, ' + skipped + ' skipped (no key)'
          )
        );
      }

      card.appendChild(meta);
      dom.hostsList.appendChild(card);
    }
  }

  function accountStatus(account) {
    const status = account && typeof account.status === 'string' ? account.status : '';
    return Object.prototype.hasOwnProperty.call(ACCOUNT_LABELS, status) ? status : 'unknown';
  }

  function accountBadgeLevel(status) {
    return ACCOUNT_LEVELS.has(status) && status !== 'unknown' ? status : 'neutral';
  }

  function accountBadgeText(account, status) {
    const provided = account && account.status_label;
    const label = (typeof provided === 'string' && provided.trim())
      ? provided.trim()
      : ACCOUNT_LABELS[status];
    if (!isFiniteNum(account && account.until)) {
      return label;
    }
    if (status === 'out') {
      const when = formatWeekdayTime(account.until);
      return when ? label + ' until ' + when : label;
    }
    if (status === 'cooling') {
      const when = formatShortTime(account.until);
      return when && when !== 'unknown time' ? label + ' until ' + when : label;
    }
    return label;
  }

  function accountErrorReason(error) {
    if (typeof error !== 'string' || error === '') {
      return '';
    }
    return Object.prototype.hasOwnProperty.call(ACCOUNT_ERROR_REASONS, error)
      ? ACCOUNT_ERROR_REASONS[error]
      : 'could not read';
  }

  function windowName(minutes) {
    if (!isFiniteNum(minutes)) {
      return 'Window';
    }
    const mins = Math.round(minutes);
    if (mins === 300) {
      return '5-hour';
    }
    if (mins === 10080) {
      return 'Week';
    }
    if (mins % 1440 === 0 && mins > 0) {
      return (mins / 1440) + '-day';
    }
    if (mins % 60 === 0 && mins > 0) {
      return (mins / 60) + '-hour';
    }
    if (mins > 0) {
      return mins + '-minute';
    }
    return 'Window';
  }

  function limitLevel(limit) {
    if (limit && ACCOUNT_LEVELS.has(limit.level)) {
      return limit.level;
    }
    if (!limit || !isFiniteNum(limit.used_pct)) {
      return 'unknown';
    }
    if (limit.used_pct >= 100) {
      return 'out';
    }
    if (limit.used_pct >= 90) {
      return 'high';
    }
    if (limit.used_pct >= 70) {
      return 'warn';
    }
    return 'ok';
  }

  function anyLimitAt100(limits) {
    for (const limit of limits) {
      if (limit && isFiniteNum(limit.used_pct) && limit.used_pct >= 100) {
        return true;
      }
    }
    return false;
  }

  function renderAccountLimit(limit) {
    const name = windowName(limit && limit.window_minutes);
    const passed = Boolean(limit && limit.reset_passed);
    const hasPct = !passed && limit && isFiniteNum(limit.used_pct);
    const level = passed ? 'unknown' : limitLevel(limit);
    const block = createEl('div', 'account-limit');

    const top = createEl('div', 'account-limit-top');
    top.appendChild(createEl('span', 'account-limit-name', name));
    let valueText = '';
    if (hasPct) {
      valueText = formatPct(limit.used_pct) + ' used';
      top.appendChild(createEl('span', 'account-limit-value', valueText));
    }
    block.appendChild(top);

    let detail = '';
    if (passed) {
      const when = formatWeekdayTime(limit.resets_at);
      detail = when
        ? 'reset ' + when + ', waiting for a new reading'
        : 'window restarted, waiting for a new reading';
    } else if (limit && isFiniteNum(limit.resets_at)) {
      const when = formatWeekdayTime(limit.resets_at);
      if (when) {
        detail = 'resets ' + when;
      }
    }

    const track = createEl('div', 'acct-track');
    track.setAttribute('role', 'progressbar');
    track.setAttribute('aria-valuemin', '0');
    track.setAttribute('aria-valuemax', '100');
    const fill = createEl('div', 'acct-fill fill-' + level);
    if (hasPct) {
      const clamped = Math.max(0, Math.min(100, limit.used_pct));
      track.setAttribute('aria-valuenow', String(Math.round(clamped * 10) / 10));
      fill.style.width = clamped.toFixed(1) + '%';
    } else {
      track.setAttribute('aria-valuenow', '0');
      fill.style.width = '0%';
    }
    const described = [name, valueText, detail].filter((part) => part).join(', ');
    track.setAttribute('aria-label', described);
    if (!hasPct && detail) {
      track.setAttribute('aria-valuetext', detail);
    }
    track.appendChild(fill);
    block.appendChild(track);

    if (detail) {
      block.appendChild(createEl('p', 'account-limit-detail', detail));
    }
    return block;
  }

  function renderActivityLines(activity) {
    const wrap = createEl('div', 'account-activity');
    if (activity && typeof activity === 'object' && isFiniteNum(activity.calls) && isFiniteNum(activity.failed)) {
      const calls = Math.max(0, Math.round(activity.calls));
      const failed = Math.max(0, Math.round(activity.failed));
      const callText = calls === 1 ? '1 call' : calls + ' calls';
      const failText = failed === 1 ? '1 failed' : failed + ' failed';
      let line = 'Today: ' + callText + ', ' + failText + '.';
      if (isFiniteNum(activity.last_ok)) {
        const when = formatShortTime(activity.last_ok);
        if (when && when !== 'unknown time') {
          line += ' Last success ' + when + '.';
        }
      }
      wrap.appendChild(createEl('p', 'account-activity-line', line));
    }
    wrap.appendChild(createEl('p', 'account-activity-line', 'No usage meter for this service'));
    return wrap;
  }

  function formatBalance(balance) {
    if (!balance || typeof balance !== 'object' || !isFiniteNum(balance.amount)) {
      return null;
    }
    const amount = balance.amount.toFixed(2);
    return balance.currency === 'USD' ? '$' + amount : amount + ' ' + String(balance.currency || '').slice(0, 3);
  }

  function renderBalanceLine(balance) {
    const wrap = createEl('div', 'account-activity');
    const text = formatBalance(balance);
    const used = balance && isFiniteNum(balance.used_pct) ? Math.round(balance.used_pct) + '% of the last top-up used' : null;
    wrap.appendChild(createEl('p', 'account-activity-line',
      text ? 'Prepaid balance: ' + text : 'Prepaid balance: no reading'));
    if (text && used) {
      wrap.appendChild(createEl('p', 'account-activity-line', used));
    }
    return wrap;
  }

  function renderAccountCard(account) {
    const status = accountStatus(account);
    const level = accountBadgeLevel(status);
    const reason = accountErrorReason(account && account.error);
    const stale = Boolean(account && account.stale);
    const card = createEl('article', 'account-card level-' + level + (reason || stale ? ' is-muted' : ''));

    if (reason || stale) {
      const when = formatWeekdayTime(account.read_at);
      let text = when ? 'No reading since ' + when : 'No reading yet';
      if (reason) {
        text += ': ' + reason;
      }
      card.appendChild(createEl('p', 'account-reason', text));
    }

    const head = createEl('div', 'account-head');
    const label = account && typeof account.label === 'string' && account.label.trim()
      ? account.label.trim()
      : 'Account';
    head.appendChild(createEl('h3', 'account-label', label));
    head.appendChild(createEl('span', 'account-badge badge-' + level, accountBadgeText(account, status)));
    card.appendChild(head);

    const limits = Array.isArray(account && account.limits) ? account.limits : [];
    if (account && account.blocked === true && status === 'out' && !isFiniteNum(account.until) && !anyLimitAt100(limits)) {
      card.appendChild(createEl('p', 'account-blocked', 'usage blocked by the service'));
    }

    if (account && account.kind === 'activity') {
      card.appendChild(renderActivityLines(account.activity));
    } else if (account && account.kind === 'balance') {
      card.appendChild(renderBalanceLine(account.balance));
    } else {
      for (const limit of limits) {
        if (limit && typeof limit === 'object') {
          card.appendChild(renderAccountLimit(limit));
        }
      }
    }

    if (account && isFiniteNum(account.age_s)) {
      const age = account.age_s + elapsedSinceFetchSec();
      let text = 'as of ' + formatAge(age);
      if (typeof account.host === 'string' && account.host.trim()) {
        text += ' from ' + account.host.trim();
      }
      card.appendChild(createEl('p', 'account-asof', text));
    }
    return card;
  }

  function renderAccounts(data) {
    const accounts = data && data.accounts;
    if (!dom.accountsPanel || !dom.accountsList) {
      return;
    }
    clearNode(dom.accountsList);
    let shown = 0;
    if (Array.isArray(accounts)) {
      for (const account of accounts) {
        if (!account || typeof account !== 'object') {
          continue;
        }
        dom.accountsList.appendChild(renderAccountCard(account));
        shown += 1;
      }
    }
    setAccountsShown(shown > 0);
  }

  // The wide two-column layout hangs on body.has-accounts, so a page with
  // no other accounts keeps the one-column layout at every width.
  function setAccountsShown(shown) {
    if (dom.accountsPanel) {
      dom.accountsPanel.hidden = !shown;
    }
    document.body.classList.toggle('has-accounts', shown);
  }

  function renderWarnings(data) {
    const warnings = Array.isArray(data && data.warnings) ? data.warnings : [];
    clearNode(dom.warningsList);
    if (warnings.length === 0) {
      dom.warningsPanel.hidden = true;
      return;
    }
    dom.warningsPanel.hidden = false;
    for (const msg of warnings) {
      dom.warningsList.appendChild(createEl('li', '', msg));
    }
  }

  function loadTasksOpen() {
    try {
      const parsed = JSON.parse(window.localStorage.getItem(TASKS_OPEN_NAME) || '{}');
      return parsed && typeof parsed === 'object' ? parsed : {};
    } catch (_err) {
      return {};
    }
  }

  function rememberTasksOpen() {
    try {
      window.localStorage.setItem(TASKS_OPEN_NAME, JSON.stringify(tasksOpen));
      return true;
    } catch (_err) {
      return false;
    }
  }

  function readTasksKey() {
    try {
      const value = window.localStorage.getItem(TASKS_KEY_NAME);
      return typeof value === 'string' && value ? value : '';
    } catch (_err) {
      return '';
    }
  }

  function storeTasksKey(value) {
    window.localStorage.setItem(TASKS_KEY_NAME, value);
  }

  function clearTasksKey() {
    try {
      window.localStorage.removeItem(TASKS_KEY_NAME);
    } catch (_err) {
      // Asking again is what matters; a stuck store still shows the form.
    }
  }

  function readActionKey() {
    try {
      const value = window.localStorage.getItem(TASKS_ACTION_KEY_NAME);
      return typeof value === 'string' && value ? value : '';
    } catch (_err) {
      return '';
    }
  }

  function storeActionKey(value) {
    window.localStorage.setItem(TASKS_ACTION_KEY_NAME, value);
    actionKeyRejected = false;
  }

  function clearActionKey() {
    try {
      window.localStorage.removeItem(TASKS_ACTION_KEY_NAME);
    } catch (_err) {
      // The buttons simply stay hidden until a key is saved again.
    }
  }

  function loadTasksPending(fallback = {}) {
    try {
      const parsed = JSON.parse(window.localStorage.getItem(TASKS_PENDING_NAME) || '{}');
      if (!parsed || typeof parsed !== 'object') {
        return {};
      }
      const now = Date.now();
      for (const key of Object.keys(parsed)) {
        const entry = parsed[key];
        // A "sent" record no older than 24 h; anything else is dropped.
        if (entry && entry.sent === true && isFiniteNum(entry.at) && now - entry.at < TASKS_SENT_MAX_MS) {
          continue;
        }
        if (entry && entry.body && entry.id) {
          continue;
        }
        delete parsed[key];
      }
      return parsed;
    } catch (_err) {
      return fallback;
    }
  }

  // Only mutate a fresh snapshot under the same lock as the send claim.
  // Keep callbacks synchronous so no network wait holds the lock.
  function tasksWithPending(change, onReadError) {
    const generation = tasksGeneration;
    const run = () => {
      if (generation !== tasksGeneration) return;
      const stored = loadTasksPending(null);
      if (!stored) {
        if (onReadError) onReadError();
        tasksMessage('Could not read saved actions: try again');
        return;
      }
      tasksPending = stored;
      change();
    };
    return navigator.locks ? navigator.locks.request(TASKS_PENDING_NAME, run) : run();
  }

  function rememberTasksPending() {
    try {
      window.localStorage.setItem(TASKS_PENDING_NAME, JSON.stringify(tasksPending));
      return true;
    } catch (_err) {
      return false;
    }
  }

  function tasksMessage(text) {
    dom.tasksStatus.hidden = false;
    dom.tasksStatus.textContent = text;
  }

  function showTasksKeyForm(message) {
    tasksMessage(message);
    dom.tasksKeyForm.hidden = false;
    dom.tasksForget.hidden = !(readTasksKey() || readActionKey());
    dom.tasksCounts.hidden = true;
    dom.tasksScans.hidden = true;
    dom.tasksWarnings.hidden = true;
    if (dom.tasksNext) {
      dom.tasksNext.hidden = true;
      clearNode(dom.tasksNextList);
    }
    clearNode(dom.tasksGroups);
  }

  function tasksList(board, name) {
    const groups = board && board.groups;
    const rows = groups && groups[name];
    return Array.isArray(rows) ? rows.filter((row) => row && typeof row === 'object') : [];
  }

  function tasksCount(board, name) {
    const counts = board && board.counts;
    const value = counts && counts[name];
    return isFiniteNum(value) ? value : tasksList(board, name).length;
  }

  function tasksNotShown(board, name) {
    const shown = board && board.not_shown;
    const value = shown && shown[name];
    return isFiniteNum(value) && value > 0 ? value : 0;
  }

  // A row folds into "N old items": ledger rows by the ledger's own stale mark
  // (W18; the server sends old=false for them), git/PR rows by old_days.
  function tasksIsOld(row) {
    return row.kind === 'ledger' ? row.group === 'later' && row.stale === true : row.old === true;
  }

  // The ledger's own count of stale Later rows, so the header is right even
  // when the server trimmed some of them; the rows on hand otherwise.
  function tasksStaleLater(board) {
    const hosts = Array.isArray(board && board.hosts) ? board.hosts : [];
    const host = hosts.find((entry) => entry && entry.name === board.ledger_host);
    const ledger = host && host.sources && host.sources.ledger;
    if (ledger && isFiniteNum(ledger.stale_later)) {
      return ledger.stale_later;
    }
    return tasksList(board, 'later').filter(tasksIsOld).length;
  }

  function tasksHeader(board) {
    const ready = tasksCount(board, 'ready');
    const blocked = tasksCount(board, 'blocked');
    const look = tasksCount(board, 'look');
    const laterOld = tasksStaleLater(board);
    const parts = [
      'Working ' + tasksCount(board, 'working'),
      'Waiting on you ' + tasksCount(board, 'needs-you') + ' + ' + ready,
      'Needs work ' + tasksCount(board, 'needs-work'),
      'Ideas ' + tasksCount(board, 'ideas'),
      'Later ' + tasksCount(board, 'later') + (laterOld ? ' (' + laterOld + ' old)' : ''),
      'Old ' + tasksCount(board, 'old'),
      'Probably done ' + tasksCount(board, 'done-ish')
    ];
    dom.tasksCounts.hidden = true;
    dom.tasksCounts.textContent = parts.join(' · ');
    dom.tasksStatus.hidden = false;
    dom.tasksStatus.textContent = actionKeyRejected && !readActionKey()
      ? 'Action key was not accepted and has been cleared. Enter it again.'
      : 'Waiting on you: ' + ready + ' ready, ' + blocked + ' blocked, ' + look + ' to look at';
  }

  function tasksScanLine(board) {
    const hosts = Array.isArray(board && board.hosts) ? board.hosts : [];
    const bits = [];
    const warnings = [];
    for (const host of hosts) {
      if (!host || typeof host !== 'object') {
        continue;
      }
      const name = typeof host.name === 'string' && host.name ? host.name : 'a machine';
      if (host.silent) {
        const when = isFiniteNum(host.scanned_at) ? formatFullDateTime(host.scanned_at) : 'an unknown time';
        warnings.push(name + ' not reporting since ' + when);
      }
      const sources = host.sources && typeof host.sources === 'object' ? host.sources : {};
      for (const source of Object.keys(TASKS_SOURCE)) {
        const entry = sources[source];
        if (!entry || typeof entry !== 'object' || entry.state === 'off') {
          continue;
        }
        const label = name + ' ' + TASKS_SOURCE[source];
        if (entry.state === 'failed' || entry.state === 'partial') {
          const when = isFiniteNum(entry.last_ok) ? ', last good ' + formatAge(Math.max(0, (board.generated_at || 0) - entry.last_ok)) : '';
          warnings.push(label + ' ' + entry.state + when);
        } else if (entry.state === 'ok' && isFiniteNum(entry.last_ok)) {
          bits.push(label + ' ' + formatAge(Math.max(0, (isFiniteNum(board.generated_at) ? board.generated_at : entry.last_ok) - entry.last_ok)));
        }
        if (source === 'repos' && isFiniteNum(entry.scanned) && isFiniteNum(entry.total)) {
          bits.push(entry.scanned + ' of ' + entry.total + ' repos rescanned');
        }
      }
    }
    dom.tasksScans.hidden = true;
    dom.tasksScans.textContent = bits.join(' · ');
    dom.tasksWarnings.hidden = warnings.length === 0;
    dom.tasksWarnings.textContent = warnings.join(' · ');
  }

  function tasksAge(row) {
    if (!isFiniteNum(row.age_days)) {
      return 'undated';
    }
    return row.age_days === 1 ? '1 day' : row.age_days + ' days';
  }

  function tasksWhere(row) {
    const places = Array.isArray(row.places) ? row.places.filter((place) => place && typeof place === 'object') : [];
    if (places.length === 0) {
      return '';
    }
    const first = places[0];
    const host = typeof first.host === 'string' ? first.host : '';
    const location = typeof first.location === 'string' ? first.location : '';
    return [host, location].filter((part) => part).join(' ');
  }

  function tasksFold(key, label, fill) {
    const open = tasksOpen[key] === true;
    const block = createEl('div', 'tasks-fold');
    const button = createEl('button', 'tasks-fold-button', (open ? 'Hide ' : 'Show ') + label);
    button.type = 'button';
    button.setAttribute('aria-expanded', open ? 'true' : 'false');
    const body = createEl('div', 'tasks-fold-body');
    body.hidden = !open;
    if (open) {
      fill(body);
    }
    button.addEventListener('click', () => {
      tasksOpen[key] = tasksOpen[key] !== true;
      rememberTasksOpen();
      const nowOpen = tasksOpen[key] === true;
      button.textContent = (nowOpen ? 'Hide ' : 'Show ') + label;
      button.setAttribute('aria-expanded', nowOpen ? 'true' : 'false');
      body.hidden = !nowOpen;
      if (nowOpen && !body.firstChild) {
        fill(body);
      }
    });
    block.appendChild(button);
    block.appendChild(body);
    return block;
  }

  // A live claim is an object carrying a host, a session or a note. Anything
  // else (absent, null) is unclaimed, so an old server answer still works.
  function tasksHasClaim(row) {
    return !!(row.claim && typeof row.claim === 'object');
  }

  // "A Claude conversation is working on this · 4 h" — hours only, no host (U3).
  function tasksClaimAge(claim) {
    if (!isFiniteNum(claim.since)) {
      return 'unknown time';
    }
    const hours = Math.max(0, Math.floor((Date.now() / 1000 - claim.since) / 3600));
    return hours === 1 ? '1 h' : hours + ' h';
  }

  // Host, place, session and claim note: hidden until "details" is opened (U3).
  function tasksNoise(row) {
    const bits = [];
    const where = tasksWhere(row);
    if (where) {
      bits.push(where);
    }
    if (row.kind === 'branch' || row.kind === 'repo') {
      const state = TASKS_STATE[row.state] || '';
      const counts = [];
      if (isFiniteNum(row.ahead) && row.ahead > 0) {
        counts.push(row.ahead + ' ahead');
      }
      if (isFiniteNum(row.behind) && row.behind > 0) {
        counts.push(row.behind + ' behind');
      }
      const detail = [state, counts.join(', ')].filter((part) => part).join(', ');
      if (detail) {
        bits.push(detail);
      }
      if (row.counts_differ) {
        bits.push('counts differ by folder');
      }
    }
    if (row.kind === 'deploy' && isFiniteNum(row.behind)) {
      bits.push(row.behind + ' commits merged, not deployed');
    }
    if (row.kind === 'pr') {
      const reasons = Array.isArray(row.reasons) ? row.reasons.filter((reason) => typeof reason === 'string') : [];
      const pr = [];
      if (row.draft) {
        pr.push('draft');
      }
      if (typeof row.checks === 'string' && row.checks) {
        pr.push('checks ' + row.checks);
      }
      if (reasons.length) {
        pr.push(reasons.join(', '));
      }
      if (pr.length) {
        bits.push(pr.join(' · '));
      }
    }
    if (tasksHasClaim(row)) {
      const session = typeof row.claim.session === 'string' && row.claim.session ? row.claim.session : 'no session';
      const age = isFiniteNum(row.claim.since)
        ? formatAge(Math.max(0, (Date.now() / 1000) - row.claim.since))
        : 'unknown time';
      bits.push((row.claim.host || 'unknown host') + ' · ' + session + ' · claimed ' + age);
      if (typeof row.claim.note === 'string' && row.claim.note) {
        bits.push(row.claim.note);
      }
    }
    const places = Array.isArray(row.places) ? row.places : [];
    for (const place of places.slice(1)) {
      if (!place || typeof place !== 'object') {
        continue;
      }
      const text = [place.host, place.location].filter((part) => typeof part === 'string' && part).join(' ');
      bits.push(text || 'another copy');
    }
    return bits;
  }

  function tasksToggle(label, role, fill) {
    const open = { value: false };
    const block = createEl('div', 'tasks-fold');
    const button = createEl('button', 'tasks-fold-button', label);
    button.type = 'button';
    button.setAttribute('data-role', role);
    button.setAttribute('aria-expanded', 'false');
    const body = createEl('div', 'tasks-fold-body');
    body.hidden = true;
    button.addEventListener('click', () => {
      open.value = !open.value;
      button.setAttribute('aria-expanded', open.value ? 'true' : 'false');
      body.hidden = !open.value;
      if (open.value && !body.firstChild) {
        fill(body);
      }
    });
    block.appendChild(button);
    block.appendChild(body);
    return block;
  }

  function renderTasksRow(row) {
    const card = createEl('article', 'tasks-row' + (row.stale ? ' is-stale' : '') + (row.silent ? ' is-silent' : ''));
    if (typeof row.id === 'string' || typeof row.key === 'string') {
      card.setAttribute('data-item', typeof row.id === 'string' ? row.id : row.key);
    }
    const top = createEl('div', 'tasks-row-top');
    const title = row.title || row.subject || row.branch || row.repo || 'Untitled';
    const detail = typeof row.detail === 'string' && row.detail ? row.detail : '';
    if (row.kind === 'pr' && typeof row.url === 'string' && row.url.indexOf('https://github.com/') === 0) {
      const link = createEl('a', 'tasks-link', title);
      link.href = row.url;
      link.rel = 'noreferrer';
      top.appendChild(link);
    } else if (detail) {
      // A title with detail opens the full text in place; clicking again closes it (U2, U5).
      const button = createEl('button', 'tasks-title tasks-title-button', title);
      button.type = 'button';
      button.setAttribute('data-role', 'title');
      button.setAttribute('aria-expanded', 'false');
      const detailBox = createEl('pre', 'tasks-detail');
      detailBox.hidden = true;
      const openDetail = (open) => {
        detailBox.hidden = !open;
        button.setAttribute('aria-expanded', open ? 'true' : 'false');
        if (open && !detailBox.firstChild) {
          detailBox.textContent = detail;
        }
        if (typeof row.key === 'string') {
          tasksOpen['detail:' + row.key] = open;
          rememberTasksOpen();
        }
      };
      button.addEventListener('click', () => openDetail(detailBox.hidden));
      if (typeof row.key === 'string' && tasksOpen['detail:' + row.key] === true) {
        openDetail(true);
      }
      top.appendChild(button);
      card._detailBox = detailBox;
    } else {
      // No detail (private, trimmed, or an old server): plain text, not clickable.
      const span = createEl('span', 'tasks-title', title);
      span.setAttribute('data-role', 'title');
      top.appendChild(span);
    }
    top.appendChild(createEl('span', 'tasks-age', tasksAge(row)));
    card.appendChild(top);

    if (typeof row.next === 'string' && row.next) {
      const next = createEl('p', 'tasks-next-line');
      next.appendChild(createEl('span', 'tasks-next-label', 'You:'));
      next.appendChild(document.createTextNode(' ' + row.next));
      card.appendChild(next);
    }

    const tags = createEl('div', 'tasks-tags');
    if (row.kind !== 'ledger') {
      tags.appendChild(createEl('span', 'tasks-tag', TASKS_KIND[row.kind] || 'item'));
    }
    if (row.repo) {
      tags.appendChild(createEl('span', '', row.repo));
    }
    if (row.project) {
      tags.appendChild(createEl('span', '', row.project));
    }
    if (row.due) {
      tags.appendChild(createEl('span', '', 'due ' + row.due));
    }
    if (row.overdue) {
      tags.appendChild(createEl('span', 'tasks-stale', 'overdue'));
    }
    if (row.stale) {
      tags.appendChild(createEl('span', 'tasks-stale', 'STALE'));
    }
    if (row.silent) {
      tags.appendChild(createEl('span', 'tasks-silent', 'not reporting'));
    }
    if (tags.childNodes.length) {
      card.appendChild(tags);
    }

    if (tasksHasClaim(row)) {
      card.appendChild(createEl('p', 'tasks-working',
        'A Claude conversation is working on this · ' + tasksClaimAge(row.claim)));
    }

    const noise = tasksNoise(row);
    if (noise.length) {
      card.appendChild(tasksToggle('details', 'details-toggle', (body) => {
        const meta = createEl('div', 'tasks-meta');
        if (row.kind === 'ledger') {
          meta.appendChild(createEl('span', 'tasks-tag', 'ledger'));
        }
        for (const bit of noise) {
          meta.appendChild(createEl('span', '', bit));
        }
        body.appendChild(meta);
      }));
    }

    card._actions = createEl('div', 'tasks-actions');
    card.appendChild(card._actions);
    if (card._detailBox) {
      card.appendChild(card._detailBox);
    }
    return card;
  }

  function tasksPlural(count, word) {
    return count + ' ' + word + (count === 1 ? '' : 's');
  }

  // The repo a git row is capped under; ledger and repoless rows are never capped (I2).
  function tasksCapRepo(row) {
    return row.kind !== 'ledger' && typeof row.repo === 'string' && row.repo ? row.repo : null;
  }

  // Render `rows` in order, showing at most TASKS_PER_REPO git rows of each repo;
  // the rest of a repo go behind one "N more in <repo>" fold placed right after
  // that repo's last shown row. `list` is 'shown' or 'fold' (plan 4.2 step 2).
  function appendCapped(container, rows, group, list, board) {
    const hiddenByRepo = new Map();
    const seen = new Map();
    for (const row of rows) {
      const repo = tasksCapRepo(row);
      if (repo === null) {
        continue;
      }
      const count = (seen.get(repo) || 0) + 1;
      seen.set(repo, count);
      if (count > TASKS_PER_REPO) {
        if (!hiddenByRepo.has(repo)) {
          hiddenByRepo.set(repo, []);
        }
        hiddenByRepo.get(repo).push(row);
      }
    }
    seen.clear();
    for (const row of rows) {
      const repo = tasksCapRepo(row);
      const count = repo === null ? 0 : (seen.get(repo) || 0) + 1;
      if (repo !== null) {
        seen.set(repo, count);
      }
      if (count > TASKS_PER_REPO) {
        continue;
      }
      const card = renderTasksRow(row);
      if (board && card._actions) {
        renderTasksActions(board, row, card._actions);
      }
      container.appendChild(card);
      const hidden = repo === null ? null : hiddenByRepo.get(repo);
      if (hidden && count === TASKS_PER_REPO) {
        container.appendChild(tasksFold('cap:' + group + ':' + list + ':' + repo,
          hidden.length + ' more in ' + repo, (body) => {
            for (const extra of hidden) {
              const card = renderTasksRow(extra);
              if (board && card._actions) {
                renderTasksActions(board, extra, card._actions);
              }
              body.appendChild(card);
            }
          }));
      }
    }
  }

  function tasksStaleLabel(board, rows) {
    const days = isFiniteNum(board.stale_days) ? board.stale_days : TASKS_STALE_DAYS;
    const ages = rows.map((row) => row.age_days).filter(isFiniteNum);
    const oldest = ages.length ? ' (oldest ' + tasksPlural(Math.max(...ages), 'day') + ')' : '';
    return rows.length + ' older than ' + days + ' days' + oldest;
  }

  // The newest action the server reports for a card, matched by its ledger id.
  function tasksServerAction(board, row) {
    const actions = Array.isArray(board && board.actions) ? board.actions : [];
    let found = null;
    for (const action of actions) {
      if (action && action.item_id === row.id) {
        found = action;
      }
    }
    return found;
  }

  // Restores are reported only in history, under the original action id.
  function tasksServerHas(board, entry) {
    const history = Array.isArray(board?.history) ? board.history : [];
    if (entry.action === 'restore') {
      const restore = history.find((row) => row?.id === entry.undo)?.restore;
      return restore?.state === 'applied' || restore?.state === 'failed';
    }
    const actions = Array.isArray(board?.actions) ? board.actions : [];
    return actions.some((row) => row?.id === entry.id && row.state && row.state !== 'queued') ||
      history.some((row) => row?.id === entry.id);
  }

  // Drop a "sent" record once the server reports its row, or after 24 h.
  function tasksPruneSent(board) {
    const now = Date.now();
    let changed = false;
    for (const key of Object.keys(tasksPending)) {
      const entry = tasksPending[key];
      if (!entry || entry.sent !== true) {
        continue;
      }
      if (!isFiniteNum(entry.at) || now - entry.at >= TASKS_SENT_MAX_MS || tasksServerHas(board, entry)) {
        delete tasksPending[key];
        changed = true;
      }
    }
    if (changed) {
      rememberTasksPending();
    }
  }

  // The "sent" record kept for this card, if the server has not reported it yet.
  function tasksSentFor(row) {
    const entry = tasksPending['sent:' + row.id];
    return entry && entry.sent === true ? entry : null;
  }

  // A restore is keyed by the action it undoes, not by the item: a card's own
  // pending entry lives under `item_id:action` and the two must never collide.
  // Every other action keeps the `item_id:action` key (U4).
  function tasksPendingKey(row, act) {
    return act === 'restore' ? 'restore:' + row.id : row.id + ':' + act;
  }

  // The same key from a saved body. A restore's body carries `undo_id`; the
  // row form above carries it as `row.id`. Both spellings name one entry.
  function tasksEntryKey(body) {
    return body.action === 'restore' ? 'restore:' + body.undo_id : body.item_id + ':' + body.action;
  }

  // Where a refusal is shown: on the history row for a restore (keyed by the
  // undone action), on the card for everything else.
  function tasksNoticeKey(body) {
    return body.action === 'restore' ? body.undo_id : body.item_id;
  }

  function tasksNewId() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') {
      return window.crypto.randomUUID();
    }
    // Older browsers: the same canonical shape, so the server accepts it.
    const bytes = new Uint8Array(16);
    if (window.crypto && typeof window.crypto.getRandomValues === 'function') {
      window.crypto.getRandomValues(bytes);
    } else {
      for (let i = 0; i < bytes.length; i++) {
        bytes[i] = Math.floor(Math.random() * 256);
      }
    }
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
    return hex.slice(0, 8) + '-' + hex.slice(8, 12) + '-' + hex.slice(12, 16) + '-' +
      hex.slice(16, 20) + '-' + hex.slice(20);
  }

  // The id is minted on the first tap and reused for every retry (U4).
  function tasksMintPending(row, act, note) {
    const key = tasksPendingKey(row, act);
    const existing = tasksPending[key];
    if (existing && existing.id) {
      return existing;
    }
    // `note` is always a string: "" when the action has none (U4). A restore
    // carries the action it undoes instead of a note (B2, B3).
    const body = act === 'restore'
      ? { id: tasksNewId(), item_id: row.item_id, action: 'restore', undo_id: row.id }
      : { id: tasksNewId(), item_id: row.id, action: act, note: note || '' };
    const now = Date.now();
    tasksPending[key] = { id: body.id, body: body, due: now + TASKS_UNDO_MS, at: now, tapped: now };
    if (!rememberTasksPending()) {
      delete tasksPending[key];
      tasksNotice[row.id] = 'Could not save this tap: try again';
    }
    return tasksPending[key];
  }

  function tasksDropPending(key, entry) {
    if (tasksPending[key]?.id !== entry.id) return true;
    delete tasksPending[key];
    if (rememberTasksPending()) return true;
    tasksPending[key] = entry;
    tasksCancelFailed.add(entry.body.item_id);
    return false;
  }

  // The POST was accepted. Keep a "sent" record until the server reports this
  // id in a state other than queued, or 24 h pass (U4). A card's record is
  // keyed by the item; a restore's by the action it undoes, so it shows on the
  // history row and never hides the card's buttons (B3).
  function tasksSentKey(body) {
    return body.action === 'restore' ? 'sent:restore:' + body.undo_id : 'sent:' + body.item_id;
  }

  function tasksMarkSent(entry) {
    const item = entry.body.item_id;
    delete tasksPending[tasksEntryKey(entry.body)];
    tasksPending[tasksSentKey(entry.body)] = {
      sent: true, id: entry.id, item: item, action: entry.body.action, at: Date.now(),
      undo: entry.body.undo_id || ''
    };
    rememberTasksPending();
  }

  function tasksActButton(act, label) {
    const button = createEl('button', 'tasks-act', label);
    button.type = 'button';
    button.setAttribute('data-act', act);
    return button;
  }

  // Buttons, the reply box and the result line. Drawn into the slot the card
  // reserved above its detail text (U4).
  function renderTasksActions(board, row, slot) {
    clearNode(slot);
    const offered = TASKS_ACTIONS[row.group];
    const canAct = !!(board && board.can_act === true && readActionKey() &&
      row.kind === 'ledger' && typeof row.id === 'string' && offered && !tasksHasClaim(row));
    const pending = offered
      ? offered.map((spec) => tasksPending[tasksPendingKey(row, spec.act)]).find((entry) => entry)
      : null;
    const server = tasksServerAction(board, row);

    if (tasksCancelFailed.has(row.id)) {
      slot.appendChild(createEl('p', 'tasks-result is-bad', 'Could not cancel: close this page and try again'));
      return;
    }
    if (pending) {
      // A pending entry hides every button until it resolves (U4).
      tasksShowPending(row, pending, slot);
      return;
    }
    const sent = tasksSentFor(row);
    if (sent && !(server && server.id === sent.id && server.state && server.state !== 'queued')) {
      // The POST succeeded. Buttons stay hidden until the server reports a
      // row for this id that is no longer queued (U4).
      slot.appendChild(createEl('p', 'tasks-result', tasksSentText(board)));
      return;
    }
    if (server && server.state === 'applied') {
      slot.appendChild(createEl('p', 'tasks-result', TASKS_RESULT_TEXT[server.action] || 'Applied'));
      return;
    }
    if (server && server.state === 'queued') {
      slot.appendChild(createEl('p', 'tasks-result', tasksSentText(board)));
      return;
    }
    if (tasksNotice[row.id]) {
      slot.appendChild(createEl('p', 'tasks-result is-bad', tasksNotice[row.id]));
    } else if (server && server.state === 'failed') {
      const message = typeof server.result === 'string' && server.result
        ? server.result
        : 'Not applied';
      slot.appendChild(createEl('p', 'tasks-result is-bad', message));
    } else if (server && server.state === 'expired') {
      slot.appendChild(createEl('p', 'tasks-result is-bad', 'Not applied: the rig did not check in'));
    }
    if (canAct) {
      slot.appendChild(tasksButtons(row));
    }
  }

  function tasksShowPending(row, entry, slot) {
    const waiting = isFiniteNum(entry.due) && entry.due > Date.now();
    const line = createEl('p', 'tasks-result');
    line.appendChild(document.createTextNode('Queued: ' + entry.body.action));
    if (waiting) {
      // "· Undo" follows the words; the button itself is on the next row, so
      // it never occupies the place the tapped button did (U4).
      line.appendChild(document.createTextNode(' ·'));
      line.appendChild(document.createElement('br'));
      const undo = createEl('button', 'tasks-undo', 'Undo');
      undo.type = 'button';
      undo.setAttribute('data-role', 'undo');
      // The first 600 ms after the tap is the same tap arriving twice. The
      // time kept is the original tap, so a redraw inside that window does
      // not start it again.
      const tapped = isFiniteNum(entry.tapped) ? entry.tapped : entry.at;
      const wait = isFiniteNum(tapped) ? TASKS_UNDO_ARM_MS - (Date.now() - tapped) : 0;
      if (wait > 0) {
        undo.disabled = true;
        const generation = tasksGeneration;
        window.setTimeout(() => {
          if (generation !== tasksGeneration) return;
          undo.disabled = false;
        }, wait);
      }
      undo.addEventListener('click', () => {
        const since = isFiniteNum(entry.tapped) ? entry.tapped : entry.at;
        if (isFiniteNum(since) && Date.now() - since < TASKS_UNDO_ARM_MS) {
          return;
        }
        tasksWithPending(() => {
          tasksDropPending(tasksPendingKey(row, entry.body.action), entry);
          renderTasks(tasksLastBoard);
        });
      });
      line.appendChild(undo);
    }
    slot.appendChild(line);
  }

  function tasksButtons(row) {
    const box = createEl('div', 'tasks-buttons');
    for (const spec of TASKS_ACTIONS[row.group]) {
      if (spec.act === 'reply') {
        box.appendChild(tasksReply(row));
        continue;
      }
      const button = tasksActButton(spec.act, spec.label);
      button.addEventListener('click', () => tasksTap(row, spec.act, null));
      box.appendChild(button);
    }
    return box;
  }

  function tasksReply(row) {
    const wrap = createEl('div', 'tasks-reply');
    const open = tasksActButton('reply', 'Reply…');
    const input = createEl('textarea', 'tasks-reply-input');
    input.setAttribute('data-role', 'reply-input');
    input.maxLength = TASKS_NOTE_MAX;
    input.rows = 3;
    const send = tasksActButton('reply', 'Send');
    send.setAttribute('data-role', 'reply-send');
    const key = 'reply-open:' + row.key;
    const showReply = (focus) => {
      input.hidden = false;
      send.hidden = false;
      open.hidden = true;
      tasksOpen[key] = true;
      if (focus) {
        input.focus();
      }
    };
    input.dataset.replyItem = row.id;
    input.addEventListener('input', () => {
      tasksOpen[key + ':text'] = input.value;
      for (const peer of document.querySelectorAll('[data-role="reply-input"]')) {
        if (peer !== input && peer.dataset.replyItem === row.id) peer.value = input.value;
      }
    });
    if (typeof tasksOpen[key + ':text'] === 'string') {
      input.value = tasksOpen[key + ':text'];
    }
    if (tasksOpen[key] === true) {
      showReply(false);
    } else {
      input.hidden = true;
      send.hidden = true;
    }
    open.addEventListener('click', () => showReply(true));
    send.addEventListener('click', () => {
      const note = (tasksOpen[key + ':text'] || '').trim();
      if (!note) {
        return;
      }
      delete tasksOpen[key];
      delete tasksOpen[key + ':text'];
      tasksTap(row, 'reply', note.slice(0, TASKS_NOTE_MAX));
    });
    wrap.appendChild(open);
    wrap.appendChild(input);
    wrap.appendChild(send);
    return wrap;
  }

  function tasksTap(row, act, note) {
    tasksWithPending(() => {
      delete tasksNotice[row.id];
      tasksMintPending(row, act, note);
      renderTasks(tasksLastBoard);
      tasksArmUndo();
    });
  }

  function tasksArmUndo() {
    if (tasksUndoTimer !== null) {
      return;
    }
    const dues = Object.values(tasksPending)
      .filter((entry) => entry.body && !tasksCancelFailed.has(entry.body.item_id))
      .map((entry) => entry.due).filter(isFiniteNum);
    if (!dues.length) {
      return;
    }
    const wait = Math.max(0, Math.min(...dues) - Date.now());
    const generation = tasksGeneration;
    tasksUndoTimer = window.setTimeout(() => {
      if (generation !== tasksGeneration) return;
      tasksUndoTimer = null;
      tasksFlushPending();
    }, wait);
  }

  // Only a successful board fetch can retry an entry without an Undo deadline.
  function tasksFlushPending(boardFetched = false, board = null) {
    return tasksWithPending(() => {
      if (board) tasksPruneSent(board);
      const now = Date.now();
      let changed = false;
      for (const [key, entry] of Object.entries(tasksPending)) {
        if (!entry.body || tasksCancelFailed.has(entry.body.item_id) ||
            (isFiniteNum(entry.due) ? entry.due > now : !boardFetched) ||
            (isFiniteNum(entry.sending) && now - entry.sending < 30000)) {
          continue;
        }
        changed = true;
        const expired = now - entry.at >= TASKS_SENT_MAX_MS;
        delete entry.due;
        entry.sending = now;
        const actionKey = readActionKey();
        if (expired || !actionKey || !rememberTasksPending()) {
          if (tasksDropPending(key, entry)) {
            tasksNotice[tasksNoticeKey(entry.body)] = expired ? 'Not sent: try again' : 'Could not save this tap: try again';
          }
          continue;
        }
        tasksPostAction(entry, actionKey);
      }
      if (board || (changed && tasksLastBoard)) {
        renderTasks(board || tasksLastBoard);
      }
      tasksArmUndo();
    }, () => {
      if (board) renderTasks(board);
    });
  }

  function renderTasksGroup(board, spec) {
    const names = spec.with ? [spec.id, spec.with] : [spec.id];
    const fresh = [];
    const stale = [];
    const old = [];
    for (const name of names) {
      for (const row of tasksList(board, name)) {
        if (row.kind !== 'ledger' && row.stale === true) {
          // Git rows fold by stale_days (I2); every old git row is also stale.
          stale.push(row);
        } else if (tasksIsOld(row)) {
          old.push(row);
        } else {
          fresh.push(row);
        }
      }
    }
    const hidden = names.reduce((sum, name) => sum + tasksNotShown(board, name), 0);
    if (fresh.length + stale.length + old.length + hidden === 0) {
      return null;
    }
    const section = createEl('section', 'tasks-group');
    section.setAttribute('data-group', spec.id);
    const count = names.reduce((sum, name) => sum + tasksCount(board, name), 0);
    const rows = createEl('div', 'tasks-rows');
    // "Do next" is separate. "Waiting on you" shows its first 5 cards; every
    // other group is one closed header row (U1).
    const collapsed = spec.id !== 'needs-you';
    const open = collapsed ? tasksOpen['group:' + spec.id] === true : true;
    if (collapsed) {
      const header = createEl('button', 'tasks-group-toggle', spec.label + ' ' + count);
      header.type = 'button';
      header.setAttribute('data-role', 'group-toggle');
      header.setAttribute('aria-expanded', open ? 'true' : 'false');
      header.addEventListener('click', () => {
        tasksOpen['group:' + spec.id] = tasksOpen['group:' + spec.id] !== true;
        rememberTasksOpen();
        renderTasks(tasksLastBoard);
      });
      section.appendChild(header);
      if (!open) {
        return section;
      }
    } else {
      section.appendChild(createEl('h3', 'tasks-group-heading', spec.label + ' ' + count));
    }
    const shown = spec.id === 'needs-you' && tasksOpen['all:' + spec.id] !== true
      ? fresh.slice(0, TASKS_NEEDS_YOU_SHOWN)
      : fresh;
    appendCapped(rows, shown, spec.id, 'shown', board);
    if (spec.id === 'needs-you' && fresh.length > TASKS_NEEDS_YOU_SHOWN) {
      const expanded = shown === fresh;
      const more = createEl('button', 'tasks-show-all', expanded ? 'Show fewer' : 'Show all ' + fresh.length);
      more.type = 'button';
      more.setAttribute('data-role', expanded ? 'show-fewer' : 'show-all');
      more.addEventListener('click', () => {
        tasksOpen['all:' + spec.id] = !expanded;
        rememberTasksOpen();
        renderTasks(tasksLastBoard);
      });
      rows.appendChild(more);
    }
    if (stale.length) {
      rows.appendChild(tasksFold('fold:' + spec.id, tasksStaleLabel(board, stale), (body) => {
        appendCapped(body, stale, spec.id, 'fold', board);
      }));
    }
    if (old.length) {
      const word = old.length === 1 ? '1 old item' : old.length + ' old items';
      rows.appendChild(tasksFold('old:' + spec.id, word, (body) => {
        for (const row of old) {
          const card = renderTasksRow(row);
          renderTasksActions(board, row, card._actions);
          body.appendChild(card);
        }
      }));
    }
    if (hidden) {
      rows.appendChild(createEl('p', 'tasks-meta', hidden + ' not shown'));
    }
    section.appendChild(rows);
    return section;
  }

  function tasksNextName(row) {
    if (typeof row.title === 'string' && row.title) {
      return row.title;
    }
    if (typeof row.branch === 'string' && row.branch) {
      return row.branch;
    }
    if (row.kind === 'pr' && isFiniteNum(row.number)) {
      return 'PR #' + row.number;
    }
    return row.kind === 'ledger' ? 'ledger item' : (TASKS_KIND[row.kind] || 'item');
  }

  function tasksNextPlace(row) {
    if (typeof row.repo === 'string' && row.repo) {
      return row.repo;
    }
    return typeof row.project === 'string' && row.project ? row.project : '';
  }

  function tasksOldestState(row) {
    if (row.kind === 'branch') {
      return 'not pushed';
    }
    if (row.kind === 'deploy') {
      return 'not deployed';
    }
    if (row.draft) {
      return 'draft';
    }
    const checks = {
      pass: 'checks pass', fail: 'checks failing', cancel: 'checks cancelled', pending: 'checks pending',
      skipping: 'checks skipped', none: 'no checks', unread: 'checks not read yet', unavailable: 'checks unavailable'
    };
    return checks[row.checks] || 'checks unknown';
  }

  // The reason words of plan 4.1, from the row's own fields and the entry's days.
  function tasksNextWords(entry, row) {
    const age = tasksAge(row);
    switch (entry.why) {
      case 'overdue':
        return typeof row.due === 'string' && row.due ? 'overdue since ' + row.due : 'overdue';
      case 'due-soon':
        if (!isFiniteNum(entry.days)) {
          return 'due soon';
        }
        return entry.days === 0 ? 'due today' : 'due in ' + tasksPlural(entry.days, 'day');
      case 'pr-ready':
        return (isFiniteNum(row.number) ? 'PR #' + row.number + ', ' : '') +
          (row.checks === 'none' ? 'no checks' : 'checks pass');
      case 'not-deployed':
        return isFiniteNum(row.behind) ? tasksPlural(row.behind, 'commit') + ' not deployed' : 'not deployed';
      case 'unpushed':
        return (isFiniteNum(row.ahead) ? tasksPlural(row.ahead, 'commit') + ' not pushed, ' : 'not pushed, ') + age;
      case 'waiting':
        return 'waiting on you, ' + age;
      case 'oldest':
        return 'sitting ' + age + ' (' + tasksOldestState(row) + '): finish, close or ignore';
      default:
        return '';
    }
  }

  function renderTasksNext(board) {
    if (!dom.tasksNext) {
      return;
    }
    clearNode(dom.tasksNextList);
    const byKey = new Map();
    const groups = board && board.groups && typeof board.groups === 'object' ? board.groups : {};
    for (const name of Object.keys(groups)) {
      for (const row of tasksList(board, name)) {
        if (typeof row.key === 'string') {
          byKey.set(row.key, row);
        }
      }
    }
    const entries = Array.isArray(board && board.next) ? board.next : [];
    for (const entry of entries) {
      const row = entry && typeof entry.key === 'string' ? byKey.get(entry.key) : null;
      const words = row ? tasksNextWords(entry, row) : '';
      if (!words) {
        continue;
      }
      const item = createEl('li', 'tasks-next-item');
      const name = tasksNextName(row);
      if (row.kind === 'pr' && typeof row.url === 'string' && row.url.indexOf('https://github.com/') === 0) {
        const link = createEl('a', 'tasks-link', name);
        link.href = row.url;
        link.rel = 'noreferrer';
        item.appendChild(link);
      } else {
        item.appendChild(createEl('span', 'tasks-title', name));
      }
      const place = tasksNextPlace(row);
      if (place) {
        item.appendChild(createEl('span', 'tasks-next-place', place));
      }
      item.appendChild(createEl('span', 'tasks-next-why', words));
      // A ledger row shows its "You:" line and, when its card would have
      // buttons, the same button row, drawn by the same function from the same
      // state. Git rows get neither (C1).
      if (row.kind === 'ledger' && typeof row.next === 'string' && row.next) {
        const next = createEl('p', 'tasks-next-line');
        next.appendChild(createEl('span', 'tasks-next-label', 'You:'));
        next.appendChild(document.createTextNode(' ' + row.next));
        item.appendChild(next);
      }
      if (row.kind === 'ledger' && (row.group === 'needs-you' || row.group === 'old')) {
        const actions = createEl('div', 'tasks-actions');
        renderTasksActions(board, row, actions);
        item.appendChild(actions);
      }
      dom.tasksNextList.appendChild(item);
    }
    dom.tasksNext.hidden = dom.tasksNextList.childNodes.length === 0;
  }

  // Counts, the per-source scan line and the key buttons, behind one toggle.
  // Scan problems (silent host, failed source) stay in tasksWarnings (U3).
  function tasksBoardDetails() {
    const block = dom.tasksBoardDetails;
    if (!block) {
      return;
    }
    const wasOpen = block.querySelector('[data-role="board-details"]') &&
      block.querySelector('[data-role="board-details"]').getAttribute('aria-expanded') === 'true';
    const addKey = tasksAddActionKey();
    clearNode(block);
    const button = createEl('button', 'tasks-fold-button', 'Board details');
    button.type = 'button';
    button.setAttribute('data-role', 'board-details');
    button.setAttribute('aria-expanded', wasOpen ? 'true' : 'false');
    const body = createEl('div', 'tasks-fold-body');
    body.hidden = !wasOpen;
    const move = () => {
      if (dom.tasksCounts.textContent) {
        body.appendChild(dom.tasksCounts);
        dom.tasksCounts.hidden = false;
      }
      if (dom.tasksScans.textContent) {
        body.appendChild(dom.tasksScans);
        dom.tasksScans.hidden = false;
      }
      body.appendChild(dom.tasksKeyForm);
      dom.tasksKeyForm.hidden = false;
      if (addKey) {
        body.appendChild(addKey);
      }
    };
    if (wasOpen) {
      move();
    }
    button.addEventListener('click', () => {
      const open = body.hidden;
      body.hidden = !open;
      button.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (open && !body.firstChild) {
        move();
      }
    });
    block.appendChild(button);
    block.appendChild(body);
  }

  // Shown only when the server says actions are on and this browser has no
  // action key yet, so one can be added without "Forget keys" (U4).
  function tasksAddActionKey() {
    const board = tasksLastBoard;
    if (!board || board.can_act !== true || readActionKey() || !readTasksKey()) {
      return null;
    }
    const form = createEl('form', 'tasks-key-form');
    form.setAttribute('data-role', 'add-action-key');
    const label = createEl('label', 'tasks-key-label', 'Add action key');
    const input = createEl('input', 'tasks-key');
    input.type = 'password';
    input.setAttribute('data-role', 'add-action-key-input');
    input.autocomplete = 'current-password';
    input.spellcheck = false;
    label.appendChild(input);
    const save = createEl('button', 'tasks-key-save', 'Save');
    save.type = 'submit';
    form.appendChild(label);
    form.appendChild(save);
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const value = input.value.trim();
      if (!value) {
        return;
      }
      try {
        storeActionKey(value);
      } catch (_err) {
        tasksMessage('This browser will not store the key.');
        return;
      }
      tasksMessage('Action key saved.');
      if (tasksLastBoard) {
        renderTasks(tasksLastBoard);
      }
    });
    return form;
  }

  // What the server said went wrong, without trusting its markup.
  async function tasksErrorText(resp) {
    try {
      const body = await resp.json();
      if (body && typeof body.error === 'string' && body.error) {
        return body.error;
      }
      if (body && typeof body.message === 'string' && body.message) {
        return body.message;
      }
    } catch (_err) {
      // No JSON: the status is the message.
    }
    return 'Not accepted (' + resp.status + ')';
  }

  // One POST per pending action. A 4xx (not 401) shows the message and gives
  // the buttons back; a network error or 5xx keeps the pending POST so the
  // next refresh retries the same id (U4).
  async function tasksPostAction(entry, key) {
    const generation = tasksGeneration;
    const pendingKey = tasksEntryKey(entry.body);
    const finish = (change) => tasksWithPending(() => {
      const stored = tasksPending[pendingKey];
      if (generation === tasksGeneration && stored?.id === entry.id && stored.sending === entry.sending) {
        change();
      }
    });
    const retry = () => {
      delete tasksPending[pendingKey].sending;
      rememberTasksPending();
    };
    const controller = new AbortController();
    const timeoutId = window.setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
    try {
      const resp = await fetch('/api/waiting/action', {
        method: 'POST',
        cache: 'no-store',
        signal: controller.signal,
        headers: {
          'Authorization': 'Bearer ' + key,
          'Content-Type': 'application/json'
        },
        body: JSON.stringify(entry.body)
      });
      const refused = resp.status >= 400 && resp.status < 500;
      const message = refused && resp.status !== 401 ? await tasksErrorText(resp) : '';
      return finish(() => {
        if (resp.status === 401) {
          clearActionKey();
          actionKeyRejected = true;
          tasksDropPending(pendingKey, entry);
        } else if (refused) {
          tasksDropPending(pendingKey, entry);
          tasksNotice[tasksNoticeKey(entry.body)] = message;
          tasksMessage(message);
        } else if (!resp.ok) {
          retry();
          return;
        } else {
          tasksMarkSent(entry);
          tasksSchedulePoll();
        }
        if (tasksLastBoard) renderTasks(tasksLastBoard);
      });
    } catch (_err) {
      return finish(retry);
    } finally {
      window.clearTimeout(timeoutId);
    }
  }

  // "how long ago" from the server's done_at, in the same words as the cards.
  function tasksHistoryAge(entry) {
    if (!isFiniteNum(entry.done_at)) {
      return 'some time ago';
    }
    return formatAge(Math.max(0, Date.now() / 1000 - entry.done_at));
  }

  // What the restore has reached, in the words the plan names (B3). A queued
  // restore still in its Undo window is drawn by the shared pending flow.
  function tasksRestoreLine(entry, restore) {
    if (restore.state === 'queued') {
      return { text: 'Putting back...', bad: false };
    }
    if (restore.state === 'applied') {
      return { text: 'Put back', bad: false };
    }
    if (restore.state === 'failed') {
      const message = typeof restore.result === 'string' && restore.result
        ? restore.result
        : 'Not put back';
      return { text: message, bad: true };
    }
    return null;
  }

  // One "Changed today" row: title, what was done, how long ago, and a Put
  // back button only while the change can still be undone (B3).
  function renderHistoryRow(board, entry) {
    const row = createEl('article', 'tasks-row');
    row.setAttribute('data-role', 'history-row');
    if (typeof entry.id === 'string') {
      row.setAttribute('data-undo', entry.id);
    }
    const top = createEl('div', 'tasks-row-top');
    top.appendChild(createEl('span', 'tasks-title',
      typeof entry.title === 'string' && entry.title ? entry.title : 'Untitled'));
    top.appendChild(createEl('span', 'tasks-age', tasksHistoryAge(entry)));
    row.appendChild(top);
    row.appendChild(createEl('p', 'tasks-history-action',
      TASKS_HISTORY_TEXT[entry.action] || 'Changed'));

    const slot = createEl('div', 'tasks-actions');
    const restore = entry.restore && typeof entry.restore === 'object' ? entry.restore : null;
    const line = restore ? tasksRestoreLine(entry, restore) : null;
    if (line) {
      slot.appendChild(createEl('p', 'tasks-result' + (line.bad ? ' is-bad' : ''), line.text));
      row.appendChild(slot);
      return row;
    }
    if (typeof entry.id === 'string' && tasksNotice[entry.id]) {
      slot.appendChild(createEl('p', 'tasks-result is-bad', tasksNotice[entry.id]));
    }
    // The button uses the same pending flow as every card button. Its pending
    // entry is keyed restore:<undo id>, and the row stands in for the card.
    const pending = typeof entry.id === 'string' ? tasksPending[tasksPendingKey(entry, 'restore')] : null;
    const sent = typeof entry.id === 'string' ? tasksPending['sent:restore:' + entry.id] : null;
    if (pending) {
      tasksShowPending(entry, pending, slot);
    } else if (sent && sent.sent === true) {
      // The POST was accepted. The button stays hidden until the server reports
      // the restore, the same rule a card follows (B3).
      slot.appendChild(createEl('p', 'tasks-result', 'Putting back...'));
    } else if (entry.restorable === true && readActionKey() && !restore) {
      const button = tasksActButton('restore', 'Put back');
      button.addEventListener('click', () => tasksTap(entry, 'restore', null));
      const box = createEl('div', 'tasks-buttons');
      box.appendChild(button);
      slot.appendChild(box);
    }
    row.appendChild(slot);
    return row;
  }

  // "Changed today N", folded like the other groups, after "Waiting on you".
  // Absent when the server sends no history, so an old answer renders as today.
  function renderTasksHistory(board) {
    const history = Array.isArray(board && board.history) ? board.history : [];
    const rows = history.filter((entry) => entry && typeof entry === 'object');
    if (rows.length === 0) {
      return null;
    }
    const section = createEl('section', 'tasks-group');
    section.setAttribute('data-group', 'changed');
    const open = tasksOpen['group:changed'] === true;
    // The count stays the last word, like every other group header: the browser
    // check reads each header's last word as its number.
    const header = createEl('button', 'tasks-group-toggle', 'Changed today ' + rows.length);
    header.type = 'button';
    header.setAttribute('data-role', 'group-toggle');
    header.setAttribute('aria-expanded', open ? 'true' : 'false');
    header.addEventListener('click', () => {
      tasksOpen['group:changed'] = tasksOpen['group:changed'] !== true;
      rememberTasksOpen();
      renderTasks(tasksLastBoard);
    });
    section.appendChild(header);
    if (!open) {
      return section;
    }
    const list = createEl('div', 'tasks-rows');
    for (const entry of rows) {
      list.appendChild(renderHistoryRow(board, entry));
    }
    const more = isFiniteNum(board.history_more) ? board.history_more : 0;
    if (more > 0) {
      list.appendChild(createEl('p', 'tasks-history-more', more + ' older changes not shown'));
    }
    section.appendChild(list);
    return section;
  }

  function renderTasks(board) {
    if (!dom.tasksGroups) {
      return;
    }
    tasksLastBoard = board;
    dom.tasksKeyForm.hidden = true;
    dom.tasksForget.hidden = !(readTasksKey() || readActionKey());
    tasksHeader(board);
    tasksScanLine(board);
    renderTasksNext(board);
    tasksBoardDetails();
    clearNode(dom.tasksGroups);
    let shown = 0;
    for (const spec of TASKS_GROUPS) {
      const section = renderTasksGroup(board, spec);
      if (section) {
        dom.tasksGroups.appendChild(section);
        shown += 1;
      }
      if (spec.id === 'needs-you') {
        const changed = renderTasksHistory(board);
        if (changed) {
          dom.tasksGroups.appendChild(changed);
          shown += 1;
        }
      }
    }
    if (shown === 0) {
      dom.tasksGroups.appendChild(createEl('p', 'empty-state', 'Nothing is waiting on you.'));
    }
  }

  // Each board fetch prunes completed sends. Keep the saved deadline across reloads.
  function tasksWaitingSend() {
    const now = Date.now();
    return Object.values(tasksPending).some((entry) =>
      entry?.sent === true && isFiniteNum(entry.at) && now - entry.at < TASKS_FAST_WINDOW_MS);
  }

  // One timer for the board fetch (A5): 5 s while a send younger than 2 minutes
  // is not yet applied or failed in the server's answer, 30 s otherwise. Each
  // fetch re-arms it, so the pace changes the moment the answer arrives.
  function tasksSchedulePoll() {
    if (tasksPollTimer !== null) {
      window.clearTimeout(tasksPollTimer);
    }
    const fast = tasksWaitingSend();
    const wait = fast ? TASKS_POLL_FAST_MS : TASKS_POLL_MS;
    const generation = tasksGeneration;
    tasksPollTimer = window.setTimeout(() => {
      if (generation !== tasksGeneration) return;
      tasksPollTimer = null;
      fetchWaiting();
    }, wait);
  }

  async function fetchWaiting() {
    if (!dom.tasksPanel || tasksInFlight || tasksStopped) {
      return;
    }
    const key = readTasksKey();
    if (!key) {
      showTasksKeyForm('Enter the read key to see your tasks.');
      tasksSchedulePoll();
      return;
    }
    const generation = tasksGeneration;
    tasksInFlight = true;
    const controller = new AbortController();
    const timeoutId = window.setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
    try {
      const resp = await fetch('/api/waiting', {
        cache: 'no-store',
        signal: controller.signal,
        headers: { 'Authorization': 'Bearer ' + key }
      });
      if (generation !== tasksGeneration) return;
      if (resp.status === 401) {
        tasksStopped = true;
        clearTasksKey();
        showTasksKeyForm('That key was not accepted. Enter it again.');
        return;
      }
      if (resp.status === 503) {
        // Not set up: say so, keep the 30 s refresh, and leave any rows on screen.
        tasksMessage('Board not set up');
        return;
      }
      if (!resp.ok) {
        throw new Error('HTTP ' + resp.status);
      }
      const board = await resp.json();
      if (generation !== tasksGeneration) return;
      if (!board || typeof board !== 'object') {
        throw new Error('Invalid JSON payload');
      }
      await tasksFlushPending(resp.status === 200, board);
    } catch (_err) {
      if (generation !== tasksGeneration) return;
      // The panel only. Last rows stay, and the page-wide banner is untouched.
      tasksMessage('Waiting board unavailable');
    } finally {
      window.clearTimeout(timeoutId);
      if (generation === tasksGeneration) {
        tasksInFlight = false;
        tasksSchedulePoll();
      }
    }
  }

  function saveTasksKey(event) {
    event.preventDefault();
    const value = dom.tasksKey.value.trim();
    const action = dom.tasksActionKey ? dom.tasksActionKey.value.trim() : '';
    if (!value && !action) {
      return;
    }
    try {
      if (value) {
        storeTasksKey(value);
      }
      if (action) {
        storeActionKey(action);
      }
    } catch (_err) {
      tasksMessage('This browser will not store the key.');
      return;
    }
    dom.tasksKey.value = '';
    if (dom.tasksActionKey) {
      dom.tasksActionKey.value = '';
    }
    tasksStopped = false;
    fetchWaiting();
  }

  window.addEventListener('storage', (event) => {
    if ((event.key === TASKS_KEY_NAME || event.key === null) && !readTasksKey()) {
      resetTasksPanel();
    } else if (event.key === TASKS_PENDING_NAME) {
      tasksPending = loadTasksPending();
      if (tasksLastBoard) {
        renderTasks(tasksLastBoard);
        tasksSchedulePoll();
        tasksArmUndo();
      }
    }
  });

  function forgetTasksKey() {
    clearTasksKey();
    clearActionKey();
    resetTasksPanel();
    tasksWithPending(() => {
      try {
        window.localStorage.removeItem(TASKS_PENDING_NAME);
        tasksPending = {};
      } catch (_err) {
        tasksMessage('Could not cancel: close this page and try again');
      }
    });
    if (!rememberTasksOpen()) {
      try {
        window.localStorage.removeItem(TASKS_OPEN_NAME);
      } catch (_err) {
        tasksMessage('Could not clear saved drafts');
      }
    }
  }

  function resetTasksPanel() {
    tasksGeneration++;
    window.clearTimeout(tasksUndoTimer);
    tasksUndoTimer = null;
    window.clearTimeout(tasksPollTimer);
    tasksPollTimer = null;
    tasksLastBoard = null;
    tasksInFlight = false;
    tasksStopped = true;
    tasksPending = {};
    actionKeyRejected = false;
    tasksCancelFailed.clear();
    for (const key of Object.keys(tasksNotice)) delete tasksNotice[key];
    for (const key of Object.keys(tasksOpen)) {
      if (key.startsWith('reply-open:')) delete tasksOpen[key];
    }
    if (dom.tasksBoardDetails) clearNode(dom.tasksBoardDetails);
    showTasksKeyForm('Enter the read key to see your tasks.');
  }

  function renderAll(data) {
    renderWeekly(data);
    try {
      renderAccounts(data);
    } catch (_err) {
      // A fault in the other-accounts panel must never stop the Claude panels below from rendering.
      setAccountsShown(false);
    }
    renderFiveHour(data);
    renderClimb(data);
    renderModels(data);
    renderSessions(data);
    renderHosts(data);
    renderWarnings(data);
  }

  function updateRefreshTicker() {
    if (lastFetchMs === null) {
      dom.refreshStatus.textContent = isUnreachable ? 'Server unreachable' : 'Loading...';
      return;
    }
    const sec = elapsedSinceFetchSec();
    dom.refreshStatus.textContent = isUnreachable
      ? 'Server unreachable (last updated ' + sec + ' s ago)'
      : 'Updated ' + sec + ' s ago';

    // Keep relative reading age fresh without rebuilding charts/tables every second
    if (lastData && lastData.weekly) {
      const w = lastData.weekly;
      if (!w.expired && isFiniteNum(w.pct) && isFiniteNum(w.age_s)) {
        const hostSuffix = w.source_host ? ' from ' + w.source_host : '';
        dom.weeklyAsOf.textContent = 'As of ' + formatAge(w.age_s + sec) + hostSuffix;
      }
    }
  }

  async function fetchSummary() {
    if (fetchInFlight) {
      return;
    }
    fetchInFlight = true;
    const controller = new AbortController();
    const timeoutId = window.setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
    try {
      const resp = await fetch('/api/summary', {
        cache: 'no-store',
        signal: controller.signal
      });
      if (!resp.ok) {
        throw new Error('HTTP ' + resp.status);
      }
      const data = await resp.json();
      if (!data || typeof data !== 'object') {
        throw new Error('Invalid JSON payload');
      }
      lastData = data;
      lastFetchMs = Date.now();
      isUnreachable = false;
      dom.unreachableBanner.hidden = true;
      renderAll(data);
      updateRefreshTicker();
    } catch (_err) {
      isUnreachable = true;
      dom.unreachableBanner.hidden = false;
      dom.unreachableDetail.textContent = lastData
        ? 'Showing last received data. Retrying every 30 s.'
        : 'Waiting for server response. Retrying every 30 s.';
      updateRefreshTicker();
    } finally {
      window.clearTimeout(timeoutId);
      fetchInFlight = false;
    }
  }

  function handleLayoutResize() {
    const heroParent = dom.weeklyPct && dom.weeklyPct.parentElement;
    if (heroParent && heroParent.clientWidth !== lastHeroAvailWidth) {
      fitHeroPct();
    }
    if (lastData) {
      const nextW = getSparklineDrawableWidth();
      if (nextW !== lastSparklineWidth) {
        renderClimb(lastData);
      }
    }
  }

  function scheduleLayoutResize() {
    if (resizeTimerId !== null) {
      window.clearTimeout(resizeTimerId);
    }
    resizeTimerId = window.setTimeout(() => {
      resizeTimerId = null;
      handleLayoutResize();
    }, RESIZE_DEBOUNCE_MS);
  }

  window.addEventListener('resize', scheduleLayoutResize);
  if (typeof ResizeObserver === 'function') {
    const layoutObserver = new ResizeObserver(scheduleLayoutResize);
    if (dom.sparklineWrap) {
      layoutObserver.observe(dom.sparklineWrap);
    }
    if (dom.weeklyPanel) {
      layoutObserver.observe(dom.weeklyPanel);
    }
  }

  if (dom.tasksKeyForm) {
    dom.tasksKeyForm.addEventListener('submit', saveTasksKey);
  }
  if (dom.tasksForget) {
    dom.tasksForget.addEventListener('click', forgetTasksKey);
  }

  fitHeroPct();
  tasksArmUndo();
  fetchSummary();
  fetchWaiting();
  window.setInterval(fetchSummary, POLL_MS);
  window.setInterval(updateRefreshTicker, TICK_MS);
})();
