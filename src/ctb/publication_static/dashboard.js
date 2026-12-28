"use strict";
const icon = (path) =>
  `<svg class="ui-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="${path}"/></svg>`;
const icons = {
  retry: "M3 4v6h6M3.5 10a9 9 0 1 1 2 8",
  regraded: "M4 12.5l5 5L20 6.5",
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
const views = {
  economics: {
    xTitle: "Agent time · minutes",
    yTitle: "API cost · USD",
    xFormat: time,
    yFormat: price,
    xBest: "Fastest",
    yBest: "Lowest cost",
    note: "Agent time excludes setup and verification.",
  },
  resources: {
    xTitle: "CPU time · seconds",
    yTitle: "Peak RSS · MiB",
    xFormat: (v) => `${fmt(v)} CPU s`,
    yFormat: (v) => `${fmt(v, 0)} MiB`,
    xBest: "Least CPU time",
    yBest: "Lowest peak RSS",
    note: "Both axes use logarithmic scales. Peak RSS is the maximum across trials, never divided by successes.",
  },
};
let view = views.economics;
const viewButtons = document.querySelectorAll("[data-view]");
viewButtons.forEach(
  (button) =>
    (button.onclick = () => {
      view = views[button.dataset.view];
      render();
    }),
);
function metric(a, n = 0) {
  const g = group(a, "", n),
    wins = pass(g),
    d = success ? wins : n ? 1 : runs(a).length;
  const avg = (key) => sum(g, key) / d;
  const [x, y] =
    view === views.resources
      ? [
          avg("agent_cpu_s"),
          Math.max(...g.map((r) => r.agent_rss_max)) / 1048576,
        ]
      : [avg("agent_ms") / 60000, avg("cost")];
  return { a, wins, total: g.length, rate: wins / g.length, x, y };
}
function extent(g, k) {
  const v = g.map((p) => p[k]).filter(Number.isFinite);
  return [Math.min(...v), Math.max(...v)];
}
function dominates(a, b) {
  return (
    a.y <= b.y &&
    a.x <= b.x &&
    a.rate >= b.rate &&
    (a.y < b.y || a.x < b.x || a.rate > b.rate)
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
  viewButtons.forEach((button) =>
    button.setAttribute("aria-pressed", views[button.dataset.view] === view),
  );
  $("xtitle").textContent = `${view.xTitle} ${unit()}`;
  $("ytitle").textContent =
    view.yTitle + (view === views.resources ? "" : ` ${unit()}`);
  $("viewNote").textContent = view.note;
  $("plot").setAttribute(
    "aria-label",
    `${view.xTitle} and ${view.yTitle}. Select an agent to see its range.`,
  );
  const low = (k) => stats.reduce((a, b) => (a[k] < b[k] ? a : b)),
    x = low("x"),
    y = low("y"),
    best = stats.reduce((a, b) => (a.rate > b.rate ? a : b));
  $("insight").innerHTML =
    `${view.xBest}: <b>${names[x.a]}</b> (${view.xFormat(x.x)}). ${view.yBest}: <b>${names[y.a]}</b> (${view.yFormat(y.y)}). Highest pass rate: <b>${names[best.a]}</b> (${fmt(best.rate * 100)}%).`;
  draw();
  overview = $("insight").innerHTML;
  selected = null;
}
function draw() {
  const area = $("plot"),
    w = area.clientWidth,
    h = area.clientHeight;
  // ResizeObserver retries once the plot has room for both axes.
  if (w <= 64 || h <= 58 || !stats.length) return;
  const show = $("ranges").checked;
  $("rangeNote").hidden = !show;
  const points = stats.filter(
    (q) => Number.isFinite(q.y) && Number.isFinite(q.x),
  );
  const all = show ? points.flatMap((q) => [q, ...q.samples]) : points;
  if (!all.length) {
    area.textContent = "No successful attempts.";
    return;
  }
  const logScale =
    view === views.resources && all.every((q) => q.x > 0 && q.y > 0);
  function scale(k, count) {
    if (logScale) {
      const [low, high] = extent(all, k);
      const ticks = [];
      for (
        let exponent = Math.floor(Math.log10(low)) - 1;
        exponent <= Math.ceil(Math.log10(high)) + 1;
        exponent++
      )
        for (const multiple of [1, 2, 5]) ticks.push(multiple * 10 ** exponent);
      const start = ticks.findLastIndex((v) => v < low / 1.05),
        end = ticks.findIndex((v) => v > high * 1.05);
      return {
        ticks: ticks.slice(start, end + 1),
        fraction: (v) =>
          Math.log(v / ticks[start]) / Math.log(ticks[end] / ticks[start]),
      };
    }
    const ns = all.map((p) => p[k]),
      lo = Math.min(...ns),
      hi = Math.max(...ns),
      raw = (hi - lo || 1) / count,
      pow = 10 ** Math.floor(Math.log10(raw)),
      step =
        pow * [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((v) => v * pow >= raw);
    const start = Math.floor(lo / step - 0.17) * step,
      end = Math.ceil(hi / step + 0.17) * step;
    return {
      ticks: Array.from(
        { length: Math.round((end - start) / step) + 1 },
        (_, i) => start + i * step,
      ),
      fraction: (v) => (v - start) / (end - start),
    };
  }
  const horizontal = scale("x", w < 500 ? 4 : 7),
    vertical = scale("y", 5),
    X = (v) => 43 + (w - 64) * horizontal.fraction(v),
    Y = (v) => h - 31 - (h - 58) * vertical.fraction(v);
  const tick = (v) => fmt(v, Math.abs(v - Math.round(v)) < 0.0001 ? 0 : 1);
  let svg = `<svg aria-hidden="true" font-size="11" fill="#5f5f5f">`;
  for (const x of horizontal.ticks)
    svg += `<path d="M${X(x)} 22 V${h - 31}" stroke="#e9dfd4"/><text x="${X(x)}" y="${h - 10}" text-anchor="middle">${tick(x)}</text>`;
  for (const y of vertical.ticks)
    svg += `<path d="M43 ${Y(y)} H${w - 21}" stroke="#e1d6ca"/><text x="36" y="${Y(y) + 4}" text-anchor="end">${view === views.economics ? fmt(y, success ? 3 : 2) : tick(y)}</text>`;

  const lines = [];
  if (show)
    for (const q of points) {
      const x = X(q.x),
        y = Y(q.y),
        [l, r] = extent(q.samples, "x").map(X),
        [b, t] = extent(q.samples, "y").map(Y);
      lines.push([l - 2, y - 7, r - l + 4, 14], [x - 7, t - 2, 14, b - t + 4]);
      svg += `<path class="whisker" data-range="${q.a}" d="M${l} ${y}H${r} M${l} ${y - 5}v10 M${r} ${y - 5}v10 M${x} ${t}V${b} M${x - 5} ${t}h10 M${x - 5} ${b}h10" stroke="${q.front ? "#aa7500" : "#766d64"}" fill="none" stroke-width="1.5"/>`;
    }
  area.innerHTML = svg + "</svg>";
  const blocks = [];
  // Give tight clusters first choice of space on opposite sides.
  const clearance = (q) =>
    Math.min(
      ...points
        .filter((o) => o !== q)
        .map((o) => Math.hypot(X(o.x) - X(q.x), Y(o.y) - Y(q.y))),
    );
  for (const q of points.sort((a, b) => clearance(a) - clearance(b))) {
    const p = document.createElement("button"),
      x = X(q.x),
      y = Y(q.y),
      good = q.front;
    p.className = "point";
    p.style.cssText = `left:${x}px;top:${y}px;--p:${good ? "#ffc420" : "#fdf9f4"};--halo:${good ? "#ffc42045" : "#8a817820"}`;
    p.setAttribute(
      "aria-label",
      `${names[q.a]} · ${q.wins}/${q.total} · ${view.yFormat(q.y)} · ${view.xFormat(q.x)}`,
    );
    p.onclick = () => selectAgent(q.a);
    area.append(p);
    p.innerHTML = `<span>${names[q.a]} ${q.wins}/${q.total}<small>${view.yFormat(q.y)} · ${view.xFormat(q.x)}</small></span>`;
    const s = p.firstChild,
      sw = s.offsetWidth,
      sh = s.offsetHeight;
    // Search near the dot first, including the gaps just between ranges.
    let best;
    const positions = [x + 17, x - 17 - sw, x - sw / 2, 40, w - sw];
    for (const start of positions) {
      const left = Math.max(40, Math.min(w - sw, start)),
        side = left + sw / 2 > x ? 1 : -1;
      for (let top = 2; top + sh <= h - 35; top += 3) {
        const over = (u, v, W, H) =>
          left < u + W && left + sw > u && top < v + H && top + sh > v;
        const distance = (px, py) =>
          Math.hypot(
            Math.max(left - px, px - left - sw, 0),
            Math.max(top - py, py - top - sh, 0),
          );
        const gap = distance(x, y);
        // Don't let a neighbour's label look like it belongs to this dot.
        const ambiguous = points.some(
          (o) => o !== q && distance(X(o.x), Y(o.y)) < gap + 3,
        );
        const penalty =
          blocks.filter((d) => over(...d)).length * 10000 +
          points.filter((o) => distance(X(o.x), Y(o.y)) < 14).length * 2000 +
          lines.filter((o) => over(...o)).length * 400 +
          (ambiguous ? 60 : 0) +
          gap +
          Math.abs(top + sh / 2 - y) * 0.3;
        if (!best || penalty < best.penalty)
          best = { left, top, penalty, side, gap };
      }
    }
    if (!best) return; // A label cannot fit yet.
    if (best.gap > 17) {
      const endX = Math.max(best.left, Math.min(x, best.left + sw)),
        endY = Math.max(best.top + 4, Math.min(y, best.top + sh - 4));
      area
        .querySelector("svg")
        .insertAdjacentHTML(
          "beforeend",
          `<path d="M${x} ${y}L${endX} ${endY}" stroke="#766d64" stroke-dasharray="3 2"/>`,
        );
    }
    s.style.cssText = `left:${best.left - x + 13}px;top:${best.top - y + 13}px;transform:none;text-align:${best.side === 1 ? "left" : "right"}`;
    blocks.push([best.left - 2, best.top - 2, sw + 4, sh + 4]);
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
  $("matrix").style.setProperty("--agents", agents.length);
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
          `<span class="${r.passed ? "ok" : "fail"}">${r.passed ? "Passed" : "Failed"}</span>` +
            (r.regraded
              ? ` ${icon(icons.regraded)}<span class="visually-hidden">Corrected grade</span>`
              : ""),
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
    ? `<b>${names[a]}</b> · ${view.xFormat(q.x)} ${unit()} · ${view.yFormat(q.y)}. Range: ${range("x", view.xFormat)} and ${range("y", view.yFormat)}.`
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
  "Peak RSS · MiB",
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
