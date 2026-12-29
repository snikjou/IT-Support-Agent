"use strict";

// Everything from the model or a document goes into the page as text, never as markup or links.

const $ = (id) => document.getElementById(id);
const INLINE = /(\*\*[^*]+\*\*|`[^`]+`|\ue000\d+\ue001)/;
const PRIORITIES = [[1, "low"], [2, "normal"], [3, "high"]];

let me = null;
let conversationId = null;
let busy = false;
let pendingCard = false;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(label, onClick, type = "button") {
  const node = element("button", label);
  node.type = type;
  if (onClick) node.addEventListener("click", onClick);
  return node;
}

function link(source, label) {
  const node = element("a", label);
  node.href = source.url;
  node.target = "_blank";
  node.rel = "noopener";
  node.title = source.name;
  return node;
}

function inline(parent, text, sources) {
  for (const part of text.split(INLINE)) {
    if (!part) continue;
    if (part.length > 4 && part.startsWith("**") && part.endsWith("**")) {
      const strong = element("strong");
      inline(strong, part.slice(2, -2), sources);
      parent.append(strong);
    } else if (part.length > 2 && part.startsWith("`") && part.endsWith("`")) {
      parent.append(element("code", part.slice(1, -1).replace(/\ue000\d+\ue001/g, "")));
    } else if (/^\ue000\d+\ue001$/.test(part)) {
      const number = part.slice(1, -1);
      const source = sources[Number(number) - 1];
      if (source) parent.append(link(source, `[${number}]`));
    } else {
      parent.append(document.createTextNode(part));
    }
  }
}

// Paragraphs, headings, lists, code blocks, bold and inline code: what the agent writes.
function markdown(parent, text, sources) {
  let list = null;
  let code = null;
  let paragraph = null;
  for (const line of text.split("\n")) {
    const trimmed = line.trim();
    if (code) {
      if (trimmed.startsWith("```")) code = null;
      else code.append(`${line}\n`);
      continue;
    }
    const item = /^(?:([-*])|(\d+)[.)])\s+(.*)$/.exec(trimmed);
    const heading = /^#{1,6}\s+(.*)$/.exec(trimmed);
    if (trimmed.startsWith("```")) {
      const pre = element("pre");
      code = element("code");
      pre.append(code);
      parent.append(pre);
      list = paragraph = null;
    } else if (item) {
      const tag = item[1] ? "UL" : "OL";
      if (!list || list.tagName !== tag) {
        list = element(tag.toLowerCase());
        if (tag === "OL") list.start = Number(item[2]);
        parent.append(list);
      }
      const entry = element("li");
      inline(entry, item[3], sources);
      list.append(entry);
      paragraph = null;
    } else if (heading) {
      const title = element("h3");
      inline(title, heading[1], sources);
      parent.append(title);
      list = paragraph = null;
    } else if (!trimmed) {
      list = paragraph = null;
    } else {
      if (paragraph) paragraph.append(element("br"));
      else {
        paragraph = element("p");
        parent.append(paragraph);
        list = null;
      }
      inline(paragraph, trimmed, sources);
    }
  }
}

function addSources(parent, title, sources) {
  if (!sources.length) return;
  const box = element("div", undefined, "sources");
  box.append(element("h3", title));
  const list = element("ol");
  for (const source of sources) {
    const entry = element("li");
    entry.append(link(source, source.name));
    list.append(entry);
  }
  box.append(list);
  parent.append(box);
}

function append(node) {
  $("log").append(node);
  node.scrollIntoView({ block: "nearest" });
}

function update() {
  $("send").disabled = busy || pendingCard;
  $("new").disabled = busy;
  $("message").placeholder = pendingCard
    ? "Confirm, edit or cancel the ticket above first"
    : "Ask a question or report a problem";
}

function setBusy(value, message = "") {
  busy = value;
  $("status").textContent = message;
  update();
}

function showSignIn() {
  $("chat").hidden = true;
  $("account").hidden = true;
  $("signin").hidden = false;
}

async function api(path, body) {
  const options = { method: "GET", headers: {} };
  if (body !== undefined) {
    options.method = "POST";
    options.headers = { "Content-Type": "application/json", "X-CSRF-Token": me.csrfToken };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (response.ok) return data;
  if (response.status === 401) showSignIn();
  const detail = typeof data.detail === "string" ? data.detail : "The request failed.";
  throw Object.assign(new Error(detail), { status: response.status });
}

function showAnswer(data) {
  if (data.notice || data.reply) {
    const node = element("article", undefined, "assistant");
    if (data.notice) node.append(element("p", data.notice, "notice"));
    markdown(node, data.reply, data.sources);
    addSources(node, "Sources", data.sources);
    addSources(node, "Documents searched", data.searched);
    append(node);
  }
  pendingCard = Boolean(data.card);
  if (data.card) showCard(data.card);
  update();
}

function showError(error) {
  append(element("p", error.message, "error"));
}

function closeCard(node) {
  node.querySelector(".actions")?.remove();
  node.classList.add("done");
}

async function decide(node, card, action, ticket) {
  // Disabled at once, so a double click sends one request.
  const controls = node.querySelectorAll("button, input, textarea, select");
  for (const control of controls) control.disabled = true;
  setBusy(true, action === "confirm" ? "Creating the ticket…" : "Working…");
  try {
    const body = { conversationId, ticket };
    const data = await api(`/api/cards/${encodeURIComponent(card.id)}/${action}`, body);
    closeCard(node);
    showAnswer(data);
  } catch (error) {
    showError(error);
    if (error.status === 409) {
      // The proposal is gone, so the message box is the way forward.
      closeCard(node);
      pendingCard = false;
    } else {
      for (const control of controls) control.disabled = false;
    }
  } finally {
    setBusy(false);
  }
}

function field(form, label, control, value) {
  const wrapper = element("label", label);
  control.value = value;
  control.required = true;
  wrapper.append(control);
  form.append(wrapper);
  return control;
}

function editCard(node, card) {
  const view = [...node.children];
  const form = element("form");
  const title = field(form, "Title", element("input"), card.title);
  title.maxLength = 200;
  const body = field(form, "Description", element("textarea"), card.body);
  body.maxLength = 5000;
  body.rows = 6;
  const select = element("select");
  for (const [value, name] of PRIORITIES) {
    const option = element("option", name);
    option.value = value;
    select.append(option);
  }
  const priority = field(form, "Priority", select, card.priorityId);
  form.append(element("p", `Requester: ${card.requester}`, "meta"));
  const actions = element("div", undefined, "actions");
  actions.append(
    button("Review changes", null, "submit"),
    button("Back", () => node.replaceChildren(...view)),
  );
  form.append(actions);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    decide(node, card, "edit", {
      title: title.value,
      body: body.value,
      priorityId: Number(priority.value),
    });
  });
  node.replaceChildren(element("h2", "Edit the ticket"), form);
}

function showCard(card) {
  const node = element("article", undefined, "card");
  node.append(element("h2", "Create this ticket?"));
  const fields = element("dl");
  const rows = [
    ["Title", card.title],
    ["Description", card.body],
    ["Priority", card.priority],
    ["Requester", card.requester],
  ];
  for (const [name, value] of rows) fields.append(element("dt", name), element("dd", value));
  const actions = element("div", undefined, "actions");
  actions.append(
    button("Confirm", () => decide(node, card, "confirm")),
    button("Edit", () => editCard(node, card)),
    button("Cancel", () => decide(node, card, "cancel")),
  );
  node.append(fields, actions);
  append(node);
}

async function send(event) {
  event.preventDefault();
  const message = $("message").value.trim();
  if (!message || busy || pendingCard) return;
  setBusy(true, "Thinking…");
  try {
    if (!conversationId) {
      conversationId = (await api("/api/conversations", {})).conversationId;
      $("conversation").textContent = conversationId;
    }
    const sent = element("article", undefined, "user");
    sent.append(element("p", message));
    append(sent);
    $("message").value = "";
    showAnswer(await api("/api/chat", { conversationId, message }));
  } catch (error) {
    showError(error);
    $("message").value ||= message;
  } finally {
    setBusy(false);
  }
}

function newConversation() {
  conversationId = null;
  pendingCard = false;
  $("conversation").textContent = "none yet";
  $("log").replaceChildren();
  update();
}

async function logout() {
  try {
    location.assign((await api("/auth/logout", {})).url);
  } catch (error) {
    showError(error);
  }
}

async function start() {
  $("form").addEventListener("submit", send);
  $("new").addEventListener("click", newConversation);
  $("logout").addEventListener("click", logout);
  $("message").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      $("form").requestSubmit();
    }
  });
  try {
    me = await api("/api/me");
  } catch (error) {
    if (error.status !== 401) $("status").textContent = error.message;
    return;
  }
  $("user").textContent = me.name;
  $("account").hidden = false;
  $("chat").hidden = false;
  if (!me.ticketing) {
    append(element("p", "Ticket tools are turned off in this deployment.", "meta"));
  }
}

start();
