"use strict";

/* Тонкий клиент над /miniapp: подписи и флаги приходят с сервера. */

const bridge = typeof window !== "undefined" && window.Telegram ? window.Telegram.WebApp : null;

const state = {
  me: null,
  labels: null,
  ui: null,
  scope: "",
  form: {},
  busy: false,
  dirty: false,
  note: null,
  noteType: "success",
  pages: {},
  unread: 0,
  navActive: "",
};

const view = document.getElementById("view");
const navNode = document.getElementById("nav");

/* ---------------------------------------------------------------- labels */

function L(key) {
  const table = (state.me && state.me.labels) || state.labels;
  return table && table[key] ? table[key] : key;
}

function U(key) {
  const table = (state.me && state.me.ui) || state.ui;
  return table && table[key] ? table[key] : key;
}

/* ------------------------------------------------------------------- dom */

function h(tag, props, kids) {
  const node = document.createElement(tag);
  const attrs = props || {};
  Object.keys(attrs).forEach((key) => {
    const value = attrs[key];
    if (value === null || value === undefined || value === false) return;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = String(value);
    else if (key.slice(0, 2) === "on") node.addEventListener(key.slice(2).toLowerCase(), value);
    else node.setAttribute(key, value === true ? "" : String(value));
  });
  (kids || []).forEach((kid) => {
    if (kid === null || kid === undefined || kid === false) return;
    node.appendChild(typeof kid === "string" ? document.createTextNode(kid) : kid);
  });
  return node;
}

function show(node) {
  if (renderPath && (renderPath !== currentPath() || renderPending)) return;
  view.replaceChildren(node);
  updateNotice();
}

let noticeTimer = null;

function updateNotice() {
  const node = document.getElementById("notice");
  if (!node) return;
  if (noticeTimer && typeof clearTimeout === "function") clearTimeout(noticeTimer);
  noticeTimer = null;
  const error = state.noteType === "error";
  node.className = "banner " + (error ? "error" : "success");
  node.setAttribute("role", error ? "alert" : "status");
  node.setAttribute("data-dismissable", state.note ? "true" : "false");
  node.replaceChildren(...(state.note ? botNodes(state.note).map((part) =>
    typeof part === "string" ? document.createTextNode(part) : part) : []));
  node.onclick = state.note ? () => { state.note = null; updateNotice(); } : null;
  /* Ошибка остаётся: её нужно прочитать. */
  if (state.note && !error && typeof setTimeout === "function") {
    noticeTimer = setTimeout(() => { state.note = null; updateNotice(); }, 6000);
  }
}

function notify(message, type) {
  state.note = message;
  state.noteType = type || "success";
  updateNotice();
}

function stateNode(text) {
  return h("p", { class: "state", text: text });
}

function listOrEmpty(items, emptyText) {
  if (!items || !items.length) return stateNode(emptyText);
  return h("div", { class: "list" }, items);
}

function metaLine(values) {
  return values.filter((value) => value !== "" && value !== null && value !== undefined).join(" · ");
}

function timeOf(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  /* Локальная полная дата читается хуже «05.12, 14:32». */
  return date.toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function moneyOf(value) {
  /* Деньги из API — строка: здесь только вывод. */
  if (value === null || value === undefined) return "";
  const text = String(value);
  const parts = /^(-?)(\d+)(?:\.(\d{1,2}))?$/.exec(text);
  if (!parts) return text;
  const whole = parts[2].replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  const fraction = !parts[3] || parts[3] === "00" ? "" : "," + parts[3];
  return parts[1] + whole + fraction + " ₽";
}

function botNodes(text) {
  /* innerHTML запрещён: в строке бывают чужие имена, теги — белый список. */
  const source = String(text === null || text === undefined ? "" : text);
  const parts = source.split(/(<\/?[biuc]\b[^>]*>|<br\s*\/?>)/gi);
  const nodes = [];
  let bold = false;
  let italic = false;
  let mono = false;
  parts.forEach((part) => {
    if (!part) return;
    if (/^<br/i.test(part)) {
      nodes.push(document.createTextNode("\n"));
      return;
    }
    const open = /^<([biuc])\b/i.exec(part);
    const close = /^<\/([biuc])\b/i.exec(part);
    if (open || close) {
      const tag = (open || close)[1].toLowerCase();
      const value = Boolean(open);
      if (tag === "b") bold = value;
      else if (tag === "i") italic = value;
      else if (tag === "c") mono = value;
      return;
    }
    const className = [];
    if (bold) className.push("b");
    if (italic) className.push("i");
    if (mono) className.push("m");
    nodes.push(className.length ? h("span", { class: className.join(" ") }, [part]) : part);
  });
  return nodes;
}

function confOf(value) {
  /* REAL в БД — float32: без округления видно 0.9300000071525574. */
  if (value === null || value === undefined || value === "") return "";
  const num = Number(value);
  return Number.isFinite(num) ? num.toFixed(2) : String(value);
}

function screenNode(title, body, actions, cls) {
  const kids = Array.isArray(body) ? body : [body];
  const ready = Boolean(state.me);
  return h("section", { class: cls }, [
    h("div", { class: "screen-top" }, [
      h("header", { class: "screen-header" }, [
        h("div", {}, [
          ready ? h("p", { class: "eyebrow", text: U(state.me.role === "owner" ? "role_owner" : "role_employee") }) : null,
          h("h1", { class: "title", tabindex: "-1", text: title }),
        ]),
        ready ? button(L("refresh"), "ghost", () => { if (!state.busy) render(); }) : null,
      ]),
      actions && actions.length ? h("div", { class: "actions" }, actions) : null,
    ]),
    h("div", { class: "body" }, kids),
  ]);
}

function skeletonNode() {
  return h("div", { class: "skeleton", "aria-hidden": "true" }, [h("i"), h("i"), h("i"), h("i")]);
}

function sectionTitle(text) {
  return h("h2", { class: "title", text: text });
}

function field(labelText, control) {
  return h("label", { class: "field" }, [h("span", { text: labelText }), control]);
}

function input(type, value, onInput) {
  const node = h("input", { class: "input", type: type, value: value === undefined ? "" : value });
  node.addEventListener("input", () => {
    markDirty();
    node.removeAttribute("aria-invalid");
    if (onInput) onInput(node.value);
  });
  return node;
}

function area(value, onInput) {
  const node = h("textarea", { text: value || "" });
  node.addEventListener("input", () => {
    markDirty();
    node.removeAttribute("aria-invalid");
    if (onInput) onInput(node.value);
  });
  return node;
}

function picker(options, value, onChange) {
  const node = h(
    "select",
    {},
    options.map((option) =>
      h("option", { value: option.value, selected: String(option.value) === String(value) }, [
        option.label,
      ])
    )
  );
  if (!options.some((option) => String(option.value) === String(value)) && options.length) {
    node.value = String(options[0].value);
    if (onChange) onChange(node.value);
  }
  node.disabled = !options.length;
  node.addEventListener("change", () => {
    markDirty();
    if (onChange) onChange(node.value);
  });
  return node;
}

function button(label, style, onClick, disabled) {
  return h("button", { type: "button", class: style, onClick: onClick, disabled: disabled }, [label]);
}

function formCard(kids, label, action, disabled, formClass) {
  const submit = h("button", { type: "submit", class: "primary", text: label, disabled: disabled });
  const cardClass = "card form-card" + (formClass ? " " + formClass : "");
  return h("form", { class: cardClass, onSubmit: (event) => {
    event.preventDefault();
    if (!submit.disabled) run(action);
  } }, [...kids, submit]);
}

function pageFor(key) {
  if (!state.pages[key]) state.pages[key] = { offset: 0, limit: 25 };
  return state.pages[key];
}

function pager(page, hasMore) {
  return h("div", { class: "pagination", "aria-label": U("pagination") }, [
    button(U("previous"), "chip", () => { page.offset = Math.max(0, page.offset - page.limit); render(); }, page.offset === 0),
    h("span", { class: "meta", text: U("page") + " " + (Math.floor(page.offset / page.limit) + 1) }),
    button(U("next"), "chip", () => { page.offset += page.limit; render(); }, !hasMore),
  ]);
}

function stableKey(draft, payload) {
  const signature = JSON.stringify(payload);
  if (draft.signature !== signature || !draft.dedupeKey) {
    draft.signature = signature;
    draft.dedupeKey = "ui:" + (globalThis.crypto && crypto.randomUUID ? crypto.randomUUID() : Date.now() + ":" + Math.random().toString(36).slice(2));
  }
  return draft.dedupeKey;
}

/* Ошибка уже в полосе role="alert"; связываем её с контролом. */
function invalid(control, message) {
  if (control) {
    control.setAttribute("aria-invalid", "true");
    control.setAttribute("aria-describedby", "notice");
  }
  throw new Error(message);
}

function positiveId(value, control) {
  if (!/^\d+$/.test(String(value)) || !Number.isSafeInteger(Number(value)) || Number(value) <= 0) {
    return invalid(control, U("invalid_id"));
  }
  return Number(value);
}

function decimalValue(value, control) {
  const normalized = String(value).trim().replace(",", ".");
  if (!/^\d+(?:\.\d{1,2})?$/.test(normalized) || !/[1-9]/.test(normalized)) {
    return invalid(control, U("invalid_price"));
  }
  return normalized;
}

/* Неизвестный ключ остаётся как есть. */
function humanize(prefix, value) {
  const key = prefix + value;
  return U(key) === key ? String(value || U("unknown")) : U(key);
}

function humanStatus(value) { return humanize("status_", value); }
function kindOf(value) { return humanize("kind_", value); }

function activeItems(data) {
  return (data.items || []).filter((item) => item.active !== false);
}

function rfqEnabled() {
  return Boolean(state.me && state.me.flags && state.me.flags.supplier_rfq_enabled);
}

function requestStatusFilterKeys() {
  const core = ["open", "all", "priced", "closed", "cancelled"];
  if (!rfqEnabled()) return core;
  return ["open", "all", "awaiting_answers", "priced", "bargaining", "needs_recheck", "closed", "cancelled"];
}

/* ariaName короткий: имя кнопки не раздуто. */
function row(main, meta, onClick, ariaName, badge) {
  const props = { type: onClick ? "button" : null, class: "row", onClick: onClick };
  if (ariaName) props["aria-label"] = ariaName;
  return h(onClick ? "button" : "div", props, [
    h("span", { class: "main", text: main }),
    meta ? h("span", { class: "meta", "aria-hidden": ariaName ? "true" : null, text: meta }) : null,
    badge ? h("span", { class: "unread", text: badge }) : null,
  ]);
}

/* Черновик живёт по пути: ошибка сервера не стирает набранное. */
function draftFor(key, initial) {
  if (!state.form[key]) state.form[key] = initial;
  return state.form[key];
}

function dropDraft(key) {
  delete state.form[key];
}

function markDirty() {
  state.dirty = true;
  if (bridge && bridge.enableClosingConfirmation) {
    try {
      bridge.enableClosingConfirmation();
    } catch (err) {
      /* older clients ignore it */
    }
  }
}

function markClean() {
  state.dirty = false;
  if (bridge && bridge.disableClosingConfirmation) {
    try {
      bridge.disableClosingConfirmation();
    } catch (err) {
      /* ignored */
    }
  }
}

/* ------------------------------------------------------------------ http */

function DeniedError(message) {
  this.name = "Denied";
  this.message = message;
}
DeniedError.prototype = Object.create(Error.prototype);

function detailOf(payload) {
  if (!payload) return "";
  if (typeof payload === "string") return payload;
  if (typeof payload.detail === "string") return payload.detail;
  if (Array.isArray(payload.detail)) {
    return payload.detail.map((issue) => {
      const key = (issue.loc || []).filter((part) => part !== "body" && part !== "query").join(".");
      const labelKey = { group_chat_id: "client_group", employee_id: "employee", supplier_id: "supplier", final_price: "purchase_price", purchased_qty: "qty", client_unit_price: "client_price", source_text: "source_text", request_id: "request_number", chat_ids: "assigned_groups" }[key] || key;
      const reason = issue.type === "missing" ? U("required_field") : U("invalid_field");
      return (labelKey ? U(labelKey) + ": " : "") + reason;
    }).join("\n");
  }
  if (payload.detail && typeof payload.detail === "object") return detailOf(payload.detail);
  if (typeof payload.message === "string") return payload.message;
  if (payload.bot_text) return payload.bot_text;
  return "";
}

async function call(path, body, method) {
  const options = { credentials: "same-origin", headers: {} };
  options.method = method || (body === undefined ? "GET" : "POST");
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  /* Без таймаута запрос держит aria-busy и кнопки. */
  const aborter = typeof AbortController === "function" ? new AbortController() : null;
  const timer = aborter && typeof setTimeout === "function"
    ? setTimeout(() => aborter.abort(), options.method === "GET" ? 20000 : 30000)
    : null;
  if (aborter) options.signal = aborter.signal;
  try {
    let response;
    try {
      response = await fetch("/miniapp" + path, options);
    } catch (err) {
      const key = err && err.name === "AbortError" ? "timeout_error"
        : options.method === "GET" ? "network_error" : "network_action_error";
      const failure = new Error(U(key));
      failure.network = true;
      throw failure;
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch (err) {
      payload = null;
    }
    if (response.status === 401 || response.status === 403) {
      throw new DeniedError(detailOf(payload) || U("access_denied"));
    }
    if (!response.ok) {
      const failure = new Error(detailOf(payload) || U("error"));
      failure.status = response.status;
      throw failure;
    }
    return payload;
  } finally {
    if (timer && typeof clearTimeout === "function") clearTimeout(timer);
  }
}

const get = (path) => call(path, undefined, "GET");
const post = (path, body) => call(path, body === undefined ? {} : body, "POST");
const drop = (path) => call(path, undefined, "DELETE");
const patch = (path, body) => call(path, body === undefined ? {} : body, "PATCH");

async function run(action) {
  if (state.busy) return;
  state.busy = true;
  notify(null);
  const previousFocus = document.activeElement;
  const controls = Array.from(view.querySelectorAll("button, input, textarea, select"));
  const disabled = controls.map((node) => node.disabled);
  controls.forEach((node) => { node.disabled = true; });
  view.setAttribute("aria-busy", "true");
  try {
    await action();
  } catch (err) {
    notify((err && err.message) || U("error"), "error");
  } finally {
    state.busy = false;
    controls.forEach((node, index) => { if (node.isConnected) node.disabled = disabled[index]; });
    if (previousFocus && previousFocus.isConnected && !previousFocus.disabled) previousFocus.focus();
    view.removeAttribute("aria-busy");
    updateNotice();
  }
}

/* ---------------------------------------------------------------- dialogs
   prompt/confirm в Mini App не показываются: подтверждение — popup моста,
   без моста — полосой поверх экрана. */

let dialogSequence = 0;

function inlineDialog(title, withInput, initial, resolve) {
  const previous = document.activeElement;
  const titleId = "dialog-title-" + (++dialogSequence);
  /* Заголовок и есть подпись поля. */
  const control = withInput ? h("input", { class: "input", type: "text", value: initial || "", "aria-labelledby": titleId }) : null;
  const cancel = button(U("dismiss"), "ghost", () => finish(null));
  cancel.autofocus = !withInput;
  const dialog = h("dialog", { class: "dialog", "aria-labelledby": titleId }, [
    h("form", { onSubmit: (event) => { event.preventDefault(); finish(withInput ? control.value : true); } }, [
      h("h2", { id: titleId, class: "dialogtext", text: title }),
      control ? h("div", { class: "field" }, [control]) : null,
      h("div", { class: "actions" }, [cancel, h("button", { type: "submit", class: "primary", text: U("ok") })]),
    ]),
  ]);
  let finished = false;
  function finish(result) {
    if (finished) return;
    finished = true;
    dialog.close();
    dialog.remove();
    if (previous && previous.isConnected) previous.focus();
    resolve(result);
  }
  dialog.addEventListener("cancel", (event) => { event.preventDefault(); finish(null); });
  document.body.appendChild(dialog);
  dialog.showModal();
  (control || cancel).focus();
}

function popup(title, withInput, initial, resolve) {
  if (!withInput && bridge && bridge.showPopup && bridge.initData) {
    try {
      bridge.showPopup({
        message: title,
        buttons: [{ id: "dismiss", type: "cancel" }, { id: "ok", type: "default", text: U("ok") }],
      }, (buttonId) => resolve(buttonId === "ok" ? true : null));
      return;
    } catch (err) {
      /* Старые клиенты: нативный HTML dialog. */
    }
  }
  inlineDialog(title, withInput, initial, resolve);
}

const askText = (title, initial) => new Promise((resolve) => popup(title, true, initial || "", resolve));
const askConfirm = (title) => new Promise((resolve) => popup(title, false, "", resolve));

/* ---------------------------------------------------------------- bridge */

const THEME_VARS = {
  bg_color: "bg",
  secondary_bg_color: "surface",
  text_color: "text",
  hint_color: "hint",
  link_color: "link",
  button_color: "button",
  button_text_color: "button-text",
  section_separator_color: "separator",
  destructive_text_color: "danger",
};

function applyTheme() {
  const params = bridge && bridge.themeParams ? bridge.themeParams : {};
  Object.keys(THEME_VARS).forEach((key) => {
    if (params[key]) {
      document.documentElement.style.setProperty("--" + THEME_VARS[key], params[key]);
    }
  });
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta && params.bg_color) meta.setAttribute("content", params.bg_color);
  /* Родные виджеты берут тон из color-scheme. */
  document.documentElement.style.colorScheme =
    bridge && bridge.colorScheme === "dark" ? "dark" : "light";
}

function applyBridge() {
  applyTheme();
  if (!bridge) return;
  if (bridge.ready) bridge.ready();
  if (bridge.expand) bridge.expand();
  if (bridge.setHeaderColor) {
    try {
      const header = bridge.themeParams && bridge.themeParams.header_bg_color;
      if (header) bridge.setHeaderColor(header);
    } catch (err) {
      /* ignored */
    }
  }
  if (bridge.onEvent) {
    bridge.onEvent("themeChanged", applyTheme);
    bridge.onEvent("backButtonClicked", () => {
      if (!state.busy) go(parentPath(currentPath()));
    });
  }
}

function syncBackButton(path) {
  if (!bridge || parseFloat(bridge.version || "99") < 6.1) return;
  const bb = bridge.BackButton;
  if (!bb) return;
  try {
    if (path !== "/" + defaultScreen()) bb.show();
    else bb.hide();
  } catch (err) {}
}

/* ---------------------------------------------------------------- router */

function defaultScreen() {
  return state.me && state.me.role === "owner" ? "home" : "requests";
}

let acceptedPath = "";
let navigating = false;
let renderPath = "";
let renderPending = false;
let rendering = null;

function parentPath(path) {
  const parts = path.split("/").filter(Boolean);
  return parts.length > 1 ? "/" + parts.slice(0, -1).join("/") : "/" + defaultScreen();
}

async function go(path, note, fromHash) {
  if (navigating) return;
  navigating = true;
  try {
    if (path !== acceptedPath && state.dirty) {
      if (!(await askConfirm(U("unsaved")))) {
        if (fromHash) history.replaceState(null, "", "#" + acceptedPath);
        return;
      }
      state.form = {};
      markClean();
    }
    if (location.hash !== "#" + path) history.pushState(null, "", "#" + path);
    acceptedPath = path;
    // Свежие счётчики приходят в ответе списка и беседы — не дублируем запрос.
    if (path.indexOf("/conversations") !== 0) refreshUnread();
    notify(note === undefined ? null : note);
    await render();
  } finally {
    navigating = false;
  }
}

function currentPath() {
  const raw = (location.hash || "").replace(/^#/, "");
  return raw || "/" + defaultScreen();
}

function markActive(name) {
  Array.prototype.forEach.call(navNode.querySelectorAll(".navbtn"), (node) => {
    if (node.getAttribute("data-key") === name) node.setAttribute("aria-current", "page");
    else node.removeAttribute("aria-current");
  });
}

function primaryNav() {
  return state.me.role === "owner" ? ["home", "price", "requests", "conversations", "more"] : ["requests", "new", "conversations", "price", "more"];
}

function buildNav() {
  navNode.hidden = false;
  navNode.setAttribute("aria-label", U("navigation"));
  navNode.replaceChildren(...primaryNav().map((key) => h("button", {
    type: "button", class: "navbtn", "data-key": key,
    onClick: () => { if (!state.busy) go("/" + key); },
  }, key === "conversations" && state.unread > 0
    ? [U("nav_" + key), h("span", { class: "navbadge", text: badgeText(state.unread) })]
    : [U("nav_" + key)])));
}

function badgeText(count) {
  return count > 99 ? "99+" : String(count);
}

/* Бейдж «новые сообщения» — личная метка. */
function paintNavBadge() {
  buildNav();
  if (state.navActive) markActive(state.navActive);
}

async function refreshUnread() {
  try {
    const data = await get("/conversations/unread");
    state.unread = Number(data.total) || 0;
  } catch (err) {
    return;
  }
  paintNavBadge();
}

/* Мини-апп во вкладке Telegram: счётчик обновляем на возврате. */
function wireUnreadRefresh() {
  if (typeof document.addEventListener !== "function") return;
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshUnread(); });
}

async function render() {
  if (!state.me) return;
  renderPending = true;
  if (rendering) return rendering;
  rendering = (async () => {
    while (renderPending) {
      renderPending = false;
      renderPath = currentPath();
      const parts = renderPath.split("/").filter(Boolean);
      const name = SCREENS[parts[0]] ? parts[0] : defaultScreen();
      state.navActive = primaryNav().includes(name) ? name : "more";
      markActive(state.navActive);
      syncBackButton(renderPath);
      view.setAttribute("aria-busy", "true");
      /* Костяк только при смене пути. */
      if (!view.firstChild || view.getAttribute("data-path") !== renderPath) show(skeletonNode());
      try {
        await SCREENS[name](parts.slice(1));
      } catch (err) {
        if (renderPath === currentPath() && !renderPending) {
          notify((err && err.message) || U("error"), "error");
          // Не заменяем уже открытую форму при ошибке обновления.
          if (view.getAttribute("data-path") !== renderPath) show(screenNode(U("error_title"), stateNode(U("retry_hint")), [
            button(L("back"), "chip", () => go(parentPath(renderPath))),
          ]));
        }
      }
      if (renderPath === currentPath() && !renderPending) {
        const changed = view.getAttribute("data-path") !== renderPath;
        view.setAttribute("data-path", renderPath);
        /* Фокус на заголовок: AT читает экран сначала. */
        if (changed) {
          const title = view.querySelector("h1.title");
          if (title) title.focus();
        }
      }
      if (!state.busy) view.removeAttribute("aria-busy");
    }
    renderPath = "";
  })();
  try { await rendering; } finally { rendering = null; }
}

function renderDenied(message) {
  navNode.hidden = true;
  show(screenNode(U("denied_title"), h("div", { class: "card" }, [
    stateNode(message || U("access_denied")),
    stateNode(U("denied_help")),
  ]), []));
}

async function loadPublicLabels() {
  /* Подписи нужны до профиля: ошибка без сессии. */
  if (state.ui) return;
  try {
    const data = await call("/labels", undefined, "GET");
    state.labels = data.labels;
    state.ui = data.ui;
  } catch (err) {
    /* Без связи остаются ключи — экран читается. */
  }
}

/* -------------------------------------------------------------- screens */

const SCREENS = {
  home: screenHome,
  more: screenMore,
  requests: screenRequests,
  new: screenNew,
  conversations: screenConversations,
  pending: screenPending,
  pending_chats: screenPendingChats,
  price: screenPrice,
  reports: screenReports,
  suppliers: screenSuppliers,
  employees: screenEmployees,
  markups: screenMarkups,
  dlq: screenDlq,
  business: screenBusiness,
};

/* requests ------------------------------------------------------------ */

async function screenMore() {
  const primary = primaryNav();
  const items = (state.me.nav || []).filter((item) => !primary.includes(item.key));
  show(screenNode(U("nav_more"), listOrEmpty([
    row(U("batches"), U("batch_help"), () => go("/requests/batches"), U("batches")),
    ...items.map((item) => row(item.label, "", () => go("/" + item.key))),
  ], U("empty")), []));
}

function sectionError(title, result) {
  return h("div", { class: "section-error" }, [
    h("span", { class: "b", text: title }),
    h("span", { class: "meta", text: result.reason.message || U("error") }),
  ]);
}

function stat(label, value, note) {
  return h("div", { class: "stat" }, [
    h("b", { text: String(value) }),
    h("span", { text: label }),
    note ? h("span", { text: note }) : null,
  ]);
}

async function screenHome() {
  if (state.me.role !== "owner") return screenRequests([]);
  const results = await Promise.allSettled([
    get("/stats"),
    get("/price/drafts?limit=25&offset=0"), get("/requests?scope=all&status=open&limit=100&offset=0"),
    get("/price/parser-status"), get("/dead-letters"),
  ]);
  const blocks = [];
  const titles = [U("stats_title"), U("drafts"), U("needs_price"), U("parser"), L("dlq")];
  results.forEach((result, index) => {
    if (result.status === "rejected") { blocks.push(sectionError(titles[index], result)); return; }
    const data = result.value;
    if (index === 0) {
      blocks.push(h("div", { class: "card stats" }, [sectionTitle(titles[index]),
        h("div", { class: "stat-grid" }, [
          stat(U("stat_chats"), data.chats_open), stat(U("stat_active"), data.requests_active),
          stat(U("stat_closed"), data.requests_closed),
          stat(U("stat_purchased"), moneyOf(data.purchase_amount), U("stat_deals") + ": " + data.deals_today),
        ]),
      ]));
    } else if (index === 1) {
      const pending = (data.items || []).filter((item) => !["approved", "rejected", "published", "cancelled"].includes(item.status));
      blocks.push(h("div", { class: "card" }, [sectionTitle(titles[index]),
        h("p", { class: "meta", text: U("summary_window") }),
        listOrEmpty(pending.map((item) => row("#" + item.id, timeOf(item.created_at), () => go("/price/drafts/" + item.id))), U("empty")),
        button(U("all_drafts"), "chip", () => go("/price/drafts")),
      ]));
    } else if (index === 2) {
      const needing = (data.items || []).filter((item) => item.client_price === null || item.client_price === undefined);
      blocks.push(h("div", { class: "card" }, [sectionTitle(titles[index]),
        listOrEmpty(needing.slice(0, 8).map((item) => row(item.source_text, "#" + item.id, () => go("/requests/" + item.id))), U("empty")),
        button(U("nav_requests"), "chip", () => go("/requests")),
      ]));
    } else if (index === 3) blocks.push(parserStatusCard(data));
    else blocks.push(h("div", { class: "card" }, [sectionTitle(titles[index]),
      row(U("queue_inbox"), String((data.inbox || []).length)), row(U("queue_outbox"), String((data.outbox || []).length)),
      button(U("open"), "chip", () => go("/dlq")),
    ]));
  });
  show(screenNode(U("nav_home"), h("div", { class: "summary-grid" }, blocks), [button(L("new_request"), "primary", () => go("/new"))]));
}

async function screenRequests(parts) {
  if (parts[0] === "batches") return screenBatches(parts.slice(1));
  if (parts.length) return screenRequestDetail(parts);
  const page = pageFor("requests");
  const filters = draftFor("request-filters", { q: "", status: "open" });
  const scope = state.me.role === "owner" ? state.scope || "all" : "own";
  const query = new URLSearchParams({ scope, q: filters.q, status: filters.status, limit: page.limit, offset: page.offset });
  const data = await get("/requests?" + query);
  const search = h("input", { type: "search", class: "input", value: filters.q, placeholder: U("search_hint"), maxlength: 256 });
  search.addEventListener("input", () => { filters.q = search.value; });
  const status = picker(requestStatusFilterKeys().map((key) => ({ value: key, label: U("status_" + key) })), filters.status);
  // Фильтры не являются несохранённой бизнес-формой.
  status.addEventListener("change", () => { filters.status = status.value; markClean(); page.offset = 0; render(); });
  const filterForm = h("form", { class: "filters", onSubmit: (event) => { event.preventDefault(); page.offset = 0; render(); } }, [
    field(U("search"), search), field(U("status"), status), h("button", { class: "chip", type: "submit", text: U("find") }),
  ]);
  const rows = (data.items || []).map((item) => row(item.source_text,
    metaLine(["#" + item.id, item.status_label || humanStatus(item.status), moneyOf(item.client_price)]), () => go("/requests/" + item.id)));
  show(screenNode(L("requests"), [filterForm, listOrEmpty(rows, U("not_found")), pager(page, data.has_more)], [
    button(L("new_request"), "primary", () => go("/new")),
    button(U("batches"), "chip", () => go("/requests/batches")),
  ]));
}

async function screenBatches(parts) {
  if (!parts.length) {
    const page = pageFor("batches");
    const data = await get("/requests/batches?limit=" + page.limit + "&offset=" + page.offset);
    show(screenNode(U("batches"), [listOrEmpty((data.items || []).map((item) => row("#" + item.id,
      metaLine([humanStatus(item.status), U("positions") + ": " + item.items_total, U("employee") + ": " + item.employee_id, U("client_group") + ": " + item.group_chat_id]),
      () => go("/requests/batches/" + item.id))), U("empty")), pager(page, data.has_more)], [button(L("new_request"), "primary", () => go("/new"))]));
    return;
  }
  const id = positiveId(parts[0]);
  const data = await get("/requests/batches/" + id);
  const batch = data.batch;
  const editable = ["draft", "awaiting_confirmation"].includes(batch.status);
  const cancellable = !["published", "closed", "cancelled"].includes(batch.status);
  async function batchAction(suffix, body) {
    try {
      const result = await post("/requests/batches/" + id + suffix, { version: batch.version, ...body });
      const prefix = "/requests/batches/" + id + "/items/";
      if (suffix.startsWith("/items/")) dropDraft("/requests/batches/" + id + suffix);
      else Object.keys(state.form).filter((key) => key.startsWith(prefix)).forEach(dropDraft);
      if (Object.entries(state.form).some(([key, value]) => key.startsWith(prefix) && value.changed)) markDirty();
      else markClean();
      notify(detailOf(result) || U("saved"));
      await render();
    } catch (err) {
      if (err.status === 409) { await render(); throw new Error(U("version_conflict")); }
      throw err;
    }
  }
  const blocks = [h("div", { class: "card" }, [
    h("p", { class: "cardtext", text: metaLine(["#" + id, humanStatus(batch.status), U("version") + ": " + batch.version]) }),
    h("p", { class: "meta", text: metaLine([U("employee") + ": " + batch.employee_id, U("client_group") + ": " + batch.group_chat_id]) }),
    h("p", { class: "meta", text: U("batch_help") }),
  ])];
  (data.items || []).forEach((item) => {
    const key = "/requests/batches/" + id + "/items/" + item.id;
    const draft = draftFor(key, { source_text: item.source_text });
    const kids = [
      row(item.source_text, metaLine(["#" + item.id, item.status_label || humanStatus(item.status)]), () => go("/requests/" + item.id)),
      item.needs_review ? h("p", { class: "badge warning", text: U("needs_review") }) : null,
      item.duplicate_of || item.duplicate_of_id || item.is_duplicate ? h("p", { class: "badge warning", text: U("duplicate") + " " + (item.duplicate_of || item.duplicate_of_id || "") }) : null,
    ];
    if (editable && !["closed", "cancelled"].includes(item.status) && item.price_state !== "published") blocks.push(formCard([...kids, field(U("source_text"), area(draft.source_text, (value) => { draft.source_text = value; draft.changed = true; }))], U("save_position"), async () => {
      if (!draft.source_text.trim()) throw new Error(U("required_field"));
      await batchAction("/items/" + item.id, { source_text: draft.source_text });
    }));
    else blocks.push(h("div", { class: "card" }, kids));
  });
  if (data.stats) blocks.push(h("div", { class: "card" }, [sectionTitle(U("batch_stats")), structuredDetails(data.stats)]));
  show(screenNode(U("batch_preview"), blocks, [
    ...(editable ? [button(U("confirm_batch"), "primary", () => run(async () => {
      if (state.dirty) throw new Error(U("save_positions_first"));
      if (await askConfirm(U("confirm_batch_question"))) await batchAction("/confirm", {});
    }), !(data.items || []).length)] : []),
    ...(cancellable ? [button(U("cancel_batch"), "danger", () => run(async () => {
      if (await askConfirm(U("cancel_batch_question"))) await batchAction("/cancel", {});
    }))] : []),
    button(L("back"), "ghost", () => go("/requests/batches")),
  ]));
}

async function screenRequestDetail(parts) {
  const id = parts[0];
  const data = await get("/requests/" + id);
  const request = data.request;
  const terminal = ["closed", "cancelled"].includes(request.status);
  const quotes = data.quotes || [];
  const blocks = [
    h("div", { class: "card" }, [
      h("p", { class: "cardtext", text: request.source_text }),
      h("p", {
        class: "meta",
        text: metaLine([
          "#" + request.id,
          request.status_label,
          moneyOf(request.client_price),
          timeOf(request.updated_at),
        ]),
      }),
    ]),
    h("div", { class: "card" }, [h("p", { class: "cardtext", text: data.card })]),
    listOrEmpty(
      quotes.map((quote) =>
        row(
          metaLine([moneyOf(quote.price_final || quote.price_initial), quote.qty ? "x" + quote.qty : ""]),
          metaLine([
            quote.supplier_name || (quote.supplier_id ? "S" + quote.supplier_id : ""),
            U("source_" + quote.source) === "source_" + quote.source ? U("source_other") : U("source_" + quote.source),
            quote.status ? humanStatus(quote.status) : "",
            quote.confidence === null || quote.confidence === undefined ? "" : U("confidence") + ": " + confOf(quote.confidence),
          ])
        )
      ),
      U("empty")
    ),
  ];
  if (data.deal) {
    blocks.push(
      h("div", { class: "card" }, [
        h("p", {
          class: "cardtext",
          text: metaLine([U("purchase_recorded"), U("purchase_price") + ": " + moneyOf(data.deal.final_price),
            data.deal.purchased_qty != null ? U("qty") + ": " + data.deal.purchased_qty : "",
            data.deal.client_unit_price != null ? U("client_price") + ": " + moneyOf(data.deal.client_unit_price) : "",
            data.deal.supplier_name || (data.deal.supplier_id ? U("supplier") + " #" + data.deal.supplier_id : ""), timeOf(data.deal.closed_at)]),
        }),
      ])
    );
  }
  if (!terminal && parts[1] === "setprice") {
    const suppliers = await get("/suppliers");
    blocks.push(setPriceForm(request, activeItems(suppliers)));
  }
  if (!terminal && parts[1] === "deal") {
    const suppliers = await get("/suppliers");
    blocks.push(purchaseForm(request, data, activeItems(suppliers)));
  }
  const actions = terminal ? [] : (data.actions || []).filter((action) => parts[1] !== action.key).map((action) =>
    button(action.label, action.key === "deal" ? "primary" : action.key === "cancel" ? "danger" : "chip", () => {
      if (action.key === "deal") go("/requests/" + request.id + "/deal");
      else run(() => requestAction(action.key, request.id));
    })
  );
  if (!terminal && !["setprice", "deal"].includes(parts[1])) actions.push(button(U("manual_price"), "chip", () => go("/requests/" + request.id + "/setprice")));
  actions.push(button(L("back"), "ghost", () => go("/requests")));
  show(screenNode(L("requests") + " #" + request.id, blocks, actions));
}

function setPriceForm(request, suppliers) {
  const key = "/requests/" + request.id + "/setprice";
  const draft = draftFor(key, { price: "", supplier_id: "" });
  const options = suppliers.map((item) => ({ value: item.id, label: item.name }));
  const price = input("text", draft.price, (value) => { draft.price = value; });
  price.setAttribute("inputmode", "decimal");
  price.setAttribute("aria-required", "true");
  const supplier = picker(options, draft.supplier_id, (value) => { draft.supplier_id = value; });
  return formCard([
    sectionTitle(U("manual_price")),
    field(U("purchase_price"), price),
    field(U("supplier"), supplier),
    !options.length ? h("p", { class: "error-text", text: U("no_suppliers") }) : null,
  ], U("apply"), async () => {
    const data = await post("/requests/" + request.id + "/setprice", {
      price: decimalValue(draft.price, price), supplier_id: positiveId(draft.supplier_id, supplier),
    });
    markClean();
    dropDraft(key);
    await go("/requests/" + request.id, detailOf(data) || U("saved"));
  }, !options.length);
}

function purchaseForm(request, data, suppliers) {
  const key = "/requests/" + request.id + "/deal";
  const context = data.purchase_context || {};
  const draft = draftFor(key, {
    final_price: context.purchase_unit_price || "",
    purchased_qty: String(context.purchased_qty || request.qty || 1),
    client_unit_price: "", supplier_id: context.supplier_id == null ? "" : String(context.supplier_id),
  });
  const purchasePrice = input("text", draft.final_price, (value) => { draft.final_price = value; });
  purchasePrice.setAttribute("inputmode", "decimal");
  purchasePrice.setAttribute("aria-required", "true");
  const qty = input("number", draft.purchased_qty, (value) => { draft.purchased_qty = value; });
  const clientPrice = input("text", draft.client_unit_price, (value) => { draft.client_unit_price = value; });
  clientPrice.setAttribute("inputmode", "decimal");
  const options = (suppliers || []).map((item) => ({ value: item.id, label: item.name }));
  if (context.supplier_id && !options.some((item) => String(item.value) === String(context.supplier_id))) options.unshift({ value: context.supplier_id, label: context.supplier_name || U("supplier") + " #" + context.supplier_id });
  const supplier = picker([{ value: "", label: U("server_supplier") }, ...options], draft.supplier_id, (value) => { draft.supplier_id = value; });
  return formCard([
    sectionTitle(U("purchase_form")),
    h("p", { class: "meta", text: U("purchase_help") }),
    h("p", { class: "cardtext", text: U("client_snapshot") + ": " + (moneyOf(request.client_price) || U("not_set")) }),
    field(U("supplier"), supplier),
    field(U("purchased_qty_optional"), qty),
    field(U("purchase_price_required"), purchasePrice),
    field(U("client_price_optional"), clientPrice),
  ], U("record_purchase"), async () => {
    const body = { final_price: decimalValue(draft.final_price, purchasePrice) };
    if (draft.client_unit_price.trim()) body.client_unit_price = decimalValue(draft.client_unit_price, clientPrice);
    if (draft.purchased_qty.trim()) body.purchased_qty = positiveId(draft.purchased_qty, qty);
    if (draft.supplier_id) body.supplier_id = positiveId(draft.supplier_id, supplier);
    const summary = [U("confirm_deal"),
      U("qty") + ": " + (body.purchased_qty || U("from_request")),
      U("purchase_price") + ": " + (body.final_price ? moneyOf(body.final_price) : U("server_purchase_price")),
      U("client_snapshot") + ": " + (moneyOf(body.client_unit_price || request.client_price) || U("not_set")),
      U("supplier") + ": " + (body.supplier_id ? ((suppliers || []).find((item) => Number(item.id) === body.supplier_id) || {}).name || "#" + body.supplier_id : U("server_supplier")),
    ].join("\n");
    if (!(await askConfirm(summary))) return;
    const result = await post("/requests/" + request.id + "/deal", body);
    markClean(); dropDraft(key);
    await go("/requests/" + request.id, detailOf(result) || U("purchase_recorded"));
  });
}

async function requestAction(key, id) {
  if ((key === "bargain" || key === "recheck") && !rfqEnabled()) {
    notify(U("rfq_disabled"));
    return;
  }
  if (key === "cancel" && !(await askConfirm(U("confirm_cancel")))) return;
  const body = {};
  if (key === "deal") return go("/requests/" + id + "/deal");
  if (key === "bargain") {
    const target = await askText(U("target_price"), "");
    if (!target) return;
    body.target_price = decimalValue(target);
  }
  if (key === "recheck") {
    const hours = await askText(U("hours"), "");
    if (hours === null) return;
    if (hours.trim()) body.hours = positiveId(hours.trim());
  }
  const data = await post("/requests/" + id + "/" + key, body);
  if (key === "cancel") {
    dropDraft("/requests/" + id + "/setprice"); dropDraft("/requests/" + id + "/deal"); markClean();
  }
  notify(detailOf(data) || U("saved"));
  await render();
}

/* new ----------------------------------------------------------------- */

async function screenNew() {
  const owner = state.me.role === "owner";
  const draft = draftFor("/new", { source_text: "", group_chat_id: "", employee_id: "" });
  const employees = owner ? activeItems(await get("/employees")) : [];
  if (owner && !employees.some((item) => String(item.id) === String(draft.employee_id))) draft.employee_id = employees.length ? String(employees[0].id) : "";
  // Группы берутся из назначенных сотруднику: иначе он не увидит переписку.
  const groupData = owner ? (draft.employee_id ? await get("/employees/" + draft.employee_id + "/groups") : { items: [] }) : await get("/groups");
  const groups = activeItems(groupData).filter((item) => !owner || item.assigned);
  if (!groups.some((item) => String(item.chat_id) === String(draft.group_chat_id))) {
    // Группу из беседы не прячем молча: подсказываем, кому её назначить.
    draft.group_unassigned = draft.group_chat_id ? String(draft.group_chat_id) : "";
    draft.group_chat_id = groups.length ? String(groups[0].chat_id) : "";
  } else {
    draft.group_unassigned = "";
  }
  const blocks = [];
  if (owner) blocks.push(field(U("employee"), picker(employees.map((item) => ({ value: item.id, label: item.name })), draft.employee_id, (value) => {
    draft.employee_id = value; draft.group_chat_id = ""; render();
  })));
  const group = picker(groups.map((item) => ({ value: item.chat_id, label: item.title || String(item.chat_id) })), draft.group_chat_id, (value) => { draft.group_chat_id = value; });
  blocks.push(field(U("client_group"), group));
  if (!groups.length) blocks.push(h("p", { class: "error-text", text: U("no_groups") }));
  if (draft.group_unassigned) blocks.push(h("p", { class: "error-text", text: U("group_unassigned_hint") }));
  if (owner && !employees.length) blocks.push(h("p", { class: "error-text", text: U("no_employees") }));
  const source = area(draft.source_text, (value) => { draft.source_text = value; });
  source.setAttribute("maxlength", "8000");
  source.setAttribute("aria-required", "true");
  blocks.push(field(U("source_text"), source));
  blocks.push(h("p", { class: "meta", text: U("new_request_help") }));
  show(screenNode(L("new_request"), formCard(blocks, U("create"), async () => {
    if (!draft.source_text.trim()) return invalid(source, U("required_field"));
    if (!groups.some((item) => String(item.chat_id) === String(draft.group_chat_id))) return invalid(group, U("group_required"));
    const body = { source_text: draft.source_text, group_chat_id: Number(draft.group_chat_id) };
    if (owner) body.employee_id = positiveId(draft.employee_id);
    body.idempotency_key = stableKey(draft, body);
    const data = await post("/requests", body);
    const created = data && data.kind === "requests" ? data.items || [] : [];
    if (!data || !(data.kind === "batch" ? data.batch_id : data.request_id || created.length)) throw new Error(U("result_empty"));
    markClean(); dropDraft("/new");
    const destination = data.kind === "batch" ? "/requests/batches/" + data.batch_id : data.request_id ? "/requests/" + data.request_id : "/requests";
    await go(destination, data.kind === "batch" ? U("batch_created") : created.length > 1 ? U("requests_created") + ": " + created.map((item) => "#" + item.id).join(", ") : U("saved"));
  }, !groups.length || (owner && !employees.length)), []));
}

/* conversations ------------------------------------------------------- */

async function screenConversations(parts) {
  if (parts.length) return screenConversation(parts);
  const page = pageFor("conversations");
  const shown = page.state === "closed" ? "closed" : "active";
  const data = await get("/conversations?state=" + shown + "&limit=" + page.limit + "&offset=" + page.offset);
  state.unread = Number(data.unread_total) || 0;
  paintNavBadge();
  const chips = h("div", { class: "pagination" }, [["active", U("chat_filter_active")], ["closed", U("chat_filter_closed")]].map((pair) => {
    const chip = button(pair[1], "chip", () => { page.state = pair[0]; page.offset = 0; render(); });
    chip.setAttribute("aria-pressed", shown === pair[0] ? "true" : "false");
    return chip;
  }));
  const rows = (data.items || []).map((item) => row(item.title || String(item.chat_id),
    metaLine([item.active === false ? U("inactive") : U("active"), item.message_count == null ? "" : U("messages") + ": " + item.message_count, timeOf(item.last_sent_at)]),
    () => go("/conversations/" + item.chat_id), undefined, Number(item.unread) > 0 ? badgeText(Number(item.unread)) : ""));
  show(screenNode(L("conversations"), [chips, listOrEmpty(rows, U("empty")), pager(page, data.has_more)], []));
}

function suggestedEmployeeOf(chat) {
  const value = chat && chat.suggested_employee_id;
  return value === null || value === undefined ? "" : String(value);
}

/* «Заявка» из беседы: группа и сотрудник уже выбраны. */
function newRequestFromChat(chat) {
  const draft = draftFor("/new", { source_text: "", group_chat_id: "", employee_id: "" });
  draft.group_chat_id = String(chat.chat_id);
  draft.employee_id = suggestedEmployeeOf(chat);
  draft.group_unassigned = "";
  go("/new");
}

async function screenConversation(parts) {
  const chatId = parts[0];
  const key = "/conversations/" + chatId;
  const page = pageFor(key);
  const draft = draftFor(key, { text: "", uncertain: false });
  const askKey = key + "/ask";
  const askDraft = draftFor(askKey, { text: "" });
  const data = await get(key + "/messages?limit=50" + (page.before ? "&before_id=" + page.before : ""));
  const chat = data.chat || { chat_id: chatId };
  if (!page.before) markConversationRead(key);
  const messages = (data.items || []).slice().sort((a, b) => Number(a.id) - Number(b.id));
  const bubbles = messages.map((item) => h("article", { class: "bubble " + (item.direction === "outbound" ? "out" : "in") }, [
    h("strong", { class: "author", text: item.actor_name || item.author_name || (item.sender_telegram_id ? String(item.sender_telegram_id) : U("unknown_author")) }),
    h("p", { class: "cardtext", text: item.text }),
    h("span", { class: "stamp", text: timeOf(item.sent_at) }),
  ]));
  const askText = area(askDraft.text, (value) => { askDraft.text = value; });
  askText.setAttribute("maxlength", "4000");
  askText.disabled = chat.active === false;
  async function sendAsk() {
    if (!askDraft.text.trim()) return invalid(askText, U("required_field"));
    const payload = { text: askDraft.text };
    payload.dedupe_key = stableKey(askDraft, payload);
    const result = await post(key + "/ask", payload);
    markClean(); dropDraft(askKey); page.before = null;
    notify((result && result.bot_text) || U("ask_ok"));
    await render();
  }
  const text = area(draft.text, (value) => { draft.text = value; });
  text.setAttribute("maxlength", "4096");
  text.disabled = chat.active === false || draft.uncertain;
  async function sendMessage() {
    if (!draft.text.trim()) return invalid(text, U("required_field"));
    if (draft.uncertain && !(await askConfirm(U("confirm_same_message_retry")))) return;
    const payload = { text: draft.text };
    payload.dedupe_key = stableKey(draft, payload);
    try {
      const result = await post(key + "/messages", payload);
      const receipt = result && (result.message || result);
      if (!receipt || ["uncertain", "unknown"].includes(receipt.delivery_status)) {
        draft.uncertain = true;
        notify(U("delivery_uncertain_help"), "error");
      } else {
        markClean(); dropDraft(key); page.before = null;
        notify(U("message_accepted"));
      }
      await render();
    } catch (err) {
      if (err.network || err.status >= 500) {
        draft.uncertain = true;
        await render();
      }
      throw err;
    }
  }
  const feed = bubbles.length ? h("div", { class: "feed", "aria-label": U("messages") }, bubbles) : null;
  const blocks = [
    h("div", { class: "pagination" }, [
      button(U("older_messages"), "chip", () => { page.before = messages[0].id; render(); }, !data.has_more || !messages.length),
      button(U("latest_messages"), "chip", () => { page.before = null; render(); }, !page.before),
    ]),
    feed || stateNode(U("empty_conversation")),
    formCard([
      h("h2", { class: "title", text: U("ask_title") }),
      h("p", { class: "meta", text: U("ask_help") }),
      field(U("ask_title"), askText),
    ], U("ask_send"), sendAsk, chat.active === false, "ask-card"),
    chat.active === false ? h("p", { class: "banner error", text: U("chat_inactive") }) : null,
    draft.uncertain ? h("div", { class: "card warning" }, [h("p", { text: U("delivery_uncertain_help") }),
      button(U("check_delivery"), "chip", () => { page.before = null; render(); }),
      button(U("retry_same_message"), "ghost", () => run(sendMessage), chat.active === false),
    ]) : null,
    formCard([field(U("message_text"), text)], U("send"), sendMessage, chat.active === false || draft.uncertain),
  ];
  const closed = chat.closed === true;
  show(screenNode(chat.title || U("chat") + " " + chatId, blocks, [
    button(closed ? U("chat_reopen") : U("chat_close"), "chip", () => run(async () => {
      if (!closed && !(await askConfirm(U("confirm_chat_close")))) return;
      await patch(key, { closed: !closed }); notify(closed ? U("chat_reopened_ok") : U("chat_closed_ok")); await render();
    })),
    button(L("back"), "ghost", () => go("/conversations")),
  ], "chat"));
  /* Лента открывается у последнего сообщения. */
  if (feed && !page.before && feed.scrollHeight) feed.scrollTop = feed.scrollHeight;
}

/* Метка прочтения личная: сбрасываем на свежей странице. */
function markConversationRead(key) {
  post(key + "/read").then(refreshUnread).catch(() => {});
}

/* pending supplier replies (RFQ) -------------------------------------- */

async function screenPending() {
  if (!rfqEnabled()) { show(screenNode(L("pending_replies"), stateNode(U("rfq_disabled")), [])); return; }
  const page = pageFor("pending");
  const data = await get("/pending-items?limit=" + page.limit + "&offset=" + page.offset);
  const cards = data.items.map((item) =>
    h("div", { class: "card" }, [
      h("p", { class: "cardtext", text: item.raw_text }),
      h("p", {
        class: "meta",
        text: metaLine([item.supplier_name, moneyOf(item.parsed_price), item.parse_method]),
      }),
      h("div", { class: "actions" }, [
        button(U("bind"), "chip", () =>
          run(async () => {
            const candidates = item.candidate_request_ids || [];
            const hint = candidates.length === 1 ? candidates[0] : "";
            const answer = await askText(U("request_number") + (candidates.length ? " (" + candidates.join(", ") + ")" : ""), String(hint));
            if (answer === null) return;
            const requestId = positiveId(answer.trim());
            const preview = await get("/requests/" + requestId);
            if (!(await askConfirm(U("confirm_bind") + "\n#" + requestId + " " + preview.request.source_text))) return;
            const payload = await post("/pending-items/" + item.id + "/bind", { request_id: requestId });
            notify(detailOf(payload) || U("saved"));
            await render();
          })
        ),
        button(L("ignore"), "ghost", () =>
          run(async () => {
            if (!(await askConfirm(U("confirm_ignore")))) return;
            const payload = await post("/pending-items/" + item.id + "/ignore");
            notify(detailOf(payload));
            await render();
          })
        ),
      ]),
    ])
  );
  show(screenNode(L("pending_replies"), [listOrEmpty(cards, U("empty")), pager(page, data.has_more)], []));
}

/* owner: pending chats ------------------------------------------------ */

async function screenPendingChats() {
  const data = await get("/pending-chats");
  const suppliers = rfqEnabled() ? { items: activeItems(await get("/suppliers")) } : { items: [] };
  const draft = draftFor("/pending_chats", {
    supplier_id: suppliers.items.length ? suppliers.items[0].id : "",
  });
  const cards = data.items.map((item) =>
    h("div", { class: "card" }, [
      h("p", { class: "cardtext", text: item.title || String(item.chat_id) }),
      h("p", { class: "meta", text: metaLine([item.chat_type, timeOf(item.created_at)]) }),
      h("div", { class: "actions" }, [
        rfqEnabled() ? button(item.labels.supplier, "chip", () =>
          run(async () => {
            await post("/pending-chats/" + item.chat_id + "/supplier", { supplier_id: positiveId(draft.supplier_id) });
            notify(U("saved")); await render();
          }), !suppliers.items.length
        ) : null,
        button(item.labels.client, "chip", () =>
          run(async () => {
            await post("/pending-chats/" + item.chat_id + "/client-group");
            await render();
          })
        ),
        button(item.labels.ignore, "ghost", () =>
          run(async () => {
            if (!(await askConfirm(U("confirm_ignore")))) return;
            await drop("/pending-chats/" + item.chat_id);
            await render();
          })
        ),
      ]),
    ])
  );
  const blocks = [];
  if (suppliers.items.length) {
    blocks.push(
      h("div", { class: "card" }, [
        field(
          U("supplier"),
          picker(
            suppliers.items.map((item) => ({ value: item.id, label: item.name })),
            draft.supplier_id,
            (value) => (draft.supplier_id = value)
          )
        ),
      ])
    );
  }
  blocks.push(listOrEmpty(cards, U("empty")));
  show(screenNode(L("pending_chats"), blocks, []));
}

/* owner: price hub ---------------------------------------------------- */

function structuredDetails(value, depth) {
  const level = depth || 0;
  if (value === null || value === undefined) return stateNode(U("not_set"));
  if (typeof value !== "object") return h("p", { class: "cardtext", text: String(value) });
  if (level > 5) return h("p", { class: "cardtext", text: JSON.stringify(value) });
  if (Array.isArray(value)) return listOrEmpty(value.map((item) => h("div", { class: "detail-item" }, [structuredDetails(item, level + 1)])), U("empty"));
  return h("dl", { class: "details" }, Object.entries(value).flatMap(([key, entry]) => [
    h("dt", { text: U(key) }), h("dd", {}, [typeof entry === "boolean" ? h("span", { text: U(entry ? "yes" : "no") }) : structuredDetails(entry, level + 1)]),
  ]));
}

function parserStatusCard(data) {
  const details = data.details || {};
  const healthy = data.ready && !data.stale;
  const reason = U("parser_reason_" + (details.error_text || details.status));
  const issues = [];
  if (details.db === "error" || (details.reasons || []).includes("database")) issues.push(U("parser_database_error"));
  if (details.schema === "mismatch" || (details.reasons || []).includes("schema")) issues.push(U("parser_schema_error"));
  if ((details.reasons || []).includes("runtime") || details.status === "no_runtime") issues.push(U("parser_runtime_error"));
  if (!data.ready && !issues.length) issues.push(reason.startsWith("parser_reason_") ? U("parser_check_service") : reason);
  return h("div", { class: "card" }, [
    sectionTitle(U("parser")),
    h("p", { class: "badge " + (healthy ? "success" : "warning"), text: healthy ? U("ready") : data.ready ? U("parser_prices_stale") : U("not_ready") }),
    h("p", { class: "meta", text: healthy ? U("parser_ready_help") : data.ready ? U("parser_stale_help") : issues.join(" ") }),
    row(U("stale_bound_channels"), String(data.stale_bound_channels ?? 0)),
    row(U("unparsed_raw_prices"), String(data.unparsed_raw_prices ?? 0)),
  ]);
}

function priceItems(items, owner, sources) {
  const review = new Map((owner ? sources || [] : []).map((item) => [item.sku_key, item]));
  return listOrEmpty((items || []).map((item, index) => {
    const source = review.get(item.sku_key);
    return h("article", { class: "price-row" }, [
      h("div", {}, [h("h3", { class: "main", text: item.title || U("position") + " " + (index + 1) }),
        source ? h("p", { class: "meta", text: metaLine([source.channel, source.purchase == null ? "" : U("purchase_price") + ": " + moneyOf(source.purchase)]) }) : null,
      ]),
      h("strong", { class: "price-value", text: item.our_price == null ? U("not_set") : moneyOf(item.our_price) }),
    ]);
  }), U("empty"));
}

function priceReviewSources(items) {
  return listOrEmpty((items || []).map((item) => h("article", { class: "card" }, [
    h("h3", { class: "main", text: item.title || item.sku_key }),
    row(U("channel"), item.channel || U("not_set")),
    row(U("purchase_price"), moneyOf(item.purchase) || U("not_set")),
    row(U("markup"), moneyOf(item.markup) || U("not_set")),
    item.alt_purchase != null ? row(U("alternative_source"), metaLine([item.alt_channel, moneyOf(item.alt_purchase)])) : null,
  ])), U("empty"));
}

async function screenPrice(parts) {
  const owner = state.me.role === "owner";
  if (parts[0] === "sources" && owner) return screenPriceSources();
  if (parts[0] === "drafts" && owner) return screenPriceDrafts(parts.slice(1));
  const data = await get("/price/current");
  const current = data.draft;
  show(screenNode(U("current_price"), [
    h("p", { class: "meta", text: current ? metaLine(["#" + current.id, timeOf(current.approved_at || current.created_at)]) : U("current_price_help") }),
    data.stale ? h("p", { class: "banner warning", text: data.bot_text }) : null,
    priceItems(data.items, owner, data.review_sources),
  ], owner ? [button(U("drafts"), "primary", () => go("/price/drafts")), button(U("price_sources"), "ghost", () => go("/price/sources"))] : []));
}

async function screenPriceDrafts(parts) {
  if (!parts.length) {
    const page = pageFor("price-drafts");
    const data = await get("/price/drafts?limit=" + page.limit + "&offset=" + page.offset);
    show(screenNode(U("drafts"), [listOrEmpty((data.items || []).map((item) => row("#" + item.id,
      metaLine([humanStatus(item.status), timeOf(item.created_at), U("positions") + ": " + item.item_count, timeOf(item.approved_at)]),
      () => go("/price/drafts/" + item.id))), U("empty")), pager(page, data.has_more)], [
      button(U("current_price"), "chip", () => go("/price")),
      button(U("price_sources"), "ghost", () => go("/price/sources")),
    ]));
    return;
  }
  const id = positiveId(parts[0]);
  const data = await get("/price/drafts/" + id);
  const draft = data.draft;
  const page = pageFor("price-draft-" + id);
  const blocks = [
    h("p", { class: "badge", text: humanStatus(draft.status) }),
    h("p", { class: "meta", text: timeOf(draft.created_at) }),
    sectionTitle(U("positions")), priceItems(data.items, true, data.review_sources),
    sectionTitle(U("price_changes")), h("div", { class: "card" }, botNodes(data.changes_text || U("no_changes"))),
    sectionTitle(U("review_sources")), priceReviewSources(data.review_sources),
    sectionTitle(U("publication_targets")), listOrEmpty((data.publication_targets || []).map((item) => row(item.title || String(item.chat_id), String(item.chat_id))), U("no_publication_targets")),
  ];
  if (page.outcome) blocks.unshift(h("div", { class: "card" }, [sectionTitle(U("action_outcome")), h("p", { class: "cardtext" }, botNodes(detailOf(page.outcome)))]));
  async function decide(action) {
    if (!(await askConfirm(U(action === "approve" ? "confirm_approve_price" : "confirm_reject_price")))) return;
    page.outcome = await post("/price/drafts/" + id + "/" + action);
    notify(detailOf(page.outcome) || U("decision_recorded"));
    await render();
  }
  const editable = !["approved", "rejected", "cancelled", "published"].includes(draft.status);
  show(screenNode(U("draft_preview") + " #" + id, blocks, [
    ...(editable ? [button(U("approve_price"), "primary", () => run(() => decide("approve")), !(data.items || []).length), button(U("reject_price"), "danger", () => run(() => decide("reject")))] : []),
    button(L("back"), "ghost", () => go("/price/drafts")),
  ]));
}

function syncSourceDirty() {
  const draft = state.form["/price/sources"] || {};
  if (draft.chat_id || draft.channel || Object.entries(state.form).some(([key, value]) => key.startsWith("channel-supplier-") && value.changed)) markDirty();
  else markClean();
}

async function screenPriceSources() {
  const results = await Promise.allSettled([
    get("/price/parser-status"), get("/price/publish-channels"), get("/price/channels"), get("/price/supplier-bots"), get("/suppliers"),
  ]);
  const draft = draftFor("/price/sources", { chat_id: "", channel: "" });
  const blocks = [];
  const titles = [U("parser"), U("publish_channels"), U("parser_channels"), U("supplier_bots")];
  const suppliers = results[4].status === "fulfilled" ? activeItems(results[4].value) : [];
  /* «Собрать актуальный прайс» — одна кнопка. */
  function buildPriceButton() {
    return button(U("run_morning"), "primary", () => run(async () => {
      if (!(await askConfirm(U("confirm_build_price")))) return;
      const result = await post("/price/morning-price");
      notify(detailOf(result) || U("build_requested")); await render();
    }));
  }
  results.slice(0, 4).forEach((result, index) => {
    if (result.status === "rejected") {
      // Список каналов мог упасть, а сбор — нет: кнопка остаётся.
      blocks.push(sectionError(titles[index], result));
      if (index === 2) blocks.push(buildPriceButton());
      return;
    }
    const data = result.value;
    if (index === 0) { blocks.push(parserStatusCard(data)); return; }
    blocks.push(sectionTitle(titles[index]));
    if (index === 1) {
      blocks.push(listOrEmpty((data.items || []).map((item) => h("div", { class: "row" }, [
        h("span", { class: "main", text: item.title || String(item.chat_id) }),
        h("span", { class: "badge", text: item.active ? U("active") : U("inactive") }),
        button(item.active ? U("toggle_off") : U("toggle_on"), "chip", () => run(async () => {
          await post("/price/publish-channels/" + item.id + "/toggle"); notify(U("saved")); await render();
        })),
      ])), U("empty")));
      blocks.push(formCard([field(U("chat"), input("text", draft.chat_id, (value) => { draft.chat_id = value; }))], U("add"), async () => {
        if (!/^-?\d+$/.test(draft.chat_id) || !Number.isSafeInteger(Number(draft.chat_id)) || Number(draft.chat_id) === 0) throw new Error(U("invalid_id"));
        await post("/price/publish-channels", { chat_id: Number(draft.chat_id) });
        draft.chat_id = ""; syncSourceDirty(); notify(U("saved")); await render();
      }));
    } else if (index === 2) {
      if (results[4].status === "rejected") blocks.push(sectionError(U("supplier"), results[4]));
      blocks.push(listOrEmpty((data.items || []).map((item) => {
        const selection = draftFor("channel-supplier-" + item.id, { supplier_id: item.supplier_id || "" });
        return h("div", { class: "card" }, [
          h("h3", { class: "main", text: item.title || item.username || String(item.channel_id) }),
          h("p", { class: "meta", text: metaLine([humanStatus(item.status), item.supplier_name || U("supplier_unbound")]) }),
          field(U("supplier"), picker([{ value: "", label: U("choose_supplier") }, ...suppliers.map((supplier) => ({ value: supplier.id, label: supplier.name }))], selection.supplier_id, (value) => { selection.supplier_id = value; selection.changed = true; })),
          h("div", { class: "actions" }, [
            button(U("bind"), "chip", () => run(async () => {
              await post("/price/channels/" + item.id + "/supplier", { supplier_id: positiveId(selection.supplier_id) });
              selection.changed = false; syncSourceDirty(); notify(U("saved")); await render();
            }), !suppliers.length),
            item.supplier_id ? button(U("unbind_supplier"), "ghost", () => run(async () => {
              if (!(await askConfirm(U("confirm_unbind_supplier")))) return;
              await drop("/price/channels/" + item.id + "/supplier");
              dropDraft("channel-supplier-" + item.id); syncSourceDirty(); notify(U("saved")); await render();
            })) : null,
            button(U("delete"), "danger", () => run(async () => {
              if (!(await askConfirm(U("confirm_delete_channel")))) return;
              await drop("/price/channels/" + item.id); notify(U("saved")); await render();
            })),
          ]),
        ]);
      }), U("empty")));
      blocks.push(formCard([field(U("channel"), input("text", draft.channel, (value) => { draft.channel = value; }))], U("add"), async () => {
        if (!draft.channel.trim()) throw new Error(U("required_field"));
        await post("/price/channels", { channel: draft.channel.trim() });
        draft.channel = ""; syncSourceDirty(); notify(U("saved")); await render();
      }));
      // Сбор прайса — про каналы: кнопка живёт рядом со списком каналов.
      blocks.push(buildPriceButton());
    } else if (index === 3) {
      if (data.disabled) blocks.push(h("p", { class: "banner warning", text: U(data.local_only ? "supplier_bots_ingest_off" : "supplier_bots_disabled") }));
      blocks.push(h("p", { class: "meta", text: U("supplier_bots_help") }));
      blocks.push(h("p", { class: "meta", text: U("bot_edit_help") }));
      blocks.push(listOrEmpty((data.items || []).map((item) => {
        const key = encodeURIComponent(String(item.source_key));
        const selection = draftFor("bot-supplier-" + item.source_key, { supplier_id: item.backend_supplier_id || "" });
        return h("div", { class: "card" }, [
          h("h3", { class: "main", text: item.bot_title || item.bot_username || item.source_key }),
          h("p", { class: "meta", text: metaLine([
            item.feed_mode || U("unknown"),
            item.enabled ? U("active") : U("inactive"),
            item.peer_resolve_state && item.peer_resolve_state !== "resolved" ? U(item.peer_resolve_state) || item.peer_resolve_state : "",
            item.error_count ? U("reason_code") + ": " + (item.last_error_code || U("unknown")) : "",
          ]) }),
          field(U("supplier"), picker([{ value: "", label: U("choose_supplier") }, ...suppliers.map((supplier) => ({ value: supplier.id, label: supplier.name }))], selection.supplier_id, (value) => { selection.supplier_id = value; })),
          h("div", { class: "actions" }, [
            button(U("bind"), "chip", () => run(async () => {
              await patch("/price/supplier-bots/" + key, { backend_supplier_id: positiveId(selection.supplier_id) });
              notify(U("saved")); await render();
            }), !selection.supplier_id),
            button(item.enabled ? U("toggle_off") : U("toggle_on"), "chip", () => run(async () => {
              await patch("/price/supplier-bots/" + key, { enabled: !item.enabled });
              notify(U("saved")); await render();
            })),
            item.peer_resolve_state && item.peer_resolve_state !== "resolved" ? button(U("resolve_peer"), "chip", () => run(async () => {
              const result = await post("/price/supplier-bots/" + key + "/resolve-peer", {});
              notify(detailOf(result) || U("saved")); await render();
            })) : null,
            button(U("collect_feed"), "chip", () => run(async () => {
              try {
                const result = await post("/price/supplier-bots/" + key + "/collect", {});
                notify(result.outcome === "pending" ? U("collect_pending") : U("collect_ready"));
              } catch (err) {
                const reason = { feed_disabled: "feed_disabled", peer_unresolved: "peer_unresolved", source_not_approved: "source_not_approved", source_disabled: "feed_disabled" }[err.message];
                if (err.status === 409 && reason) notify(U(reason), "error");
                else throw err;
              }
              await render();
            }), !item.enabled || item.feed_mode === "disabled"),
            button(U("archive_bot"), "danger", () => run(async () => {
              if (!(await askConfirm(U("confirm_archive_bot")))) return;
              await patch("/price/supplier-bots/" + key, { archive: true });
              dropDraft("bot-supplier-" + item.source_key);
              notify(U("saved")); await render();
            })),
          ]),
        ]);
      }), U("empty")));
    }
  });
  show(screenNode(U("price_sources"), blocks, [button(U("current_price"), "chip", () => go("/price")), button(U("drafts"), "chip", () => go("/price/drafts"))]));
}

/* owner: reports ------------------------------------------------------ */

async function screenReports(parts) {
  const period = parts[0];
  if (period === "day" || period === "week" || period === "purchases") {
    const path = period === "purchases" ? "/reports/purchases" : "/reports/" + period;
    const data = await get(path);
    const label =
      period === "day" ? L("report_day") : period === "week" ? L("report_week") : L("purchases");
    show(
      screenNode(
        label,
        h("div", { class: "card" }, [h("p", { class: "cardtext" }, botNodes(data.text))]),
        [button(L("back"), "chip", () => go("/reports"))]
      )
    );
    return;
  }
  show(
    screenNode(
      L("reports"),
      listOrEmpty(
        [
          row(L("report_day"), "", () => go("/reports/day")),
          row(L("report_week"), "", () => go("/reports/week")),
          row(L("purchases"), "", () => go("/reports/purchases")),
        ],
        U("empty")
      ),
      []
    )
  );
}

/* owner: suppliers / employees / markups ------------------------------ */

async function screenSuppliers() {
  const data = await get("/suppliers");
  const draft = draftFor("/suppliers", { name: "", telegram_id: "" });
  const rows = data.items.map((item) =>
    h("div", { class: "row" }, [
      h("span", { class: "main", text: item.name }),
      h("span", {
        class: "meta",
        text: metaLine([item.telegram_id, item.price_channel_username]),
      }),
      button(item.active ? U("toggle_off") : U("toggle_on"), "chip", () =>
        run(async () => {
          await post("/suppliers/" + item.id + "/toggle");
          await render();
        })
      ),
    ])
  );
  show(
    screenNode(
      L("suppliers"),
      [
        listOrEmpty(rows, U("empty")),
        formCard([
          field(U("name"), input("text", draft.name, (value) => (draft.name = value))),
          field(U("telegram_id"), input("text", draft.telegram_id, (value) => (draft.telegram_id = value))),
        ], U("add"), async () => {
          if (!draft.name.trim()) throw new Error(U("required_field"));
          const body = { name: draft.name.trim() };
          if (draft.telegram_id.trim()) body.telegram_id = positiveId(draft.telegram_id.trim());
          await post("/suppliers", body);
          dropDraft("/suppliers"); markClean(); notify(U("saved"));
          await render();
        }),
      ],
      []
    )
  );
}

async function screenEmployees(parts) {
  if (parts && parts.length) {
    const id = positiveId(parts[0]);
    const data = await get("/employees/" + id + "/groups");
    const key = "/employees/" + id + "/groups";
    const draft = draftFor(key, { chat_ids: (data.items || []).filter((item) => item.assigned).map((item) => Number(item.chat_id)) });
    const choices = (data.items || []).map((item) => {
      const checkbox = h("input", { type: "checkbox", value: item.chat_id, checked: draft.chat_ids.includes(Number(item.chat_id)) });
      checkbox.addEventListener("change", () => {
        draft.chat_ids = draft.chat_ids.filter((chatId) => chatId !== Number(item.chat_id));
        if (checkbox.checked) draft.chat_ids.push(Number(item.chat_id));
        markDirty();
      });
      return h("label", { class: "check-row" }, [checkbox, h("span", {}, [h("strong", { text: item.title || String(item.chat_id) }), h("span", { class: "meta", text: String(item.chat_id) })])]);
    });
    show(screenNode(U("assigned_groups") + " · " + (data.employee && data.employee.name || "#" + id), formCard([
      h("p", { class: "meta", text: U("group_assignment_help") }),
      h("fieldset", {}, [h("legend", { text: U("client_groups") }), listOrEmpty(choices, U("empty"))]),
    ], U("save"), async () => {
      await call(key, { chat_ids: draft.chat_ids }, "PUT");
      markClean(); dropDraft(key); notify(U("saved")); await render();
    }), [button(L("back"), "ghost", () => go("/employees"))]));
    return;
  }
  const data = await get("/employees");
  const draft = draftFor("/employees", { name: "", telegram_id: "" });
  const rows = data.items.map((item) =>
    h("div", { class: "row" }, [
      h("span", { class: "main", text: item.name }),
      h("span", { class: "meta", text: metaLine([item.telegram_id, item.active ? U("active") : U("inactive")]) }),
      button(U("assigned_groups"), "chip", () => go("/employees/" + item.id + "/groups")),
      button(item.active ? U("toggle_off") : U("toggle_on"), "chip", () =>
        run(async () => {
          await post("/employees/" + item.id + "/toggle");
          await render();
        })
      ),
      button(U("delete"), "ghost", () =>
        run(async () => {
          if (!(await askConfirm(U("confirm_delete")))) return;
          await drop("/employees/" + item.id);
          await render();
        })
      ),
    ])
  );
  show(
    screenNode(
      L("employees"),
      [
        listOrEmpty(rows, U("empty")),
        formCard([
          field(U("name"), input("text", draft.name, (value) => (draft.name = value))),
          field(U("telegram_id"), input("text", draft.telegram_id, (value) => (draft.telegram_id = value))),
        ], U("add"), async () => {
          if (!draft.name.trim()) throw new Error(U("required_field"));
          await post("/employees", { name: draft.name.trim(), telegram_id: positiveId(draft.telegram_id.trim()) });
          dropDraft("/employees"); markClean(); notify(U("saved"));
          await render();
        }),
      ],
      []
    )
  );
}

async function screenMarkups() {
  const data = await get("/markups");
  const rows = data.items.map((item) =>
    h("div", { class: "row" }, [
      h("span", { class: "main", text: item.label }),
      h("span", { class: "meta", text: metaLine([moneyOf(item.markup_rub), item.priority]) }),
      button(U("apply"), "chip", () =>
        run(async () => {
          const answer = await askText(U("price"), item.markup_rub || "");
          if (!answer) return;
          await post("/markups/" + item.id, { markup_rub: answer });
          await render();
        })
      ),
    ])
  );
  show(screenNode(L("markups"), listOrEmpty(rows, U("empty")), []));
}

/* owner: dead letters ------------------------------------------------- */

async function screenDlq() {
  const data = await get("/dead-letters");
  const section = (title, rows, queue) =>
    h("div", {}, [
      sectionTitle(title),
      listOrEmpty(
        (rows || []).map((item) =>
          h("div", { class: "row" }, [
            h("span", {
              class: "main",
              text: metaLine([item.id, kindOf(item.kind), humanStatus(item.status)]),
            }),
            h("span", { class: "meta", text: metaLine([item.last_error, U("queue_attempts") + ": " + (item.attempts ?? 0), timeOf(item.created_at)]) }),
            button(L("retry"), "chip", () =>
              run(async () => {
                if (queue === "outbox" && !(await askConfirm(U("confirm_replay")))) return;
                const payload = await post("/dead-letters/" + queue + "/" + item.id + "/replay", {
                  confirmed: queue === "outbox",
                });
                notify(detailOf(payload));
                await render();
              })
            ),
            button(L("close"), "ghost", () =>
              run(async () => {
                if (!(await askConfirm(U("confirm_close_dlq")))) return;
                const payload = await post("/dead-letters/" + queue + "/" + item.id + "/close", {});
                notify(detailOf(payload));
                await render();
              })
            ),
          ])
        ),
        U("empty")
      ),
    ]);
  show(
    screenNode(
      L("dlq"),
      [h("p", { class: "meta", text: U("dlq_help") }),
        section(U("queue_inbox"), data.inbox, "inbox"), section(U("queue_outbox"), data.outbox, "outbox")],
      []
    )
  );
}

async function screenBusiness() {
  const data = await get("/business");
  /* business_connection_id — технический id. */
  const rows = (data.items || []).map((item) =>
    row(
      metaLine([item.tg_user_id, item.can_reply ? U("ready") : U("not_ready")]),
      timeOf(item.created_at)
    )
  );
  show(screenNode(L("business"), [h("p", { class: "meta", text: U("business_help") }), listOrEmpty(rows, U("empty"))], []));
}

/* ------------------------------------------------------------------ boot */

function initDataFromLocation() {
  if (bridge && bridge.initData) return bridge.initData;
  const params = new URLSearchParams(location.search);
  return params.get("init_data") || "";
}

async function boot() {
  const skipLink = document.querySelector(".skip-link");
  if (skipLink) skipLink.addEventListener("click", (event) => { event.preventDefault(); document.getElementById("workspace").focus(); });
  applyBridge();
  const raw = initDataFromLocation();
  try {
    if (raw) {
      state.me = await call("/session", { init_data: raw }, "POST");
    } else {
      // Повторный вход по cookie: подписанных данных в URL нет, но сессия жива.
      // Фразу об отказе формулирует сервер: без сессии показываем его 403.
      state.me = await get("/me");
    }
  } catch (err) {
    await loadPublicLabels();
    renderDenied(err instanceof DeniedError
      ? err.message || U("access_denied")
      : U(err.network ? "network_error" : "error"));
    return;
  }
  buildNav();
  acceptedPath = currentPath();
  refreshUnread();
  wireUnreadRefresh();
  window.addEventListener("hashchange", () => {
    const target = currentPath();
    // Сначала возвращаем принятый URL: отмена не запускает параллельный рендер.
    history.replaceState(null, "", "#" + acceptedPath);
    if (!state.busy && !navigating) go(target, undefined, true);
  });
  window.addEventListener("beforeunload", (event) => {
    if (state.dirty) { event.preventDefault(); event.returnValue = ""; }
  });
  await render();
}

boot();
