"use strict";

const datasets = window.VOIP_DATA;
const colors = ["#1a5e87", "#a34d22"];
const week = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const durationBins = ["<30 s", "30–59 s", "1–1.9 min", "2–3.9 min", "4–7.9 min", "8+ min"];
const frequencyBins = ["0", "1–4", "5–9", "10–19", "20–39", "40+"];
const outcomeOrder = ["answered", "busy", "no_answer", "rejected", "failed", "canceled"];
const filters = ["scenario", "category", "outcome", "role"];
const networkThresholds = new Map();
const byId = (id) => document.getElementById(id);
const title = (value) => value.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
const increment = (map, key, amount = 1) => map.set(key, (map.get(key) || 0) + amount);
const pairKey = (a, b) => [a, b].sort().join(" ↔ ");
const median = (values) => {
  if (!values.length) return 0;
  const ordered = [...values].sort((a, b) => a - b);
  const middle = Math.floor(ordered.length / 2);
  return (ordered[middle] + ordered[Math.ceil(ordered.length / 2) - 1]) / 2;
};

for (const [index, scenario] of datasets.entries()) {
  scenario.color = colors[index];
  scenario.index = new Map(scenario.users.map((user) => [user.user_id, user]));
  const context = new Map(scenario.context.map((row) => [row.session_id, row]));
  const formatter = new Intl.DateTimeFormat("en-GB", {
    timeZone: scenario.timezone, hour: "2-digit", hourCycle: "h23", weekday: "short",
  });
  scenario.rows = scenario.sessions.map((row) => {
    const local = Object.fromEntries(formatter.formatToParts(new Date(row.start_time))
      .map((part) => [part.type, part.value]));
    return { ...row, ...context.get(row.session_id), hour: Number(local.hour), weekday: local.weekday,
      caller: scenario.index.get(row.caller_id), callee: scenario.index.get(row.callee_id) };
  });
}

const options = {
  category: [...new Set(datasets.flatMap((dataset) => dataset.context.map((row) => row.category)))].sort(),
  outcome: outcomeOrder,
  role: [...new Set(datasets.flatMap((dataset) => dataset.users.map((row) => row.role)))].sort(),
};
for (const [name, values] of Object.entries(options)) {
  for (const value of values) byId(name).add(new Option(title(value), value));
}

const tooltip = document.createElement("div");
tooltip.className = "tooltip";
tooltip.hidden = true;
document.body.append(tooltip);

function activeData() {
  const choices = Object.fromEntries(filters.map((name) => [name, byId(name).value]));
  return datasets.filter((dataset) => choices.scenario === "both" || choices.scenario === dataset.id)
    .map((dataset) => ({ ...dataset, filtered: dataset.rows.filter((row) =>
      (choices.category === "all" || row.category === choices.category)
      && (choices.outcome === "all" || row.call_outcome === choices.outcome)
      && (choices.role === "all" || [row.caller.role, row.callee.role].includes(choices.role))) }));
}

function metrics(dataset) {
  const stats = Object.fromEntries(["hours", "days", "peak", "duration", "frequency", "categories",
    "outcomes", "roles", "departments", "departmentFlows", "users", "pairs", "direction", "repeats",
    "reporting", "queue"]
    .map((name) => [name, new Map()]));
  const outgoing = new Map();
  for (const row of dataset.filtered) {
    const seconds = row.duration_ms / 1000;
    increment(stats.hours, String(row.hour));
    increment(stats.days, row.weekday);
    increment(stats.peak, dataset.peak.includes(row.hour) ? "Peak" : "Off-peak");
    increment(stats.duration, durationBins[[30, 60, 120, 240, 480].filter((cut) => seconds >= cut).length]);
    increment(stats.categories, title(row.category));
    increment(stats.outcomes, title(row.call_outcome));
    increment(stats.pairs, pairKey(row.caller_id, row.callee_id));
    increment(stats.direction, `${title(row.caller.user_type)} → ${title(row.callee.user_type)}`);
    increment(stats.departmentFlows, `${row.caller.department || "External"} → ${row.callee.department || "External"}`);
    increment(stats.reporting, title(row.reporting_relation));
    if (row.queue_status) increment(stats.queue, title(row.queue_status));
    increment(outgoing, row.caller_id);
    for (const user of [row.caller, row.callee]) {
      increment(stats.roles, title(user.role));
      increment(stats.departments, user.department || "External");
      increment(stats.users, user.user_id);
    }
  }
  for (const user of dataset.users) {
    const count = outgoing.get(user.user_id) || 0;
    increment(stats.frequency, frequencyBins[[1, 5, 10, 20, 40].filter((cut) => count >= cut).length]);
  }
  for (const count of stats.pairs.values()) {
    increment(stats.repeats, "First within filter");
    increment(stats.repeats, "Repeat within filter", count - 1);
  }
  return stats;
}

function panel(container, name, width, height, filename) {
  const wrapper = document.createElement("article");
  wrapper.className = "panel";
  const header = document.createElement("div");
  header.className = "panel-head";
  const heading = document.createElement("h2");
  heading.textContent = name;
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = "Save PNG";
  button.setAttribute("aria-label", `Save ${name} as PNG`);
  const canvas = document.createElement("canvas");
  canvas.width = width * 2;
  canvas.height = height * 2;
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", name);
  button.addEventListener("click", () => canvas.toBlob((blob) => {
    if (!blob) return;
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${filename}.png`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }, "image/png"));
  header.append(heading, button);
  wrapper.append(header, canvas);
  container.append(wrapper);
  const ctx = canvas.getContext("2d");
  ctx.scale(2, 2);
  return { canvas, ctx, header, button };
}

function hover(canvas, width, height, lookup) {
  canvas.addEventListener("pointermove", (event) => {
    const bounds = canvas.getBoundingClientRect();
    const x = (event.clientX - bounds.left) * width / bounds.width;
    const y = (event.clientY - bounds.top) * height / bounds.height;
    const label = lookup(x, y);
    tooltip.hidden = !label;
    if (label) {
      tooltip.textContent = label;
      tooltip.style.left = `${Math.min(event.clientX + 12, window.innerWidth - 250)}px`;
      tooltip.style.top = `${event.clientY + 13}px`;
    }
  });
  canvas.addEventListener("pointerleave", () => { tooltip.hidden = true; });
}

function frame(ctx, width, height, heading, series) {
  ctx.fillStyle = "#fff";
  ctx.fillRect(0, 0, width, height);
  ctx.fillStyle = "#17263a";
  ctx.font = "bold 14px system-ui";
  ctx.fillText(heading, 14, 24);
  let x = 14;
  ctx.font = "11px system-ui";
  for (const item of series) {
    ctx.fillStyle = item.color;
    ctx.fillRect(x, 36, 9, 9);
    ctx.fillStyle = "#456076";
    ctx.fillText(item.name, x + 14, 44);
    x += ctx.measureText(item.name).width + 30;
  }
}

function drawBars(dataset, config) {
  const [key, heading, fixed, limit] = config;
  const series = dataset.map((item) => {
    const source = item.stats[key];
    if (dataset.length === 1 || !["users", "pairs"].includes(key)) return { ...item, values: source };
    const prefix = item.id === "enterprise" ? "E" : "S";
    return { ...item, values: new Map([...source].map(([label, count]) => [`${prefix} · ${label}`, count])) };
  });
  const combined = new Map();
  for (const item of series) for (const [name, value] of item.values) increment(combined, name, value);
  const labels = fixed || [...combined.keys()].sort((a, b) => combined.get(b) - combined.get(a)
    || a.localeCompare(b)).slice(0, limit || 12);
  const width = 600;
  const horizontal = key !== "hours";
  const height = horizontal ? Math.max(165, 80 + labels.length * 25) : 255;
  const { ctx, canvas } = panel(byId("charts"), heading, width, height, key);
  frame(ctx, width, height, heading, dataset);
  const max = Math.max(1, ...series.flatMap((item) => labels.map((label) => item.values.get(label) || 0)));
  const hits = [];
  if (!labels.length || !combined.size) {
    ctx.fillText("No matching calls", 15, 82);
    return;
  }
  canvas.setAttribute("aria-label", `${heading}. ${labels.map((label) =>
    `${label}: ${series.map((d) => `${d.name} ${d.values.get(label) || 0}`).join(", ")}`).join("; ")}`);
  ctx.font = "11px system-ui";
  if (horizontal) {
    labels.forEach((label, i) => {
      const y = 57 + i * 25;
      ctx.fillStyle = "#23394c";
      ctx.fillText(label, 14, y + 14, 161);
      series.forEach((item, j) => {
        const value = item.values.get(label) || 0;
        const bar = value / max * 376;
        const rowY = y + j * 10;
        ctx.fillStyle = item.color;
        ctx.fillRect(180, rowY, bar, 8);
        ctx.fillText(String(value), 184 + bar, rowY + 8);
        hits.push({ x: 180, y: rowY, w: Math.max(bar, 10), h: 9, label: `${item.name} · ${label} · ${value}` });
      });
    });
  } else {
    const baseline = 218;
    const step = 22;
    const ceiling = Math.ceil(max / 4) * 4;
    for (let tick = 0; tick <= 4; tick++) {
      const y = baseline - (tick / 4) * 151;
      ctx.fillStyle = "#d9e3eb";
      ctx.fillRect(40, y, 536, 1);
      ctx.fillStyle = "#456076";
      ctx.fillText(String(ceiling * tick / 4), 14, y + 4);
    }
    labels.forEach((label, i) => {
      const x = 43 + i * step;
      if (i % 2 === 0) {
        ctx.fillStyle = "#23394c";
        ctx.fillText(label.padStart(2, "0"), x, baseline + 15);
      }
      series.forEach((item, j) => {
        const value = item.values.get(label) || 0;
        const bar = value / ceiling * 151;
        ctx.fillStyle = item.color;
        ctx.fillRect(x + j * 8, baseline - bar, 7, bar);
        hits.push({ x: x + j * 8, y: baseline - Math.max(bar, 4), w: 7, h: Math.max(bar, 4),
          label: `${item.name} · ${label}:00 · ${value} calls` });
      });
    });
  }
  hover(canvas, width, height, (x, y) => hits.find((hit) =>
    x >= hit.x && x <= hit.x + hit.w && y >= hit.y && y <= hit.y + hit.h)?.label);
}

function drawNetwork(dataset) {
  const width = 600;
  const height = 390;
  const name = `${dataset.name} network`;
  const { ctx, canvas, header, button } = panel(byId("networks"), name, width, height, `${dataset.id}-network`);
  const select = document.createElement("select");
  select.setAttribute("aria-label", `Minimum pair count for ${name}`);
  for (const n of [1, 2, 3, 5, 10]) select.add(new Option(`${n}+ calls`, n));
  select.value = networkThresholds.get(dataset.id) ?? "3";
  header.insertBefore(select, button);
  let nodes = [];
  function redraw() {
    const edges = [...dataset.stats.pairs].filter(([, count]) => count >= Number(select.value));
    const nodesById = new Map();
    for (const [key] of edges) for (const uid of key.split(" ↔ ")) nodesById.set(uid, dataset.index.get(uid));
    const sorted = [...nodesById.values()].sort((a, b) =>
      a.community.localeCompare(b.community) || a.user_id.localeCompare(b.user_id));
    const coordinates = new Map(sorted.map((user, i) => {
      const angle = i * 2 * Math.PI / sorted.length - Math.PI / 2;
      const count = dataset.stats.users.get(user.user_id);
      return [user.user_id, { user, count, x: 300 + 236 * Math.cos(angle), y: 216 + 134 * Math.sin(angle),
        r: Math.min(11, 3.5 + Math.sqrt(count) * .8) }];
    }));
    nodes = [...coordinates.values()];
    frame(ctx, width, height, name, [{ ...dataset, name: `${edges.length} pairs · ${nodes.length} users` }]);
    if (!edges.length) {
      ctx.fillText("No pairs meet the current filters and minimum.", 14, 82);
      return;
    }
    for (const [key, count] of edges) {
      const [a, b] = key.split(" ↔ ").map((id) => coordinates.get(id));
      ctx.beginPath();
      ctx.strokeStyle = count >= 5 ? "#758da1" : "#ccd8e3";
      ctx.lineWidth = Math.min(4, .5 + count * .30);
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
    }
    for (const node of nodes) {
      ctx.beginPath();
      ctx.fillStyle = node.user.user_type === "internal" ? dataset.color : "#fff";
      ctx.strokeStyle = dataset.color;
      ctx.lineWidth = 1.7;
      ctx.arc(node.x, node.y, node.r, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    }
    ctx.fillStyle = "#456076";
    ctx.font = "11px system-ui";
    ctx.fillText("Filled: internal  ·  Outline: external  ·  Larger nodes and thicker links indicate more calls", 14, 375);
    canvas.setAttribute("aria-label", `${name}, ${edges.length} interacting pairs and ${nodes.length} users at the selected threshold`);
  }
  select.addEventListener("change", () => {
    networkThresholds.set(dataset.id, select.value);
    redraw();
  });
  redraw();
  hover(canvas, width, height, (x, y) => {
    const node = nodes.find((n) => Math.hypot(n.x - x, n.y - y) <= n.r + 2);
    return node && `${node.user.user_id} · ${title(node.user.role)} · ${node.user.community} · ${node.count} calls`;
  });
}

const charts = [
  ["hours", "Calls by local hour", Array.from({ length: 24 }, (_, i) => String(i))],
  ["days", "Calls by day of week", week],
  ["peak", "Peak and off-peak activity", ["Peak", "Off-peak"]],
  ["duration", "Total call-duration distribution", durationBins],
  ["frequency", "Outgoing call-frequency distribution", frequencyBins],
  ["categories", "Communication categories"],
  ["outcomes", "Call outcomes", outcomeOrder.map(title)],
  ["roles", "Activity by role"],
  ["departments", "Activity by department"],
  ["departmentFlows", "Calls between departments"],
  ["users", "Most active users", null, 12],
  ["pairs", "Most frequent pairs", null, 10],
  ["repeats", "Repeated interactions", ["First within filter", "Repeat within filter"]],
  ["direction", "Internal and external connections"],
  ["reporting", "Reporting relationships"],
  ["queue", "Support queue outcomes", ["Served", "Abandoned"]],
];

function render() {
  tooltip.hidden = true;
  const current = activeData().map((item) => ({ ...item, stats: metrics(item) }));
  for (const id of ["summary", "charts", "networks"]) byId(id).replaceChildren();
  for (const item of current) {
    const article = document.createElement("article");
    const name = document.createElement("span");
    const count = document.createElement("strong");
    const detail = document.createElement("span");
    const answered = item.stats.outcomes.get("Answered") || 0;
    name.textContent = item.name;
    count.textContent = `${item.filtered.length.toLocaleString()} attempts`;
    detail.textContent = item.filtered.length
      ? `${(100 * answered / item.filtered.length).toFixed(1)}% answered · median ${(median(item.filtered.map((r) => r.duration_ms)) / 1000).toFixed(1)} s`
      : "No matching attempts";
    article.append(name, count, detail);
    byId("summary").append(article);
  }
  for (const config of charts) {
    if (config[0] !== "queue" || current.some((item) => item.id === "customer-support")) drawBars(current, config);
  }
  current.forEach(drawNetwork);
}

filters.forEach((filter) => byId(filter).addEventListener("change", render));
render();
