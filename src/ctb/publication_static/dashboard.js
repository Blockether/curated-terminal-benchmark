"use strict";
const icon = (path) =>
  `<svg class="ui-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="${path}"/></svg>`;
const icons = {
  retry: "M3 4v6h6M3.5 10a9 9 0 1 1 2 8",
  next: "M4 12h16m-6-6 6 6-6 6",
  up: "M6 15l6-6 6 6",
  asc: "M12 20V4m-6 6 6-6 6 6",
  desc: "M12 4v16m-6-6 6 6 6-6",
  sort: "M8 20V4L4 8m12-4v16l4-4",
};
const $ = (id) => document.getElementById(id),
  { rows, names, transcripts } = JSON.parse($("records").textContent),
  agents = Object.keys(names);
const sum = (g, k) => g.reduce((n, r) => n + Number(r[k]), 0),
  fmt = (v, n = 1) =>
    !Number.isFinite(v)
      ? "—"
      : v.toLocaleString("en-US", {
          minimumFractionDigits: n,
          maximumFractionDigits: n,
        }),
  usd = (v, n = 2) => "$" + fmt(v, n),
  time = (v) => fmt(v) + " min",
  pass = (g) => sum(g, "passed");
const group = (a, t = "", n = 0) =>
  rows.filter(
    (r) => r.agent === a && (!t || r.task === t) && (!n || r.run === n),
  );
const tasks = [...new Set(rows.map((r) => r.task))],
  fails = (t) => rows.filter((r) => r.task === t && !r.passed).length;
tasks.sort((a, b) => fails(b) - fails(a) || a.localeCompare(b));
const table = (heads, body, cls = "") =>
  `<table class="data ${cls}"><thead><tr>${heads.map((h) => `<th scope="col">${h}</th>`).join("")}</tr></thead><tbody>${body.join("")}</tbody></table>`;
const tr = (arr) => "<tr>" + arr.map((c) => `<td>${c}</td>`).join("") + "</tr>";
let success = false,
  sort = "cost",
  dir = 1,
  stats = [];

const price = (v) => usd(v, success ? 3 : 2),
  unit = () => (success ? "per success" : "per round");
const runs = (a) => [...new Set(group(a).map((r) => r.run))];
function metric(a, n = 0) {
  const g = group(a, "", n),
    wins = pass(g),
    count = n ? 1 : runs(a).length,
    d = success ? wins : count,
    cost = sum(g, "cost"),
    min = sum(g, "agent_ms") / 60000;
  return {
    a,
    wins,
    total: g.length,
    count,
    rate: wins / g.length,
    cost: cost / d,
    min: min / d,
    rc: cost / count,
    rt: min / count,
    cp: cost / wins,
    tp: min / wins,
    perfect: tasks.filter((t) => pass(group(a, t)) === count).length,
    version: g[0].version,
  };
}
function extent(g, k) {
  const v = g.map((p) => p[k]).filter(Number.isFinite);
  return [Math.min(...v), Math.max(...v)];
}
function dominates(a, b) {
  return (
    a.cost <= b.cost &&
    a.min <= b.min &&
    a.rate >= b.rate &&
    (a.cost < b.cost || a.min < b.min || a.rate > b.rate)
  );
}
function render() {
  stats = agents.map((a) => metric(a));
  stats.forEach((b) => (b.front = !stats.some((a) => dominates(a, b))));
  $("round").setAttribute("aria-pressed", !success);
  $("success").setAttribute("aria-pressed", success);

  for (const q of stats)
    q.samples = runs(q.a)
      .map((n) => metric(q.a, n))
      .filter((s) => !success || s.wins);
  const low = (k) => stats.reduce((a, b) => (a[k] < b[k] ? a : b)),
    cheap = low("cost"),
    fast = low("min"),
    best = stats.reduce((a, b) => (a.rate > b.rate ? a : b));
  $("insight").innerHTML =
    `Lowest cost: <b>${names[cheap.a]}</b> (${price(cheap.cost)} ${unit()}). Fastest: <b>${names[fast.a]}</b> (${time(fast.min)} ${unit()}). Highest pass rate: <b>${names[best.a]}</b> (${fmt(best.rate * 100)}%).`;
  draw();
  ranking();
}
function draw() {
  const area = $("plot"),
    w = area.clientWidth,
    h = area.clientHeight;
  if (!w || !stats.length) return;
  $("ytitle").textContent = "API cost · USD " + unit();
  $("xtitle").textContent = "Agent time · minutes " + unit();
  const show = $("ranges").checked;
  $("rangeNote").hidden = !show;
  const points = stats.filter(
    (q) => Number.isFinite(q.cost) && Number.isFinite(q.min),
  );
  const all = show ? points.flatMap((q) => [q, ...q.samples]) : points;
  if (!all.length) {
    area.textContent = "No successful attempts.";
    return;
  }
  function range(k, count) {
    const ns = all.map((p) => p[k]),
      lo = Math.min(...ns),
      hi = Math.max(...ns),
      raw = (hi - lo || 1) / count,
      pow = 10 ** Math.floor(Math.log10(raw)),
      step =
        pow * [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((v) => v * pow >= raw);
    return [
      Math.floor(lo / step - 0.17) * step,
      Math.ceil(hi / step + 0.17) * step,
      step,
    ];
  }
  const [l, r, dx] = range("min", w < 500 ? 4 : 7),
    [b, t, dy] = range("cost", 5),
    X = (v) => 43 + ((w - 62) * (v - l)) / (r - l),
    Y = (v) => h - 31 - ((h - 58) * (v - b)) / (t - b);
  let svg = `<svg aria-hidden="true" font-size="11" fill="#5f5f5f">`;
  for (let x = l; x <= r + 0.001; x += dx)
    svg += `<path d="M${X(x)} 22 V${h - 31}" stroke="#e9dfd4"/><text x="${X(x)}" y="${h - 10}" text-anchor="middle">${fmt(x, Math.abs(x - Math.round(x)) < 0.0001 ? 0 : 1)}</text>`;
  for (let y = b; y <= t + 0.0001; y += dy)
    svg += `<path d="M43 ${Y(y)} H${w - 19}" stroke="#e1d6ca"/><text x="36" y="${Y(y) + 4}" text-anchor="end">${fmt(y, success ? 3 : 2)}</text>`;

  const lines = [];
  if (show)
    for (const q of points) {
      const x = X(q.min),
        y = Y(q.cost),
        [l, r] = extent(q.samples, "min").map(X),
        [b, t] = extent(q.samples, "cost").map(Y);
      lines.push([l, y - 3, r - l, 6], [x - 3, t, 6, b - t]);
      svg += `<path class="whisker" data-range="${q.a}" d="M${l} ${y}H${r} M${l} ${y - 5}v10 M${r} ${y - 5}v10 M${x} ${t}V${b} M${x - 5} ${t}h10 M${x - 5} ${b}h10" stroke="${q.front ? "#aa7500" : "#766d64"}" fill="none" stroke-width="1.5"/>`;
    }
  area.innerHTML = svg + "</svg>";
  const blocks = [];
  for (const q of points) {
    const p = document.createElement("button"),
      x = X(q.min),
      y = Y(q.cost),
      good = q.front;
    p.className = "point";
    p.style.cssText = `left:${x}px;top:${y}px;--p:${good ? "#ffc420" : "#fdf9f4"};--halo:${good ? "#ffc42045" : "#8a817820"}`;
    p.setAttribute(
      "aria-label",
      `${names[q.a]} · ${q.wins}/${q.total} · ${price(q.cost)} · ${time(q.min)}`,
    );
    p.onclick = () => selectAgent(q.a);
    area.append(p);
    p.innerHTML = `<span>${names[q.a]} &nbsp;${q.wins}/${q.total}<small>${price(q.cost)} · ${time(q.min)}</small></span>`;
    const s = p.firstChild,
      sw = s.offsetWidth,
      sh = s.offsetHeight;
    let best;
    for (const side of x > w / 2 ? [-1, 1] : [1, -1])
      for (const shift of [0, -sh, sh, -sh * 1.6, sh * 1.6]) {
        const left = x + (side === 1 ? 17 : -17 - sw),
          top = y - sh / 2 + shift,
          over = (u, v, W, H) =>
            left < u + W && left + sw > u && top < v + H && top + sh > v;
        const penalty =
          (left < 30 || left + sw > w || top < 0 || top + sh > h - 22
            ? 10000
            : 0) +
          blocks.filter((d) => over(...d)).length * 500 +
          points.filter((o) => over(X(o.min) - 9, Y(o.cost) - 9, 18, 18))
            .length *
            300 +
          lines.filter((o) => over(...o)).length * 32 +
          Math.abs(shift) * 0.4;
        if (!best || penalty < best.penalty)
          best = { left, top, penalty, side };
      }
    s.style.cssText = `left:${best.left - x + 13}px;top:${best.top - y + 13}px;transform:none;text-align:${best.side === 1 ? "left" : "right"}`;
    blocks.push([best.left, best.top, sw, sh]);
  }
}
function ranking() {
  clearInline("ranking");
  const cols = [
    ["a", "Harness"],
    ["rate", "Pass rate"],
    ["wins", "Passes"],
    ["cost", "USD / round"],
    ["min", "Min / round"],
    ["cp", "USD / success"],
    ["tp", "Min / success"],
    ["perfect", "Always passed"],
  ];
  const g = stats.map((s) => ({ ...s, cost: s.rc, min: s.rt }));
  g.sort(
    (a, b) =>
      dir *
      (sort === "a" ? names[a.a].localeCompare(names[b.a]) : a[sort] - b[sort]),
  );
  const cell = (s, k, v) =>
    `<span class="${s[k] === (["rate", "wins", "perfect"].includes(k) ? Math.max : Math.min)(...g.map((r) => r[k])) ? "best" : ""}">${v}</span>`;
  $("ranking").innerHTML = table(
    cols.map(
      ([k, label]) =>
        `<button data-sort="${k}">${label} ${icon(sort === k ? (dir === 1 ? icons.asc : icons.desc) : icons.sort)}</button>`,
    ),
    g.map((s) =>
      tr([
        `<button class="plain" data-agent="${s.a}"><i class="dot ${s.front ? "good" : ""}"></i><b>${names[s.a]}</b></button> <small>${s.version}</small>`,
        cell(s, "rate", `${fmt(100 * s.rate)}%`),
        cell(s, "wins", s.wins + "/" + s.total),
        cell(s, "cost", usd(s.cost)),
        cell(s, "min", fmt(s.min)),
        cell(s, "cp", usd(s.cp, 3)),
        cell(s, "tp", fmt(s.tp, 2)),
        cell(s, "perfect", s.perfect + "/" + tasks.length),
      ]),
    ),
  );
  document.querySelectorAll("[data-sort]").forEach(
    (e) =>
      (e.onclick = () => {
        const k = e.dataset.sort;
        dir =
          k === sort ? -dir : ["rate", "wins", "perfect"].includes(k) ? -1 : 1;
        sort = k;
        ranking();
        document
          .querySelector(`[data-sort="${k}"]`)
          .focus({ preventScroll: true });
      }),
  );
  document
    .querySelectorAll("[data-agent]")
    .forEach((e) => (e.onclick = () => selectAgent(e.dataset.agent)));
}
function matrix() {
  clearInline("matrix");
  const ts = tasks.filter((t) => !$("hard").checked || fails(t));
  $("matrix").innerHTML = table(
    ["Task", ...Object.values(names)],
    ts.map((t) =>
      tr([
        t,
        ...agents.map((a) => {
          const n = pass(group(a, t));
          return `<button class="h${Math.round((n * 5) / runs(a).length)}" aria-label="${names[a]}, ${t}: ${n} of ${runs(a).length}" data-a="${a}" data-t="${t}"><span class="mobile-agent">${names[a]}</span>${n}/${runs(a).length}</button>`;
        }),
      ]),
    ),
    "heat",
  );
  document
    .querySelectorAll("[data-t]")
    .forEach(
      (e) =>
        (e.onclick = () => expand(e, trials(group(e.dataset.a, e.dataset.t)))),
    );
}
function trials(g) {
  return table(
    ["Task", "Harness", "Round", "Result", "USD", "Agent time", "Evidence"],
    g.map((r) =>
      tr([
        r.task,
        names[r.agent],
        r.run +
          (r.retry
            ? ` ${icon(icons.retry)}<span class="visually-hidden">Retry</span>`
            : ""),
        `<span class="${r.passed ? "ok" : "fail"}">${r.passed ? "Passed" : "Failed"}</span>`,
        usd(r.cost, 3),
        time(r.agent_ms / 60000),
        transcripts
          ? `<a href="trial/${r.result_sha256}.html?show=all#transcript">Transcript ${icon(icons.next)}</a>`
          : "—",
      ]),
    ),
  );
}
let active = null;
function clearInline(scope) {
  if (!active || (scope && active.scope !== scope)) return;
  active.el.setAttribute("aria-expanded", "false");
  active.mount.remove();
  active = null;
}
function expand(el, contents) {
  const same = active?.el === el;
  clearInline();
  if (same) return;
  const row = el.closest("tr"),
    mount = document.createElement("tr");
  mount.className = "expand";
  const td = mount.insertCell();
  td.colSpan = row.cells.length;
  td.innerHTML = `<div class="drawer"><div class="spread"><b>${names[el.dataset.a || el.dataset.agent]} · ${el.dataset.t || unit()}</b><button>Collapse ${icon(icons.up)}</button></div>${contents}</div>`;
  row.after(mount);
  active = { el, mount, scope: el.dataset.a ? "matrix" : "ranking" };
  el.setAttribute("aria-expanded", "true");
  td.querySelector("button").onclick = () => {
    clearInline();
    el.focus({ preventScroll: true });
  };
  if (mount.getBoundingClientRect().bottom > innerHeight)
    mount.scrollIntoView({ block: "nearest" });
}
function selectAgent(a) {
  const q = stats.find((s) => s.a === a);
  const range = (field, f) =>
    extent(q.samples, field)
      .map((v) => f(v))
      .join(" – ");
  expand(
    document.querySelector(`[data-agent="${a}"]`),
    q.samples.length
      ? `Cost: ${range("cost", price)} · Agent time: ${range("min", time)} · ${q.samples.length} rounds`
      : "No successful attempts.",
  );
}
$("taskNote").textContent =
  `Every agent passed ${tasks.filter((t) => !fails(t)).length} of ${tasks.length} tasks on every attempt. Select a cell to inspect the trials.`;
function log() {
  const g = rows.filter(
    (r) =>
      (!$("who").value || $("who").value === r.agent) &&
      (!$("which").value || $("which").value === String(+r.passed)) &&
      r.task.includes($("search").value.toLowerCase().trim()),
  );
  $("found").innerHTML =
    `${g.length} of ${rows.length} · ${icon(icons.retry)} infrastructure retry`;
  $("log").innerHTML = g.length
    ? trials(g)
    : '<p class="pad">No matching trials.</p>';
}
$("resources").innerHTML = table(
  [
    "Harness",
    "RAM max · MiB",
    "CPU · s",
    "Input · M",
    "Cache",
    "Output · k",
    "Model calls",
    "Tool calls",
    "Tool errors",
  ],
  agents.map((a) => {
    const g = group(a);
    return tr([
      names[a],
      fmt(Math.max(...g.map((r) => r.agent_rss_max)) / 1048576, 0),
      fmt(sum(g, "agent_cpu_s") / runs(a).length),
      fmt(sum(g, "input") / runs(a).length / 1e6, 2),
      fmt((100 * sum(g, "cache")) / sum(g, "input")) + "%",
      fmt(sum(g, "output") / runs(a).length / 1000),
      ...["provider_calls", "tool_calls", "tool_errors"].map((k) =>
        fmt(sum(g, k) / runs(a).length),
      ),
    ]);
  }),
);
$("who").innerHTML += agents
  .map((a) => `<option value="${a}">${names[a]}</option>`)
  .join("");
$("who").onchange = $("which").onchange = $("search").oninput = log;
$("round").onclick = () => {
  success = false;
  render();
};
$("success").onclick = () => {
  success = true;
  render();
};
$("ranges").onchange = draw;
$("hard").onchange = matrix;
$("csv").onclick = () => {
  const cols = Object.keys(rows[0]),
    csv = [
      cols.join(","),
      ...rows.map((r) => cols.map((k) => r[k] ?? "").join(",")),
    ].join("\r\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob([csv], { type: "text/csv;charset=utf-8" }),
  );
  a.download = "terminal-bench.csv";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
};
function openSection() {
  const d = document.getElementById(location.hash.slice(1));
  if (d?.tagName === "DETAILS") d.open = true;
}
window.addEventListener("hashchange", openSection);
document.querySelectorAll("nav a").forEach(
  (e) =>
    (e.onclick = () => {
      const d = document.querySelector(e.hash);
      if (d.tagName === "DETAILS") d.open = true;
    }),
);
openSection();
render();
matrix();
log();
new ResizeObserver(draw).observe($("plot"));
document.fonts.ready.then(draw);
