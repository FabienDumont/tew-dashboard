/* Records tab: win-loss records and analysis, computed in the browser from every match in the save. */
let REC = null, wSort = 'pct', wDir = -1, wSel = null;
const wEl = id => document.getElementById(id);
const pct = v => v == null ? '–' : (v * 100).toFixed(0) + '%';

async function loadRecords() {
  if (!DATA) { setTimeout(loadRecords, 300); return; }   // the roster comes with the main data
  const res = await fetch('/api/records'); if (!res.ok) return;
  REC = await res.json();
  REC.matches.sort((a, b) => a.d < b.d ? -1 : a.d > b.d ? 1 : a.id - b.id);
  for (const m of REC.matches) {
    const n = m.sides.length, big = Math.max(...m.sides.map(s => s.length));
    m.kind = n > 6 ? 'royal' : n > 2 ? 'multi' : big > 1 ? 'tag' : 'singles';
  }
  const years = [...new Set(REC.matches.map(m => m.d.slice(0, 4)))].sort().reverse();
  const keep = wEl('wPeriod').value;
  wEl('wPeriod').innerHTML = '<option value="">All time</option><option value="d365">Last 12 months</option><option value="d90">Last 90 days</option><option value="d30">Last 30 days</option>' +
    years.map(y => `<option value="y${y}">${y}</option>`).join('');
  wEl('wPeriod').value = keep;
  renderRecords();
}

function recFilter() {
  const p = wEl('wPeriod').value, kind = wEl('wKind').value, show = wEl('wShow').value;
  let from = '', year = '';
  if (p[0] === 'y') year = p.slice(1);
  else if (p[0] === 'd') { const t = new Date(REC.today + 'T00:00:00Z'); t.setUTCDate(t.getUTCDate() - +p.slice(1)); from = t.toISOString().slice(0, 10); }
  return REC.matches.filter(m => (!year || m.d.startsWith(year)) && (!from || m.d >= from) &&
    (kind === 'all' || (kind === 'std' ? m.kind !== 'royal' : m.kind === kind)) &&
    (!show || (show === 'tv') === m.tv) && (wEl('wTitle').value !== 't' || m.titles.length));
}
const nameOf = id => REC.people[id] || '?';
const teamKey = side => [...side].sort((a, b) => a - b).join('+');

/* One pass over the filtered matches: a record per wrestler, or per exact team. */
function tally(matches, teams) {
  const out = new Map();
  const get = (key, ids) => { let e = out.get(key); if (!e) out.set(key, e = { key, ids, m: 0, w: 0, l: 0, d: 0, tw: 0, tl: 0, td: 0, rs: 0, rn: 0, seq: [], last: '' }); return e; };
  for (const m of matches) m.sides.forEach((side, i) => {
    const res = m.win < 0 ? 'D' : m.win === i ? 'W' : 'L';
    const ents = teams ? (side.length > 1 ? [get(teamKey(side), side)] : []) : side.map(id => get(String(id), [id]));
    for (const e of ents) {
      e.m++; e[res.toLowerCase()]++; e.seq.push(res); e.last = m.d;
      if (m.titles.length) e['t' + res.toLowerCase()]++;
      if (m.r > 0) { e.rs += m.r; e.rn++; }
    }
  });
  for (const e of out.values()) {
    e.name = e.ids.map(nameOf).join(' & ');
    e.pct = e.m ? e.w / e.m : null; e.avg = e.rn ? e.rs / e.rn : null;
    let run = 0; const lastRes = e.seq[e.seq.length - 1];
    for (let i = e.seq.length - 1; i >= 0 && e.seq[i] === lastRes; i--) run++;
    e.streak = lastRes === 'W' ? run : lastRes === 'L' ? -run : 0;
    let best = 0, cur = 0; for (const r of e.seq) { cur = r === 'W' ? cur + 1 : 0; if (cur > best) best = cur; }
    e.best = best; e.form = e.seq.slice(-10).join('');
  }
  return out;
}
const streakTxt = s => s > 0 ? `<span class="up">W${s}</span>` : s < 0 ? `<span class="down">L${-s}</span>` : '–';
const sideNames = side => side.map(nameOf).join(' & ');

function renderRecords() {
  if (!REC) return;
  const teams = wEl('wEntity').value === 'teams', scope = wEl('wRoster').value, min = Math.max(+wEl('wMin').value || 0, 1);
  const q = wEl('wSearch').value.trim().toLowerCase();
  const matches = recFilter(), all = tally(matches, teams);
  const current = new Set((DATA ? DATA.roster : []).map(r => r.id));
  const inScope = e => scope === 'all' || e.ids.every(id => current.has(id));
  const pool = [...all.values()].filter(inScope);
  const ranked = pool.filter(e => e.m >= min);
  let rows = ranked.filter(e => !q || e.name.toLowerCase().includes(q));
  const val = e => wSort === 'title' ? (e.tw + e.tl + e.td ? e.tw / (e.tw + e.tl + e.td) : -1) : e[wSort];
  rows.sort((a, b) => { const x = val(a), y = val(b); if (x == null) return 1; if (y == null) return -1;
    return (typeof x === 'string' ? x.localeCompare(y) : x - y) * wDir || b.m - a.m; });

  wEl('wCount').textContent = `${num(matches.length)} matches · ${rows.length} ${teams ? 'teams' : 'wrestlers'} with ${min}+`;
  const top = (arr, f) => arr.slice().sort(f)[0];
  const bw = top(ranked, (a, b) => b.pct - a.pct || b.m - a.m), ws = top(pool, (a, b) => b.streak - a.streak), ls = top(pool, (a, b) => a.streak - b.streak);
  const draws = matches.filter(m => m.win < 0).length;
  wEl('wKpis').innerHTML = [
    ['Matches counted', num(matches.length), `${draws} without a winner`],
    ['Best win rate', bw ? pct(bw.pct) : '–', bw ? `${bw.name} · ${bw.w}-${bw.l}-${bw.d}` : `nobody with ${min}+ matches`],
    ['Longest active winning streak', ws && ws.streak > 0 ? ws.streak : '–', ws && ws.streak > 0 ? ws.name : ''],
    ['Longest active losing streak', ls && ls.streak < 0 ? -ls.streak : '–', ls && ls.streak < 0 ? ls.name : ''],
  ].map(k => `<div class="kpi"><div class="l">${k[0]}</div><div class="v">${k[1]}</div><div class="d">${esc(k[2])}</div></div>`).join('');

  const cols = [['name', teams ? 'Team' : 'Wrestler'], ['m', 'Matches', 1], ['w', 'W', 1], ['l', 'L', 1], ['d', 'D', 1], ['pct', 'Win rate', 1],
    ['streak', 'Streak', 1], ['best', 'Best run', 1], ['title', 'Title matches', 1], ['avg', 'Avg rating', 1], ['last', 'Last match', 1], ['form', 'Last 10']];
  wEl('wTable').innerHTML = '<thead><tr>' + cols.map(c => `<th class="sort ${c[2] ? 'num' : ''}" data-k="${c[0]}">${c[1]}${wSort === c[0] ? (wDir > 0 ? ' ▲' : ' ▼') : ''}</th>`).join('') + '</tr></thead><tbody>' +
    (rows.map(e => `<tr data-key="${e.key}" class="pick${wSel === e.key ? ' mine' : ''}"><td>${esc(e.name)}</td><td class="num">${e.m}</td><td class="num">${e.w}</td><td class="num">${e.l}</td><td class="num">${e.d}</td>
      <td class="num"><span class="mini"><i style="width:${e.pct * 100}%"></i></span>${pct(e.pct)}</td><td class="num">${streakTxt(e.streak)}</td><td class="num">${e.best || '–'}</td>
      <td class="num">${e.tw + e.tl + e.td ? `${e.tw}-${e.tl}-${e.td}` : '–'}</td><td class="num">${r1(e.avg)}</td><td class="num">${e.last}</td><td>${formHtml(e.form)}</td></tr>`).join('') ||
      `<tr><td colspan="12" class="muted">Nobody matches these filters.</td></tr>`) + '</tbody>';

  const bars = (id, list, fmt, max, cls) => { wEl(id).innerHTML = list.length ? '<div class="bars">' + barsHtml(list, cls || '', fmt, max) + '</div>' : '<p class="muted">None.</p>'; };
  const sw = pool.filter(e => e.streak >= 2).sort((a, b) => b.streak - a.streak).slice(0, 10);
  const sl = pool.filter(e => e.streak <= -2).sort((a, b) => a.streak - b.streak).slice(0, 10);
  bars('wStreakW', sw.map(e => ({ k: e.name, v: e.streak, title: `${e.w}-${e.l}-${e.d} in this selection` })), v => v);
  bars('wStreakL', sl.map(e => ({ k: e.name, v: -e.streak, title: `${e.w}-${e.l}-${e.d} in this selection` })), v => v, null, 'exp');
  bars('wRating', ranked.filter(e => e.avg != null).sort((a, b) => b.avg - a.avg).slice(0, 12).map(e => ({ k: e.name, v: e.avg, title: `${e.rn} rated matches` })), r1, 100);
  bars('wBusy', pool.slice().sort((a, b) => b.m - a.m).slice(0, 12).map(e => ({ k: e.name, v: e.m, title: `${e.w}-${e.l}-${e.d}` })), v => v);

  renderReigns(); renderScatter(teams ? tally(matches, false) : all, min); renderDetail(matches, all, teams);
}

function renderReigns() {
  const rs = REC.reigns.filter(r => r.holders.length && !r.trophy);
  const days = r => r.days;
  wEl('wReigns').innerHTML = '<table><thead><tr><th>Title</th><th>Holder</th><th>Won</th><th class="num">Days</th><th class="num">Defences</th></tr></thead><tbody>' +
    rs.slice().sort((a, b) => days(b) - days(a)).slice(0, 12).map(r => `<tr><td>${esc(r.belt)}</td><td>${esc(r.holders.join(' & '))}</td><td>${r.from}</td>
      <td class="num">${num(r.days)}${r.to ? '' : ' <span class="pill">current</span>'}</td><td class="num">${r.defences ?? '–'}</td></tr>`).join('') + '</tbody></table>';
  const by = new Map();
  // by person, not by name: some held titles under an earlier ring name
  for (const r of rs) r.ids.forEach((id, i) => { const e = by.get(id) || { k: REC.people[id] || r.holders[i], n: 0, days: 0, belts: new Set() }; e.n++; e.days += r.days; e.belts.add(r.belt); by.set(id, e); });
  const list = [...by.values()].sort((a, b) => b.n - a.n || b.days - a.days).slice(0, 12);
  const tro = REC.reigns.filter(r => r.trophy).sort((a, b) => a.from < b.from ? 1 : -1);
  wEl('wTrophies').innerHTML = tro.length ? '<table><thead><tr><th>Year</th><th>Trophy</th><th>Winner</th></tr></thead><tbody>' +
    tro.map(r => `<tr><td>${r.from.slice(0, 4)}</td><td>${esc(r.belt)}</td><td>${esc(r.holders.join(' & '))}</td></tr>`).join('') + '</tbody></table>' : '<p class="muted">None.</p>';
  wEl('wMostReigns').innerHTML = '<table><thead><tr><th>Wrestler</th><th class="num">Reigns</th><th class="num">Days as champion</th><th>Titles</th></tr></thead><tbody>' +
    list.map(e => `<tr><td>${esc(e.k)}</td><td class="num">${e.n}</td><td class="num">${num(e.days)}</td><td class="muted">${esc([...e.belts].join(', '))}</td></tr>`).join('') + '</tbody></table>';
}

/* Win rate against popularity, current roster only. Two series (face, heel), each also named in the tooltip. */
function renderScatter(single, min) {
  const el = wEl('wScatter'), W = el.clientWidth; if (!W) return;
  const pts = (DATA ? DATA.roster : []).map(r => ({ r, e: single.get(String(r.id)) })).filter(p => p.e && p.e.m >= min && p.r.pop != null);
  if (!pts.length) { el.innerHTML = '<p class="muted">Nobody on the current roster has enough matches in this selection.</p>'; return; }
  const H = 300, m = { l: 44, r: 14, t: 10, b: 34 }, x = v => m.l + (W - m.l - m.r) * v, y = v => m.t + (H - m.t - m.b) * (1 - v / 100);
  let s = `<svg viewBox="0 0 ${W} ${H}" height="${H}" role="img">`;
  for (const t of [0, 25, 50, 75, 100]) s += `<line x1="${m.l}" x2="${W - m.r}" y1="${y(t)}" y2="${y(t)}" stroke="var(--grid)"/><text x="${m.l - 8}" y="${y(t) + 4}" text-anchor="end">${t}</text>` +
    `<text x="${x(t / 100)}" y="${H - 16}" text-anchor="middle">${t}%</text>`;
  s += `<text x="${(W + m.l - m.r) / 2}" y="${H - 2}" text-anchor="middle">Win rate</text>`;
  pts.forEach((p, i) => s += `<circle data-i="${i}" cx="${x(p.e.pct)}" cy="${y(p.r.pop)}" r="5" fill="${p.r.face ? 'var(--s1)' : 'var(--s2)'}" stroke="var(--surface)" stroke-width="2"/>`);
  el.innerHTML = s + '</svg><div class="tip"></div>';
  const tip = el.querySelector('.tip'), svg = el.querySelector('svg');
  svg.onmousemove = ev => {   // nearest point, so the target is bigger than the dot
    const b = svg.getBoundingClientRect(), px = ev.clientX - b.left, py = ev.clientY - b.top;
    let best = null, bd = 900; pts.forEach(p => { const dx = x(p.e.pct) - px, dy = y(p.r.pop) - py, dd = dx * dx + dy * dy; if (dd < bd) { bd = dd; best = p; } });
    if (!best) { tip.style.display = 'none'; return; }
    tip.innerHTML = `<b>${esc(best.r.name)}</b> · ${best.r.face ? 'Face' : 'Heel'}<br>Popularity <b>${r1(best.r.pop)}</b><br>Win rate <b>${pct(best.e.pct)}</b> · ${best.e.w}-${best.e.l}-${best.e.d}`;
    tip.style.display = 'block'; const tw = tip.offsetWidth, cx = x(best.e.pct);
    tip.style.left = (cx + 12 + tw > W ? cx - tw - 12 : cx + 12) + 'px'; tip.style.top = Math.max(y(best.r.pop) - 20, 0) + 'px';
  };
  svg.onmouseleave = () => tip.style.display = 'none';
}

function renderDetail(matches, all, teams) {
  const box = wEl('wDetail'), e = wSel && all.get(wSel);
  if (!e) { box.style.display = 'none'; box.innerHTML = ''; return; }
  box.style.display = '';
  const mine = side => teams ? teamKey(side) === e.key : side.includes(e.ids[0]);
  const own = matches.map(m => ({ m, i: m.sides.findIndex(mine) })).filter(x => x.i >= 0)
    .map(x => ({ ...x, res: x.m.win < 0 ? 'D' : x.m.win === x.i ? 'W' : 'L' }));
  const group = keyer => { const g = new Map(); for (const x of own) for (const [k, label] of keyer(x)) {
    const o = g.get(k) || { label, m: 0, W: 0, L: 0, D: 0, last: '' }; o.m++; o[x.res]++; o.last = x.m.d; g.set(k, o); } return [...g.values()]; };
  const tbl = (list, head, n) => list.length ? `<table><thead><tr><th>${head}</th><th class="num">Matches</th><th class="num">W-L-D</th><th class="num">Win rate</th><th class="num">Last</th></tr></thead><tbody>` +
    list.sort((a, b) => b.m - a.m || (a.last < b.last ? 1 : -1)).slice(0, n).map(o => `<tr><td>${esc(o.label)}</td><td class="num">${o.m}</td><td class="num">${o.W}-${o.L}-${o.D}</td><td class="num">${pct(o.W / o.m)}</td><td class="num">${o.last}</td></tr>`).join('') + '</tbody></table>'
    : '<p class="muted">None in this selection.</p>';
  const opp = group(x => x.m.kind === 'royal' ? [] : x.m.sides.flatMap((s, i) => i === x.i ? [] : s.map(id => [id, nameOf(id)])));
  const partners = teams ? [] : group(x => x.m.sides[x.i].filter(id => id !== e.ids[0]).map(id => [id, nameOf(id)]));
  const kinds = group(x => [[x.m.kind, { singles: 'Singles', tag: 'Tag', multi: 'Multi-way', royal: 'Battle royals' }[x.m.kind]]]);
  const where = group(x => [[x.m.tv, x.m.tv ? 'Weekly TV' : 'Events']]);
  const years = group(x => [[x.m.d.slice(0, 4), x.m.d.slice(0, 4)]]).sort((a, b) => a.label.localeCompare(b.label));
  const fins = own.filter(x => x.res !== 'D' && REC.finishes[x.m.id] && REC.finishes[x.m.id].finish);
  const finTxt = ['W', 'L'].map(r => { const c = {}; fins.filter(x => x.res === r).forEach(x => c[REC.finishes[x.m.id].finish] = (c[REC.finishes[x.m.id].finish] || 0) + 1);
    return (r === 'W' ? 'Wins: ' : 'Losses: ') + (Object.entries(c).map(([k, v]) => `${v} ${k.toLowerCase()}`).join(', ') || 'none recorded'); }).join(' · ');
  const reigns = REC.reigns.filter(r => e.ids.every(id => r.ids.includes(id)));
  const recent = own.slice(-15).reverse();
  box.innerHTML = `<div class="filters" style="margin-bottom:4px"><h2 style="margin:0;font-size:16px">${esc(e.name)}</h2>
      <span class="muted">${e.w}-${e.l}-${e.d} · ${pct(e.pct)} wins · streak ${e.streak > 0 ? 'W' + e.streak : e.streak < 0 ? 'L' + -e.streak : 'none'} · best run ${e.best} wins · average rating ${r1(e.avg)}</span>
      <span class="spacer"></span><button id="wClose">Close</button></div>
    <p class="hint">Follows the filters above. Finishes you recorded, ${fins.length} of ${own.length} matches: ${esc(finTxt)}</p>
    <div class="grid">
      <div class="card"><h2>Win rate by year</h2><p class="hint">Share of matches won; hover for the record</p><div class="chart" id="wYears"></div></div>
      <div class="card"><h2>By kind of match and show</h2><p class="hint">&nbsp;</p>${tbl(kinds.concat(where), 'Type', 8)}</div>
      <div class="card"><h2>Opponents</h2><p class="hint">Everyone faced, most often first; battle royals left out</p><div class="scroll" style="max-height:330px">${tbl(opp, 'Against', 60)}</div></div>
      <div class="card"><h2>${teams ? 'Title reigns' : 'Partners'}</h2><p class="hint">${teams ? 'As a team' : 'Record when teaming with'}</p><div class="scroll" style="max-height:330px">${teams ? '' : tbl(partners, 'With', 60)}</div>
        ${reigns.length ? `<h2 style="margin-top:14px">Titles and trophies</h2><table><tbody>${reigns.map(r => `<tr><td>${esc(r.belt)}</td><td>${r.trophy ? r.from.slice(0, 4) : r.from + ' → ' + (r.to || 'now')}</td><td class="num">${r.trophy ? 'trophy' : r.days + ' days'}</td></tr>`).join('')}</tbody></table>` : (teams ? '<p class="muted">None.</p>' : '')}</div>
      <div class="card c12"><h2>Latest matches</h2><p class="hint">Newest first</p><table><tbody>${recent.map(x => `<tr><td class="num" style="text-align:left">${x.m.d}</td><td>${formHtml(x.res)}</td>
        <td>${esc(x.m.text)}${x.m.note ? ` <span class="muted">· ${esc(x.m.note)}</span>` : ''}${REC.finishes[x.m.id] ? ` <span class="muted">· ${esc([REC.finishes[x.m.id].way, REC.finishes[x.m.id].finish].filter(Boolean).join(', ').toLowerCase())}</span>` : ''}</td>
        <td class="muted">${esc(x.m.show)}</td><td class="num">${r1(x.m.r)}</td></tr>`).join('')}</tbody></table></div>
    </div>`;
  if (years.length) chart(wEl('wYears'), { labels: years.map(o => o.label), fmt: v => v + '%', zero: true, height: 220,
    series: [{ color: 'var(--s1)', mode: 'bars', values: years.map(o => Math.round(o.W / o.m * 100)) }],
    tip: i => `<b>${years[i].label}</b><br>${years[i].W}-${years[i].L}-${years[i].D} in ${years[i].m} matches<br>Win rate <b>${pct(years[i].W / years[i].m)}</b>` });
}

document.getElementById('tab-records').addEventListener('click', ev => {
  const th = ev.target.closest('#wTable th.sort');
  if (th) { if (wSort === th.dataset.k) wDir = -wDir; else { wSort = th.dataset.k; wDir = wSort === 'name' ? 1 : -1; } return renderRecords(); }
  if (ev.target.id === 'wClose') { wSel = null; return renderRecords(); }
  const tr = ev.target.closest('#wTable tr.pick');
  if (tr) { wSel = wSel === tr.dataset.key ? null : tr.dataset.key; renderRecords(); if (wSel) wEl('wDetail').scrollIntoView({ block: 'start', behavior: 'smooth' }); }
});
['wPeriod', 'wKind', 'wShow', 'wTitle', 'wRoster', 'wMin', 'wSearch'].forEach(id => wEl(id).addEventListener('input', renderRecords));
wEl('wEntity').addEventListener('input', () => { wSel = null; renderRecords(); });
