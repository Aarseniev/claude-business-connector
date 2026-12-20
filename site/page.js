/* Try it: recorded answers, or the live demo server. */
(() => {
  const LIVE = "https://pellmere-connector.denmarkeast.cloudapp.azure.com/demo/";
  const $ = (id) => document.getElementById(id), send = document.querySelector("#write button");
  const make = (tag, text, cls) => { const e = document.createElement(tag); if (text != null) e.textContent = text; if (cls) e.className = cls; return e; };
  const COLUMNS = { company: "Company", customer: "Customer", number: "Number", name: "Name", month: "Month", product: "Product", category: "Category", state: "State", status: "Status", ordered_on: "Ordered", due_on: "Due",
    in_stock: "In stock", reorder_at: "Reorder at", arriving: "Arriving", arriving_on: "On", open: "Open", days_overdue: "Days late", total: "Total", revenue: "Revenue", orders: "Orders", units: "Units", next_step: "Next step", owner: "Owner", date: "Date", author: "Author", text: "Text" };
  const LABEL = { next_step: "Next step", next_date: "Next date" }, OUTCOME = { done: "Saved", rejected: "Rejected, nothing was saved", failed: "Not saved", expired: "Too old" };
  const label = (k) => LABEL[k] || k[0].toUpperCase() + k.slice(1), value = (v) => (v === null || v === "" ? "none" : typeof v === "number" ? v.toLocaleString("en-US") : String(v));

  const table = (rows) => {
    const keys = Object.keys(COLUMNS).filter((k) => rows.some((r) => k in r)).slice(0, 6), t = make("table"), box = make("div", null, "scroll"), head = make("tr");
    head.append(...keys.map((k) => make("th", COLUMNS[k])));
    t.append(head, ...rows.map((r) => { const tr = make("tr"); tr.append(...keys.map((k) => make("td", value(r[k] ?? null), k === "text" ? "text" : ""))); return tr; }));
    box.append(t);
    return box;
  };
  const addStep = (s) => {
    const r = s.result || {}, rows = r.rows || r.lines || r.notes || [], box = make("details", null, "step" + (s.error ? " bad" : "")), top = make("summary");
    const found = s.error ? "refused" : r.change_id ? "waits for approval" : r.matches !== undefined ? `${r.matches} found` : r.notes ? `${rows.length} notes` : "found";
    top.append(make("b", s.title), make("span", `${found}, ${s.ms} ms`));
    box.append(top);
    if (s.error) box.append(make("p", s.error));
    else if (rows.length) { box.append(table(rows.slice(0, 5))); if (rows.length > 5) box.append(make("p", `and ${rows.length - 5} more`, "soft")); }
    else if (r.change_id) box.append(make("p", "The suggestion is stored. The contact is not changed."));
    $("steps").append(box);
  };
  /* Claude's answer may contain bold text, lists and small tables. Everything else stays plain text. */
  const bold = (e, text) => { text.replace(/^#+ /, "").split(/\*\*(.+?)\*\*/).forEach((p, i) => e.append(i % 2 ? make("b", p) : p)); return e; };
  const showAnswer = (text) => {
    const out = $("answer"); out.replaceChildren();
    let list = null, grid = null;
    for (const raw of text.split("\n")) {
      const s = raw.trim(), item = s.match(/^([-*]|\d+\.) (.+)/);
      if (!s) continue;
      if (s.startsWith("|")) {
        list = null;
        if (!grid) { const box = make("div", null, "scroll"); grid = make("table"); box.append(grid); out.append(box); }
        if (!/^[|\s:-]+$/.test(s)) { const tr = make("tr"), cell = grid.rows.length ? "td" : "th"; tr.append(...s.replace(/^\||\|$/g, "").split("|").map((c) => bold(make(cell), c.trim()))); grid.append(tr); }
        continue;
      }
      grid = null;
      if (item) {
        const tag = /\d/.test(item[1]) ? "OL" : "UL";
        if (!list || list.tagName !== tag) { list = make(tag); if (tag === "OL") list.start = parseInt(item[1], 10); out.append(list); }
        list.append(bold(make("li"), item[2]));
      } else { list = null; out.append(bold(make("p"), s)); }
    }
  };
  const showLog = (rows) => $("log").replaceChildren(...rows.slice(0, 6).map((a) => {
    const tr = make("tr"), d = Object.entries(a.details).filter(([, v]) => v !== null && v !== "").map(([k, v]) => `${k}: ${v}`).join(", ");
    tr.append(make("td", `${a.who}, ${a.role}`), make("td", a.action), make("td", d.length > 130 ? d.slice(0, 130) + "…" : d), make("td", a.outcome));
    return tr;
  }));
  const showChange = (changes, decide) => {
    const c = changes[0], box = $("approve");
    box.replaceChildren();
    if (!c) return;
    const card = make("div", null, "card"), t = make("table");
    card.append(make("h3", c.title));
    const order = ["to", "subject", "body"];  // the database does not keep the order of the fields
    for (const [k, v] of Object.entries(c.after).sort((a, b) => order.indexOf(a[0]) - order.indexOf(b[0]))) {
      const tr = make("tr"), td = make("td"), inner = make("div");
      if (k in c.before) inner.append(make("del", c.before[k] || "empty"), " ");
      inner.append(k in c.before ? make("ins", v) : v);
      td.append(inner); tr.append(make("th", label(k)), td); t.append(tr);
    }
    card.append(t);
    if (c.status === "waiting") {
      const row = make("div", null, "row");
      for (const [text, yes] of [["Approve", true], ["Reject", false]]) {
        const b = make("button", text, yes ? "" : "second"); b.type = "button";
        b.onclick = () => { row.querySelectorAll("button").forEach((x) => (x.disabled = true)); decide(c, yes); };
        row.append(b);
      }
      card.append(row);
    } else { const p = make("p"); p.setAttribute("role", "status"); p.append(make("b", (OUTCOME[c.status] || c.status) + ". "), c.result || ""); card.append(p); }
    box.append(card);
  };

  let turn = 0;
  const people = {}, past = {};
  const examples = window.EXAMPLES, buttons = examples.map((r) => {
    const b = make("button", r.title);
    b.type = "button";
    b.onclick = () => {
      turn++; send.disabled = false;
      buttons.forEach((x) => x.setAttribute("aria-pressed", x === b));
      document.querySelector(`[name=role][value=${r.role}]`).checked = true;
      $("q").value = r.question;
      $("steps").replaceChildren(); r.steps.forEach(addStep); showAnswer(r.answer); showLog(r.activity);
      const decide = (c, yes) => {
        showChange([{ ...c, status: yes ? "done" : "rejected", result: yes ? "In this recorded example nothing is sent to the server." : "" }], decide);
        showLog([{ who: r.activity[0].who, role: r.role, action: yes ? "approve change" : "reject change", details: { change: c.id, title: c.title }, outcome: "ok" }, ...r.activity]);
      };
      showChange(r.changes, decide);
      $("state").textContent = `Recorded answer, ${r.seconds.toFixed(1)} s`;
    };
    return b;
  });
  $("picks").append(...buttons);
  (buttons[1] || buttons[0]).click();
  const own = () => { buttons.forEach((x) => x.setAttribute("aria-pressed", false)); $("state").textContent = ""; };
  $("q").oninput = own;
  document.querySelectorAll("[name=role]").forEach((x) => (x.onchange = own));

  const post = (path, body) => fetch(LIVE + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal: AbortSignal.timeout(70000) });
  const rest = "The live demo did not answer. The recorded examples still work.";
  $("write").onsubmit = async (e) => {
    e.preventDefault();
    const mine = ++turn, role = document.querySelector("[name=role]:checked").value, question = $("q").value.trim();
    own(); send.disabled = true;
    $("state").textContent = "Claude is working…";
    $("steps").replaceChildren(); $("answer").replaceChildren(); $("approve").replaceChildren(); $("log").replaceChildren();
    let text = rest;
    try {
      if (!people[role]) { const r = await post("start", { role }), d = await r.json(); if (!r.ok) throw d.error; people[role] = d.token; past[role] = []; }
      const r = await post("ask", { token: people[role], question, history: past[role].slice(-3) });
      if (!r.ok) { if (r.status === 400) delete people[role]; throw (await r.json()).error; }
      const reader = r.body.getReader(), decoder = new TextDecoder();
      let rest = "", shown = new Set();
      for (;;) {
        const { done, value: bytes } = await reader.read();
        if (mine !== turn) return reader.cancel();
        if (done) break;
        const lines = (rest + decoder.decode(bytes, { stream: true })).split("\n");
        rest = lines.pop();
        for (const l of lines) {
          const d = JSON.parse(l);
          if (d.type === "step") { addStep(d); if (d.result?.change_id) shown.add(d.result.change_id); }
          if (d.type === "answer") { showAnswer(d.text); past[role].push({ q: question, a: d.text }); text = `Live answer, ${d.seconds.toFixed(1)} s`; $("state").textContent = text; }
          if (d.type === "error") throw d.text;
          if (d.type === "state") {
            const mineOnly = (cs) => cs.filter((c) => shown.has(c.id));
            const decide = async (c, yes) => {
              try {
                const x = await post("decide", { token: people[role], change: c.id, approve: yes }), s = await x.json();
                if (mine !== turn) return;
                if (s.changes) { showChange(mineOnly(s.changes), decide); showLog(s.activity); }
                $("state").textContent = s.error || (yes ? "Approved and saved in your copy" : "Rejected");
              } catch { if (mine === turn) $("state").textContent = rest; }
            };
            showChange(mineOnly(d.changes), decide); showLog(d.activity);
            text += d.left > 0 ? `. ${d.left} more this hour` : ". That was the last one for this hour";
          }
        }
      }
    } catch (err) { if (mine !== turn) return; text = typeof err === "string" ? err : text; }
    send.disabled = false;
    $("state").textContent = text;
  };
  $("copy").onclick = async () => { try { await navigator.clipboard.writeText($("address").textContent); $("copy").textContent = "Copied"; } catch { getSelection().selectAllChildren($("address")); } };
})();

/* Replay of the recorded example "Mark a customer as won". */
(() => {
  const steps = [
    ["msg me", "", "Fernway Campgrounds just signed. Mark them as won and set the next step to a welcome call."],
    ["act", "Who is asking?", "Sam, role sales. May suggest changes."],
    ["act", "Finds the contact", "Fernway Campgrounds, C128, status lost"],
    ["act", "Stores the suggestion", "Nothing is changed in the contact"],
    ["msg bot", "", "I've prepared the update for Fernway Campgrounds […]. It changes the status from “lost” to “won” and sets the next step to “Welcome call”. It is waiting for approval, so nothing is changed until someone approves it. […]"],
    ["own", "Update Fernway Campgrounds", "Status: lost → won\nNext step: Welcome call"],
    ["own go-ahead", "Sam presses Approve", "On the web page, with Sam's own sign-in"],
    ["act", "Looks again", "Nobody changed the contact in the meantime"],
    ["act", "Saves it, once", "And writes both steps in the activity log"],
    ["own", "Done", "Contact updated."],
  ];
  const root = document.querySelector("#replay"), bar = root.querySelector("input"), play = root.querySelector("button");
  const nodes = steps.map(([kind, a, b]) => {
    const e = document.createElement("div");
    e.className = kind;
    if (a) { const t = document.createElement("b"); t.textContent = a; e.append(t, b); } else e.textContent = b;
    root.querySelector(`[data-pane=${kind.startsWith("msg") ? "chat" : kind.split(" ")[0]}]`).append(e);
    return e;
  });
  bar.max = steps.length;
  let timer = null;
  const show = (n) => { bar.value = n; nodes.forEach((e, i) => e.classList.toggle("gone", i >= n)); };
  const stop = () => { clearInterval(timer); timer = null; play.textContent = +bar.value >= steps.length ? "Play again" : "Play"; };
  const start = () => {
    if (+bar.value >= steps.length) show(0);
    play.textContent = "Pause";
    timer = setInterval(() => { show(+bar.value + 1); if (+bar.value >= steps.length) stop(); }, 2000);
  };
  play.onclick = () => (timer ? stop() : start());
  bar.oninput = () => { stop(); show(+bar.value); };
  window.showStep = show;  // used to record the video
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) { show(steps.length); stop(); return; }
  show(1);
  new IntersectionObserver((seen, o) => { if (seen[0].isIntersecting) { o.disconnect(); if (!window.noAutoplay) start(); } }, { threshold: .4 }).observe(root.querySelector(".panes"));
})();
