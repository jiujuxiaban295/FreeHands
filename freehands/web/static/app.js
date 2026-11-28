// FreeHands page: renders the store's event log as a conversation, and turns what the person
// types into the store's own actions, verbatim. All text goes in through textContent.

const ROLE = {
  human: { name: "你", glyph: "你" },
  freehands: { name: "FreeHands", glyph: "" },
  planner: { name: "规划者", glyph: "规" },
  implementer: { name: "实现者", glyph: "实" },
  reviewer: { name: "验收者", glyph: "验" },
  system: { name: "系统", glyph: "系" },
};
const REQ_STATUS = { draft: "规划中", awaiting_approval: "等你确认计划", approved: "进行中", delivered: "已交付", aborted: "已终止" };
const PLAIN_TASK = {
  todo: "准备开工", in_progress: "正在写代码", in_review: "正在检查", rework: "正在修改", accepted: "检查通过，正在合并",
  merged: "正在写交付报告", escalated: "等你回答", developed: "写好了",
};
const TASK_STATUS = {
  todo: "待开始", in_progress: "进行中", in_review: "待验收", rework: "返工中", accepted: "已通过",
  merged: "已合并", escalated: "等你回答", aborted: "已终止", void: "已作废", developed: "已写好",
};

const state = {
  project: null,         // the open project folder's id
  projects: [],          // recently opened project folders
  selected: null,        // requirement id, or null for "new requirement"
  list: [],
  detail: null,
  listKey: "", detailKey: "", composerKey: "",
  edits: freshEdits(),   // the person's changes to the plan before approving it
  error: "",
  showLog: false,        // the work log: which agent did what; hidden from the conversation by default
};

function freshEdits(task = null) { return { task, drop: new Set(), edit: {}, add: [], addTo: {} }; }

// --- tiny DOM helper -------------------------------------------------------------------------

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "text") el.textContent = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}
const id = (s) => h("span", { class: "id", text: s });
const when = (ts) => new Date(ts * 1000).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
function tokens(n) { return n >= 10000 ? `${(n / 10000).toFixed(1)} 万` : n >= 1000 ? `${(n / 1000).toFixed(1)} 千` : `${n}`; }

// --- talking to the server -------------------------------------------------------------------

async function get(path) {
  const r = await fetch(path, { cache: "no-store" });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
  return r.json();
}
async function post(path, body) {
  const r = await fetch(path, {
    method: "POST", headers: { "Content-Type": "application/json", "X-FreeHands": "1" }, body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}

const api = (path) => `/api/p/${state.project}${path}`;

async function refresh() {
  if (!state.project) return;
  try {
    const list = await get(api("/requirements"));
    state.list = list.requirements;
    const key = JSON.stringify([list.requirements, list.running, list.error, state.selected]);
    if (key !== state.listKey) { state.listKey = key; renderList(list); }
    if (state.selected) {
      const detail = await get(api(`/requirements/${state.selected}${state.showLog ? "?log=1" : ""}`));
      state.detail = detail;
      const dkey = JSON.stringify([detail.items, detail.log, detail.requirement, state.showLog]);
      if (dkey !== state.detailKey) { state.detailKey = dkey; renderThread(); }
      const ckey = JSON.stringify([detail.composer, detail.running]);
      if (ckey !== state.composerKey) { state.composerKey = ckey; renderComposer(); }
      else if (detail.composer.mode === "working") updateWorking();
    }
  } catch (e) {
    document.getElementById("rail-foot").textContent = `连不上 FreeHands：${e.message}`;
  }
}

function select(rid) {
  state.selected = rid;
  state.detail = null;
  state.detailKey = state.composerKey = state.listKey = "";
  state.edits = freshEdits();
  state.error = "";
  if (!rid) { renderList({ requirements: state.list }); renderEmpty(); renderComposer(); }
  history.replaceState(null, "", `#${state.project}${rid ? "/" + rid : ""}`);
  refresh();
}

// --- the rail --------------------------------------------------------------------------------

function renderList(list) {
  const nav = document.getElementById("list");
  nav.replaceChildren(...list.requirements.map((r) => {
    const waiting = r.waiting;
    const status = waiting ? (r.status === "awaiting_approval" ? "等你确认计划" : "等你回答")
      : r.task && r.status === "approved" ? (PLAIN_TASK[r.task.status] || "进行中") : REQ_STATUS[r.status];
    return h("button", { type: "button", class: "req-link", "aria-current": r.id === state.selected ? "true" : null,
      onclick: () => select(r.id) },
      h("span", { class: "excerpt", text: r.text.replace(/\s+/g, " ") }),
      h("span", { class: `state${waiting ? " waiting" : ""}`, text: status }));
  }));
  const foot = document.getElementById("rail-foot");
  foot.classList.toggle("error", Boolean(list.error));
  foot.textContent = list.error || (list.running ? "FreeHands 正在工作" : "");
}

// --- the conversation ------------------------------------------------------------------------

function renderEmpty() {
  document.getElementById("head").replaceChildren(h("h1", { text: "新需求" }));
  document.getElementById("items").replaceChildren(h("li", { class: "empty" },
    h("h2", { text: "说说要做什么" }),
    h("p", { text: "你写的需求会原样存下来，不经过任何模型转述。FreeHands 会先把它拆成一份计划和一组要求，拿给你确认，确认之后才动手。" }),
    h("p", { text: "之后写代码、检查、修改都由它自己完成。遇到需要你拿主意的事，它会停下来问你。" })));
}

function renderThread() {
  const { requirement: req } = state.detail;
  const log = state.showLog && state.detail.log;
  const items = log || state.detail.items;
  const lastTask = [...items].reverse().find((i) => i.kind === "plan");
  const summary = state.list.find((r) => r.id === req.id);
  const t = summary && summary.task;
  const now = req.status === "approved" && t ? (PLAIN_TASK[t.status] || "进行中") : REQ_STATUS[req.status] || req.status;
  const facts = [h("span", { text: now })];
  if (t && t.parts) facts.push(h("span", { text: `${t.parts} 部分，写好 ${t.parts_done} 部分` }));
  if (t && t.round) facts.push(h("span", { text: `已经修改了 ${t.round} 轮` }));
  const toggle = h("button", { type: "button", class: "mini log-toggle", "aria-pressed": state.showLog ? "true" : "false",
    onclick: () => { state.showLog = !state.showLog; state.detailKey = ""; refresh(); } },
    state.showLog ? "回到对话" : "工作记录");
  const title = req.text.split("\n")[0];
  document.getElementById("head").replaceChildren(
    h("h1", { title: req.text, text: title.length > 48 ? title.slice(0, 48) + "…" : title }),
    h("div", { class: "facts" }, facts), toggle);

  const scroller = document.getElementById("scroller");
  const atBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80;
  let prev = null;
  const nodes = items.map((item) => {
    const node = log ? renderItem(item, false) : renderTalk(item, item === lastTask);
    // A run of messages from the same agent reads as one turn: only the first shows who it is.
    if (node.classList.contains("turn") && prev && prev.who === item.who && prev.agent === item.agent
        && prev.turn && item.ts - prev.ts < 600) node.classList.add("cont");
    prev = { who: item.who, agent: item.agent, ts: item.ts, turn: node.classList.contains("turn") };
    return node;
  });
  document.getElementById("items").replaceChildren(...(log ? nodes : fold(items, nodes)));
  if (atBottom) scroller.scrollTop = scroller.scrollHeight;
}

// A long run of progress lines (many rounds of fixing) folds into one line, so the plan, the questions
// and the latest state stay easy to find. Only plain progress folds; questions, rulings and the
// person's own words never do.
const FOLDABLE = new Set(["progress", "ruling"]);
const KEEP_VISIBLE = 4;
function fold(items, nodes) {
  const out = [];
  let run = [];
  const flush = () => {
    if (run.length > KEEP_VISIBLE + 2) {
      const hidden = run.slice(0, run.length - KEEP_VISIBLE);
      const list = h("ol", { class: "items folded" }, hidden.map((n) => n.node));
      out.push(h("li", { class: "fold" }, h("details", {}, h("summary", { text: `前面的过程，共 ${hidden.length} 条` }), list)));
      run.slice(-KEEP_VISIBLE).forEach((n) => out.push(n.node));
    } else run.forEach((n) => out.push(n.node));
    run = [];
  };
  items.forEach((item, i) => {
    if (FOLDABLE.has(item.kind)) run.push({ node: nodes[i] });
    else { flush(); out.push(nodes[i]); }
  });
  flush();
  return out;
}

function slip(item, what, ...content) {
  return h("li", { class: "slip" },
    h("div", { class: "filed" }, h("span", { text: what }), h("span", { text: when(item.ts), title: "原样存档的时间" })),
    ...content);
}

function turn(item, ...content) {
  const role = ROLE[item.who] || ROLE.system;
  return h("li", { class: `turn ${item.who}${item.kind === "working" ? " working" : ""}` },
    h("span", { class: "glyph", "aria-hidden": "true", text: role.glyph }),
    h("div", { class: "body" },
      h("div", { class: "who" }, h("b", { text: role.name }), `${item.agent} `, item.task ? id(item.task) : null,
        h("span", { text: `  ${when(item.ts)}` })),
      ...content));
}

function sys(item, cls, ...content) {
  return h("li", { class: `sys ${cls || ""}` }, h("div", {}, ...content));
}

function renderItem(item, isCurrentPlan) {
  switch (item.kind) {
    case "requirement":
      return slip(item, "需求，原样存档", h("p", { class: "verbatim", text: item.text }));
    case "replan":
      return slip(item, "要求重做计划的理由，原样存档", h("p", { class: "verbatim", text: item.text }));
    case "approval": {
      const changes = [
        ...item.drop.map((c) => h("li", {}, "删掉 ", id(c))),
        ...Object.entries(item.edit).map(([c, t]) => h("li", {}, "改写 ", id(c), `：${t}`)),
        ...item.add.map((t) => h("li", { text: `追加检查项：${t}` })),
      ];
      return slip(item, "确认计划", h("p", { class: "verbatim", text: changes.length ? "确认，并做了这些修改：" : "确认，不做修改。" }),
        changes.length ? h("ul", { class: "extra" }, changes) : null);
    }
    case "answer":
      return slip(item, `回答 ${item.decision}`, h("p", { class: "verbatim", text: `选择：${item.choice}` }),
        item.text ? h("p", { class: "verbatim", text: item.text }) : null,
        item.check ? h("p", { class: "extra" }, "追加检查项 ", item.check_id ? id(item.check_id) : null, `：${item.check}`) : null);
    case "plan":
      return turn(item, h("p", { text: "拆好了计划，确认后才会开工。" }), renderPlan(item, isCurrentPlan));
    case "say":
      return turn(item, h("p", {}, h("span", { class: "verb", text: item.verb }), item.text ? "：" : ""),
        item.text ? h("p", { class: "text", text: item.text }) : null);
    case "defect":
      return turn(item, h("div", { class: "defect" },
        h("p", { class: "defect-head" }, h("span", { class: "verb", text: "缺陷" }), id(item.defect || ""),
          h("span", { class: "file" }, id(item.file || ""))),
        h("p", { class: "cite" }, "违反 ", id(item.check || ""), item.check_text ? h("q", { text: item.check_text }) : null),
        h("p", { class: "text", text: item.text })));
    case "verify":
      return turn(item, h("p", {}, id(item.defect), item.passed ? h("span", { class: "verdict-pass", text: " 复验通过" })
        : h("span", { class: "verb", text: " 复验没通过" })), item.text ? h("p", { class: "text", text: item.text }) : null);
    case "verdict":
      return turn(item, item.verdict === "approve" ? h("p", { class: "verdict-pass", text: "验收通过" })
        : h("p", {}, h("span", { class: "verb", text: "要求修改" }), "：", ...item.open.flatMap((d, i) => [i ? "、" : "", id(d)])));
    case "ruling":
      return turn(item, h("p", {}, h("span", { class: "verb", text: item.verdict === "uphold" ? "维持" : "驳回" }), " ", id(item.defect)),
        h("p", { class: "text", text: item.text }),
        item.quote ? h("blockquote", { class: "quote" }, h("span", { class: "quote-label", text: "依据的原话：" }), h("span", { class: "quoted", text: item.quote })) : null);
    case "report":
      return turn(item, h("p", { text: "交付报告" }), h("div", { class: "report text", text: item.text }));
    case "decision":
      return turn(item, h("div", { class: `question${item.status === "open" ? "" : " answered"}` },
        h("p", {}, h("span", { class: "id", text: item.decision }), item.status === "open" ? " 需要你决定" : " 已回答"),
        h("p", { class: "text", text: item.question }),
        item.status === "open" ? h("p", { class: "status-line", text: "在下面选一个回答。" })
          : h("ol", {}, item.options.map((o) => h("li", { class: o === item.choice ? "picked" : null, text: o }))),
        item.detail ? h("pre", { text: item.detail }) : null));
    case "working":
      return turn(item, h("p", { class: "status-line", "data-started": item.started, text: workingText(item) }));
    case "session": {
      const stall = !item.progressed;
      const line = `${ROLE[item.role]?.name || ""} ${item.agent} ${item.purpose}结束，用时 ${Math.round(item.seconds)} 秒，输入 ${tokens(item.tokens_in)} token`
        + (item.tokens_cached ? `（缓存 ${tokens(item.tokens_cached)}）` : "") + `，输出 ${tokens(item.tokens_out)}`
        + (stall ? "。没有推动状态" : "") + (item.ok ? "" : "。会话不正常");
      const more = [item.final_text && `最后说：\n${item.final_text}`, item.error && `说明：${item.error}`].filter(Boolean).join("\n\n");
      return sys(item, stall ? "stall" : "", more ? h("details", {}, h("summary", { text: line }), h("pre", { text: more })) : line);
    }
    case "refused":
      return sys(item, "refused", `${ROLE[item.who]?.name || item.who} ${item.agent} 的 ${item.action} 被规则拒绝：${item.reason}`);
    default:
      return sys(item, "", item.text || item.kind);
  }
}

function workingText(item) {
  const secs = Math.max(0, Math.round(Date.now() / 1000 - item.started));
  const took = secs < 90 ? `${secs} 秒` : `${Math.round(secs / 60)} 分钟`;
  return item.doing ? `正在${item.doing}，已经 ${took}` : `${item.agent} 正在${item.purpose}${item.task ? " " + item.task : ""}，已 ${took}`;
}
function updateWorking() {
  document.querySelectorAll(".working .status-line").forEach((el) => {
    const started = Number(el.dataset.started);
    const item = state.detail.items.find((i) => i.kind === "working");
    if (item && started) el.textContent = workingText(item);
  });
}

function renderPlan(item, editable) {
  const canEdit = editable && state.detail.composer.mode === "approve" && state.detail.composer.task === item.task;
  if (canEdit && state.edits.task !== item.task) state.edits = freshEdits(item.task);
  const e = state.edits;
  const checks = item.checks.filter((c) => c.status === "active" || !canEdit ? true : false);
  const rows = checks.map((c) => {
    const dropped = canEdit && e.drop.has(c.id);
    const editing = canEdit && c.id in e.edit;
    return h("li", { class: `check${dropped || c.status === "dropped" ? " dropped" : ""}` },
      id(c.id),
      editing ? h("input", { type: "text", value: e.edit[c.id], "aria-label": `改写 ${c.id}`,
        oninput: (ev) => { e.edit[c.id] = ev.target.value; } })
        : h("span", { class: "ctext" }, c.text, c.source === "human" ? h("span", { class: "src", text: "  你写的" }) : null),
      canEdit ? h("span", { class: "check-tools" },
        h("button", { type: "button", class: "mini", onclick: () => { dropped ? e.drop.delete(c.id) : e.drop.add(c.id); delete e.edit[c.id]; rerenderPlan(); } },
          dropped ? "恢复" : "删掉"),
        !dropped ? h("button", { type: "button", class: "mini", onclick: () => { editing ? delete e.edit[c.id] : (e.edit[c.id] = c.text); rerenderPlan(); } },
          editing ? "不改了" : "改写") : null) : h("span"));
  });
  const added = canEdit ? e.add.map((t, i) => h("li", { class: "check" }, h("span", { class: "id", text: "新" }),
    h("span", { class: "ctext" }, t, h("span", { class: "src", text: "  你写的" })),
    h("span", { class: "check-tools" }, h("button", { type: "button", class: "mini", onclick: () => { e.add.splice(i, 1); rerenderPlan(); } }, "去掉")))) : [];
  let addInput;
  return h("div", { class: "plan", "data-plan": item.task },
    h("h3", {}, id(item.task), " ", item.title),
    h("ul", { class: "files", "aria-label": "这个任务负责的文件" }, item.files.map((f) => h("li", { text: f }))),
    h("details", {}, h("summary", { text: "任务说明" }), h("p", { class: "spec", text: item.spec })),
    h("ol", { class: "checks", "aria-label": "检查项" }, rows, added),
    canEdit ? h("div", { class: "add-check" },
      addInput = h("input", { type: "text", placeholder: "追加一条检查项，会原样存档", "aria-label": "追加检查项",
        onkeydown: (ev) => { if (ev.key === "Enter") { ev.preventDefault(); addCheck(addInput); } } }),
      h("button", { type: "button", class: "mini", onclick: () => addCheck(addInput) }, "追加")) : null);
}
function addCheck(input) {
  const t = input.value.trim();
  if (!t) return;
  state.edits.add.push(t);
  rerenderPlan();
}
function rerenderPlan() { state.detailKey = ""; renderThread(); renderComposer(); }

// --- the conversation: the person and FreeHands, nothing else -----------------------------------

// A small, safe Markdown reader for what the planner writes: paragraphs, headings, lists, code,
// **bold** and `code`. Everything goes in as text nodes; nothing is parsed as HTML.
function md(text) {
  const out = [];
  const lines = String(text || "").replace(/\r/g, "").split("\n");
  let i = 0;
  const inline = (line) => {
    const parts = [];
    const re = /(\*\*[^*]+\*\*|`[^`]+`)/g;
    let last = 0, m;
    while ((m = re.exec(line))) {
      if (m.index > last) parts.push(line.slice(last, m.index));
      parts.push(m[0].startsWith("**") ? h("strong", { text: m[0].slice(2, -2) }) : h("code", { text: m[0].slice(1, -1) }));
      last = m.index + m[0].length;
    }
    if (last < line.length) parts.push(line.slice(last));
    return parts;
  };
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (line.trim().startsWith("```")) {
      const code = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith("```")) code.push(lines[i++]);
      i++;
      out.push(h("pre", { class: "md-code", text: code.join("\n") }));
      continue;
    }
    const heading = line.match(/^#{1,6}\s+(.*)/);
    if (heading) { out.push(h("p", { class: "md-h" }, inline(heading[1]))); i++; continue; }
    const bullet = /^\s*([-*+]|\d+[.)])\s+/;
    if (bullet.test(line)) {
      const ordered = /^\s*\d/.test(line);
      const list = h(ordered ? "ol" : "ul", { class: "md-list" });
      while (i < lines.length && bullet.test(lines[i])) list.append(h("li", {}, inline(lines[i++].replace(bullet, ""))));
      out.push(list);
      continue;
    }
    const para = [];
    while (i < lines.length && lines[i].trim() && !bullet.test(lines[i]) && !/^#{1,6}\s/.test(lines[i])
           && !lines[i].trim().startsWith("```")) para.push(lines[i++]);
    out.push(h("p", {}, inline(para.join("\n"))));
  }
  return h("div", { class: "md" }, out);
}

function fh(item, ...content) {  // FreeHands speaking
  return h("li", { class: `turn freehands${item.kind === "working" ? " working" : ""}` },
    h("span", { class: "glyph", "aria-hidden": "true" }, h("span", { class: "mark" })),
    h("div", { class: "body" }, h("div", { class: "who" }, h("b", { text: "FreeHands" }), h("span", { text: when(item.ts) })),
      ...content));
}

function renderTalk(item, isCurrentPlan) {
  switch (item.kind) {
    case "requirement":
      return slip(item, "你的需求，原样存档", h("p", { class: "verbatim", text: item.text }));
    case "replan":
      return slip(item, "要求重做计划，理由原样存档", h("p", { class: "verbatim", text: item.text }));
    case "approval": {
      const changes = [
        ...item.drop.map((c) => h("li", { text: `删掉：「${item.texts[c] || c}」` })),
        ...Object.values(item.edit).map((t) => h("li", { text: `改成：「${t}」` })),
        ...item.add.map((t) => h("li", { text: `加上：「${t}」` })),
        ...Object.values(item.add_to || {}).flat().map((t) => h("li", { text: `加上：「${t}」` })),
      ];
      return slip(item, "确认计划", h("p", { class: "verbatim", text: changes.length ? "确认，并改了这些检查项：" : "确认，开工。" }),
        changes.length ? h("ul", { class: "extra" }, changes) : null);
    }
    case "answer":
      return slip(item, "你的回答，原样存档", h("p", { class: "verbatim", text: item.choice }),
        item.text ? h("p", { class: "verbatim note", text: item.text }) : null,
        item.check ? h("p", { class: "extra", text: `另外加一条要求：「${item.check}」` }) : null);
    case "plan":
      if (item.voided)  // sent back: kept for the record, out of the way
        return fh(item, h("details", { class: "aside" }, h("summary", { text: "上一版计划（你要求重做，已作废）" }),
          item.summary ? md(item.summary) : null, renderPersonPlan(item, false)));
      return fh(item, h("p", { text: "我把你的需求拆成了下面的计划，你确认之后才会开工。" }),
        item.summary ? md(item.summary) : null,
        item.parts ? renderParts(item, isCurrentPlan) : renderPersonPlan(item, isCurrentPlan));
    case "progress":
      return fh(item, h("p", { text: item.text }),
        item.points && item.points.length ? h("ul", { class: "points" }, item.points.map((p) => h("li", { text: p }))) : null,
        item.reason ? h("details", { class: "aside" }, h("summary", { text: "我的理由" }), md(item.reason)) : null);
    case "ruling":
      return fh(item, h("p", { text: item.keep ? "我裁定：这一条在你的需求范围内，要继续修。" : "我裁定：这一条超出了你的需求，不用修了。" }),
        item.point ? h("p", { class: "point", text: `「${item.point.replace(/[。.]$/, "")}」` }) : null,
        item.quote ? h("p", { class: "aside-line", text: `依据你的原话：「${item.quote}」` }) : null,
        item.reason ? h("details", { class: "aside" }, h("summary", { text: "我的理由" }), md(item.reason)) : null);
    case "decision":
      return fh(item, h("div", { class: `question${item.status === "open" ? "" : " answered"}` },
        md(item.question),
        item.status === "open" ? h("p", { class: "status-line", text: "在下面选一个回答。" })
          : h("p", { class: "aside-line", text: `你选了：${item.choice}` }),
        item.detail ? h("details", { class: "aside" }, h("summary", { text: "技术细节" }), h("pre", { text: item.detail })) : null));
    case "report":
      return fh(item, h("p", { text: "做完了。下面是交付说明：" }), h("div", { class: "report" }, md(item.text)));
    case "working":
      return fh(item, h("p", { class: "status-line", "data-started": item.started, text: workingText(item) }));
    default:
      return fh(item, h("p", { text: item.text || "" }));
  }
}

function renderPersonPlan(item, editable) {
  const canEdit = editable && state.detail.composer.mode === "approve" && state.detail.composer.task === item.task;
  if (canEdit && state.edits.task !== item.task) state.edits = freshEdits(item.task);
  const e = state.edits;
  const shown = item.checks.filter((c) => c.status === "active");
  const rows = shown.map((c) => {
    const dropped = canEdit && e.drop.has(c.id);
    const editing = canEdit && c.id in e.edit;
    return h("li", { class: `check${dropped ? " dropped" : ""}` },
      editing ? h("input", { type: "text", value: e.edit[c.id], "aria-label": "改写这条检查项",
        oninput: (ev) => { e.edit[c.id] = ev.target.value; } })
        : h("span", { class: "ctext" }, c.text, c.source === "human" ? h("span", { class: "src", text: "  你写的" }) : null),
      canEdit ? h("span", { class: "check-tools" },
        h("button", { type: "button", class: "mini", onclick: () => { dropped ? e.drop.delete(c.id) : e.drop.add(c.id); delete e.edit[c.id]; rerenderPlan(); } },
          dropped ? "恢复" : "删掉"),
        !dropped ? h("button", { type: "button", class: "mini", onclick: () => { editing ? delete e.edit[c.id] : (e.edit[c.id] = c.text); rerenderPlan(); } },
          editing ? "不改了" : "改写") : null) : h("span"));
  });
  const added = canEdit ? e.add.map((t, i) => h("li", { class: "check" },
    h("span", { class: "ctext" }, t, h("span", { class: "src", text: "  你写的" })),
    h("span", { class: "check-tools" }, h("button", { type: "button", class: "mini", onclick: () => { e.add.splice(i, 1); rerenderPlan(); } }, "去掉")))) : [];
  let addInput;
  return h("div", { class: "plan" },
    h("p", { class: "plan-label", text: canEdit ? "完成之后会逐条检查这些要求，你可以删改或补充：" : "会逐条检查这些要求：" }),
    h("ol", { class: "checks person" }, rows, added),
    canEdit ? h("div", { class: "add-check" },
      addInput = h("input", { type: "text", placeholder: "再加一条要求，会原样存档", "aria-label": "再加一条要求",
        onkeydown: (ev) => { if (ev.key === "Enter") { ev.preventDefault(); addCheck(addInput); } } }),
      h("button", { type: "button", class: "mini", onclick: () => addCheck(addInput) }, "加上")) : null,
    h("details", { class: "aside" }, h("summary", { text: "给写代码一方的详细说明" }),
      h("ul", { class: "files", "aria-label": "会改动的文件" }, item.files.map((f) => h("li", { text: f }))),
      md(item.spec)));
}

// A plan of several parts (v0.2): each part with its own checks, in plain words, no ids.
function renderParts(item, editable) {
  const canEdit = editable && state.detail.composer.mode === "approve" && state.detail.composer.task === item.task;
  if (canEdit && state.edits.task !== item.task) state.edits = freshEdits(item.task);
  const e = state.edits;
  const titles = Object.fromEntries(item.parts.map((p) => [p.task, p.title]));
  return h("div", { class: "plan parts" }, item.parts.map((p, n) => {
    const rows = p.checks.filter((c) => c.status === "active").map((c) => {
      const dropped = canEdit && e.drop.has(c.id);
      const editing = canEdit && c.id in e.edit;
      return h("li", { class: `check${dropped ? " dropped" : ""}` },
        editing ? h("input", { type: "text", value: e.edit[c.id], "aria-label": "改写这条检查项",
          oninput: (ev) => { e.edit[c.id] = ev.target.value; } })
          : h("span", { class: "ctext" }, c.text, c.source === "human" ? h("span", { class: "src", text: "  你写的" }) : null),
        canEdit ? h("span", { class: "check-tools" },
          h("button", { type: "button", class: "mini", onclick: () => { dropped ? e.drop.delete(c.id) : e.drop.add(c.id); delete e.edit[c.id]; rerenderPlan(); } },
            dropped ? "恢复" : "删掉"),
          !dropped ? h("button", { type: "button", class: "mini", onclick: () => { editing ? delete e.edit[c.id] : (e.edit[c.id] = c.text); rerenderPlan(); } },
            editing ? "不改了" : "改写") : null) : h("span"));
    });
    const added = canEdit ? (e.addTo[p.task] || []).map((t, i) => h("li", { class: "check" },
      h("span", { class: "ctext" }, t, h("span", { class: "src", text: "  你写的" })),
      h("span", { class: "check-tools" }, h("button", { type: "button", class: "mini", onclick: () => { e.addTo[p.task].splice(i, 1); rerenderPlan(); } }, "去掉")))) : [];
    let addInput;
    const addOne = () => { const t = addInput.value.trim(); if (!t) return; (e.addTo[p.task] = e.addTo[p.task] || []).push(t); rerenderPlan(); };
    return h("section", { class: "part" },
      h("h4", { text: `第 ${n + 1} 部分：${p.title}` }),
      p.after.length ? h("p", { class: "aside-line", text: `等「${p.after.join("」「")}」做好之后开始` }) : null,
      p.review_first ? h("p", { class: "aside-line", text: "做好后先单独检查，通过了后面的部分才开始" }) : null,
      h("ol", { class: "checks person" }, rows, added),
      canEdit ? h("div", { class: "add-check" },
        addInput = h("input", { type: "text", placeholder: "给这一部分再加一条要求，会原样存档", "aria-label": `给「${p.title}」再加一条要求`,
          onkeydown: (ev) => { if (ev.key === "Enter") { ev.preventDefault(); addOne(); } } }),
        h("button", { type: "button", class: "mini", onclick: addOne }, "加上")) : null,
      h("details", { class: "aside" }, h("summary", { text: "给写代码一方的详细说明" }),
        h("ul", { class: "files", "aria-label": "会改动的文件" }, p.files.map((f) => h("li", { text: f }))),
        md(p.spec)));
  }));
}

// --- the composer: what the person's words will become -----------------------------------------

function renderComposer() {
  const form = document.getElementById("composer");
  const c = state.selected ? state.detail?.composer : { mode: "new" };
  if (!c) return;
  const keep = form.querySelector("textarea")?.value || "";
  const err = state.error ? h("p", { class: "form-error", role: "alert", text: state.error }) : null;
  const inner = (...kids) => h("div", { class: "composer-inner" }, ...kids, err);
  const area = (placeholder, label) => h("textarea", { name: "text", rows: "3", placeholder, "aria-label": label });
  let content;
  form.onsubmit = (ev) => ev.preventDefault();

  if (c.mode === "new") {
    const ta = area("比如：给 pager.py 加一个按游标分页的函数，参数不合法时报错。", "新需求");
    content = inner(h("p", { class: "files-as" }, "你写的这段话会原样存为", h("b", { text: "一条新需求" })), ta,
      h("div", { class: "row" }, h("span", { class: "spacer" }),
        h("button", { type: "submit", class: "btn primary" }, "提交需求")));
    form.onsubmit = act(async () => {
      const r = await post(api("/requirements"), { text: ta.value });
      ta.value = "";
      select(r.result.requirement_id);
    });
  } else if (c.mode === "approve") {
    const ta = area("如果整个拆法不对，写下为什么，FreeHands 会照着重拆。", "重做计划的理由");
    const e = state.edits;
    const n = e.drop.size + Object.keys(e.edit).length + e.add.length
      + Object.values(e.addTo || {}).reduce((s, l) => s + l.length, 0);
    content = inner(
      h("p", { class: "files-as" }, "要求可以在上面的计划里直接删改，", h("b", { text: n ? `已改 ${n} 处` : "还没改" }),
        "。要整个重做的话，下面写的理由会原样存为", h("b", { text: "重做计划的理由" })),
      ta,
      h("div", { class: "row" },
        h("button", { type: "button", class: "btn", onclick: act(async () => {
          await post(api(`/requirements/${state.selected}/replan`), { note: ta.value }); ta.value = ""; }) }, "重做计划"),
        h("span", { class: "spacer" }),
        h("button", { type: "submit", class: "btn primary" }, "确认计划，开工")));
    form.onsubmit = act(async () => {
      const edit = Object.fromEntries(Object.entries(e.edit).filter(([k, v]) => v.trim()));
      await post(api(`/requirements/${state.selected}/approve`), { add: e.add, drop: [...e.drop], edit, add_to: e.addTo || {} });
      state.edits = freshEdits();
    });
  } else if (c.mode === "answer") {
    const ta = area("可以补一句话（可选）", "附言");
    const check = c.can_add_check ? h("input", { type: "text", name: "check", hidden: true,
      placeholder: "再加一条要求，原样存档，之后会按它检查", "aria-label": "再加一条要求" }) : null;
    const showCheck = check ? h("button", { type: "button", class: "btn", onclick: (ev) => {
      check.hidden = false; check.focus(); ev.target.hidden = true; } }, "再加一条要求") : null;
    const opts = h("div", { class: "options", role: "radiogroup", "aria-label": "选项" }, c.options.map((o, i) =>
      h("label", { class: "option" }, h("input", { type: "radio", name: "choice", value: String(i), checked: i === 0 }), o)));
    content = inner(
      h("p", { class: "files-as" }, "选一个回答。想补充的话写在下面，会原样存为", h("b", { text: "你的附言" }), "，后面干活的一方都能看到"),
      opts, ta, check,
      h("div", { class: "row" }, showCheck, h("span", { class: "spacer" }),
        h("button", { type: "submit", class: "btn primary" }, "回答")));
    form.onsubmit = act(async () => {
      const choice = Number(form.querySelector("input[name=choice]:checked")?.value ?? 0);
      await post(api(`/decisions/${c.decision}/answer`), { choice, note: ta.value, check: check ? check.value : "" });
      ta.value = "";
    });
  } else if (c.mode === "working") {
    content = inner(h("p", { class: "status-line", text: "FreeHands 在干活。需要你确认或回答的时候，会停下来等你。" }));
  } else if (c.mode === "idle") {
    content = inner(h("div", { class: "row" },
      h("p", { class: "status-line", text: "现在没有在跑。" }), h("span", { class: "spacer" }),
      h("button", { type: "button", class: "btn primary", onclick: act(() => post(api("/run"), {})) }, "继续运行")));
  } else {
    content = inner(h("div", { class: "row" },
      h("p", { class: "status-line", text: c.status === "delivered" ? "这个需求已交付。" : "这个需求已终止。" }),
      h("span", { class: "spacer" }), h("button", { type: "button", class: "btn", onclick: () => select(null) }, "写新需求")));
  }
  form.replaceChildren(content);
  const ta = form.querySelector("textarea");
  if (ta && keep) ta.value = keep;
  // The composer just changed size or purpose: keep the latest message in view above it.
  const scroller = document.getElementById("scroller");
  requestAnimationFrame(() => { scroller.scrollTop = scroller.scrollHeight; });
}

function act(fn) {
  return async (ev) => {
    ev?.preventDefault?.();
    const buttons = [...document.querySelectorAll("#composer button")];
    buttons.forEach((b) => (b.disabled = true));
    state.error = "";
    try {
      await fn();
      state.composerKey = state.detailKey = "";
      await refresh();
    } catch (e) {
      state.error = `没有存进去：${e.message}`;
      renderComposer();
    } finally {
      buttons.forEach((b) => (b.disabled = false));
    }
  };
}

// --- projects: which folder FreeHands works in -------------------------------------------------

async function loadProjects() {
  state.projects = (await get("/api/projects")).projects;
  renderSwitcher();
}

function current() { return state.projects.find((p) => p.id === state.project); }

function renderSwitcher() {
  const p = current();
  const box = document.getElementById("project");
  box.replaceChildren(
    h("button", { type: "button", class: "project-button", "aria-haspopup": "true", "aria-expanded": "false",
      onclick: (ev) => toggleMenu(ev.currentTarget) },
      h("span", { class: "project-name", text: p ? p.name : "选一个项目" }),
      p ? h("span", { class: "project-path", text: p.path }) : null));
  document.getElementById("new-req").hidden = !p;
}

function toggleMenu(button) {
  const box = document.getElementById("project");
  const open = box.querySelector(".project-menu");
  if (open) { open.remove(); button.setAttribute("aria-expanded", "false"); return; }
  button.setAttribute("aria-expanded", "true");
  const items = state.projects.filter((p) => p.exists).map((p) =>
    h("li", {}, h("button", { type: "button", class: `menu-item${p.id === state.project ? " current" : ""}`,
      onclick: () => { box.querySelector(".project-menu")?.remove(); openProject(p.id); } },
      h("span", { class: "project-name", text: p.name }), h("span", { class: "project-path", text: p.path }))));
  box.append(h("div", { class: "project-menu", role: "menu" },
    items.length ? h("ul", {}, items) : h("p", { class: "status-line", text: "还没有打开过项目。" }),
    h("button", { type: "button", class: "btn", onclick: () => { box.querySelector(".project-menu")?.remove(); pickFolder(); } },
      "打开文件夹…")));
}

function openProject(pid, rid = null) {
  state.project = pid;
  state.list = [];
  renderSwitcher();
  document.getElementById("list").replaceChildren();
  select(rid);
}

// The folder picker: the page cannot see local paths, so the local server lists folders and the
// person walks to the one they want.
async function pickFolder(from) {
  const dlg = document.getElementById("picker");
  const err = h("p", { class: "form-error", role: "alert" });
  const pathInput = h("input", { type: "text", "aria-label": "文件夹路径", spellcheck: "false" });
  const list = h("ul", { class: "dirs" });
  const here = h("p", { class: "status-line" });
  let current = null;

  async function go(path) {
    err.textContent = "";
    try {
      const info = await get(`/api/fs${path ? `?path=${encodeURIComponent(path)}` : ""}`);
      current = info;
      pathInput.value = info.path;
      here.textContent = info.project ? "这个文件夹已经是 FreeHands 项目。" : info.git ? "这是一个 git 仓库。"
        : info.empty ? "空文件夹：会在这里新建一个 git 仓库。" : "这个文件夹还不是 git 仓库。";
      list.replaceChildren(
        info.parent ? h("li", {}, h("button", { type: "button", class: "dir", onclick: () => go(info.parent) }, h("span", { text: "上一级" }))) : null,
        ...info.dirs.map((d) => h("li", {}, h("button", { type: "button", class: "dir", ondblclick: () => go(d.path), onclick: () => go(d.path) },
          h("span", { text: d.name }), d.project ? h("span", { class: "badge", text: "FreeHands 项目" }) : d.git ? h("span", { class: "badge", text: "git 仓库" }) : null))));
    } catch (e) { err.textContent = e.message; }
  }

  async function launch() {
    err.textContent = "";
    try {
      const r = await post("/api/projects", { path: pathInput.value });
      dlg.close();
      await loadProjects();
      openProject(r.project.id);
    } catch (e) { err.textContent = e.message; }
  }

  dlg.replaceChildren(h("form", { method: "dialog", class: "picker", onsubmit: (ev) => { ev.preventDefault(); launch(); } },
    h("h2", { text: "选一个项目文件夹" }),
    h("p", { class: "status-line", text: "FreeHands 会在这个 git 仓库里干活：每个任务一个分支，做完合并回它当前的分支。" }),
    h("div", { class: "row" }, pathInput, h("button", { type: "button", class: "btn", onclick: () => go(pathInput.value) }, "前往")),
    here, list, err,
    h("div", { class: "row" }, h("button", { type: "button", class: "btn", onclick: () => dlg.close() }, "取消"),
      h("span", { class: "spacer" }), h("button", { type: "submit", class: "btn primary" }, "在这里启动"))));
  dlg.showModal();
  await go(from || null);
}

function renderNoProject() {
  document.getElementById("head").replaceChildren(h("h1", { text: "FreeHands" }));
  const recent = state.projects.filter((p) => p.exists);
  document.getElementById("items").replaceChildren(h("li", { class: "empty" },
    h("h2", { text: "先选一个项目文件夹" }),
    h("p", { text: "FreeHands 会在你选的 git 仓库里干活：每个任务开一个分支，做完合并回仓库当前的分支。它的记录存在这个仓库的 .freehands 文件夹里，不会出现在 git status 里。" }),
    recent.length ? h("ul", { class: "recent" }, recent.map((p) => h("li", {},
      h("button", { type: "button", class: "menu-item", onclick: () => openProject(p.id) },
        h("span", { class: "project-name", text: p.name }), h("span", { class: "project-path", text: p.path }))))) : null,
    h("button", { type: "button", class: "btn primary", onclick: () => pickFolder() }, "打开文件夹…")));
  document.getElementById("composer").replaceChildren();
  document.getElementById("list").replaceChildren();
}

// --- start -------------------------------------------------------------------------------------

document.getElementById("new-req").addEventListener("click", () => select(null));
function fromHash() {
  const [pid, rid] = location.hash.slice(1).split("/");
  return { pid: pid || null, rid: rid || null };
}
window.addEventListener("hashchange", () => {
  const { pid, rid } = fromHash();
  if (pid && pid !== state.project) openProject(pid, rid);
  else if (rid !== state.selected) select(rid);
});
document.addEventListener("click", (ev) => {  // close the project menu when clicking elsewhere
  const box = document.getElementById("project");
  if (!box.contains(ev.target)) box.querySelector(".project-menu")?.remove();
});
(async () => {
  await loadProjects();
  const { pid, rid } = fromHash();
  const known = state.projects.filter((p) => p.exists);
  const pick = known.find((p) => p.id === pid) || null;
  if (!pick) { renderNoProject(); }
  else {
    state.project = pick.id;
    renderSwitcher();
    await refresh();
    select(rid || (state.list[0] && state.list[0].id) || null);
  }
  setInterval(refresh, 1500);
})();
