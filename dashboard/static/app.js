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
  const TASKS_OPEN_NAME = 'usage-dashboard-waiting-open';
  const TASKS_GROUPS = [
    { id: 'working', label: 'Working on it' },
    { id: 'needs-you', label: 'Waiting on you', with: 'ready' },
    { id: 'blocked', label: 'Blocked' },
    { id: 'look', label: 'Needs a look' },
    { id: 'needs-work', label: 'Needs work' },
    { id: 'ideas', label: 'Ideas and improvements' },
    { id: 'later', label: 'Later' },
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
  let tasksInFlight = false;
  let tasksStopped = false;
  let tasksOpen = loadTasksOpen();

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
      if (isFiniteNum(proj.available_at)) {
        dom.projectionPrimary.textContent =
          'Projection available 24 h into the week (around ' + formatApproxDayHour(proj.available_at) + ').';
      } else {
        dom.projectionPrimary.textContent = 'Projection available 24 h into the week.';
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
    } catch (_err) {
      // A full or blocked store must not stop the panel from drawing.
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

  function tasksMessage(text) {
    dom.tasksStatus.hidden = false;
    dom.tasksStatus.textContent = text;
  }

  function showTasksKeyForm(message) {
    tasksMessage(message);
    dom.tasksKeyForm.hidden = false;
    dom.tasksForget.hidden = true;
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
      'Probably done ' + tasksCount(board, 'done-ish')
    ];
    dom.tasksCounts.hidden = false;
    dom.tasksCounts.textContent = parts.join(' · ');
    dom.tasksStatus.hidden = false;
    dom.tasksStatus.textContent =
      'Waiting on you: ' + ready + ' ready, ' + blocked + ' blocked, ' + look + ' to look at';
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
    dom.tasksScans.hidden = bits.length === 0;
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

  function renderTasksRow(row) {
    const card = createEl('article', 'tasks-row' + (row.stale ? ' is-stale' : '') + (row.silent ? ' is-silent' : ''));
    const top = createEl('div', 'tasks-row-top');
    const title = row.title || row.subject || row.branch || row.repo || 'Untitled';
    if (row.kind === 'pr' && typeof row.url === 'string' && row.url.indexOf('https://github.com/') === 0) {
      const link = createEl('a', 'tasks-link', title);
      link.href = row.url;
      link.rel = 'noreferrer';
      top.appendChild(link);
    } else {
      top.appendChild(createEl('span', 'tasks-title', title));
    }
    top.appendChild(createEl('span', 'tasks-age', tasksAge(row)));
    card.appendChild(top);

    const tags = createEl('div', 'tasks-tags');
    tags.appendChild(createEl('span', 'tasks-tag', TASKS_KIND[row.kind] || 'item'));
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
    card.appendChild(tags);

    const meta = createEl('div', 'tasks-meta');
    const where = tasksWhere(row);
    if (where) {
      meta.appendChild(createEl('span', '', where));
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
        meta.appendChild(createEl('span', '', detail));
      }
      if (row.counts_differ) {
        meta.appendChild(createEl('span', '', 'counts differ by folder'));
      }
    }
    if (row.kind === 'deploy' && isFiniteNum(row.behind)) {
      meta.appendChild(createEl('span', '', row.behind + ' commits merged, not deployed'));
    }
    if (row.kind === 'pr') {
      const reasons = Array.isArray(row.reasons) ? row.reasons.filter((reason) => typeof reason === 'string') : [];
      const bits = [];
      if (row.draft) {
        bits.push('draft');
      }
      if (typeof row.checks === 'string' && row.checks) {
        bits.push('checks ' + row.checks);
      }
      if (reasons.length) {
        bits.push(reasons.join(', '));
      }
      if (bits.length) {
        meta.appendChild(createEl('span', '', bits.join(' · ')));
      }
    }
    if (row.kind === 'ledger' && row.group === 'working' && row.claim && typeof row.claim === 'object') {
      const session = typeof row.claim.session === 'string' && row.claim.session ? row.claim.session : 'no session';
      const age = isFiniteNum(row.claim.since)
        ? formatAge(Math.max(0, (Date.now() / 1000) - row.claim.since))
        : 'unknown time';
      meta.appendChild(createEl('span', '',
        (row.claim.host || 'unknown host') + ' · ' + session + ' · claimed ' + age));
      if (typeof row.claim.note === 'string' && row.claim.note) {
        meta.appendChild(createEl('span', '', row.claim.note));
      }
    }
    if (meta.childNodes.length) {
      card.appendChild(meta);
    }

    const places = Array.isArray(row.places) ? row.places : [];
    if (places.length > 1 && typeof row.key === 'string') {
      const extra = places.length - 1;
      const where = 'also in ' + extra + (extra === 1 ? ' place' : ' places');
      card.appendChild(tasksFold('also:' + row.key, where, (body) => {
        const list = createEl('ul', 'tasks-places');
        for (const place of places.slice(1)) {
          if (!place || typeof place !== 'object') {
            continue;
          }
          const text = [place.host, place.location].filter((part) => typeof part === 'string' && part).join(' ');
          list.appendChild(createEl('li', '', text || 'another copy'));
        }
        body.appendChild(list);
      }));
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
  function appendCapped(container, rows, group, list) {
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
      container.appendChild(renderTasksRow(row));
      const hidden = repo === null ? null : hiddenByRepo.get(repo);
      if (hidden && count === TASKS_PER_REPO) {
        container.appendChild(tasksFold('cap:' + group + ':' + list + ':' + repo,
          hidden.length + ' more in ' + repo, (body) => {
            for (const extra of hidden) {
              body.appendChild(renderTasksRow(extra));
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
    const count = names.reduce((sum, name) => sum + tasksCount(board, name), 0);
    section.appendChild(createEl('h3', 'tasks-group-heading', spec.label + ' ' + count));
    const rows = createEl('div', 'tasks-rows');
    appendCapped(rows, fresh, spec.id, 'shown');
    if (stale.length) {
      rows.appendChild(tasksFold('fold:' + spec.id, tasksStaleLabel(board, stale), (body) => {
        appendCapped(body, stale, spec.id, 'fold');
      }));
    }
    if (old.length) {
      const word = old.length === 1 ? '1 old item' : old.length + ' old items';
      rows.appendChild(tasksFold('old:' + spec.id, word, (body) => {
        for (const row of old) {
          body.appendChild(renderTasksRow(row));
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
      dom.tasksNextList.appendChild(item);
    }
    dom.tasksNext.hidden = dom.tasksNextList.childNodes.length === 0;
  }

  function renderTasks(board) {
    if (!dom.tasksGroups) {
      return;
    }
    dom.tasksKeyForm.hidden = true;
    dom.tasksForget.hidden = !readTasksKey();
    tasksHeader(board);
    tasksScanLine(board);
    renderTasksNext(board);
    clearNode(dom.tasksGroups);
    let shown = 0;
    for (const spec of TASKS_GROUPS) {
      const section = renderTasksGroup(board, spec);
      if (section) {
        dom.tasksGroups.appendChild(section);
        shown += 1;
      }
    }
    if (shown === 0) {
      dom.tasksGroups.appendChild(createEl('p', 'empty-state', 'Nothing is waiting on you.'));
    }
  }

  async function fetchWaiting() {
    if (!dom.tasksPanel || tasksInFlight || tasksStopped) {
      return;
    }
    const key = readTasksKey();
    if (!key) {
      showTasksKeyForm('Enter the read key to see your tasks.');
      return;
    }
    tasksInFlight = true;
    const controller = new AbortController();
    const timeoutId = window.setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
    try {
      const resp = await fetch('/api/waiting', {
        cache: 'no-store',
        signal: controller.signal,
        headers: { 'Authorization': 'Bearer ' + key }
      });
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
      if (!board || typeof board !== 'object') {
        throw new Error('Invalid JSON payload');
      }
      renderTasks(board);
    } catch (_err) {
      // The panel only. Last rows stay, and the page-wide banner is untouched.
      tasksMessage('Waiting board unavailable');
    } finally {
      window.clearTimeout(timeoutId);
      tasksInFlight = false;
    }
  }

  function saveTasksKey(event) {
    event.preventDefault();
    const value = dom.tasksKey.value.trim();
    if (!value) {
      return;
    }
    try {
      storeTasksKey(value);
    } catch (_err) {
      tasksMessage('This browser will not store the key.');
      return;
    }
    dom.tasksKey.value = '';
    tasksStopped = false;
    fetchWaiting();
  }

  function forgetTasksKey() {
    clearTasksKey();
    tasksStopped = false;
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
  fetchSummary();
  fetchWaiting();
  window.setInterval(fetchSummary, POLL_MS);
  window.setInterval(fetchWaiting, POLL_MS);
  window.setInterval(updateRefreshTicker, TICK_MS);
})();
