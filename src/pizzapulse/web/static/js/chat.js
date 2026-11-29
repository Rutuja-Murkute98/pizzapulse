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
    status.append(pizzaImg(22), dots);
    status.setAttribute("aria-label", "Looking that up");
    card.appendChild(status);
    row.append(avatar, card);
    messages.appendChild(row);
    scrollDown();
    return card;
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
    return details;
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

  async function ask(question) {
    addUser(question);
    const card = addThinking();
    button.disabled = true;
    try {
      const res = await post("/api/chat", { question });
      if (res.status === 401) {
        window.location.href = "/login";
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
