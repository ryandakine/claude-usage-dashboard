// Usage lanes: Claude's weekly usage as the hero, one lane per outside AI account.
// Data: the usage dashboard's /api/summary, reachable only on your tailnet (Tailscale).
// SITE: your dashboard's HTTPS address, reachable from the phone (see phone-widget/README.md). Also put its host name in widget.json "hosts".
const SITE = "https://usage.example.com", STOP = 93, EVERY = 15;
const M = Modifier, { Normal, Medium, SemiBold } = FontWeight, middle = Alignment.CenterVertically, gap = Arrangement.spacedBy;
const K = { ground: ColorProvider("#FFD04A", "#3D3008"), ink: ColorProvider("#231A00", "#FFFFFF"), soft: ColorProvider("#655116", "#C5C1B5"), muted: ColorProvider("#6E5819", "#A09A86"), box: ColorProvider("#FFE59B", "#302506"), accent: ColorProvider("#231A00", "#FFD04A"), onAccent: ColorProvider("#FFD04A", "#3D3008"), track: ColorProvider("#DAB13D", "#5E5332") };
const edge = ctx => (ctx.width < 150 || ctx.height < 130 ? 16 : 20);
const say = (text, size, weight, color, m = M, more) => Text(String(text), m, { fontSize: size, fontWeight: weight, color, letterSpacing: 0, maxLines: 1, overflow: TextOverflow.Ellipsis, ...(more?.maxLines > 1 && size < 20 ? { lineHeight: size * 1.3 } : {}), ...more });
const label = (K, text, icon, m = M) => Row(m, { verticalAlignment: Alignment.CenterVertically, horizontalArrangement: Arrangement.spacedBy(6) }, icon ? Icon(icon, M.size(20), { tint: K.ink }) : null, say(text, 15, FontWeight.Normal, K.soft));
const heroSize = (value, room, most = 34) => [48, 34, 28].find(s => s <= most && [...String(value)].reduce((w, c) => w + (/[a-z .,:]/.test(c) ? 0.52 : c > '⹿' ? 1 : 0.6), 0) * s <= room * 0.92) ?? 20;
const disc = (icon, says, onClick, fill, ink, m = M, size = 40, enabled = true) => FilledIconButton(m.size(size), { onClick, enabled, colors: IconButtonDefaults.filledIconButtonColors({ containerColor: fill, contentColor: ink }) }, Icon(icon, M.size(20), { bold: true, contentDescription: says }));
const fits = (room, pitch, ctx) => Math.max(1, Math.floor(room / (pitch * Math.min(ctx.fontScale, 1.2)) + (ctx.fontScale > 1 ? 0.15 : 0)));

const ago = ms => { const m = Math.round(ms / 60000); return m < 60 ? m + "m" : m < 2880 ? Math.round(m / 60) + "h" : Math.round(m / 1440) + "d"; };
const when = (ms, ctx, opts) => new Intl.DateTimeFormat(ctx.locale, { timeZone: ctx.timeZone, ...opts }).format(new Date(ms));
const thin = (series, n = 48) => { const s = (series || []).map(p => p[1]).filter(v => typeof v === "number"); if (s.length <= n) return s; const step = s.length / n; return Array.from({ length: n }, (_, i) => s[Math.min(s.length - 1, Math.round((i + 1) * step) - 1)]); };
// A prepaid balance (kind "balance") shows its amount, "$3.83", spoken "3 dollars 83";
// its bar is the share of the last top-up already spent (used_pct), when the dashboard knows it.
const money = b => b && typeof b.amount === "number" ? (b.currency === "USD" ? "$" + b.amount.toFixed(2) : b.amount.toFixed(2) + " " + String(b.currency || "").slice(0, 3)) : "?";
const spoken = b => { if (!b || typeof b.amount !== "number") return "no reading"; const [whole, cents] = b.amount.toFixed(2).split("."); return b.currency === "USD" ? whole + " dollars " + Number(cents) : whole + "." + cents + " " + b.currency; };
const usedOf = b => b && typeof b.used_pct === "number" && b.used_pct >= 0 && b.used_pct <= 100 ? b.used_pct : null;
const lane = a => { const l = a.limits || [], wk = l.find(x => x.window_minutes === 10080) || l[0]; return { id: a.id, name: a.label, pct: wk ? wk.used_pct : null, out: a.status === "out" }; };

widget = {
  initialState: { d: null, at: 0, failed: 0 }, refreshMinutes: EVERY,
  leftOut: { small: ["refresh"] },
  async load(ctx) {
    const r = await fetch(SITE + "/api/summary");
    if (!r.ok) throw new Error("status " + r.status);
    const j = await r.json(), w = j.weekly, p = (w && w.projection) || {};
    if (!w || typeof w.pct !== "number") throw new Error("bad data");
    // Balances always keep a slot; meters fill the rest of the six.
    const all = j.accounts || [], bal = all.filter(a => a && a.kind === "balance").slice(0, 6), met = all.filter(a => a && a.kind === "meter").slice(0, 6 - bal.length);
    ctx.state.d = {
      pct: w.pct, landing: p.available ? p.landing_pct : null, stopAt: p.stop_at ? p.stop_at * 1000 : null, stopNow: !!p.stop_now, resetsAt: (w.resets_at || 0) * 1000,
      accts: met.map(lane).concat(bal.map(a => ({ id: a.id, name: a.label, money: money(a.balance), spoken: spoken(a.balance), pct: usedOf(a.balance), out: a.status === "out" }))),
      series: thin(w.series),
    };
    ctx.state.at = ctx.now; ctx.state.failed = 0;
  },
  actions: { async refresh(ctx) { try { await widget.load(ctx); } catch (e) { ctx.state.failed = (ctx.state.failed || 0) + 1; } } },
  timeline(ctx) { return Array.from({ length: 12 }, (_, i) => ({ at: ctx.now + (i + 1) * 30 * 60000, state: {} })); },
  render(ctx) {
    const d = ctx.state.d, E = edge(ctx), W = ctx.width, H = ctx.height, f = ctx.size, small = f === "small";
    const flat = H < 160 && W >= 250, side = f === "wide" && !flat, big = f === "large";
    const old = d && ctx.now - ctx.state.at > 2 * EVERY * 60000, ink = old ? K.muted : K.ink;
    const root = x => Surface({ color: K.ground, contentColor: K.ink }, x);
    const grid = W >= 250, row1 = grid && !big;   // wide: hero, label and meta on 1 row over the grid
    const headW = flat || row1 ? W - 2 * E - 140 : W - 2 * E;
    const ageT = old ? "Old " + ago(ctx.now - ctx.state.at) : "", over = d && d.landing != null && d.landing >= STOP && d.stopAt;
    const pace = !d ? (ctx.loadError || ctx.state.failed ? "Needs Tailscale" : "Loading") : d.stopNow ? "Past 93% stop" : d.landing == null ? "No pace yet" :
      over ? (flat ? "Over pace" : (headW >= 220 ? "Over pace, 93% by " : headW >= 140 ? "Hits 93% " : "93% ") + when(d.stopAt, ctx, { weekday: "short", hour: "numeric" })) :
      headW >= 220 ? "On pace, resets " + when(d.resetsAt, ctx, { weekday: "short" }) : "On pace";
    const meta = old && (flat || small) ? ageT : (old ? ageT + ". " : "") + pace, metaLines = flat || small ? 1 : 2;
    const most = flat || (grid && H < 180) || (small && H < 180) ? 28 : small || row1 || H < 360 || (f === "tall" && d && d.accts.length > 4) ? 34 : 48, value = d ? Math.round(d.pct) + "%" : "No data yet";
    const hs = d ? heroSize(value, row1 ? 90 : headW, most) : 20, heroH = Math.round(hs * 1.2);
    const heroT = say(value, hs, FontWeight.Bold, d ? ink : K.ink, M, d ? {} : { maxLines: 2 });
    const refresh = disc("arrowClockwise", "Refresh", action("refresh"), K.track, K.ink, M, 36);
    const name = headW < 120 ? "Claude" : headW < 230 ? "Claude week" : "Claude week used";
    const top = Row(M.fillMaxWidth(), { verticalAlignment: middle }, label(K, name, null, M.weight(1)), small ? null : refresh);
    const metaT = say(meta, 13, Normal, K.soft, M, { maxLines: metaLines });
    const open = d ? openUrl(SITE + "/") : null, tap = m => d ? m.heightIn({ min: 40 }).clickable(open) : m;
    const claudeLane = d ? Box(M.fillMaxWidth().height(24).semantics({ contentDescription: "Claude week " + Math.round(d.pct) + " percent used, stop line at 93" }), { contentAlignment: Alignment.CenterStart },
      Box(M.fillMaxWidth().height(12).clip(CircleShape).background(K.track), Box(M.fillMaxWidth(Math.min(1, Math.max(0.03, d.pct / 100))).fillMaxHeight().background(K.accent, CircleShape))),
      Row(M.fillMaxSize(), Spacer(M.weight(STOP)), Box(M.width(3).fillMaxHeight().background(K.accent, CircleShape)), Spacer(M.weight(100 - STOP)))) : null;
    const accts = d ? d.accts : [], rs = grid && H < 200 || flat ? 13 : 15;
    // Past 4 accounts, a wide enough grid takes 3 columns so every account stays in 2 rows;
    // a narrow large one takes the compact rows of the wide size so a third row still fits.
    const cols = accts.length > 4 && W - 2 * E >= 300 ? 3 : 2, colW = (W - 2 * E - 16 * (cols - 1)) / cols;
    const compact = row1 && H < 190 || big && H < 360 && accts.length > 4 && cols === 2;
    // A balance with a known share reads like the other lanes: its bar and "23%" used, the money beside its name.
    const cellW = grid ? colW : W - 2 * E, short = n => cellW < 130 ? n.replace("Gemini", "Gem").replace("DeepSeek", "Deep") : n;
    const cell = a => { const cash = a.money != null, share = a.out ? 1 : Math.min(1, Math.max(0, (a.pct || 0) / 100)), v = cash ? (a.pct == null ? a.money : Math.round(a.pct) + "%") : a.out ? "OUT" : a.pct == null ? "?" : Math.round(a.pct) + "%";
      const title = cash && a.pct != null ? short(a.name) + (compact ? "" : "  " + a.money) : a.name;
      const num = say(v, rs, a.out ? FontWeight.Bold : SemiBold, ink, M, { fontFeatureSettings: "tnum" }), bar = m => cash && a.pct == null && !a.out ? Spacer(m.height(compact ? 4 : 6)) : Box(m.height(compact ? 4 : 6).clip(CircleShape).background(K.track), Box(M.fillMaxWidth(Math.max(0.03, share)).fillMaxHeight().background(K.accent, CircleShape)));
      return Column(M.fillMaxWidth().semantics({ contentDescription: cash ? a.name + " balance " + a.spoken + (a.pct != null ? ", " + Math.round(a.pct) + " percent of the last top-up used" : "") : a.name + ", " + (a.out ? "out" : v + " of the week used") }), { verticalArrangement: gap(compact ? 2 : 4) },
        compact ? Row(M.fillMaxWidth(), { verticalAlignment: middle, horizontalArrangement: gap(8) }, say(short(title), rs, Medium, ink, M.weight(1)), num) : say(title, rs, Medium, ink),
        compact ? bar(M.fillMaxWidth()) : Row(M.fillMaxWidth(), { verticalAlignment: middle, horizontalArrangement: gap(8) }, bar(M.weight(1)), num)); };
    const cellH = Math.round(rs * 1.17 * 2 + 4) + 2;
    const gridOf = m => accts.length ? LazyVerticalGrid(m, { columns: GridCells.Fixed(cols), horizontalArrangement: gap(16), verticalArrangement: gap(compact ? 3 : 8) }, items(accts, { key: a => a.id }, cell)) : Spacer(m);
    const listOf = (m, room) => { const k = Math.min(accts.length || 1, fits(room, 40, ctx)); return accts.length ? LazyColumn(m, items(accts, { key: a => a.id }, a => Column(M.fillMaxWidth().fillParentMaxHeight(1 / k), { verticalArrangement: Arrangement.Center }, cell(a)))) : Spacer(m); };
    if (flat) return root(Row(M.fillMaxSize().padding({ horizontal: E, vertical: H < 130 ? 8 : 12 }), { horizontalArrangement: gap(12), verticalAlignment: middle },
      Box(tap(M), { contentAlignment: Alignment.CenterStart }, heroT), Column(tap(M.weight(1)), { verticalArrangement: gap(2, Alignment.CenterVertically) }, say(name, 15, Normal, K.soft), metaT), refresh));
    if (row1) return root(Column(M.fillMaxSize().padding(E), { verticalArrangement: gap(8) },
      Row(M.fillMaxWidth(), { verticalAlignment: middle, horizontalArrangement: gap(12) }, Box(tap(M), { contentAlignment: Alignment.CenterStart }, heroT), Column(tap(M.weight(1)), { verticalArrangement: gap(2, Alignment.CenterVertically) }, say(name, 15, Normal, K.soft), metaT), refresh),
      H >= 240 ? claudeLane : null, gridOf(M.weight(1).fillMaxWidth())));
    const head = Column(M.fillMaxWidth(), { verticalArrangement: gap(4) }, top, Column(tap(M.fillMaxWidth()), { verticalArrangement: gap(4) }, heroT, metaT));
    if (small) return root(Column(M.fillMaxSize().padding(E), head, Spacer(M.height(4)), listOf(M.weight(1).fillMaxWidth(), H - 2 * E - (18 + 8 + heroH + 17 + 4))));
    const withLane = H >= 360, chart = big && d && d.series.length > 2 && H >= 400 ? Column(M.fillMaxWidth().weight(1).padding({ top: 12, bottom: 12 }), { verticalArrangement: gap(4) },
      say("This week", 13, Normal, K.soft), Chart(M.weight(1).fillMaxWidth(), { type: "area", data: d.series, color: K.accent, lineWidth: 2.5, xAxis: false, yAxis: false, domain: [0, 100], goal: STOP, fill: { from: 0.3, to: 0 }, mark: { at: -1, dot: 8 } })) : null;
    if (big) return root(Column(M.fillMaxSize().padding(E), head, withLane ? Column(M.padding({ top: 8 }), claudeLane) : null, chart || Spacer(M.weight(1)), Box(M.fillMaxWidth().height(cellH * 2 + 8 + 4), gridOf(M.fillMaxSize()))));
    const used = 36 + 8 + heroH + 8 + metaLines * 17 + 8 + (withLane ? 32 : 0) + 12;
    return root(Column(M.fillMaxSize().padding(E), head, withLane ? Column(M.padding({ top: 8 }), claudeLane) : null, Spacer(M.height(12)), listOf(M.weight(1).fillMaxWidth(), H - 2 * E - used)));
  },
};
