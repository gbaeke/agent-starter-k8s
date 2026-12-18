// The UI only talks to the BFF (/api/...). It never calls the agent directly.
let current = null;          // the chat on screen
const running = new Set();   // chats this page is sending a message in; others stay usable meanwhile
let following = null;        // {id} of the chat whose answer we wait for after reopening it (followAnswer)
let opening = 0;             // the latest openChat call: an older one that answers late is ignored

// Name, description and sample questions come from the agent's Agent Card (GET /api/agent).
let AGENT = { name: "Weather agent", description: "", examples: [], service: "weather-agent", max_chars: 4000 };

const $ = id => document.getElementById(id);
const thread = $("thread");
const escape = s => String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// The one place where HTML enters the page. Callers build it from fixed markup, escape() and md() (DOMPurify);
// keeping the sink here means the security scan (make scan) checks every other line for innerHTML & co.
function html(markup) {
  const t = document.createElement("template");
  t.innerHTML = markup;  // nosemgrep: javascript.browser.security.insecure-document-method.insecure-document-method, javascript.browser.security.insecure-innerhtml.insecure-innerhtml
  return t.content;
}

// Markdown → safe HTML. If the libraries didn't load (offline), fall back to plain text.
function md(text) {
  if (window.marked && window.DOMPurify) return DOMPurify.sanitize(marked.parse(text, { gfm: true, breaks: true }));
  return escape(text).replace(/\n/g, "<br>");
}

// Every BFF error has the same shape: {"error": {"code", "message"}}.
async function api(path, options = {}) {
  const res = await fetch(path, options);
  if (res.ok) return res.status === 204 ? null : res;
  let message = `Request failed (${res.status}).`;
  try { message = (await res.json()).error?.message || message; } catch { /* not JSON */ }
  throw new Error(message);
}
const getJSON = async (path, options) => (await api(path, options)).json();

function scrollDown() { const m = $("messages"); m.scrollTop = m.scrollHeight; }
function setHeader(title, id) { $("title").textContent = title || "New chat"; $("meta").textContent = id ? id.slice(0, 8) : ""; }
const errorHtml = text => `<span class="error">${escape(text)}</span>`;

function showSamples() {
  const initial = escape(AGENT.name.charAt(0) || "A");
  thread.replaceChildren(html(`<div class="empty"><div class="logo">${initial}</div><h2>${escape(AGENT.name)}</h2>
    <p>${escape(AGENT.description || "Ask a question to start.")}</p><div class="samples">` +
    AGENT.examples.map((q, i) => `<button type="button" data-sample="${i}">${escape(q)}</button>`).join("") +
    `</div></div>`));
  thread.querySelectorAll("[data-sample]").forEach(b => b.addEventListener("click", () => send(AGENT.examples[+b.dataset.sample])));
}

async function loadAgent() {
  try { AGENT = { ...AGENT, ...(await getJSON("/api/agent")) }; } catch { /* keep the defaults */ }
  $("agent-name").textContent = AGENT.name;
  $("logo").textContent = AGENT.name.charAt(0) || "A";
  $("text").placeholder = "Message " + AGENT.name;
  $("text").maxLength = AGENT.max_chars;
  document.title = AGENT.name;
}

function addRow(role, markup) {
  const row = document.createElement("div");
  row.className = "row " + role;
  row.replaceChildren(html(role === "agent"
    ? `<div class="avatar" aria-hidden="true">${escape(AGENT.name.charAt(0) || "A")}</div><div class="bubble"></div>`
    : `<div class="bubble"></div><div class="avatar" aria-hidden="true">You</div>`));
  const bubble = row.querySelector(".bubble");
  if (markup !== undefined) bubble.replaceChildren(html(markup));
  thread.appendChild(row); scrollDown();
  return bubble;
}
const userRow = text => { const b = addRow("user"); b.textContent = text; };

// --- Steps: what the agent did, one line each ------------------------------------------------
const ICONS = { thinking: "…", skill: "📖", tool_call: "🔧", tool_result: "✓" };
const WRITING = "Writing the answer…";

function stepItem(text, step = {}) {
  const li = document.createElement("li");
  const failed = step.step === "tool_result" && step.ok === false;
  li.className = [step.step || "", step.step === "tool_result" ? (failed ? "fail" : "ok") : ""].join(" ");
  const args = step.step === "tool_call" && step.args && Object.keys(step.args).length
    ? ` <code>${escape(step.tool)}(${escape(Object.entries(step.args).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(", "))})</code>` : "";
  li.replaceChildren(html(`<span class="ico">${failed ? "✕" : (ICONS[step.step] || "•")}</span><span>${escape(text)}${args}</span>`));
  return li;
}

// An agent answer: a step list above the Markdown answer. The list starts closed: while working,
// the summary line with the spinner shows the current step, and the full list is one click away.
function agentBubble(steps = [], answer = "", working = false) {
  const bubble = addRow("agent", `<details class="steps"><summary></summary><ol></ol></details>
    <div class="answer md">${md(answer)}</div>`);
  const view = {
    bubble, count: 0, ol: bubble.querySelector("ol"), details: bubble.querySelector("details"),
    summary: bubble.querySelector("summary"), answer: bubble.querySelector(".answer"),
    // The line next to the spinner says what happens now: a finished step ("Got the weather…") means
    // the agent moves on, so it shows "Writing the answer…" instead of a past-tense step.
    add(text, step = {}) { this.ol.appendChild(stepItem(text, step)); this.count++;
      if (working) this.label(step.step === "tool_result" ? WRITING : text, true); },
    writing() { if (working) this.label(WRITING, true); },
    label(text, spinning) { this.summary.replaceChildren(html((spinning ? `<span class="spinner"></span>` : "") + `<span>${escape(text)}</span>`)); },
    close() { working = false; this.details.open = false; this.details.hidden = !this.count; this.label(`${this.count} step${this.count === 1 ? "" : "s"}`); },
  };
  steps.forEach(text => view.add(text));
  if (working) view.label("Sending…", true); else view.close();
  return view;
}

async function loadChats() {
  let chats = [];
  try { chats = await getJSON("/api/chats"); } catch (err) { $("chats").replaceChildren(html(`<div class="no-chats">${escape(err.message)}</div>`)); return; }
  const list = $("chats");
  list.replaceChildren(...(chats.length ? [] : [html(`<div class="no-chats">No chats yet.</div>`)]));
  for (const c of chats) {
    const div = document.createElement("div");
    div.className = "chat" + (c.id === current ? " active" : "");
    div.title = c.id;
    div.replaceChildren(html(`<span>${escape(c.title)}</span><button class="del" type="button" aria-label="Delete chat">×</button>`));
    div.addEventListener("click", () => openChat(c.id));
    div.querySelector(".del").addEventListener("click", e => { e.stopPropagation(); deleteChat(c.id); });
    list.appendChild(div);
    if (c.id === current) setHeader(c.title, c.id);
  }
}

// Deletes the chat in the BFF and, through the BFF, the agent's checkpoints and A2A tasks.
async function deleteChat(id) {
  try { await api(`/api/chats/${id}`, { method: "DELETE" }); }
  catch (err) { addRow("agent", errorHtml(`Could not delete the chat: ${err.message}`)); return; }
  if (id === current) { current = null; following = null; updateBusy(); setHeader(); showSamples(); }
  await loadChats();
}

async function newChat() {
  const chat = await getJSON("/api/chats", { method: "POST" });
  current = chat.id; following = null; updateBusy(); setHeader(chat.title, chat.id); showSamples();
  document.body.classList.remove("drawer");
  await loadChats(); $("text").focus();
  return chat.id;
}

const RENDER = {
  user: m => userRow(m.text),
  agent: m => agentBubble(m.data?.steps || [], m.text),
  approval: m => approvalCard(m.text, m.data || {}, m.data?.decision),  // decided, or still open
  error: m => addRow("agent", errorHtml(m.text)),
};

async function openChat(id) {
  const seq = ++opening;
  let chat;
  try { chat = await getJSON(`/api/chats/${id}`); } catch (err) { addRow("agent", errorHtml(err.message)); return; }
  if (seq !== opening) return;  // another chat was opened meanwhile
  current = id; following = null; updateBusy();  // followAnswer below marks it again if still answering
  setHeader(chat.title, id);
  thread.replaceChildren();
  if (!chat.messages.length) showSamples();
  chat.messages.forEach(m => (RENDER[m.role] || RENDER.agent)(m));
  if (chat.answering) followAnswer(id);
  document.body.classList.remove("drawer");
  await loadChats();
}

// The chat is still answering in the BFF (e.g. this page was reloaded mid-answer): show that, and
// reopen the chat once the answer is saved.
const FOLLOW_MS = 2000;
function followAnswer(id) {
  agentBubble([], "", true).writing();
  const token = following = { id };
  updateBusy();
  const poll = async () => {
    if (following !== token) return;  // the user opened another chat (or this one again: a new poll took over)
    let answering = false;
    try { answering = (await getJSON(`/api/chats/${id}`)).answering; } catch { /* reopening shows the error */ }
    if (following !== token) return;
    if (answering) return setTimeout(poll, FOLLOW_MS);
    following = null; updateBusy();
    openChat(id);
  };
  setTimeout(poll, FOLLOW_MS);
}

// Read the BFF's Server-Sent Events and call onEvent for each.
async function readEvents(res, onEvent) {
  const reader = res.body.getReader(), decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    const events = buffer.split("\n\n");
    buffer = events.pop();
    events.filter(e => e.startsWith("data: ")).forEach(e => onEvent(JSON.parse(e.slice(6))));
  }
}

// `decision` is set when the text answers an approval card: the card shows the choice,
// so no separate user bubble is added. The answer belongs to `chat`: it is drawn only while its bubble is on
// screen, so switching chats never puts it (or its approval card) in another chat. Reopening the chat later
// shows it from the BFF.
async function send(text, decision = false, chat = current) {
  text = (text ?? $("text").value).trim();
  if (!text || isBusy(chat)) return;
  try { if (!chat) chat = await newChat(); } catch (err) { addRow("agent", errorHtml(err.message)); return; }
  if (chat !== current) return;  // another chat was opened while this one was made: the text stays in the box
  if (thread.querySelector(".empty")) thread.replaceChildren();  // first message: hide the samples
  if (!decision) { $("text").value = ""; grow(); userRow(text); }
  running.add(chat); updateBusy();
  const view = agentBubble([], "", true);
  const shown = () => view.bubble.isConnected;
  let full = "", ended = false, failed = false;
  const handlers = {
    status: ev => view.add(ev.text, ev.step),
    token: ev => { if (!full) view.writing(); full += ev.text; view.answer.replaceChildren(html(md(full))); if (shown()) scrollDown(); },
    approval: ev => { ended = true; view.close(); if (!shown()) return;
      if (!full && !view.count) view.bubble.closest(".row").remove(); approvalCard(ev.text, ev, null, chat); },
    error: ev => { ended = failed = true; view.close(); view.answer.append(html(errorHtml(ev.message))); },
    done: () => { ended = true; view.close(); },
  };
  try {
    const res = await api(`/api/chats/${chat}/messages`, {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ text }) });
    await readEvents(res, ev => (handlers[ev.type] || (() => {}))(ev));
  } catch (err) {
    ended = failed = true; view.close(); view.answer.replaceChildren(html(errorHtml(err.message)));
  }
  if (!ended) { failed = true; view.close(); view.answer.replaceChildren(html(errorHtml(`No answer from the agent. Check kubectl logs deploy/${AGENT.service} -n weather.`))); }
  running.delete(chat); updateBusy();
  if (decision && failed && shown()) return openChat(chat);  // the card may wait again if the agent never got the decision
  loadChats();
}

// The proposed tool calls with their arguments. `decision` is "approved" / "rejected" for a card
// from history; null or undefined means it still waits, so it gets the buttons.
function approvalCard(text, data, decision, chat = current) {
  const actions = data.actions || (data.action ? [data.action] : []);
  const dl = args => { const rows = Object.entries(args || {}).map(([k, v]) =>
    `<dt>${escape(k)}</dt><dd>${escape(typeof v === "string" ? v : JSON.stringify(v))}</dd>`).join(""); return rows ? `<dl>${rows}</dl>` : ""; };
  const calls = actions.map(a => `<div class="call"><span class="tool">${escape(a.tool)}</span>${dl(a.args)}</div>`).join("");
  // d comes from the saved chat too: only these two values ever reach the markup.
  const decided = d => d === "approved" ? `<div class="decided approved">✓ Approved</div>` : `<div class="decided rejected">✕ Rejected</div>`;
  const card = addRow("agent", `<div class="approval${decision ? " done" : ""}">
      <div class="head">${decision ? "Proposed" : "Approval needed"}${actions.length > 1 ? ` · ${actions.length} calls` : ""}</div>
      ${decision ? "" : `<p>${escape(text)}</p>`}${calls}
      ${decision ? decided(decision) : `<div class="actions"><button class="btn primary" type="button" data-d="approve">Approve</button><button class="btn" type="button" data-d="reject">Reject</button></div>`}
    </div>`);
  card.querySelectorAll("[data-d]").forEach(b => b.addEventListener("click", () => {
    if (isBusy(chat)) return;
    const approve = b.dataset.d === "approve";
    card.querySelector(".actions").replaceWith(html(decided(approve ? "approved" : "rejected")));
    card.querySelector(".approval").classList.add("done");
    send(approve ? "approve" : "Rejected by the user.", true, chat);
  }));
}

const isBusy = chat => running.has(chat) || following?.id === chat;
function updateBusy() { $("sendbtn").disabled = isBusy(current); }
function grow() { const t = $("text"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 160) + "px"; }

$("composer").addEventListener("submit", e => { e.preventDefault(); send(); });
$("text").addEventListener("input", grow);
$("text").addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } });
$("new").addEventListener("click", () => newChat().catch(err => addRow("agent", errorHtml(err.message))));
$("menu").addEventListener("click", () => document.body.classList.toggle("drawer"));

loadAgent().then(() => { if (!thread.children.length || thread.querySelector(".empty")) showSamples(); });
showSamples();
loadChats();
