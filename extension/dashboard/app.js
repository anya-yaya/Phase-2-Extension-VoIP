"use strict";

const datasets = window.VOIP_DATA;
const colors = ["#1a5e87", "#a34d22"];
const week = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const durationBins = ["<30 s", "30–59 s", "1–1.9 min", "2–3.9 min", "4–7.9 min", "8+ min"];
const frequencyBins = ["0", "1–4", "5–9", "10–19", "20–39", "40+"];
const outcomeOrder = ["answered", "busy", "no_answer", "rejected", "failed", "canceled"];
const filters = ["scenario", "category", "outcome", "role", "participant"];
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

function legacyMeeting(row, detail) {
  const end = row.duration_ms;
  const answer = row.call_outcome === "answered"
    ? end - row.media_duration_ms + Number(detail.early_media_duration_ms || 0) : null;
  const lanes = answer === null ? [] : ["caller", "callee"].map(role =>
    ({ user: row[role + "_id"], role, spans: [{ start: answer, end }] }));
  return { kind: "two_party", end, answer, mcu: null, unique: lanes.length, peak: lanes.length,
    lanes, paths: [], decision: null };
}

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
    const detail = context.get(row.session_id);
    const meeting = scenario.meetings?.[row.session_id] ?? legacyMeeting(row, detail);
    return { ...row, ...detail, meeting, hour: Number(local.hour), weekday: local.weekday,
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
const attending = datasets.flatMap(d => d.rows.flatMap(r => r.meeting.lanes.filter(l => l.user !== null)
  .map(l => ({ session: l.role, roster: d.index.get(l.user).role }))));
for (const kind of ["session", "roster"]) {
  const group = document.createElement("optgroup");
  group.label = title(kind) + " role";
  for (const role of [...new Set(attending.map(p => p[kind]))].sort())
    group.append(new Option(title(role), kind + "/" + role));
  byId("participant").append(group);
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
      && (choices.role === "all" || [row.caller.role, row.callee.role].includes(choices.role))
      && (choices.participant === "all" || row.meeting.lanes.some(l => l.user !== null && (
        "session/" + l.role === choices.participant || "roster/" + dataset.index.get(l.user).role === choices.participant)))) }));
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
  const ranked = [...combined.keys()].sort((a, b) => combined.get(b) - combined.get(a) || a.localeCompare(b));
  const labels = fixed || ranked.slice(0, limit || 12);
  if (key === "departmentFlows" && ranked.length > labels.length) {
    const remainder = ranked.slice(labels.length);
    for (const item of series) {
      item.values = new Map(item.values);
      item.values.set("Other", remainder.reduce((sum, name) => sum + (item.values.get(name) || 0), 0));
    }
    labels.push("Other");
  }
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
  ["departmentFlows", "Top 12 department flows", null, 12],
  ["users", "Most active users", null, 12],
  ["pairs", "Most frequent pairs", null, 10],
  ["repeats", "Repeated interactions", ["First within filter", "Repeat within filter"]],
  ["direction", "Internal and external connections"],
  ["reporting", "Reporting relationships"],
  ["queue", "Support queue outcomes", ["Served", "Abandoned"]],
];


const mediaChoices = new Map();
const format = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const display = value => value == null ? "Unavailable" : format.format(value);
const lossPercent = (lost, sent) => {
  if (lost == null || !sent) return "Unavailable";
  const percent = 100 * lost / sent;
  return percent > 0 && percent < 0.01 ? "<0.01%" : display(percent) + "%";
};
const sec = ms => display(ms / 1000) + " s";

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function section(name, note, wide = false) {
  const box = element("article", undefined, "panel analysis" + (wide ? " wide" : ""));
  box.append(element("h2", name), element("p", note, "hint"));
  byId("media-view").append(box);
  return box;
}

function selector(parent, key, label, entries) {
  const field = element("label", label);
  const select = element("select");
  select.id = "media-" + key;
  for (const [value, name] of entries) select.add(new Option(name, value));
  if (entries.some(([value]) => value === mediaChoices.get(key))) select.value = mediaChoices.get(key);
  select.addEventListener("change", () => {
    mediaChoices.set(key, select.value);
    renderMedia(activeData());
    byId(select.id)?.focus();
  });
  field.append(select);
  parent.append(field);
  return select.value;
}

function tableOf(parent, columns, rows) {
  const wrap = element("div", undefined, "table-scroll");
  const table = element("table");
  const header = table.createTHead().insertRow();
  for (const name of columns) {
    const th = element("th", name);
    th.scope = "col";
    header.append(th);
  }
  const body = table.createTBody();
  for (const values of rows) {
    const tr = body.insertRow();
    for (const value of values) tr.insertCell().textContent = value;
  }
  wrap.append(table);
  parent.append(wrap);
}

function percentile(values, p) {
  if (!values.length) return null;
  const sorted = [...values].sort((a,b) => a-b);
  const pos = (sorted.length-1)*p;
  return sorted[Math.floor(pos)] + (pos % 1)*(sorted[Math.ceil(pos)]-sorted[Math.floor(pos)]);
}

function conferenceAttendance(current) {
  const box = section("Conference size", "Distinct admitted humans per realized conference. Each bar counts conferences of that size.");
  const peaks = section("Peak concurrent attendees", "Humans per realized conference. The peak counts simultaneous attendance across half-open intervals.");
  const rows = [];
  const series = current.map(d => {
    const counts = new Map();
    for (const r of d.filtered.filter(r => r.meeting.mcu !== null)) {
      increment(counts, r.meeting.unique);
      rows.push([d.name, r.session_id, r.meeting.unique, r.meeting.peak]);
    }
    return {d, counts};
  });
  const max = Math.max(1, ...series.flatMap(s => [...s.counts.values()]));
  for (const {d,counts} of series) {
    box.append(element("h3", d.name));
    if (!counts.size) box.append(element("p", "No realized conferences in this selection.", "hint"));
    for (const [n, count] of [...counts].sort((a,b) => a[0]-b[0])) {
      const line = element("div", undefined, "hist-row");
      const bar = element("span", undefined, "hist-bar");
      bar.style.width = (count / max * 100) + "%";
      bar.style.background = d.color;
      const track = element("span");
      track.append(bar);
      line.append(element("span", n + " humans"), track, element("strong", String(count)));
      box.append(line);
    }
  }
  if (rows.length) tableOf(peaks, ["Scenario", "Conference attempt", "Unique humans", "Peak humans"], rows);
  else peaks.append(element("p", "No realized conferences in this selection."));
}

function meetingTimeline(current) {
  const box = section("Join, leave, and speech timeline", "Seconds from attempt start. Pale bands show attendance and dark overlays show speech. Gaps show absence.", true);
  const choices = current.flatMap(d => d.filtered.filter(r => r.meeting.answer !== null).map(r =>
    ({ id: d.id + "/" + r.session_id, d, r }))).sort((a,b) =>
      Number(b.r.meeting.mcu !== null) - Number(a.r.meeting.mcu !== null));
  if (!choices.length) { box.append(element("p", "No answered sessions in this selection.")); return; }
  const controls = element("div", undefined, "controls");
  box.append(controls);
  const id = selector(controls, "meeting", "Meeting or answered call", choices.map(c =>
    [c.id, c.d.name + " · " + c.r.session_id + " · " + title(c.r.meeting.kind)]));
  const {r, d} = choices.find(c => c.id === id);
  const m = r.meeting;
  const markers = [["Answer", m.answer], ["MCU", m.mcu], ["End", m.end]].filter(([,t]) => t !== null);
  box.append(element("p", markers.map(([name,t]) => name + " " + sec(t)).join("   ·   "), "marker-key"));
  const position = (node, start, end, duration) => {
    node.style.left = (100*start/duration) + "%";
    node.style.width = (100*(end-start)/duration) + "%";
  };
  for (const lane of m.lanes) {
    const line = element("div", undefined, "timeline-row");
    const track = element("div", undefined, "timeline-track");
    for (const s of lane.spans) {
      const band = element("span", undefined, lane.user === null ? "attendance bridge" : "attendance");
      position(band, s.start, s.end, m.end);
      band.title = "Present " + sec(s.start) + " – " + sec(s.end);
      track.append(band);
      const overlay = (a,b,opacity,description) => {
        const patch = element("i", undefined, "speech");
        position(patch, a,b,m.end);
        patch.style.opacity = opacity;
        patch.title = description + " · " + sec(a) + " – " + sec(b);
        track.append(patch);
      };
      for (const [a,b] of s.talk || []) overlay(a,b,1,"Speech");
      if (s.density) s.density.forEach((v,i) => {
        const width = (s.end-s.start)/s.density.length;
        if (v) overlay(s.start+i*width,s.start+(i+1)*width,v/100,v+"% speech");
      });
    }
    for (const [label,t] of markers) {
      const mark = element("span", undefined, "time-mark");
      mark.style.left = (t/m.end*100) + "%";
      mark.title = label + " " + sec(t);
      track.append(mark);
    }
    line.append(element("span", lane.user === null ? "MCU_BRIDGE" : lane.user + " · " + title(lane.role)), track);
    box.append(line);
  }
  if (!d.schema_version) box.append(element("p", "Speech timing is unavailable in v1.", "hint"));
  else if (m.lanes.some(l => l.spans.some(s => s.density)))
    box.append(element("p", "Dense speech overlays show the percentage of each time bin spent speaking.", "hint"));
}

function escalationPanel(current) {
  const box = section("Supervisor escalations", "Eligibility counts answered, served queue offers. Admission share uses all eligible offers. Join delay starts at answer. Queue time-to-answer starts at queue entry.");
  const d = current.find(s => s.id === "customer-support");
  if (!d) { box.append(element("p","Select Customer Support to view supervisor escalations.")); return; }
  const offers = d.filtered.filter(r => r.queue_status === "served" && r.call_outcome === "answered");
  const admitted = offers.filter(r => r.meeting.kind === "support_barge_in");
  const delays = admitted.map(r => (r.meeting.mcu-r.meeting.answer)/1000);
  const tta = offers.map(r => (Number(r.queue_wait_ms)+r.ring_duration_ms)/1000);
  const results = [["Eligible served offers", offers.length], ["Median queue time-to-answer (s)", display(percentile(tta,.5))]];
  if (d.schema_version) results.push(
    ["Selected offers", offers.filter(r => r.meeting.decision && r.meeting.decision !== "not_selected").length],
    ["Admitted offers", admitted.length],
    ["Insufficient time", offers.filter(r => r.meeting.decision === "insufficient_time").length],
    ["No available candidate", offers.filter(r => r.meeting.decision === "no_available_candidate").length],
    ["Admitted / eligible (%)", display(offers.length ? 100*admitted.length/offers.length : null)],
    ["Median supervisor join delay (s)", display(percentile(delays,.5))],
    ["P90 supervisor join delay (s)", display(percentile(delays,.9))]);
  else box.append(element("p","Escalation decisions are unavailable in v1.", "hint"));
  tableOf(box,["Customer Support","Value"],results);
}

function receiverPanel(current) {
  const box = section("Receiver QoS", "Loss is lost packets divided by sent packets. Jitter is terminal receiver jitter in ms, with one observation per stream that received packets.", true);
  const controls = element("div", undefined, "controls");
  box.append(controls);
  const sources = current.map(d => ({d, paths:d.filtered.flatMap(r => r.meeting.paths)}));
  const selected = {};
  const receivers = sources.flatMap(({d,paths}) => [...new Set(paths.map(p => p.receiver))].sort()
    .map(id => [d.id + "/" + id, d.name + " · " + id]));
  const receiver = selector(controls, "receiver", "Receiver", [["","All"], ...receivers]);
  for (const [key,label] of [["kind","Path kind"],["codec","Codec"],["network","Network profile"]]) {
    const levels = [...new Set(sources.flatMap(s => s.paths.map(p => p[key])))].sort();
    selected[key] = selector(controls, key, label, [["","All"], ...levels.map(v => [v,v])]);
  }
  const rows = [];
  for (const {d,paths} of sources) {
    const matches = paths.filter(p => (!receiver || receiver === d.id + "/" + p.receiver)
      && Object.entries(selected).every(([k,v]) => !v || v === p[k]));
    const sum = key => matches.reduce((a,p) => a+p[key],0);
    const jitter = matches.map(p => p.jitter).filter(x => x != null);
    const sent = sum("sent");
    rows.push([d.name, ...[matches.length,sent].map(v => display(d.schema_version ? v : null)),
      ...["received","lost","late"].map(k => display(d.traced ? sum(k) : null)),
      lossPercent(d.traced ? sum("lost") : null, sent),
      display(percentile(jitter,.5)),display(percentile(jitter,.9))]);
  }
  tableOf(box,["Scenario","Streams","Sent","Received","Lost","Late discards","Loss (%)","Median jitter (ms)","P90 jitter (ms)"],rows);
  box.append(element("p","MOS unavailable (no quality model configured).", "hint"));
}


function overlapSeconds(a,b) {
  let i = 0, j = 0, ms = 0;
  while (i < a.length && j < b.length) {
    ms += Math.max(0, Math.min(a[i].end,b[j].end)-Math.max(a[i].start,b[j].start));
    if (a[i].end < b[j].end) i++; else j++;
  }
  return ms/1000;
}

function graphEdges(dataset, flow, unit) {
  const edges = new Map();
  function add(a,b,weight) {
    if (!weight) return;
    const key = JSON.stringify([a,b]);
    if (!edges.has(key)) edges.set(key,{a,b,weight:0});
    edges.get(key).weight += weight;
  }
  for (const row of dataset.filtered) {
    const m = row.meeting;
    if (flow) {
      m.paths.forEach(p => add(p.sender,p.receiver,unit === "packets" ? p.sent : p.ms/1000));
    } else {
      if (unit === "conferences" && m.mcu === null) continue;
      const lanes = m.lanes.filter(l => l.user !== null).sort((a,b) => a.user.localeCompare(b.user));
      for (let i=0; i<lanes.length; i++) for (let j=i+1; j<lanes.length; j++) {
        const seconds = overlapSeconds(lanes[i].spans,lanes[j].spans);
        if (seconds) add(lanes[i].user,lanes[j].user,unit === "conferences" ? 1 : seconds);
      }
    }
  }
  return [...edges.values()].sort((a,b) => b.weight-a.weight);
}

function graphPanel(current, flow) {
  const box = section(flow ? "Media-flow graph" : "Co-attendance graph", flow
    ? "Directed edges connect senders to receivers. MCU_BRIDGE groups mixers. QUEUE_ANNOUNCEMENT identifies automated pre-answer media."
    : "Undirected edges connect humans with positive overlapping attendance. Each shared conference counts once per pair.");
  const controls = element("div", undefined, "controls");
  box.append(controls);
  const unit = selector(controls,flow ? "flow-unit" : "attendance-unit","Edge weight",
    flow ? [["packets","Sent packets"],["seconds","Active stream seconds"]]
         : [["seconds","Overlapping attendance seconds"],["conferences","Shared conferences"]]);
  for (const d of current) {
    box.append(element("h3", d.name));
    const edges = graphEdges(d,flow,unit);
    if (!edges.length) {
      box.append(element("p",flow && !d.schema_version ? "Stream paths are unavailable in v1." : "No edges match these filters.", "hint"));
      continue;
    }
    const ids = [...new Set(edges.flatMap(e => [e.a,e.b]))].sort();
    const points = new Map(ids.map((id,i) => {
      const angle = 2*Math.PI*i/ids.length-Math.PI/2;
      return [id, id === "MCU_BRIDGE" ? [300,154] : [300+221*Math.cos(angle),154+114*Math.sin(angle)]];
    }));
    const canvas = element("canvas");
    canvas.width = 1200; canvas.height = 620;
    canvas.setAttribute("role","img");
    canvas.setAttribute("aria-label",d.name + ", " + ids.length + " nodes and " + edges.length + " weighted edges. Edge weights follow in the table.");
    box.append(canvas);
    const ctx = canvas.getContext("2d");
    ctx.scale(2,2);
    const maximum = edges[0].weight;
    for (const {a,b,weight} of [...edges].reverse()) {
      const [ax,ay] = points.get(a), [bx,by] = points.get(b);
      const length = Math.hypot(bx-ax,by-ay);
      const ux = (bx-ax)/length, uy = (by-ay)/length;
      const lateral = flow ? 2.5 : 0;
      const x = bx-ux*7-uy*lateral, y = by-uy*7+ux*lateral;
      ctx.beginPath(); ctx.moveTo(ax-uy*lateral,ay+ux*lateral); ctx.lineTo(x,y);
      ctx.lineWidth = .5+3.5*weight/maximum;
      ctx.strokeStyle = "#74899b"; ctx.stroke();
      if (flow) {
        ctx.beginPath(); ctx.moveTo(x,y); ctx.lineTo(x-ux*7+uy*3,y-uy*7-ux*3);
        ctx.lineTo(x-ux*7-uy*3,y-uy*7+ux*3); ctx.closePath(); ctx.fillStyle="#405d70"; ctx.fill();
      }
    }
    for (const [id,[x,y]] of points) {
      ctx.fillStyle = id === "MCU_BRIDGE" ? "#17263a" : d.color;
      ctx.beginPath(); ctx.arc(x,y,id === "MCU_BRIDGE" ? 7 : 4,0,2*Math.PI); ctx.fill();
      if (ids.length <= 10 || id === "MCU_BRIDGE" || id === "QUEUE_ANNOUNCEMENT") ctx.fillText(id,x+6,y-6);
    }
    hover(canvas,600,310,(x,y) => [...points].find(([,p]) => Math.hypot(x-p[0],y-p[1]) < 9)?.[0]);
    const detail = element("details");
    detail.append(element("summary",edges.length + " edges · " + unit));
    tableOf(detail,[flow ? "Sender" : "Human A",flow ? "Receiver" : "Human B",title(unit)],
      edges.map(e => [e.a,e.b,display(e.weight)]));
    box.append(detail);
  }
}

function renderMedia(current) {
  byId("media-view").replaceChildren();
  conferenceAttendance(current);
  meetingTimeline(current);
  escalationPanel(current);
  receiverPanel(current);
  graphPanel(current,false);
  graphPanel(current,true);
}

function selectView(media) {
  byId("attempt-view").hidden = media;
  byId("media-view").hidden = !media;
  byId("show-attempts").setAttribute("aria-pressed", String(!media));
  byId("show-media").setAttribute("aria-pressed", String(media));
  tooltip.hidden = true;
  if (media) renderMedia(activeData());
}
byId("show-attempts").addEventListener("click", () => selectView(false));
byId("show-media").addEventListener("click", () => selectView(true));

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
  if (!byId("media-view").hidden) renderMedia(current);
}

filters.forEach((filter) => byId(filter).addEventListener("change", render));
for (const dataset of datasets) {
  const p = dataset.provenance;
  const card = element("article");
  card.append(element("h3", dataset.name), element("p", "Run ID " + dataset.run_id));
  if (p) {
    card.append(element("p", p.schema_version + " · seed " + p.seed + " · media trace " + (p.traced ? "enabled" : "disabled")),
      element("p", "Structural validation " + (p.structural_status ?? "unavailable")));
    const c = p.checks;
    card.append(element("p", c ? `Configured checks · ${c.pass} pass · ${c.insufficient_sample} inconclusive · ${c.review} review`
      + (c.inapplicable ? ` · ${c.inapplicable} inapplicable` : "") : "Configured checks unavailable"));
  } else card.append(element("p", "Validation provenance unavailable for this bundle."));
  byId("provenance").append(card);
}
render();
