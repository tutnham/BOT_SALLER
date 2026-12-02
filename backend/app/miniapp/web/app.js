"use strict";

/* Тонкий клиент над /miniapp. Ни одного интерфейсного слова здесь нет: подписи
   приходят из профиля, который отдаёт /session, поэтому экран не расходится с
   клавиатурой бота и не знает про флаги, которые читает сервер. */

const bridge = typeof window !== "undefined" && window.Telegram ? window.Telegram.WebApp : null;

const state = {
  me: null,
  scope: "own",
  form: {},
  busy: false,
  dirty: false,
  note: null,
};

const view = document.getElementById("view");
const navNode = document.getElementById("nav");

/* ---------------------------------------------------------------- labels */

function L(key) {
  const table = state.me && state.me.labels;
  return table && table[key] ? table[key] : key;
}

function U(key) {
  const table = state.me && state.me.ui;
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
    else if (key.slice(0, 2) === "on") node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : String(value));
  });
  (kids || []).forEach((kid) => {
    if (kid === null || kid === undefined || kid === false) return;
    node.appendChild(typeof kid === "string" ? document.createTextNode(kid) : kid);
  });
  return node;
}

function show(node) {
  view.replaceChildren(node);
  state.dirty = false;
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
  return date.toLocaleString();
}

function moneyOf(value) {
  return value === null || value === undefined ? "" : String(value);
}

function screenNode(title, body, actions) {
  const kids = Array.isArray(body) ? body : [body];
  return h("section", {}, [
    h("h1", { class: "title", text: title }),
    actions && actions.length ? h("div", { class: "actions" }, actions) : null,
    h("div", { class: "body" }, kids),
    state.note ? h("p", { class: "banner", text: state.note }) : null,
  ]);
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
    if (onInput) onInput(node.value);
  });
  return node;
}

function area(value, onInput) {
  const node = h("textarea", { text: value || "" });
  node.addEventListener("input", () => {
    markDirty();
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
  node.addEventListener("change", () => {
    markDirty();
    if (onChange) onChange(node.value);
  });
  return node;
}

function button(label, style, onClick) {
  return h("button", { class: style, onClick: onClick }, [label]);
}

function row(main, meta, onClick) {
  return h(onClick ? "button" : "div", { class: "row", onClick: onClick }, [
    h("span", { class: "main", text: main }),
    meta ? h("span", { class: "meta", text: meta }) : null,
  ]);
}

/* Ответ парсера — сырой словарь: поля берём как есть, ничего не угадываем. */
function passthroughRow(item) {
  const main =
    item.name ||
    item.title ||
    item.username ||
    item.channel ||
    item.source_key ||
    String(item.id === undefined ? "" : item.id);
  const meta = Object.keys(item)
    .filter((key) => key !== "id" && key !== "name" && key !== "title")
    .filter((key) => typeof item[key] !== "object")
    .slice(0, 3)
    .map((key) => item[key])
    .join(" · ");
  return row(main, meta);
}

/* Черновик формы живёт пока открыт тот же путь: ошибка сервера не стирает набранное. */
function draftFor(key, initial) {
  if (!state.form[key]) state.form[key] = initial;
  return state.form[key];
}

function dropDraft(key) {
  delete state.form[key];
}

function markDirty() {
  state.dirty = true;
  if (bridge && bridge.setDataChanged) {
    try {
      bridge.setDataChanged(true);
    } catch (err) {
      /* older clients ignore it */
    }
  }
}

function markClean() {
  state.dirty = false;
  if (bridge && bridge.setDataChanged) {
    try {
      bridge.setDataChanged(false);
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
  const response = await fetch("/miniapp" + path, options);
  let payload = null;
  try {
    payload = await response.json();
  } catch (err) {
    payload = null;
  }
  if (response.status === 401 || response.status === 403) {
    throw new DeniedError(detailOf(payload) || U("access_denied"));
  }
  if (!response.ok) throw new Error(detailOf(payload) || U("error"));
  return payload;
}

const get = (path) => call(path, undefined, "GET");
const post = (path, body) => call(path, body === undefined ? {} : body, "POST");
const drop = (path) => call(path, undefined, "DELETE");

async function run(action) {
  if (state.busy) return;
  state.busy = true;
  state.note = null;
  Array.prototype.forEach.call(view.querySelectorAll("button"), (node) => {
    node.disabled = true;
  });
  try {
    await action();
  } catch (err) {
    state.note = err instanceof DeniedError ? err.message : (err && err.message) || U("error");
  } finally {
    state.busy = false;
    Array.prototype.forEach.call(view.querySelectorAll("button"), (node) => {
      node.disabled = false;
    });
  }
}

/* ---------------------------------------------------------------- bridge */

const THEME_VARS = {
  bg_color: "bg",
  secondary_bg_color: "surface",
  text_color: "text",
  hint_color: "hint",
  link_color: "link",
  button_color: "button",
  button_text_color: "button-text",
  section_bg_color: "surface",
  section_separator_color: "separator",
  destructive_button_color: "danger",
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
      if (state.dirty && !window.confirm(U("unsaved"))) return;
      markClean();
      if (history.length > 1) history.back();
      else render();
    });
  }
}

function syncBackButton(path) {
  if (!bridge || !bridge.BackButton) return;
  try {
    bridge.BackButton.setVisible(path !== "/" + defaultScreen());
  } catch (err) {
    /* ignored */
  }
}

/* ---------------------------------------------------------------- router */

function defaultScreen() {
  const nav = state.me && state.me.nav ? state.me.nav : [];
  return nav.length ? nav[0].key : "requests";
}

let skipHashChange = false;

function go(path, note) {
  state.note = note === undefined ? null : note;
  const target = "#" + path;
  if (location.hash === target) {
    render();
    return;
  }
  skipHashChange = true;
  location.hash = target;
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

function buildNav() {
  navNode.hidden = false;
  navNode.replaceChildren();
  state.me.nav.forEach((item) => {
    navNode.appendChild(
      h("button", { class: "navbtn", "data-key": item.key, onClick: () => go("/" + item.key) }, [
        item.label,
      ])
    );
  });
  navNode.appendChild(h("button", { class: "navbtn", onClick: () => render() }, [L("refresh")]));
}

async function render() {
  if (!state.me) return;
  const parts = currentPath().split("/").filter(Boolean);
  const name = SCREENS[parts[0]] ? parts[0] : defaultScreen();
  markActive(name);
  syncBackButton("/" + parts.join("/"));
  show(stateNode(U("loading")));
  try {
    await SCREENS[name](parts.slice(1));
  } catch (err) {
    if (err instanceof DeniedError) {
      renderDenied(err.message);
      return;
    }
    show(screenNode(U("error"), stateNode((err && err.message) || U("error")), []));
  }
}

function renderDenied(message) {
  navNode.hidden = true;
  show(stateNode(message || U("access_denied")));
}

/* -------------------------------------------------------------- screens */

const SCREENS = {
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

async function screenRequests(parts) {
  if (parts.length) return screenRequestDetail(parts);
  const owner = state.me.role === "owner";
  const scope = owner ? state.scope : "own";
  const data = await get("/requests?scope=" + scope + "&limit=50");
  const rows = data.items.map((item) =>
    row(
      item.source_text,
      metaLine(["#" + item.id, item.status_label, moneyOf(item.client_price)]),
      () => go("/requests/" + item.id)
    )
  );
  const actions = [button(L("new_request"), "primary", () => go("/new"))];
  if (owner) {
    actions.push(
      button(scope === "all" ? U("scope_mine") : U("scope_all"), "chip", () => {
        state.scope = scope === "all" ? "own" : "all";
        render();
      })
    );
  }
  show(screenNode(L("requests"), listOrEmpty(rows, U("empty")), actions));
}

async function screenRequestDetail(parts) {
  const id = parts[0];
  const data = await get("/requests/" + id);
  const request = data.request;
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
      data.quotes.map((quote) =>
        row(
          metaLine([moneyOf(quote.price_final || quote.price_initial), quote.qty ? "x" + quote.qty : ""]),
          metaLine([
            quote.supplier_id ? "S" + quote.supplier_id : "",
            quote.source,
            quote.confidence === null ? "" : quote.confidence,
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
          text: metaLine([L("deal"), moneyOf(data.deal.final_price), timeOf(data.deal.closed_at)]),
        }),
      ])
    );
  }
  if (parts[1] === "setprice") blocks.push(setPriceForm(request, data.quotes));
  const actions = data.actions.map((action) =>
    button(
      action.label,
      action.key === "deal" ? "primary" : action.key === "cancel" ? "danger" : "chip",
      () => run(() => requestAction(action.key, request.id))
    )
  );
  if (parts[1] !== "setprice") {
    actions.push(button(U("manual_price"), "chip", () => go("/requests/" + request.id + "/setprice")));
  }
  show(screenNode(L("requests"), blocks, actions));
}

function setPriceForm(request, quotes) {
  const draft = draftFor("/requests/" + request.id + "/setprice", {
    price: "",
    supplier_id: quotes.length === 1 ? quotes[0].supplier_id : "",
  });
  const options = quotes.map((quote) => ({ value: quote.supplier_id, label: "S" + quote.supplier_id }));
  return h("div", { class: "card" }, [
    field(U("price"), input("text", draft.price, (value) => (draft.price = value))),
    options.length > 1
      ? field(
          U("supplier"),
          picker(options, draft.supplier_id, (value) => (draft.supplier_id = value))
        )
      : null,
    button(U("apply"), "primary", () =>
      run(async () => {
        const body = { price: draft.price };
        if (draft.supplier_id) body.supplier_id = Number(draft.supplier_id);
        const data = await post("/requests/" + request.id + "/setprice", body);
        markClean();
        dropDraft("/requests/" + request.id + "/setprice");
        go("/requests/" + request.id, detailOf(data) || U("saved"));
      })
    ),
  ]);
}

async function requestAction(key, id) {
  if (key === "cancel" && !window.confirm(U("confirm_cancel"))) return;
  const body = {};
  if (key === "deal") {
    if (!window.confirm(U("confirm_deal"))) return;
    const price = window.prompt(U("price"), "");
    if (price) body.final_price = price;
  }
  if (key === "bargain") {
    const target = window.prompt(U("target_price"), "");
    if (!target) return;
    body.target_price = target;
  }
  if (key === "recheck") {
    const hours = window.prompt(U("hours"), "");
    if (hours) body.hours = Number(hours);
  }
  const data = await post("/requests/" + id + "/" + key, body);
  state.note = detailOf(data) || U("saved");
  await render();
}

/* new ----------------------------------------------------------------- */

async function screenNew() {
  const groups = await get("/groups");
  const owner = state.me.role === "owner";
  const employees = owner ? await get("/employees") : { items: [] };
  const draft = draftFor("/new", { source_text: "", group_chat_id: "", employee_id: "" });
  const blocks = [field(U("source_text"), area(draft.source_text, (value) => (draft.source_text = value)))];
  if (groups.items.length > 1) {
    blocks.push(
      field(
        U("client_group"),
        picker(
          groups.items.map((group) => ({ value: group.chat_id, label: group.title })),
          draft.group_chat_id,
          (value) => (draft.group_chat_id = value)
        )
      )
    );
  }
  if (owner && employees.items.length) {
    blocks.push(
      field(
        U("employee"),
        picker(
          employees.items.map((item) => ({ value: item.id, label: item.name })),
          draft.employee_id,
          (value) => (draft.employee_id = value)
        )
      )
    );
  }
  show(
    screenNode(L("new_request"), h("div", { class: "card" }, blocks), [
      button(U("create"), "primary", () =>
        run(async () => {
          const body = { source_text: draft.source_text };
          if (draft.group_chat_id) body.group_chat_id = Number(draft.group_chat_id);
          if (draft.employee_id) body.employee_id = Number(draft.employee_id);
          const data = await post("/requests", body);
          markClean();
          dropDraft("/new");
          go("/requests", data.kind === "batch" ? U("batch_created") : U("saved"));
        })
      ),
    ])
  );
}

/* conversations ------------------------------------------------------- */

async function screenConversations(parts) {
  if (parts.length) return screenConversation(parts);
  const data = await get("/conversations");
  const rows = data.items.map((item) =>
    row(
      item.title || String(item.chat_id),
      metaLine([item.message_count, timeOf(item.last_sent_at)]),
      () => go("/conversations/" + item.chat_id)
    )
  );
  show(screenNode(L("conversations"), listOrEmpty(rows, U("empty")), []));
}

async function screenConversation(parts) {
  const chatId = parts[0];
  const data = await get("/conversations/" + chatId + "/messages?limit=100");
  const bubbles = data.items.map((item) =>
    h("div", { class: "bubble " + (item.direction === "outbound" ? "out" : "in") }, [
      h("span", { text: item.text }),
      h("span", {
        class: "stamp",
        text: metaLine([timeOf(item.sent_at), item.delivered ? "" : U("undelivered")]),
      }),
    ])
  );
  const draft = draftFor("/conversations/" + chatId, { text: "" });
  const blocks = [
    bubbles.length ? h("div", { class: "feed" }, bubbles) : stateNode(U("empty_conversation")),
    h("div", { class: "composer" }, [
      area(draft.text, (value) => {
        draft.text = value;
      }),
      button(U("send"), "primary", () =>
        run(async () => {
          if (!draft.text.trim()) return;
          await post("/conversations/" + chatId + "/messages", {
            text: draft.text,
            dedupe_key: "ui:" + Date.now(),
          });
          markClean();
          dropDraft("/conversations/" + chatId);
          await render();
        })
      ),
    ]),
  ];
  show(screenNode(L("conversations"), blocks, []));
}

/* pending supplier replies (RFQ) -------------------------------------- */

async function screenPending() {
  const data = await get("/pending-items?limit=50");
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
            const hint = item.candidate_request_ids.length ? item.candidate_request_ids[0] : "";
            const answer = window.prompt(U("request_number"), String(hint));
            if (!answer) return;
            const payload = await post("/pending-items/" + item.id + "/bind", {
              request_id: Number(answer),
            });
            state.note = detailOf(payload) || U("saved");
            await render();
          })
        ),
        button(L("ignore"), "ghost", () =>
          run(async () => {
            const payload = await post("/pending-items/" + item.id + "/ignore");
            state.note = detailOf(payload);
            await render();
          })
        ),
      ]),
    ])
  );
  show(screenNode(L("pending_replies"), cards.length ? cards : [stateNode(U("empty"))], []));
}

/* owner: pending chats ------------------------------------------------ */

async function screenPendingChats() {
  const data = await get("/pending-chats");
  const suppliers = await get("/suppliers");
  const draft = draftFor("/pending_chats", {
    supplier_id: suppliers.items.length ? suppliers.items[0].id : "",
  });
  const cards = data.items.map((item) =>
    h("div", { class: "card" }, [
      h("p", { class: "cardtext", text: item.title || String(item.chat_id) }),
      h("p", { class: "meta", text: metaLine([item.chat_type, timeOf(item.created_at)]) }),
      h("div", { class: "actions" }, [
        button(item.labels.supplier, "chip", () =>
          run(async () => {
            await post("/pending-chats/" + item.chat_id + "/supplier", {
              supplier_id: Number(draft.supplier_id),
            });
            await render();
          })
        ),
        button(item.labels.client, "chip", () =>
          run(async () => {
            await post("/pending-chats/" + item.chat_id + "/client-group");
            await render();
          })
        ),
        button(item.labels.ignore, "ghost", () =>
          run(async () => {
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
  blocks.push(cards.length ? cards : [stateNode(U("empty"))]);
  show(screenNode(L("pending_chats"), blocks, []));
}

/* owner: price hub ---------------------------------------------------- */

async function screenPrice() {
  const status = await get("/price/parser-status");
  const publish = await get("/price/publish-channels");
  const channels = await get("/price/channels");
  const bots = await get("/price/supplier-bots");
  const draft = draftFor("/price", { chat_id: "", channel: "" });
  const blocks = [
    h("div", { class: "card" }, [
      h("p", {
        class: "cardtext",
        text: metaLine([
          U("parser"),
          status.ready ? U("ready") : U("not_ready"),
          String(status.unparsed_raw_prices),
        ]),
      }),
    ]),
    sectionTitle(U("publish_channels")),
    listOrEmpty(
      publish.items.map((item) =>
        h("div", { class: "row" }, [
          h("span", { class: "main", text: item.title || String(item.chat_id) }),
          button(item.active ? U("toggle_off") : U("toggle_on"), "chip", () =>
            run(async () => {
              await post("/price/publish-channels/" + item.id + "/toggle");
              await render();
            })
          ),
        ])
      ),
      U("empty")
    ),
    h("div", { class: "card" }, [
      field(U("chat"), input("text", draft.chat_id, (value) => (draft.chat_id = value))),
      button(U("add"), "primary", () =>
        run(async () => {
          await post("/price/publish-channels", { chat_id: Number(draft.chat_id) });
          draft.chat_id = "";
          await render();
        })
      ),
    ]),
    sectionTitle(U("parser_channels")),
    listOrEmpty(
      channels.items.map((item) =>
        h("div", { class: "row" }, [
          h("span", {
            class: "main",
            text: item.title || item.username || String(item.channel_id),
          }),
          h("span", { class: "badge", text: item.status }),
          button(U("delete"), "ghost", () =>
            run(async () => {
              await drop("/price/channels/" + item.id);
              await render();
            })
          ),
        ])
      ),
      U("empty")
    ),
    h("div", { class: "card" }, [
      field(U("channel"), input("text", draft.channel, (value) => (draft.channel = value))),
      button(U("add"), "primary", () =>
        run(async () => {
          await post("/price/channels", { channel: draft.channel });
          draft.channel = "";
          await render();
        })
      ),
    ]),
  ];
  if (!bots.disabled) {
    blocks.push(
      sectionTitle(U("supplier_bots")),
      listOrEmpty(
        (bots.items || []).map((item) => passthroughRow(item)),
        U("empty")
      )
    );
  }
  show(
    screenNode(L("price"), blocks, [
      button(U("run_morning"), "primary", () =>
        run(async () => {
          const data = await post("/price/morning-price");
          state.note = detailOf(data) || U("saved");
          await render();
        })
      ),
    ])
  );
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
        h("div", { class: "card" }, [h("p", { class: "cardtext", text: data.text })]),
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
        h("div", { class: "card" }, [
          field(U("name"), input("text", draft.name, (value) => (draft.name = value))),
          field(U("telegram_id"), input("text", draft.telegram_id, (value) => (draft.telegram_id = value))),
          button(U("add"), "primary", () =>
            run(async () => {
              const body = { name: draft.name };
              if (draft.telegram_id) body.telegram_id = Number(draft.telegram_id);
              await post("/suppliers", body);
              dropDraft("/suppliers");
              await render();
            })
          ),
        ]),
      ],
      []
    )
  );
}

async function screenEmployees() {
  const data = await get("/employees");
  const draft = draftFor("/employees", { name: "", telegram_id: "" });
  const rows = data.items.map((item) =>
    h("div", { class: "row" }, [
      h("span", { class: "main", text: item.name }),
      h("span", { class: "meta", text: String(item.telegram_id) }),
      button(item.active ? U("toggle_off") : U("toggle_on"), "chip", () =>
        run(async () => {
          await post("/employees/" + item.id + "/toggle");
          await render();
        })
      ),
      button(U("delete"), "ghost", () =>
        run(async () => {
          if (!window.confirm(U("confirm_delete"))) return;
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
        h("div", { class: "card" }, [
          field(U("name"), input("text", draft.name, (value) => (draft.name = value))),
          field(U("telegram_id"), input("text", draft.telegram_id, (value) => (draft.telegram_id = value))),
          button(U("add"), "primary", () =>
            run(async () => {
              await post("/employees", {
                name: draft.name,
                telegram_id: Number(draft.telegram_id || 0),
              });
              dropDraft("/employees");
              await render();
            })
          ),
        ]),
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
          const answer = window.prompt(U("price"), item.markup_rub || "");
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
              text: metaLine([item.id, item.kind, item.status, item.attempts]),
            }),
            h("span", { class: "meta", text: metaLine([item.last_error, timeOf(item.created_at)]) }),
            button(L("retry"), "chip", () =>
              run(async () => {
                if (queue === "outbox" && !window.confirm(U("confirm_replay"))) return;
                const payload = await post("/dead-letters/" + queue + "/" + item.id + "/replay", {
                  confirmed: queue === "outbox",
                });
                state.note = detailOf(payload);
                await render();
              })
            ),
            button(L("close"), "ghost", () =>
              run(async () => {
                if (!window.confirm(U("confirm_close_dlq"))) return;
                const payload = await post("/dead-letters/" + queue + "/" + item.id + "/close", {});
                state.note = detailOf(payload);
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
      [section(U("queue_inbox"), data.inbox, "inbox"), section(U("queue_outbox"), data.outbox, "outbox")],
      []
    )
  );
}

async function screenBusiness() {
  const data = await get("/business");
  const rows = data.items.map((item) =>
    row(
      metaLine([item.tg_user_id, item.can_reply ? U("ready") : U("not_ready")]),
      metaLine([item.business_connection_id, timeOf(item.created_at)])
    )
  );
  show(screenNode(L("business"), listOrEmpty(rows, U("empty")), []));
}

/* ------------------------------------------------------------------ boot */

function initDataFromLocation() {
  if (bridge && bridge.initData) return bridge.initData;
  const params = new URLSearchParams(location.search);
  return params.get("init_data") || "";
}

async function boot() {
  applyBridge();
  const raw = initDataFromLocation();
  if (!raw) {
    renderDenied(U("sign_in"));
    return;
  }
  try {
    state.me = await call("/session", { init_data: raw }, "POST");
  } catch (err) {
    renderDenied(err instanceof DeniedError ? U("access_denied") : U("error"));
    return;
  }
  buildNav();
  window.addEventListener("hashchange", () => {
    if (skipHashChange) {
      skipHashChange = false;
      render();
      return;
    }
    state.note = null;
    render();
  });
  await render();
}

boot();
