/* Chat page: send questions to /api/chat and render answers, tables, charts and SQL.
 * All server text is inserted with textContent (never innerHTML), so it can't inject markup. */
(function () {
  "use strict";

  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const form = document.getElementById("ask-form");
  const input = document.getElementById("question");
  const button = document.getElementById("ask-button");
  const messages = document.getElementById("messages");
  const empty = document.getElementById("empty");
  const avatarSrc = messages.dataset.avatar;
  const TABLE_LIMIT = 200;

  const number = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 });
  const MONEY = /(revenue|sales|aov|amount|discount|value|spend|inr|price|fee|tax)/i;
  const BADGES = { clarify: "Need more detail", refused: "Can't help with that", failed: "Something went wrong" };

  function make(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function prettyColumn(name) {
    const s = name.replace(/_/g, " ");
    return s.charAt(0).toUpperCase() + s.slice(1);
  }

  function formatCell(value, column) {
    if (value === null || value === undefined) return "–";
    if (typeof value === "number") {
      const text = number.format(value);
      return MONEY.test(column) ? "₹" + text : text;
    }
    return String(value);
  }

  function scrollDown() {
    messages.scrollTop = messages.scrollHeight;
  }

  function pizzaImg(size) {
    const img = make("img");
    img.src = avatarSrc;
    img.alt = "";
    img.width = size;
    img.height = size;
    return img;
  }

  function addUser(text) {
    if (empty && empty.isConnected) empty.remove();
    const row = make("div", "row user");
    row.appendChild(make("div", "msg-user", text));
    messages.appendChild(row);
    scrollDown();
  }

  function addThinking() {
    const row = make("div", "row bot");
    const avatar = make("div", "mini-avatar");
    avatar.appendChild(pizzaImg(26));
    const card = make("div", "msg-bot");
    const status = make("div", "typing");
    const dots = make("span", "dots");
    dots.append(make("span"), make("span"), make("span"));
    const label = make("span", "typing-label", "Looking that up…");
    label.setAttribute("role", "status");
    status.append(pizzaImg(22), dots, label);
    card.appendChild(status);
    row.append(avatar, card);
    messages.appendChild(row);
    scrollDown();
    return card;
  }

  // Live progress: the step the agent is working on ("Writing the SQL…").
  function setProgress(card, text) {
    const label = card.querySelector(".typing-label");
    if (label && text) label.textContent = text;
  }

  // Read a text/event-stream body and call handlers[event](data) for each event.
  async function readEvents(body, handlers) {
    const reader = body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let cut;
      while ((cut = buffer.indexOf("\n\n")) >= 0) {
        const frame = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        let event = "message";
        const data = [];
        frame.split("\n").forEach((line) => {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
        });
        if (data.length && handlers[event]) handlers[event](JSON.parse(data.join("\n")));
      }
    }
  }

  function renderTable(columns, rows, truncated) {
    const details = make("details", "data");
    const shown = rows.slice(0, TABLE_LIMIT);
    let summary = `Show data (${rows.length} row${rows.length === 1 ? "" : "s"}${truncated ? ", cut off" : ""})`;
    if (rows.length > shown.length) summary += `, first ${shown.length} shown`;
    details.appendChild(make("summary", "", summary));
    if (rows.length <= 12) details.open = true;

    const wrap = make("div", "table-wrap");
    const table = make("table", "result");
    const head = table.createTHead().insertRow();
    columns.forEach((c) => head.appendChild(make("th", "", prettyColumn(c))));
    const body = table.createTBody();
    shown.forEach((row) => {
      const tr = body.insertRow();
      row.forEach((value, i) => {
        const td = make("td", typeof value === "number" ? "num" : "", formatCell(value, columns[i]));
        tr.appendChild(td);
      });
    });
    wrap.appendChild(table);
    details.appendChild(wrap);
    const actions = make("div", "sql-actions");
    const download = make("button", "btn btn-ghost btn-small", "Download CSV");
    download.type = "button";
    download.addEventListener("click", () => downloadCsv(columns, rows));
    actions.appendChild(download);
    details.appendChild(actions);
    return details;
  }

  // CSV of every returned row. Cells that a spreadsheet would run as a formula are prefixed
  // with an apostrophe (CSV injection), and a BOM makes Excel read ₹ and Telugu text correctly.
  function csvCell(value) {
    if (value === null || value === undefined) return "";
    let text = String(value);
    if (typeof value !== "number" && /^[=+\-@\t\r]/.test(text)) text = "'" + text;
    return /[",\r\n]/.test(text) ? '"' + text.replace(/"/g, '""') + '"' : text;
  }

  function downloadCsv(columns, rows) {
    const lines = [columns.map(csvCell).join(",")].concat(rows.map((r) => r.map(csvCell).join(",")));
    const blob = new Blob(["﻿" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
    const link = document.createElement("a");
    const stamp = new Date().toISOString().slice(0, 16).replace(/[-:T]/g, "");
    link.href = URL.createObjectURL(blob);
    link.download = `pizzapulse-${stamp}.csv`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }

  // Suggested follow-ups, "compare with the previous period" and "save this question".
  function renderNextSteps(data) {
    const box = make("div", "next-steps");
    (data.follow_ups || []).forEach((q) => {
      const chip = make("button", "chip chip-small", q);
      chip.type = "button";
      chip.addEventListener("click", () => { if (!button.disabled) ask(q); });
      box.appendChild(chip);
    });
    if (data.compare_question) {
      const compare = make("button", "chip chip-small chip-compare", "Compare with the previous period");
      compare.type = "button";
      compare.addEventListener("click", () => { if (!button.disabled) ask(data.compare_question); });
      box.appendChild(compare);
    }
    if (data.question) {
      const save = make("button", "btn btn-ghost btn-small save-btn", "☆ Save question");
      save.type = "button";
      save.addEventListener("click", async () => {
        save.disabled = true;
        const res = await post("/api/saved", { question: data.question });
        let body = null;
        try { body = await res.json(); } catch (_) { /* ignore */ }
        save.textContent = res.ok ? "★ Saved" : (body && body.message) || "Couldn't save";
        if (!res.ok) save.disabled = false;
      });
      box.appendChild(save);
      const schedule = make("a", "btn btn-ghost btn-small", "⏰ Schedule");
      schedule.href = `/account/schedules?question=${encodeURIComponent(data.question)}`;
      schedule.title = "Get this answer on a schedule, in your inbox";
      box.appendChild(schedule);
    }
    return box.childElementCount ? box : null;
  }

  function renderSql(sql) {
    const details = make("details", "sql");
    details.appendChild(make("summary", "", "Show SQL"));
    details.appendChild(make("pre", "sql", sql));
    const actions = make("div", "sql-actions");
    const copy = make("button", "btn btn-ghost btn-small", "Copy SQL");
    copy.type = "button";
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(sql);
        copy.textContent = "Copied";
      } catch (_) {
        copy.textContent = "Copy failed";
      }
      setTimeout(() => { copy.textContent = "Copy SQL"; }, 1500);
    });
    actions.appendChild(copy);
    details.appendChild(actions);
    return details;
  }

  function renderAnswer(card, data) {
    card.replaceChildren();
    const hasData = data.columns && data.columns.length && data.rows && data.rows.length;
    card.className = `msg-bot status-${data.status}${hasData || data.sql ? " wide" : ""}`;
    if (BADGES[data.status]) card.appendChild(make("span", `badge badge-${data.status}`, BADGES[data.status]));
    if (data.demo_mode && data.status === "answered") {
      const demo = make("span", "badge badge-demo", "Demo answer");
      demo.title = "Demo mode: this reuses the closest built-in example query, not an AI-written one.";
      card.appendChild(demo);
    }
    card.appendChild(make("p", "msg-answer", data.answer));

    if (data.assumptions && data.assumptions.length) {
      const list = make("ul", "assumptions");
      data.assumptions.forEach((a) => list.appendChild(make("li", "", a)));
      card.appendChild(list);
    }
    if (data.chart && data.rows && data.rows.length) {
      const box = make("div", "chart");
      if (window.PizzaChart.render(box, data.chart, data.columns, data.rows)) card.appendChild(box);
    }
    if (hasData) {
      card.appendChild(renderTable(data.columns, data.rows, data.truncated));
    }
    if (data.sql) card.appendChild(renderSql(data.sql));
    if (data.status === "answered") {
      const next = renderNextSteps(data);
      if (next) card.appendChild(next);
    }
    if (data.turn_id && data.status === "answered") card.appendChild(renderFeedback(data.turn_id));
    scrollDown();
  }

  // Thumbs up proposes the question + SQL as an example (an admin reviews it); thumbs down
  // (with an optional note) becomes an evaluation case.
  function renderFeedback(turnId) {
    const box = make("div", "feedback");
    const label = make("span", "feedback-label", "Was this right?");
    const up = make("button", "btn btn-ghost btn-small feedback-btn", "👍 Yes");
    const down = make("button", "btn btn-ghost btn-small feedback-btn", "👎 No");
    up.type = down.type = "button";
    up.setAttribute("aria-label", "Yes, this answer was right");
    down.setAttribute("aria-label", "No, this answer was wrong");
    box.append(label, up, down);

    async function send(rating, comment) {
      up.disabled = down.disabled = true;
      try {
        const res = await post("/api/feedback", { turn_id: turnId, rating, comment: comment || null });
        box.replaceChildren(make("span", "feedback-label", res.ok
          ? (rating === 1 ? "Thanks! This helps PizzaPulse learn." : "Thanks, we'll look into it.")
          : "Couldn't save your feedback. Please try again later."));
      } catch (_) {
        up.disabled = down.disabled = false;
      }
    }

    up.addEventListener("click", () => send(1));
    down.addEventListener("click", () => {
      const note = make("textarea", "feedback-note");
      note.rows = 2;
      note.maxLength = 500;
      note.placeholder = "What was wrong? (optional)";
      note.setAttribute("aria-label", "What was wrong with this answer");
      const submit = make("button", "btn btn-primary btn-small", "Send");
      submit.type = "button";
      submit.addEventListener("click", () => send(-1, note.value.trim()));
      box.replaceChildren(note, submit);
      note.focus();
    });
    return box;
  }

  function renderError(card, message) {
    card.replaceChildren();
    card.className = "msg-bot status-failed";
    card.appendChild(make("span", "badge badge-failed", BADGES.failed));
    card.appendChild(make("p", "msg-answer", message));
  }

  async function post(url, body) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify(body || {}),
    });
  }

  async function getJson(url) {
    const res = await fetch(url, { credentials: "same-origin" });
    if (!res.ok) throw new Error(String(res.status));
    return res.json();
  }

  // ---------------------------------------------------------------- history panel
  const panel = document.getElementById("history");
  const panelButton = document.getElementById("history-btn");
  const savedList = document.getElementById("saved-list");
  const conversationList = document.getElementById("conversation-list");

  function setPanel(open) {
    if (!panel) return;
    panel.hidden = !open;
    panelButton.setAttribute("aria-expanded", String(open));
    if (open) { setInbox(false); loadHistory(); }
  }

  function emptyItem(text) {
    return make("li", "history-empty", text);
  }

  async function loadHistory() {
    savedList.replaceChildren(emptyItem("Loading…"));
    conversationList.replaceChildren(emptyItem("Loading…"));
    try {
      const [saved, convs] = await Promise.all([getJson("/api/saved"), getJson("/api/conversations")]);
      renderSaved(saved.items);
      renderConversations(convs.items, convs.current);
    } catch (_) {
      savedList.replaceChildren(emptyItem("Couldn't load your history."));
      conversationList.replaceChildren();
    }
  }

  function renderSaved(items) {
    savedList.replaceChildren();
    if (!items.length) {
      savedList.appendChild(emptyItem("Nothing saved yet. Use “☆ Save question” under an answer."));
      return;
    }
    items.forEach((item) => {
      const li = make("li", "history-item");
      const open = make("button", "history-link", item.question);
      open.type = "button";
      open.addEventListener("click", () => { setPanel(false); if (!button.disabled) ask(item.question); });
      const remove = make("button", "history-remove", "×");
      remove.type = "button";
      remove.setAttribute("aria-label", `Remove saved question: ${item.question}`);
      remove.addEventListener("click", async () => {
        const res = await fetch(`/api/saved/${item.id}`, {
          method: "DELETE", credentials: "same-origin", headers: { "X-CSRF-Token": csrf },
        });
        if (res.ok) li.remove();
        if (!savedList.childElementCount) renderSaved([]);
      });
      li.append(open, remove);
      savedList.appendChild(li);
    });
  }

  const dateTime = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

  function renderConversations(items, current) {
    conversationList.replaceChildren();
    if (!items.length) {
      conversationList.appendChild(emptyItem("No conversations yet."));
      return;
    }
    items.forEach((c) => {
      const li = make("li", "history-item" + (c.id === current ? " current" : ""));
      const open = make("button", "history-link");
      open.type = "button";
      open.append(make("span", "history-title", c.title),
        make("span", "history-meta", `${dateTime.format(new Date(c.last_at))} · ${c.turns} question${c.turns === 1 ? "" : "s"}`));
      open.addEventListener("click", () => openConversation(c.id));
      li.appendChild(open);
      conversationList.appendChild(li);
    });
  }

  // Show a past conversation (questions and short answers; result rows are never stored) and
  // continue it, so follow-up questions see its turns.
  async function openConversation(id) {
    try {
      const data = await getJson(`/api/conversations/${encodeURIComponent(id)}`);
      const res = await post("/api/conversation/switch", { conversation_id: id });
      if (!res.ok) throw new Error(String(res.status));
      setPanel(false);
      messages.replaceChildren();
      data.turns.forEach((t) => {
        addUser(t.question);
        const row = make("div", "row bot");
        const avatar = make("div", "mini-avatar");
        avatar.appendChild(pizzaImg(26));
        const card = make("div", `msg-bot status-${t.status} past`);
        card.appendChild(make("p", "msg-answer", t.answer || "(no answer)"));
        const note = make("div", "past-note");
        note.append(make("span", "", `Answered ${dateTime.format(new Date(t.at))}.`));
        const again = make("button", "chip chip-small", "Ask again for the data");
        again.type = "button";
        again.addEventListener("click", () => { if (!button.disabled) ask(t.question); });
        note.appendChild(again);
        card.appendChild(note);
        row.append(avatar, card);
        messages.appendChild(row);
      });
      scrollDown();
      input.focus();
    } catch (_) {
      conversationList.prepend(emptyItem("Couldn't open that conversation."));
    }
  }

  if (panel && panelButton) {
    panelButton.addEventListener("click", () => setPanel(panel.hidden));
    document.getElementById("history-close").addEventListener("click", () => setPanel(false));
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !panel.hidden) setPanel(false);
    });
  }

  // ---------------------------------------------------------------- inbox (the bell)
  // Scheduled reports and alerts, written by the scheduler. Text only, shown with textContent.
  const inbox = document.getElementById("inbox");
  const inboxButton = document.getElementById("inbox-btn");
  const inboxCount = document.getElementById("inbox-count");
  const inboxList = document.getElementById("inbox-list");
  const INBOX_POLL_MS = 60000;
  const KIND_LABELS = { report: "Report", alert: "Alert", problem: "Needs attention" };

  function showCount(unread) {
    if (!inboxCount) return;
    inboxCount.hidden = !unread;
    inboxCount.textContent = unread > 9 ? "9+" : String(unread);
    inboxButton.setAttribute("aria-label", unread ? `Inbox, ${unread} unread` : "Inbox");
  }

  async function refreshInboxCount() {
    if (!inboxButton || document.visibilityState !== "visible") return;
    try {
      const data = await getJson("/api/inbox?count=1");
      inboxButton.hidden = !data.available;
      showCount(data.unread || 0);
    } catch (_) { /* keep the last count */ }
  }

  function setInbox(open) {
    if (!inbox) return;
    inbox.hidden = !open;
    inboxButton.setAttribute("aria-expanded", String(open));
    if (open) { setPanel(false); loadInbox(); }
  }

  async function loadInbox() {
    inboxList.replaceChildren(emptyItem("Loading…"));
    try {
      const data = await getJson("/api/inbox");
      showCount(data.unread || 0);
      renderInbox(data.items || []);
    } catch (_) {
      inboxList.replaceChildren(emptyItem("Couldn't load your inbox."));
    }
  }

  function renderInbox(items) {
    inboxList.replaceChildren();
    if (!items.length) {
      inboxList.appendChild(emptyItem("Nothing yet. Add a schedule or an alert, and results will appear here."));
      return;
    }
    items.forEach((n) => {
      const li = make("li", `inbox-item kind-${n.kind}${n.read ? "" : " unread"}`);
      const head = make("div", "inbox-head");
      head.append(make("span", `badge inbox-kind`, KIND_LABELS[n.kind] || n.kind),
        make("span", "history-meta", dateTime.format(new Date(n.created_at))));
      li.append(head, make("strong", "history-title", n.title), make("p", "inbox-body", n.body));
      if (n.sql) {
        const details = make("details", "sql");
        details.append(make("summary", "", "Show SQL"), make("pre", "sql", n.sql));
        li.appendChild(details);
      }
      if (!n.read) {
        li.addEventListener("click", async () => {
          if (!li.classList.contains("unread")) return;
          li.classList.remove("unread");
          const res = await post(`/api/inbox/${n.id}/read`);
          if (res.ok) showCount((await res.json()).unread || 0);
        });
      }
      inboxList.appendChild(li);
    });
  }

  if (inbox && inboxButton) {
    inboxButton.addEventListener("click", () => setInbox(inbox.hidden));
    document.getElementById("inbox-close").addEventListener("click", () => setInbox(false));
    document.getElementById("inbox-read-all").addEventListener("click", async () => {
      const res = await post("/api/inbox/read-all");
      if (res.ok) {
        showCount(0);
        inboxList.querySelectorAll(".unread").forEach((el) => el.classList.remove("unread"));
      }
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !inbox.hidden) setInbox(false);
    });
    document.addEventListener("visibilitychange", refreshInboxCount);
    refreshInboxCount();
    setInterval(refreshInboxCount, INBOX_POLL_MS);
  }

  async function ask(question) {
    addUser(question);
    const card = addThinking();
    button.disabled = true;
    try {
      // Streamed when the browser supports reading the body; the answer is the same either way.
      const streaming = typeof ReadableStream !== "undefined" && typeof TextDecoder !== "undefined";
      const res = await post(streaming ? "/api/chat/stream" : "/api/chat", { question });
      if (res.status === 401) {
        window.location.href = "/login";
        return;
      }
      const type = res.headers.get("Content-Type") || "";
      if (res.ok && res.body && type.startsWith("text/event-stream")) {
        let finished = false;
        await readEvents(res.body, {
          progress: (d) => setProgress(card, d.label),
          answer: (d) => { finished = true; renderAnswer(card, d); },
          error: (d) => { finished = true; renderError(card, d.message); },
        });
        if (!finished) renderError(card, "The connection was interrupted. Please try again.");
        return;
      }
      let data = null;
      try { data = await res.json(); } catch (_) { /* non-JSON error page */ }
      if (!res.ok) {
        renderError(card, (data && data.message) || `The server returned an error (${res.status}).`);
        return;
      }
      renderAnswer(card, data);
    } catch (_) {
      renderError(card, "Couldn't reach PizzaPulse. Check your connection and try again.");
    } finally {
      button.disabled = false;
      input.focus();
    }
  }

  function autosize() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 160) + "px";
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const question = input.value.trim();
    if (!question || button.disabled) return;
    input.value = "";
    autosize();
    ask(question);
  });

  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  input.addEventListener("input", autosize);

  document.querySelectorAll(".chip[data-question]").forEach((chip) => {
    chip.addEventListener("click", () => {
      if (!button.disabled) ask(chip.dataset.question);
    });
  });

  document.getElementById("new-chat").addEventListener("click", async () => {
    try {
      await post("/api/conversation/reset");
    } finally {
      window.location.reload();
    }
  });

  // Close the account menu when clicking anywhere else.
  const menu = document.querySelector("details.menu");
  if (menu) {
    document.addEventListener("click", (event) => {
      if (menu.open && !menu.contains(event.target)) menu.open = false;
    });
  }

  input.focus();
})();
