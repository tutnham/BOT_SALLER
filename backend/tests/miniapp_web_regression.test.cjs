"use strict";
// Isolated DOM-contract tests. No backend imports, database, network or dependencies.
// Run: node --test backend/tests/miniapp_web_regression.test.cjs
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../app/miniapp/web/app.js"), "utf8").replace(/boot\(\);\s*$/, "");
const labelsSource = fs.readFileSync(path.join(__dirname, "../app/miniapp/labels.py"), "utf8");
const labels = Object.fromEntries([...labelsSource.matchAll(/"([a-z_]+)": "([^"\n]*)"/g)].map((match) => [match[1], match[2]]));

function fixture(bridge) {
  let document;
  class Element {
    constructor(tag) {
      this.tagName = tag.toUpperCase(); this.children = []; this.attributes = {}; this.listeners = {};
      this.disabled = false; this.value = ""; this.parentNode = null; this._text = ""; this.className = "";
    }
    set textContent(value) { this._text = String(value); this.children = []; if (this.tagName === "TEXTAREA") this.value = String(value); }
    get textContent() { return this._text + this.children.map((child) => child.textContent).join(""); }
    setAttribute(key, value) {
      this.attributes[key] = String(value);
      if (key === "value") this.value = String(value);
      if (key === "class") this.className = String(value);
      if (key === "disabled") this.disabled = true;
      if (key === "checked") this.checked = true;
    }
    getAttribute(key) { return this.attributes[key] ?? null; }
    removeAttribute(key) { delete this.attributes[key]; }
    appendChild(child) {
      child.parentNode = this; this.children.push(child);
      if (this.tagName === "SELECT" && (this.children.length === 1 || child.getAttribute("selected") !== null)) this.value = child.value;
      return child;
    }
    replaceChildren(...children) { this.children.forEach((child) => { child.parentNode = null; }); this.children = []; this._text = ""; children.forEach((child) => this.appendChild(child)); }
    addEventListener(name, listener) { (this.listeners[name] ||= []).push(listener); }
    dispatch(name) { return Promise.all((this.listeners[name] || []).map((listener) => listener({ preventDefault() {}, target: this }))); }
    querySelectorAll(selector) {
      const names = selector.split(",").map((name) => name.trim());
      const match = (node) => names.some((name) => name.startsWith(".") ? node.className.split(" ").includes(name.slice(1)) : node.tagName === name.toUpperCase());
      return this.children.flatMap((node) => [...(match(node) ? [node] : []), ...node.querySelectorAll(selector)]);
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    get firstChild() { return this.children[0] || null; }
    get isConnected() { return this === document.body || Boolean(this.parentNode && this.parentNode.isConnected); }
    remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter((child) => child !== this); this.parentNode = null; }
    focus() { if (!this.disabled) document.activeElement = this; }
    showModal() { this.open = true; }
    close() { this.open = false; }
  }
  const nodes = {};
  document = { createElement: (tag) => new Element(tag), createTextNode: (text) => { const node = new Element("#text"); node.textContent = text; return node; }, getElementById: (id) => nodes[id], querySelector: () => null, documentElement: { style: { setProperty() {} } } };
  document.body = new Element("body"); document.activeElement = document.body;
  for (const id of ["view", "nav", "notice", "workspace"]) { nodes[id] = new Element("div"); document.body.appendChild(nodes[id]); }
  const location = { hash: "#/requests", search: "" };
  const window = { addEventListener() {}, ...(bridge ? { Telegram: { WebApp: bridge } } : {}) };
  const context = vm.createContext({ document, window, location, history: { pushState: (_, __, hash) => { location.hash = hash; }, replaceState: (_, __, hash) => { location.hash = hash; } }, URLSearchParams, Date, crypto: require("node:crypto").webcrypto, console, fetch: async () => { throw new Error("Unexpected network request"); } });
  vm.runInContext(source + "\n globalThis.app = { state, h, picker, show, run, detailOf, stableKey, decimalValue, requestAction, rfqEnabled, requestStatusFilterKeys, inlineDialog, popup, markDirty, markClean, syncBackButton, primaryNav, screenNew, screenRequests, screenRequestDetail, screenConversation, screenConversations, screenEmployees, screenPriceSources, screenBatches, purchaseForm, priceItems, parserStatusCard, go, render, SCREENS, refreshUnread, paintNavBadge, badgeText, wireUnreadRefresh, suggestedEmployeeOf, newRequestFromChat };", context);
  const app = context.app;
  app.state.me = { role: "employee", employee_id: 7, nav: [{ key: "requests" }], flags: { supplier_rfq_enabled: true }, labels, ui: labels };
  vm.runInContext('acceptedPath = "/requests";', context);
  const evaluate = (code) => vm.runInContext(code, context);
  const requests = [];
  const mockApi = (handler) => {
    context.fetch = async (url, options) => {
      const body = options.body ? JSON.parse(options.body) : undefined;
      requests.push({ url, method: options.method, body });
      const result = await handler(url.replace(/^\/miniapp/, ""), body, options.method);
      return { status: 200, ok: true, json: async () => result };
    };
  };
  return { app, context, evaluate, nodes, document, location, requests, mockApi };
}
const turn = () => new Promise((resolve) => setImmediate(resolve));
const normalized = (value) => JSON.parse(JSON.stringify(value));

 test("failed action announces its error without replacing form or enabling a permanently disabled button", async () => {
  const f = fixture();
  const text = f.app.h("textarea", { text: "unsent" });
  const disabled = f.app.h("button", { disabled: true });
  const enabled = f.app.h("button", {});
  f.app.show(f.app.h("div", {}, [text, disabled, enabled]));
  await f.app.run(async () => { throw new Error("Validation failed"); });
  assert.equal(text.value, "unsent"); assert.equal(text.isConnected, true);
  assert.equal(disabled.disabled, true); assert.equal(enabled.disabled, false);
  assert.match(f.nodes.notice.textContent, /Validation failed/); assert.match(f.nodes.notice.className, /error/);
  assert.equal(f.app.state.busy, false);
});

test("picker persists its real first option and an empty picker is disabled", () => {
  const f = fixture(); let selected;
  const node = f.app.picker([{ value: -1001, label: "Group" }], "", (value) => { selected = value; });
  assert.equal(node.value, "-1001"); assert.equal(selected, "-1001");
  assert.equal(f.app.picker([], "").disabled, true);
});

test("validation arrays are localized and money validation never converts through Number", () => {
  const f = fixture();
  const text = f.app.detailOf({ detail: [{ loc: ["body", "group_chat_id"], type: "missing" }] });
  assert.match(text, /Клиентская группа/); assert.match(text, /обязательное/);
  assert.equal(f.app.decimalValue("9007199254740993,25"), "9007199254740993.25");
  assert.throws(() => f.app.decimalValue("1e9"));
});

test("idempotency keys survive an unchanged retry and change with the payload", () => {
  const f = fixture(); const draft = {};
  const first = f.app.stableKey(draft, { text: "a" });
  assert.equal(f.app.stableKey(draft, { text: "a" }), first);
  assert.notEqual(f.app.stableKey(draft, { text: "b" }), first);
});

test("recheck cancellation never POSTs", async () => {
  const f = fixture(); f.evaluate("popup = (title, withInput, initial, resolve) => resolve(null); go = async () => {};");
  await f.app.requestAction("recheck", 42);
  assert.equal(f.requests.length, 0);
});

test("RFQ-disabled filters hide RFQ statuses", () => {
  const f = fixture();
  assert.equal(f.app.rfqEnabled(), true);
  f.app.state.me.flags.supplier_rfq_enabled = false;
  assert.equal(f.app.rfqEnabled(), false);
  assert.deepEqual(normalized(f.app.requestStatusFilterKeys()), ["open", "all", "priced", "closed", "cancelled"]);
});

test("RFQ-disabled bargain and recheck do not POST", async () => {
  const f = fixture();
  f.app.state.me.flags.supplier_rfq_enabled = false;
  await f.app.requestAction("bargain", 42);
  await f.app.requestAction("recheck", 42);
  assert.equal(f.requests.length, 0);
  assert.equal(f.nodes.notice.textContent, labels.rfq_disabled);
});

test("native dialog handles Escape and restores focus; Telegram popup receives button ID", async () => {
  let popupArguments;
  const f = fixture({ initData: "signed", showPopup: (options, callback) => { popupArguments = options; callback("ok"); } });
  const previous = f.app.h("button", {}); f.document.body.appendChild(previous); previous.focus();
  const result = new Promise((resolve) => f.app.inlineDialog("Delete?", false, "", resolve));
  const dialog = f.document.body.querySelector("dialog");
  assert.equal(dialog.open, true); assert.ok(dialog.getAttribute("aria-labelledby"));
  assert.equal(f.document.activeElement.textContent, labels.dismiss);
  await dialog.dispatch("cancel"); assert.equal(await result, null); assert.equal(f.document.activeElement, previous);
  assert.equal(await new Promise((resolve) => f.app.popup("Confirm", false, "", resolve)), true);
  assert.equal(popupArguments.message, "Confirm"); assert.equal(popupArguments.inputs, undefined);
  const textResult = new Promise((resolve) => f.app.popup("Text", true, "saved", resolve));
  assert.equal(f.document.body.querySelector("input").value, "saved");
  await f.document.body.querySelector("dialog").dispatch("cancel"); assert.equal(await textResult, null);
});

test("Telegram closing and BackButton use supported APIs", () => {
  const events = [];
  const f = fixture({ enableClosingConfirmation: () => events.push("dirty"), disableClosingConfirmation: () => events.push("clean"), BackButton: { show: () => events.push("show"), hide: () => events.push("hide") } });
  f.app.markDirty(); f.app.markClean(); f.app.syncBackButton("/requests/1"); f.app.syncBackButton("/requests");
  assert.deepEqual(events, ["dirty", "clean", "show", "hide"]);
});

test("dirty navigation cancellation neither changes route nor renders", async () => {
  const f = fixture(); f.app.markDirty(); f.evaluate('popup = (title, withInput, initial, resolve) => resolve(null); render = async () => { throw new Error("must not render"); };');
  await f.app.go("/new");
  assert.equal(f.location.hash, "#/requests"); assert.equal(f.app.state.dirty, true);
});

test("owner and employee primary navigation have exactly five short destinations", () => {
  const f = fixture(); assert.equal(f.app.primaryNav().length, 5);
  assert.deepEqual(normalized(f.app.primaryNav()), ["requests", "new", "conversations", "price", "more"]);
  f.app.state.me.role = "owner";
  assert.deepEqual(normalized(f.app.primaryNav()), ["home", "price", "requests", "conversations", "more"]);
});

test("new request uses the visible only group, retries with same key and opens a batch preview", async () => {
  const f = fixture(); let fail = true;
  f.mockApi((url, body) => {
    if (url === "/groups") return { items: [{ chat_id: -1001, title: "Group" }] };
    assert.equal(url, "/requests");
    if (fail) { fail = false; throw new Error("offline"); }
    return { kind: "batch", batch_id: 12 };
  });
  f.evaluate('go = async (path) => { globalThis.destination = path; };');
  await f.app.screenNew();
  const textarea = f.nodes.view.querySelector("textarea"); textarea.value = "Two positions"; await textarea.dispatch("input");
  const form = f.nodes.view.querySelector("form"); await form.dispatch("submit"); await turn();
  assert.equal(textarea.value, "Two positions");
  await form.dispatch("submit"); await turn();
  const posts = f.requests.filter((request) => request.method === "POST");
  assert.equal(posts.length, 2); assert.equal(posts[0].body.group_chat_id, -1001);
  assert.equal(posts[0].body.idempotency_key, posts[1].body.idempotency_key);
  assert.equal(f.context.destination, "/requests/batches/12");
});

test("owner creation selects active employees and only explicitly assigned groups", async () => {
  const f = fixture(); f.app.state.me.role = "owner";
  f.mockApi((url) => {
    if (url === "/employees") return { items: [{ id: 1, name: "Disabled", active: false }, { id: 2, name: "Active", active: true }] };
    assert.equal(url, "/employees/2/groups");
    return { items: [{ chat_id: -1, title: "Not assigned", assigned: false }, { chat_id: -2, title: "Assigned", assigned: true }] };
  });
  await f.app.screenNew();
  assert.equal(f.app.state.form["/new"].employee_id, "2");
  assert.equal(f.app.state.form["/new"].group_chat_id, "-2");
  assert.doesNotMatch(f.nodes.view.textContent, /Disabled|Not assigned/);
});

test("purchase form requires the final price and prefills it from the published selection", async () => {
  const f = fixture(); f.evaluate('popup = (title, withInput, initial, resolve) => resolve(null); go = async () => {};');
  f.mockApi(() => ({ bot_text: "Done" }));
  const context = { supplier_id: 5, supplier_name: "Техника Опт", purchase_unit_price: "100000.00", purchased_qty: 2 };
  const form = f.app.purchaseForm({ id: 9, client_price: "12000", qty: 2 }, { purchase_context: context }, [{ id: 5, name: "Техника Опт", active: true }]);
  f.app.show(form);
  const inputs = f.nodes.view.querySelectorAll("input");
  assert.equal(inputs[0].value, "2");
  assert.equal(inputs[1].value, "100000.00");
  assert.equal(f.nodes.view.querySelectorAll("select")[0].value, "5");
  await form.dispatch("submit"); await turn(); assert.equal(f.requests.length, 0);
  f.evaluate("popup = (title, withInput, initial, resolve) => resolve(true);");
  await form.dispatch("submit"); await turn();
  assert.equal(f.requests[0].url, "/miniapp/requests/9/deal");
  assert.deepEqual(f.requests[0].body, { final_price: "100000.00", purchased_qty: 2, supplier_id: 5 });
});

test("purchase form rejects a blank final price instead of defaulting to the client price", async () => {
  const f = fixture(); f.evaluate('popup = (title, withInput, initial, resolve) => resolve(true); go = async () => {};');
  f.mockApi(() => ({ bot_text: "Done" }));
  const form = f.app.purchaseForm({ id: 9, client_price: "12000", qty: 1 }, {}, []); f.app.show(form);
  const inputs = f.nodes.view.querySelectorAll("input");
  assert.equal(inputs[1].value, "");
  await form.dispatch("submit"); await turn();
  assert.equal(f.requests.length, 0);
  assert.match(f.nodes.notice.textContent, /Введите положительную цену/);
});

test("batch route is resolved before numeric request detail", async () => {
  const f = fixture();
  f.mockApi((url) => { assert.match(url, /^\/requests\/batches\?/); return { items: [], has_more: false }; });
  await f.app.screenRequests(["batches"]);
  assert.match(f.nodes.view.textContent, /Пакеты заявок/);
});

test("confirmed batch cannot be edited or sent again", async () => {
  const f = fixture();
  f.mockApi(() => ({ batch: { id: 7, status: "awaiting_quotes", version: 3 }, items: [{ id: 1, source_text: "Item", status: "open" }], stats: { recognized: 1, needs_review: 0, duplicates: 0 } }));
  await f.app.screenRequests(["batches", "7"]);
  assert.equal(f.nodes.view.querySelectorAll("form").length, 0);
  assert.equal(f.nodes.view.querySelectorAll("button").some((node) => node.textContent === labels.confirm_batch), false);
  assert.equal(f.nodes.view.querySelectorAll("button").some((node) => node.textContent === labels.cancel_batch), true);
});

test("saving one batch position preserves unsaved edits in another", async () => {
  const f = fixture();
  f.mockApi(() => ({ batch: { id: 7, status: "awaiting_confirmation", version: 3 }, items: [{ id: 1, source_text: "One", status: "open" }, { id: 2, source_text: "Two", status: "open" }], stats: {} }));
  f.evaluate('render = async () => screenRequests(["batches", "7"]);');
  await f.app.screenRequests(["batches", "7"]);
  const inputs = f.nodes.view.querySelectorAll("textarea");
  inputs[0].value = "First edited"; await inputs[0].dispatch("input");
  inputs[1].value = "Second edited"; await inputs[1].dispatch("input");
  const forms = f.nodes.view.querySelectorAll("form");
  assert.equal(forms[0].querySelector("button").getAttribute("type"), "button");
  await forms[0].dispatch("submit"); await turn();
  assert.equal(f.app.state.dirty, true);
  assert.equal(f.nodes.view.querySelectorAll("textarea")[1].value, "Second edited");
  const request = f.requests.find((item) => item.method === "POST");
  assert.deepEqual(request.body, { version: 3, source_text: "First edited" });
});

test("conversation refresh preserves unsent text and send dedupe key across failed retry", async () => {
  const f = fixture(); let fail = true;
  f.mockApi((url, body, method) => {
    if (method === "GET") return { items: [], has_more: false, chat: { chat_id: -1, title: "Client", active: true } };
    if (url.endsWith("/read")) return { last_read_message_id: 1 };
    if (fail) { fail = false; throw new Error("offline"); }
    return { delivery_status: "pending" };
  });
  f.evaluate('render = async () => screenConversation(["-1"]); popup = (title, withInput, initial, resolve) => resolve(true);');
  const replyForm = () => f.nodes.view.querySelectorAll("form").find((node) => !node.className.includes("ask-card"));
  await f.app.screenConversation(["-1"]);
  let text = replyForm().querySelector("textarea"); text.value = "Keep me"; await text.dispatch("input");
  await f.app.screenConversation(["-1"]); text = replyForm().querySelector("textarea"); assert.equal(text.value, "Keep me");
  await replyForm().dispatch("submit"); await turn();
  assert.equal(f.app.state.form["/conversations/-1"].uncertain, true);
  const retry = f.nodes.view.querySelectorAll("button").find((node) => node.textContent === labels.retry_same_message);
  await retry.dispatch("click"); await turn();
  const posts = f.requests.filter((request) => request.method === "POST" && !request.url.endsWith("/read"));
  assert.equal(posts.length, 2); assert.equal(posts[0].body.dedupe_key, posts[1].body.dedupe_key);
  assert.equal(replyForm().querySelector("textarea").value, "");
});

test("employee group save sends explicit checked chat IDs via PUT", async () => {
  const f = fixture(); f.app.state.me.role = "owner";
  f.mockApi((url, body, method) => method === "GET" ? { items: [{ chat_id: -10, title: "A", assigned: true }, { chat_id: -20, title: "B", assigned: false }] } : { ok: true });
  f.evaluate("render = async () => {};");
  await f.app.screenEmployees(["7", "groups"]);
  const checks = f.nodes.view.querySelectorAll("input"); checks[1].checked = true; await checks[1].dispatch("change");
  await f.nodes.view.querySelector("form").dispatch("submit"); await turn();
  const request = f.requests.find((item) => item.method === "PUT");
  assert.equal(request.url, "/miniapp/employees/7/groups"); assert.deepEqual(request.body, { chat_ids: [-10, -20] });
});

test("staff price rendering never exposes purchase source fields even if a payload leaks them", () => {
  const f = fixture();
  const node = f.app.priceItems(
    [{ title: "iPhone 15", our_price: "120000.00" }],
    false,
    [{ sku_key: "iphone 15", purchase: "100000.00", channel: "Техника Опт" }]
  );
  assert.match(node.textContent, /120 000/);
  assert.doesNotMatch(node.textContent, /100 000|Техника Опт/);
});

test("parser status card summarizes readiness in words, not raw diagnostics", () => {
  const f = fixture();
  const card = f.evaluate(`parserStatusCard(${JSON.stringify({
    ready: true, stale: true, unparsed_raw_prices: 4, stale_bound_channels: 2,
    details: { status: "ok", db: "ok", schema: "ok", stale: true },
  })})`);
  assert.match(card.textContent, /Парсер отвечает, но цены устарели/);
  assert.doesNotMatch(card.textContent, /db|schema|status/);
});

test("supplier-bot card collects a configured snapshot with a single click", async () => {
  const f = fixture(); f.app.state.me.role = "owner";
  f.mockApi((url, body, method) => {
    if (url === "/price/parser-status") return { ready: true, details: { status: "ok" }, stale_bound_channels: 0, unparsed_raw_prices: 0 };
    if (url === "/price/publish-channels") return { items: [] };
    if (url === "/price/channels") return { items: [] };
    if (url === "/price/supplier-bots") return { disabled: false, items: [{ source_key: "opt24", bot_title: "Техника Опт", feed_mode: "polling", enabled: true, peer_resolve_state: "resolved" }] };
    if (url === "/suppliers") return { items: [] };
    if (method === "POST" && url.endsWith("/collect")) return { outcome: "pending" };
    throw new Error("unexpected " + url);
  });
  f.evaluate("render = async () => screenPriceSources();");
  await f.app.screenPriceSources();
  const collect = f.nodes.view.querySelectorAll("button").find((node) => node.textContent === labels.collect_feed);
  await collect.dispatch("click"); await turn();
  assert.equal(f.requests.find((r) => r.method === "POST").url, "/miniapp/price/supplier-bots/opt24/collect");
});

test("parser action button on a request hits the /parser route and reports the outcome", async () => {
  const f = fixture();
  f.mockApi((url, body, method) => {
    if (method === "GET") return {
      request: { id: 5, status: "awaiting_answers", source_text: "iPhone", client_price: "120000", updated_at: null, status_label: "Ожидает ответов" },
      card: "card", quotes: [], deal: null, purchase_context: {},
      actions: [
        { key: "parser", label: "Проверить парсер" },
        { key: "deal", label: labels.deal },
        { key: "cancel", label: labels.cancel },
      ],
    };
    if (method === "POST" && url === "/requests/5/parser") return { outcome: "sent", bot_text: "Цена из парсера поставлена в очередь отправки клиенту." };
    throw new Error("unexpected " + url);
  });
  f.evaluate("render = async () => screenRequestDetail(['5']);");
  await f.app.screenRequestDetail(["5"]);
  const parser = f.nodes.view.querySelectorAll("button").find((n) => n.textContent === "Проверить парсер");
  await parser.dispatch("click"); await turn();
  assert.equal(f.requests.find((r) => r.method === "POST").url, "/miniapp/requests/5/parser");
});

test("source administration isolates a failed parser section from working channel sections", async () => {
  const f = fixture(); f.app.state.me.role = "owner";
  f.mockApi((url) => {
    if (url === "/price/parser-status") throw new Error("parser offline");
    if (url === "/price/publish-channels") return { items: [{ id: 1, chat_id: -1, title: "Publishing still works", active: true }] };
    return { items: [] };
  });
  await f.app.screenPriceSources();
  assert.match(f.nodes.view.textContent, /Publishing still works/);
  assert.match(f.nodes.view.textContent, /Нет связи/);
});

test("serialized renderer drops an obsolete screen after navigation", async () => {
  const f = fixture(); let finish;
  f.app.SCREENS.requests = async () => { await new Promise((resolve) => { finish = resolve; }); f.app.show(f.app.h("p", { text: "stale" })); };
  f.app.SCREENS.new = async () => f.app.show(f.app.h("p", { text: "new" }));
  const first = f.app.render(); f.location.hash = "#/new"; const second = f.app.render(); finish();
  await Promise.all([first, second]); assert.equal(f.nodes.view.textContent, "new");
});

test("all literal UI keys used by the client have server-provided labels", () => {
  const missing = [...source.matchAll(/U\("([a-z_]+)"\)/g)].map((match) => match[1]).filter((key) => !(key in labels));
  assert.deepEqual(missing, []);
});

test("unread badge paints the conversations tab only while the counter is positive", async () => {
  const f = fixture();
  f.mockApi(() => ({ total: 7, items: [{ chat_id: -1001, unread: 7 }] }));
  const tab = () => f.nodes.nav.children
    .find((node) => node.attributes["data-key"] === "conversations")
    .children.find((child) => child.tagName === "SPAN");
  await f.app.refreshUnread();
  assert.equal(f.app.state.unread, 7);
  assert.match(tab().className, /navbadge/);
  assert.equal(tab().textContent, "7");
  f.evaluate("state.unread = 120; paintNavBadge();");
  assert.equal(tab().textContent, "99+");
  f.evaluate("state.unread = 0; paintNavBadge();");
  assert.equal(tab(), undefined);
});

test("conversation rows carry their own counter and the page total feeds the badge", async () => {
  const f = fixture();
  f.mockApi(() => ({ items: [{ chat_id: -1001, title: "Client", active: true, message_count: 3, unread: 2, last_sent_at: null }], has_more: false, unread_total: 5 }));
  await f.app.screenConversations([]);
  assert.equal(f.app.state.unread, 5);
  const badges = f.nodes.view.querySelectorAll(".unread");
  assert.equal(badges.length, 1);
  assert.equal(badges[0].textContent, "2");
});

test("opening the latest page marks the conversation read once, paging back does not", async () => {
  const f = fixture();
  f.mockApi((url) => (url.endsWith("/read")
    ? { last_read_message_id: 10 }
    : { chat: { chat_id: -1001, title: "Client", active: true }, items: [], has_more: false }));
  await f.app.screenConversation(["-1001"]);
  await turn();
  assert.equal(f.requests.filter((request) => request.url.endsWith("/read")).length, 1);
  assert.equal(f.app.state.unread, 0);
  f.evaluate('state.pages["/conversations/-1001"] = { offset: 0, limit: 25, before: 12 };');
  await f.app.screenConversation(["-1001"]);
  await turn();
  assert.equal(f.requests.filter((request) => request.url.endsWith("/read")).length, 1);
});

test("unread wiring survives a document without addEventListener and registers when available", () => {
  const f = fixture();
  assert.doesNotThrow(() => f.app.wireUnreadRefresh());
  const events = [];
  f.document.addEventListener = (name) => events.push(name);
  f.document.hidden = false;
  f.app.wireUnreadRefresh();
  assert.deepEqual(events, ["visibilitychange"]);
});

test("conversation screen renders ask block and posts to /ask", async () => {
  const f = fixture();
  f.mockApi((url, body, method) => {
    if (url.endsWith("/read")) return { last_read_message_id: 1 };
    if (method === "POST" && url.endsWith("/ask")) return { bot_text: labels.ask_ok };
    return { items: [], has_more: false, chat: { chat_id: -1001, title: "Client", active: true } };
  });
  f.evaluate("render = async () => {};");
  await f.app.screenConversation(["-1001"]);
  assert.match(f.nodes.view.textContent, new RegExp(labels.ask_title));
  const askForm = f.nodes.view.querySelectorAll("form").find((node) => node.className.includes("ask-card"));
  assert.ok(askForm);
  const textarea = askForm.querySelector("textarea");
  textarea.value = "iPhone 15";
  textarea.dispatch("input");
  await askForm.dispatch("submit");
  await turn();
  const ask = f.requests.find((request) => request.method === "POST" && request.url.endsWith("/ask"));
  assert.ok(ask);
  assert.equal(ask.body.text, "iPhone 15");
});

test("new request keeps a prefilled group and says why an unassigned one was dropped", async () => {
  const f = fixture();
  f.app.state.form["/new"] = { source_text: "", group_chat_id: "-1001", employee_id: "" };
  f.mockApi(() => ({ items: [{ chat_id: -1002, title: "Other", active: true, assigned: true }] }));
  await f.app.screenNew();
  assert.equal(f.app.state.form["/new"].group_unassigned, "-1001");
  assert.match(f.nodes.view.textContent, new RegExp(labels.group_unassigned_hint));
});

test("supplier bots stay visible when ingest is off and edits use PATCH", async () => {
  const f = fixture();
  f.app.state.me.role = "owner";
  f.evaluate('render = async () => {}; popup = (title, withInput, initial, resolve) => resolve(true);');
  f.mockApi((url) => (url === "/price/supplier-bots"
    ? { items: [{ source_key: "live_bot", bot_title: "Price Bot", enabled: true, feed_mode: "live", peer_resolve_state: "unresolved" }], disabled: true, local_only: true }
    : { items: [{ id: 5, name: "Supplier", chat_id: -1001, title: "Chan", status: "active", supplier_id: 5 }] }));
  await f.app.screenPriceSources();
  assert.match(f.nodes.view.textContent, new RegExp(labels.supplier_bots_ingest_off));
  assert.match(f.nodes.view.textContent, /Price Bot/);
  const buttons = f.nodes.view.querySelectorAll("button");
  const toggle = buttons.find((node) => node.textContent === labels.toggle_off);
  await toggle.dispatch("click");
  await turn();
  const patched = f.requests.find((request) => request.method === "PATCH");
  assert.equal(patched.url, "/miniapp/price/supplier-bots/live_bot");
  assert.deepEqual(patched.body, { enabled: false });
  const resolve = buttons.find((node) => node.textContent === labels.resolve_peer);
  await resolve.dispatch("click");
  await turn();
  assert.ok(f.requests.some((request) => request.url.endsWith("/resolve-peer") && request.method === "POST"));
});

test("build price is a single entry living in the parser channels section", async () => {
  const f = fixture();
  f.app.state.me.role = "owner";
  f.evaluate('render = async () => {}; popup = (title, withInput, initial, resolve) => resolve(true);');
  f.mockApi(() => ({ items: [{ id: 41, title: "Chan", status: "active", channel_id: -1001 }] }));
  await f.app.screenPriceSources();
  const build = f.nodes.view.querySelectorAll("button").find((node) => node.textContent === labels.run_morning);
  assert.ok(build);
  await build.dispatch("click");
  await turn();
  assert.ok(f.requests.some((request) => request.url === "/miniapp/price/morning-price" && request.method === "POST"));
});

test("build price button survives a failed parser-channels list", async () => {
  const f = fixture();
  f.app.state.me.role = "owner";
  f.evaluate('render = async () => {}; popup = (title, withInput, initial, resolve) => resolve(true);');
  f.mockApi((url) => {
    if (url === "/price/channels") throw new Error("offline");
    return { items: [] };
  });
  await f.app.screenPriceSources();
  const build = f.nodes.view.querySelectorAll("button").filter((node) => node.textContent === labels.run_morning);
  assert.equal(build.length, 1);
  await build[0].dispatch("click");
  await turn();
  assert.ok(f.requests.some((request) => request.url === "/miniapp/price/morning-price" && request.method === "POST"));
});

test("conversation screen pins its header and action row above the feed", async () => {
  const f = fixture();
  f.mockApi((url) => (url.endsWith("/read")
    ? { last_read_message_id: 1 }
    : { items: [], has_more: false, chat: { chat_id: -1, title: "Client", active: true } }));
  f.evaluate("render = async () => {};");
  await f.app.screenConversation(["-1"]);
  const section = f.nodes.view.querySelectorAll("section")[0];
  assert.match(section.className, /(^|\s)chat(\s|$)/);
  const top = section.children[0];
  assert.equal(top.className, "screen-top");
  assert.deepEqual(top.children.map((node) => node.className), ["screen-header", "actions"]);
  assert.equal(section.children[1].className, "body");
});

test("transcript stamps carry the send time and nothing else", async () => {
  const f = fixture();
  const items = [
    { id: 1, direction: "outbound", text: "a", sent_at: "2026-12-03T06:36:00Z", delivery_status: "delivered" },
    { id: 2, direction: "outbound", text: "b", sent_at: "2026-12-03T06:37:00Z", delivery_status: "uncertain" },
    { id: 3, direction: "inbound", text: "c", sent_at: "2026-12-03T06:38:00Z" },
  ];
  f.mockApi((url) => (url.endsWith("/read")
    ? { last_read_message_id: 3 }
    : { items, has_more: false, chat: { chat_id: -1, title: "Client", active: true } }));
  f.evaluate("render = async () => {};");
  await f.app.screenConversation(["-1"]);
  const stamps = f.nodes.view.querySelectorAll("span").filter((node) => node.className === "stamp");
  assert.equal(stamps.length, 3);
  stamps.forEach((node) => assert.match(node.textContent, /^\d{2}\.\d{2}, \d{2}:\d{2}$/));
});

const overviewApi = (stats) => (url) => {
  if (url === "/stats") { if (!stats) throw new Error("stats offline"); return stats; }
  if (url.startsWith("/price/drafts")) return { items: [] };
  if (url.startsWith("/requests")) return { items: [] };
  if (url === "/price/parser-status") return { ready: true, stale: false, details: {} };
  if (url === "/dead-letters") return { inbox: [], outbox: [] };
  throw new Error("unexpected " + url);
};

test("owner overview opens with the day summary taken from /stats", async () => {
  const f = fixture();
  f.app.state.me.role = "owner";
  f.mockApi(overviewApi({
    chats_open: 3, requests_active: 4, requests_closed: 5, deals_today: 2, purchase_amount: "12500.50",
  }));
  await f.app.SCREENS.home();
  const grid = f.nodes.view.querySelector(".summary-grid");
  const card = f.nodes.view.querySelector(".stats");
  assert.equal(grid.children[0], card);
  const tiles = card.querySelectorAll(".stat");
  assert.equal(tiles.length, 4);
  assert.deepEqual(tiles.map((tile) => tile.children[0].textContent), ["3", "4", "5", "12 500,50 ₽"]);
  assert.deepEqual(tiles.map((tile) => tile.children[1].textContent),
    [labels.stat_chats, labels.stat_active, labels.stat_closed, labels.stat_purchased]);
  assert.equal(tiles[3].children[2].textContent, labels.stat_deals + ": 2");
});

test("a failed day summary isolates its error and keeps the other cards", async () => {
  const f = fixture();
  f.app.state.me.role = "owner";
  f.mockApi(overviewApi(null));
  await f.app.SCREENS.home();
  const errors = f.nodes.view.querySelectorAll(".section-error");
  assert.equal(errors.length, 1);
  assert.equal(errors[0].children[0].textContent, labels.stats_title);
  assert.equal(f.nodes.view.querySelectorAll(".card").length, 4);
});

const chatRow = (chatId) => ({
  chat_id: chatId, title: "Клиент", message_count: 1, unread: 0, last_sent_at: null,
});

test("conversation list opens on active chats and the closed chip changes the query", async () => {
  const f = fixture();
  f.mockApi((url) => ({
    items: [chatRow(-1001)],
    has_more: false, unread_total: 0,
  }));
  f.evaluate("render = async () => {};");
  await f.app.screenConversations([]);
  assert.match(f.requests[0].url, /\/conversations\?state=active/);
  assert.deepEqual(f.nodes.view.querySelectorAll("button")
    .filter((node) => node.getAttribute("aria-pressed") === "true").map((node) => node.textContent),
  [labels.chat_filter_active]);
  const chip = f.nodes.view.querySelectorAll("button").find((node) => node.textContent === labels.chat_filter_closed);
  await chip.dispatch("click");
  await turn();
  f.requests.length = 0;
  await f.app.screenConversations([]);
  assert.match(f.requests[0].url, /\/conversations\?state=closed/);
  assert.match(f.nodes.view.textContent, /Клиент/);
});

test("desktop window is fluid from 700px and the phone column stays fixed", () => {
  const css = fs.readFileSync(path.join(__dirname, "../app/miniapp/web/styles.css"), "utf8");
  assert.equal(css.includes("68ch"), false);
  assert.equal(css.includes("78ch"), false);
  assert.equal(css.includes("min-width: 1024px"), false);
  const desktop = css.slice(css.indexOf("@media (min-width: 700px)"));
  assert.match(desktop, /\.view\s*\{[^}]*max-width:\s*none/);
  assert.match(css, /@media \(max-width:\s*420px\)/);
  const base = css.slice(0, css.indexOf("@media"));
  assert.match(base, /\.nav\s*\{[^}]*position:\s*fixed/);
});

test("closing a conversation PATCHes the chat and a closed one offers a return", async () => {
  const f = fixture();
  let isClosed = false;
  f.mockApi((url, body, method) => {
    if (method === "PATCH") { isClosed = body.closed; return { chat_id: -1001, closed: isClosed }; }
    if (url.endsWith("/read")) return { last_read_message_id: 1 };
    return { items: [], has_more: false, chat: { chat_id: -1001, title: "Клиент", active: true, closed: isClosed } };
  });
  f.evaluate("render = async () => {}; popup = (title, withInput, initial, resolve) => resolve(true);");
  await f.app.screenConversation(["-1001"]);
  const buttons = () => f.nodes.view.querySelectorAll("button");
  await buttons().find((node) => node.textContent === labels.chat_close).dispatch("click");
  await turn();
  const closed = f.requests.find((request) => request.method === "PATCH");
  assert.equal(closed.url, "/miniapp/conversations/-1001");
  assert.deepEqual(closed.body, { closed: true });
  assert.match(f.nodes.notice.textContent, new RegExp(labels.chat_closed_ok));
  f.requests.length = 0;
  await f.app.screenConversation(["-1001"]);
  assert.equal(buttons().some((node) => node.textContent === labels.chat_close), false);
  await buttons().find((node) => node.textContent === labels.chat_reopen).dispatch("click");
  await turn();
  assert.deepEqual(f.requests.find((request) => request.method === "PATCH").body, { closed: false });
  assert.equal(isClosed, false);
});
