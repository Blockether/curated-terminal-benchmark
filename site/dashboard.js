"use strict";
const icon = (path) =>
  `<svg class="ui-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="${path}"/></svg>`;
const icons = {
  retry: "M3 4v6h6M3.5 10a9 9 0 1 1 2 8",
  next: "M4 12h16m-6-6 6 6-6 6",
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
const tr = (arr, labels = []) =>
  "<tr>" +
  arr
    .map(
      (c, i) =>
        `<td>${i && labels[i] ? `<span class="cell-label">${labels[i]}</span>` : ""}${c}</td>`,
    )
    .join("") +
  "</tr>";
let success = false,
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
let overview, selected;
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
  overview = $("insight").innerHTML;
  selected = null;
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
function setExpanded(button, expanded) {
  button.setAttribute("aria-expanded", String(expanded));
  $(button.getAttribute("aria-controls")).hidden = !expanded;
}
document.querySelectorAll(".panel-toggle").forEach((button) => {
  button.onclick = () =>
    setExpanded(button, button.getAttribute("aria-expanded") !== "true");
});
document.querySelectorAll('nav a[href^="#"]').forEach((link) => {
  link.addEventListener("click", () => {
    const button = $(link.hash.slice(1))?.querySelector(".panel-toggle");
    if (button) setExpanded(button, true);
  });
});
function matrix() {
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
  document.querySelectorAll("[data-t]").forEach((e) => {
    e.onclick = () => {
      const toggle = $("trials").querySelector(".panel-toggle");
      setExpanded(toggle, true);
      filterTrials(e.dataset.a, e.dataset.t);
      toggle.focus({ preventScroll: true });
      $("trials").scrollIntoView();
    };
  });
}
function trials(g) {
  return table(
    ["Task", "Harness", "Round", "Result", "USD", "Agent time", "Evidence"],
    g.map((r) =>
      tr(
        [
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
        ],
        ["", "", "Round", "", "", "Agent time"],
      ),
    ),
  );
}
function selectAgent(a) {
  const q = stats.find((s) => s.a === a);
  const range = (field, f) =>
    extent(q.samples, field)
      .map((v) => f(v))
      .join(" – ");
  selected = selected === a ? null : a;
  $("insight").innerHTML = selected
    ? `<b>${names[a]}</b> · ${price(q.cost)} · ${time(q.min)} ${unit()}. Range: ${range("cost", price)} and ${range("min", time)}.`
    : overview;
}
$("taskNote").textContent =
  `Every agent passed ${tasks.filter((t) => !fails(t)).length} of ${tasks.length} tasks on every attempt. Select a cell to inspect the trials.`;
const pageSize = 10;
let offset = 0;
function filterTrials(agent = "", task = "") {
  $("who").value = agent;
  $("search").value = task;
  $("which").value = "";
  log();
}
function log(start = 0) {
  offset = start;
  const g = rows.filter(
    (r) =>
      (!$("who").value || $("who").value === r.agent) &&
      (!$("which").value || $("which").value === String(+r.passed)) &&
      r.task.includes($("search").value.toLowerCase().trim()),
  );
  const end = Math.min(offset + pageSize, g.length);
  $("prev").disabled = offset === 0;
  $("next").disabled = end === g.length;
  $("found").textContent = g.length
    ? `${offset + 1}–${end} of ${g.length}`
    : "0 trials";
  $("log").innerHTML = g.length
    ? trials(g.slice(offset, end))
    : '<p class="pad">No matching trials.</p>';
}
$("prev").onclick = () => log(offset - pageSize);
$("next").onclick = () => log(offset + pageSize);
$("reset").onclick = () => filterTrials();
const resourceLabels = [
  "Harness",
  "Peak RAM · MiB",
  "CPU / round · s",
  "Input tokens · M",
  "Cache",
  "Output tokens · k",
  "Model calls",
  "Tool calls",
  "Tool errors",
];
$("resources").innerHTML = table(
  resourceLabels,
  agents.map((a) => {
    const g = group(a);
    return tr(
      [
        names[a],
        fmt(Math.max(...g.map((r) => r.agent_rss_max)) / 1048576, 0),
        fmt(sum(g, "agent_cpu_s") / runs(a).length),
        fmt(sum(g, "input") / runs(a).length / 1e6, 2),
        fmt((100 * sum(g, "cache")) / sum(g, "input")) + "%",
        fmt(sum(g, "output") / runs(a).length / 1000),
        ...["provider_calls", "tool_calls", "tool_errors"].map((k) =>
          fmt(sum(g, k) / runs(a).length),
        ),
      ],
      resourceLabels,
    );
  }),
);
$("who").innerHTML += agents
  .map((a) => `<option value="${a}">${names[a]}</option>`)
  .join("");
$("who").onchange = $("which").onchange = $("search").oninput = () => log();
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

render();
matrix();
log();
new ResizeObserver(draw).observe($("plot"));
document.fonts.ready.then(draw);
