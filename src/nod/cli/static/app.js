// Browser side of `nod serve`: live refresh, actions (POST /api), modal dialogs, tabs, find, our
// select component, the board filter, kanban drag and drop and keyboard moves, copy buttons, the chat panel.
// No build step and no dependencies: this file is served as is.
"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const toast = $("#toast");
const token = $('meta[name="nod-token"]')?.content;
// status => the statuses an item may move to next, rendered by the server from its own rules
const transitions = JSON.parse($('meta[name="nod-transitions"]')?.content || "{}");
const allowed = (from, to) => (transitions[from] || []).includes(to);

// ---------- messages ----------
function say(text, kind = "error") {
  toast.textContent = text;
  toast.className = `on ${kind}`;
  clearTimeout(say.timer);
  say.timer = setTimeout(() => toast.classList.remove("on"), kind === "ok" ? 2500 : 7000);
}

// ---------- live refresh ----------
// Refetches the page every 1.5s and swaps it in when it changed. Items carry a
// view-transition-name, so the browser animates each one from its old place to its new one.
const states = () => new Map($$("[data-id][data-status]").map(e => [e.dataset.id, e.dataset.status]));
// the badge sits in the bar on top, which every swap renders anew
const online = on => {
  const badge = $("#live");
  if (!badge) return;
  badge.className = on ? "" : "off";
  badge.lastChild.textContent = on ? "live" : "offline";
};
let seen, dragging = null;
// never swap the page from under someone who is typing, has a dialog or a list open, or is dragging
// (the chat box is not one of those: the board should keep moving while you talk to the agent)
const busy = () => dragging || $("dialog[open], form[data-dirty], .select.open") || document.activeElement?.closest?.("form[data-action], #find, #filter");
// the same control in the next render, so keyboard focus survives a swap: by its id, or an item's link
const locate = el => {
  if (!el || !$(".page")?.contains(el)) return null;
  if (el.id) return `#${CSS.escape(el.id)}`;
  const item = el.matches(".item-link") && el.closest("[data-id]");
  return item ? `.${item.classList[0]}[data-id="${CSS.escape(item.dataset.id)}"] .item-link` : null;
};

async function tick(force) {
  try {
    const response = await fetch(location.href, {cache: "no-store"});
    if (!response.ok) throw new Error(response.status);
    const text = await response.text();
    online(true);
    // force: right after an action, so the page shows the outcome even when the text did not change
    if (!force && (text === seen || busy())) return;
    const next = new DOMParser().parseFromString(text, "text/html"), before = states();
    const swap = () => {
      // keyboard focus stays put; so does someone reading back in the agent log, the rest see its newest lines
      const focus = locate(document.activeElement);
      const log = $("pre.log"), back = log && log.scrollHeight - log.scrollTop - log.clientHeight > 24 ? log.scrollTop : null;
      $(".page").replaceWith(next.querySelector(".page"));
      document.title = next.title;
      enhance();
      if (back !== null && $("pre.log")) $("pre.log").scrollTop = back;
      if (focus) $(focus)?.focus({preventScroll: true});
    };
    // the first poll catches up quietly with whatever changed since the page was loaded
    if (seen === undefined || !document.startViewTransition) swap(); else await document.startViewTransition(swap).updateCallbackDone;
    if (seen !== undefined)
      for (const [id, status] of states())
        if (before.get(id) !== status) $$(`[data-id="${CSS.escape(id)}"][data-status]`).forEach(e => e.classList.add("changed"));
    seen = text;
  } catch { online(false); }
}
setInterval(tick, 1500);

// ---------- actions ----------
async function act(body) {
  try {
    const response = await fetch("/api", {
      method: "POST", headers: {"Content-Type": "application/json", "X-Nod-Token": token}, body: JSON.stringify(body),
    });
    const out = await response.json();
    if (!response.ok) { say(out.error || "Request failed"); return null; }
    return out;
  } catch { say("Server not reachable"); return null; }
}

const DONE_TEXT = {
  create: out => `Created ${out.identifier}`, update: () => "Saved", cycle: () => "Cycle saved", delegate: () => "Agent started",
  reply: () => "Reply sent: the lead routes it", hand: () => "Handed to the team", resume: () => "Sent: the agent resumes",
};

document.addEventListener("input", e => e.target.closest?.("form[data-action]")?.setAttribute("data-dirty", ""));
document.addEventListener("submit", async e => {
  const form = e.target.closest("form[data-action]");
  if (!form) return;
  e.preventDefault();
  const button = $("button.primary", form);
  button?.setAttribute("aria-busy", "true");
  const out = await act({action: form.dataset.action, identifier: form.dataset.id, ...Object.fromEntries(new FormData(form))});
  button?.removeAttribute("aria-busy");
  if (!out) return;  // the message is up; what was typed stays
  form.removeAttribute("data-dirty");
  say(DONE_TEXT[form.dataset.action](out), "ok");
  form.closest("dialog")?.close();
  // a page that sends you where you already are only needs a refresh, which keeps the open tab
  if (out.goto && out.goto !== location.pathname) location.href = out.goto; else await tick(true);
});
document.addEventListener("click", async e => {
  const move = e.target.closest?.("button[data-move]");
  if (move && await act({action: "update", identifier: move.dataset.id, status: move.dataset.move})) await tick(true);
});

// ---------- copy: a command to paste in a terminal, such as claude attach ----------
document.addEventListener("click", async e => {
  const button = e.target.closest?.("[data-copy]");
  if (!button) return;
  try { await navigator.clipboard.writeText(button.dataset.copy); say("Copied", "ok"); }
  catch { say("Copy failed: select the command and copy it"); }
});

// ---------- modal dialogs ----------
// status: what the new item starts in, when the dialog is opened from a board column's +
function openDialog(id, status) {
  const dialog = document.getElementById(id);
  if (!dialog || dialog.open) return;
  dialog.showModal();
  const select = status && $('select[name="status"]', dialog);
  if (select) { select.value = status; select.dispatchEvent(new Event("nod:sync")); }
  $("input:not([type=hidden]), textarea", dialog)?.focus();
}
document.addEventListener("click", e => {
  const opener = e.target.closest?.("[data-open]");
  if (opener) return openDialog(opener.dataset.open, opener.dataset.newStatus);
  if (e.target.closest?.("[data-close]")) return e.target.closest("dialog").close();
  if (e.target.matches?.("dialog.modal")) e.target.close();  // a click on the backdrop lands on the dialog itself
});
// closing throws away what was typed, so the next open starts clean
document.addEventListener("close", e => {
  const form = $("form", e.target);
  if (!form) return;
  form.reset();
  form.removeAttribute("data-dirty");
  $$("select", form).forEach(s => s.dispatchEvent(new Event("nod:sync")));
}, true);

// ---------- one key shortcuts: N new item, E edit the item, / find, C chat ----------
// not while a field has the keys, nor one of our lists, which jump to what you type
const typing = e => e.metaKey || e.ctrlKey || e.altKey || $("dialog[open]") || e.target.closest?.("input, textarea, select, .select-button, [role=listbox]");
const KEYS = {n: () => openDialog("new-item"), e: () => openDialog("edit-item"), "/": () => $("#find")?.focus()};
document.addEventListener("keydown", e => {
  const run = KEYS[e.key.toLowerCase()];
  if (run && !typing(e)) { e.preventDefault(); run(); }
});

// ---------- tabs: the item page shows one panel at a time, and the address names it (#history) ----------
function showTab() {
  const tabs = $$('[role="tab"]');
  if (!tabs.length) return;
  const chosen = tabs.find(tab => tab.hash === location.hash) || tabs[0];
  for (const tab of tabs) {
    tab.setAttribute("aria-selected", String(tab === chosen));
    tab.tabIndex = tab === chosen ? 0 : -1;
    document.getElementById(tab.getAttribute("aria-controls")).hidden = tab !== chosen;
  }
  $$("pre.log").forEach(log => { log.scrollTop = log.scrollHeight; });  // the newest output in view
}
addEventListener("hashchange", showTab);
document.addEventListener("click", e => {
  const tab = e.target.closest?.('[role="tab"]');
  if (!tab || e.metaKey || e.ctrlKey || e.shiftKey) return;  // a modified click still opens it elsewhere
  e.preventDefault();
  history.replaceState(null, "", tab.hash);  // so Back leaves the page instead of stepping through its tabs
  showTab();
});
document.addEventListener("keydown", e => {
  const tab = e.target.closest?.('[role="tab"]'), step = {ArrowLeft: -1, ArrowRight: 1}[e.key];
  if (!tab || !step) return;
  e.preventDefault();
  const tabs = $$('[role="tab"]'), next = tabs[(tabs.indexOf(tab) + step + tabs.length) % tabs.length];
  next.focus();
  next.click();
});

// ---------- folded sections stay the way you left them, across refreshes and pages ----------
document.addEventListener("toggle", e => {
  if (e.target.matches?.("details[id]")) sessionStorage.setItem(`nod-open:${e.target.id}`, e.target.open ? "1" : "");
}, true);

// ---------- find: every item by id or title, fetched afresh each time the box gets focus ----------
let found = [], leaving = false;
const visit = id => { leaving = true; location.href = `/item/${encodeURIComponent(id)}`; };
document.addEventListener("focusin", async e => {
  if (e.target.id !== "find") return;
  try { found = (await (await fetch("/items.json", {cache: "no-store"})).json()).items; } catch { return; }
  $("#find-items")?.replaceChildren(...found.map(x => Object.assign(document.createElement("option"), {value: `${x.id} ${x.title}`})));
});
document.addEventListener("input", e => {
  const hit = e.target.id === "find" && found.find(x => `${x.id} ${x.title}` === e.target.value);
  if (hit) visit(hit.id);  // a suggestion was picked
});
document.addEventListener("keydown", e => {
  const box = e.target;
  if (box.id !== "find") return;
  if (e.key === "Escape" && !box.value) box.blur();
  if (e.key !== "Enter") return;
  e.preventDefault();
  // a turn later: a suggestion picked with this very Enter lands first, through the input event
  setTimeout(() => {
    const query = box.value.trim().toLowerCase();
    if (leaving || !query) return;
    const hit = found.find(x => x.id.toLowerCase() === query.split(/\s+/)[0])
      || found.find(x => `${x.id} ${x.title}`.toLowerCase().includes(query));
    if (hit) visit(hit.id); else say(`Nothing matches "${box.value.trim()}"`);
  });
});

// ---------- board filter: a card stays when every word typed is on it or names its module ----------
function applyFilter() {
  const box = $("#filter");
  if (!box) return;
  sessionStorage.setItem(`nod-filter:${location.pathname}`, box.value);
  const words = box.value.toLowerCase().split(/\s+/).filter(Boolean), whole = box.value.trim().toLowerCase();
  for (const card of $$(".kanban .note"))
    card.hidden = !words.every(word => `${card.textContent} ${card.dataset.module}`.toLowerCase().includes(word));
  for (const chip of $$("[data-filter]")) chip.setAttribute("aria-pressed", String(chip.dataset.filter.toLowerCase() === whole));
}
document.addEventListener("input", e => { if (e.target.id === "filter") applyFilter(); });
document.addEventListener("click", e => {
  const chip = e.target.closest?.("[data-filter]"), box = $("#filter");
  if (!chip || !box) return;
  box.value = box.value.trim().toLowerCase() === chip.dataset.filter.toLowerCase() ? "" : chip.dataset.filter;
  applyFilter();
});

// ---------- select ----------
// Every <select> is replaced on screen by a button and a listbox we draw ourselves. The native
// select stays in the form, hidden, and keeps the value, so forms and FormData work unchanged.
let selects = 0;
function enhanceSelects() {
  for (const select of $$("select:not([data-enhanced])")) {
    select.dataset.enhanced = "";
    select.hidden = true;
    const uid = `select-${++selects}`;
    const box = Object.assign(document.createElement("div"), {className: "select"});
    const button = Object.assign(document.createElement("button"), {type: "button", className: "select-button"});
    const list = Object.assign(document.createElement("ul"), {className: "select-list", hidden: true, id: uid});
    button.setAttribute("aria-haspopup", "listbox");
    button.setAttribute("aria-expanded", "false");
    button.setAttribute("aria-controls", uid);
    list.setAttribute("role", "listbox");
    const options = [...select.options].map((option, index) => {
      const item = Object.assign(document.createElement("li"), {id: `${uid}-${index}`, textContent: option.textContent});
      item.setAttribute("role", "option");
      list.append(item);
      return item;
    });
    const label = document.createElement("span");
    button.append(label);
    box.append(button, list);
    select.before(box);

    let active = 0, typed = "", typedAt = 0;
    const sync = () => {
      label.textContent = select.selectedOptions[0]?.textContent ?? "";
      options.forEach((item, index) => item.setAttribute("aria-selected", String(index === select.selectedIndex)));
    };
    const mark = index => {
      active = (index + options.length) % options.length;
      options.forEach((item, i) => item.classList.toggle("active", i === active));
      button.setAttribute("aria-activedescendant", options[active].id);
      options[active].scrollIntoView({block: "nearest"});
    };
    const open = () => {
      $$(".select.open").forEach(other => other !== box && other.dispatchEvent(new Event("nod:close")));
      list.hidden = false;
      box.classList.add("open");
      button.setAttribute("aria-expanded", "true");
      mark(Math.max(select.selectedIndex, 0));
    };
    const close = () => {
      list.hidden = true;
      box.classList.remove("open");
      button.setAttribute("aria-expanded", "false");
      button.removeAttribute("aria-activedescendant");
    };
    const choose = index => {
      if (index !== select.selectedIndex) {
        select.selectedIndex = index;
        select.dispatchEvent(new Event("input", {bubbles: true}));
        select.dispatchEvent(new Event("change", {bubbles: true}));
      }
      sync();
      close();
      button.focus();
    };

    button.addEventListener("click", () => (list.hidden ? open() : close()));
    button.addEventListener("keydown", e => {
      const isOpen = !list.hidden;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (isOpen) mark(active + (e.key === "ArrowDown" ? 1 : -1)); else open();
      } else if (e.key === "Home" && isOpen) { e.preventDefault(); mark(0); }
      else if (e.key === "End" && isOpen) { e.preventDefault(); mark(options.length - 1); }
      else if ((e.key === "Enter" || e.key === " ") && isOpen) { e.preventDefault(); choose(active); }
      else if (e.key === "Escape" && isOpen) { e.preventDefault(); e.stopPropagation(); close(); }  // not the dialog around it
      else if (e.key === "Tab" && isOpen) close();
      else if (e.key.length === 1 && e.key !== " " && !e.metaKey && !e.ctrlKey) {
        // type to jump: letters typed within half a second build one prefix
        const now = Date.now();
        typed = (now - typedAt > 500 ? "" : typed) + e.key.toLowerCase();
        typedAt = now;
        const hit = options.findIndex(item => item.textContent.toLowerCase().startsWith(typed));
        if (hit >= 0) { if (isOpen) mark(hit); else choose(hit); }
      }
    });
    list.addEventListener("mousedown", e => e.preventDefault());  // focus stays on the button
    list.addEventListener("mousemove", e => { const i = options.indexOf(e.target.closest("li")); if (i >= 0 && i !== active) mark(i); });
    list.addEventListener("click", e => {
      e.preventDefault();  // the list sits inside the field's <label>; without this the click reopens it
      const index = options.indexOf(e.target.closest("li"));
      if (index >= 0) choose(index);
    });
    box.addEventListener("nod:close", close);
    select.addEventListener("nod:sync", sync);
    sync();
  }
}
document.addEventListener("click", e => $$(".select.open").forEach(box => box.contains(e.target) || box.dispatchEvent(new Event("nod:close"))));

// What the server renders comes back the way it was left: selects drawn, the chosen tab, folded
// sections, the board filter. Runs on load and after every swap.
function enhance() {
  enhanceSelects();
  showTab();
  for (const fold of $$("details[id]")) fold.open = sessionStorage.getItem(`nod-open:${fold.id}`) === "1";
  const box = $("#filter");
  if (box) { box.value = sessionStorage.getItem(`nod-filter:${location.pathname}`) || ""; applyFilter(); }
}

// ---------- kanban: drop a card on a column to move it there ----------
// The columns a card may not go to are dimmed while it is dragged; the server still has the last word.
const column = e => e.target.closest?.(".col[data-status]");
const clear = () => $$(".col.over, .col.no").forEach(c => c.classList.remove("over", "no"));
document.addEventListener("dragstart", e => {
  const card = e.target.closest?.(".kanban .note");
  if (!card) return;
  dragging = card.dataset.id;
  e.dataTransfer.setData("text/plain", dragging);
  e.dataTransfer.effectAllowed = "move";
  card.classList.add("dragging");
  $$(".col[data-status]").forEach(c => c.classList.toggle("no", c.dataset.status !== card.dataset.status && !allowed(card.dataset.status, c.dataset.status)));
});
document.addEventListener("dragend", () => { dragging = null; clear(); $$(".note.dragging").forEach(c => c.classList.remove("dragging")); });
document.addEventListener("dragover", e => {
  const col = column(e);
  if (!col || !dragging) return;
  e.preventDefault();
  $$(".col.over").forEach(c => c !== col && c.classList.remove("over"));
  col.classList.add("over");
});
document.addEventListener("drop", async e => {
  const col = column(e);
  if (!col) return;
  e.preventDefault();
  const id = e.dataTransfer.getData("text/plain"), card = $(`.kanban .note[data-id="${CSS.escape(id)}"]`);
  dragging = null;
  clear();
  if (!card || card.dataset.status === col.dataset.status) return;
  // an allowed move shows at once; the refresh after the answer puts the card where the server says
  if (allowed(card.dataset.status, col.dataset.status)) $(".body", col).prepend(card);
  await act({action: "update", identifier: id, status: col.dataset.status});
  await tick(true);
});

// ---------- kanban by keyboard: Shift+Arrow moves the focused card to the next column it may go to ----------
document.addEventListener("keydown", async e => {
  const card = e.target.closest?.(".kanban .note"), step = {ArrowLeft: -1, ArrowRight: 1}[e.key];
  if (!card || !step || !e.shiftKey) return;
  e.preventDefault();
  const columns = $$(".col[data-status]").map(c => c.dataset.status), id = card.dataset.id;
  let i = columns.indexOf(card.dataset.status) + step;
  while (columns[i] && !allowed(card.dataset.status, columns[i])) i += step;
  if (!columns[i]) return say(`${id} cannot move further that way`);
  if (await act({action: "update", identifier: id, status: columns[i]})) await tick(true);  // focus follows the card
});

// ---------- chat: a panel that talks to the agent command behind `nod serve --chat` ----------
// The server runs the command once per message and keeps the transcript; this side sends and polls.
if ($('meta[name="nod-chat"]')) {
  const el = (tag, props = {}, ...children) => { const node = Object.assign(document.createElement(tag), props); node.append(...children); return node; };
  const toggle = el("button", {id: "chat-toggle", type: "button", className: "primary"}, "Chat", el("kbd", {}, "C"));
  const log = el("div", {id: "chat-log"});
  log.setAttribute("role", "log");
  log.setAttribute("aria-live", "polite");
  const input = el("textarea", {rows: 2, placeholder: "Ask the agent, Enter to send"});
  input.setAttribute("aria-label", "Message to the agent");
  const send = el("button", {type: "submit", className: "primary"}, "Send");
  const stop = el("button", {type: "button", hidden: true}, "Stop");
  const fresh = el("button", {type: "button"}, "New chat");
  const shut = el("button", {type: "button", className: "x"}, "×");
  shut.setAttribute("aria-label", "Close chat");
  const form = el("form", {id: "chat-form"}, input, el("div", {className: "form-foot"}, stop, send));
  const panel = el("aside", {id: "chat", hidden: true}, el("header", {}, el("h3", {}, "Agent chat"), el("span", {}, fresh, shut)), log, form);
  panel.setAttribute("aria-label", "Agent chat");
  document.body.append(toggle, panel);

  let shown = 0, running = false, timer;
  const working = el("div", {className: "msg working", hidden: true}, "working");
  log.append(working);
  const show = open => {
    panel.hidden = !open;
    toggle.hidden = open;
    sessionStorage.setItem("nod-chat", open ? "open" : "");
    if (open) { input.focus(); log.scrollTop = log.scrollHeight; }
  };
  async function pull() {
    clearTimeout(timer);
    try {
      const state = await (await fetch(`/chat?after=${shown}`, {cache: "no-store"})).json();
      if (state.total < shown) { $$(".msg:not(.working)", log).forEach(m => m.remove()); shown = 0; return pull(); }  // a new chat began
      const stick = log.scrollHeight - log.scrollTop - log.clientHeight < 60;
      for (const message of state.messages) working.before(el("div", {className: `msg ${message.role}`}, message.text));
      shown = state.total;
      running = state.running;
      working.hidden = stop.hidden = !running;
      send.hidden = running;
      if (stick) log.scrollTop = log.scrollHeight;
    } catch { /* the live badge already says the server is gone */ }
    if (running || !panel.hidden) timer = setTimeout(pull, running ? 600 : 3000);
  }
  form.addEventListener("submit", async e => {
    e.preventDefault();
    const message = input.value.trim();
    if (!message || running) return;
    if (await act({action: "chat", message, viewing: location.pathname})) { input.value = ""; log.scrollTop = log.scrollHeight; await pull(); }
  });
  input.addEventListener("keydown", e => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
  });
  stop.addEventListener("click", async () => { await act({action: "chat_stop"}); pull(); });
  fresh.addEventListener("click", async () => { await act({action: "chat_reset"}); pull(); input.focus(); });
  toggle.addEventListener("click", () => { show(true); pull(); });
  shut.addEventListener("click", () => show(false));
  KEYS.c = () => { show(true); pull(); };
  document.addEventListener("keydown", e => { if (e.key === "Escape" && !panel.hidden && panel.contains(e.target)) show(false); });
  show(sessionStorage.getItem("nod-chat") === "open");  // stays open while you move between pages
  pull();
}

enhance();
