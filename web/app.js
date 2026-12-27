"use strict";
const $ = (selector) => document.querySelector(selector);
const node = (tag, text = "", cls = "") => {
  const el = document.createElement(tag);
  el.textContent = text;
  el.className = cls;
  return el;
};
function button(label, fn, cls = "choice") {
  const b = node("button", label, cls);
  b.type = "button";
  b.onclick = fn;
  return b;
}
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#" + name);
  svg.append(use);
  return svg;
}
function dietMark(type) {
  const m = node("span", "", "diet-mark " + (type || "veg"));
  m.title =
    type === "veg"
      ? "Vegetarian"
      : type === "egg"
        ? "Contains egg"
        : "Non-vegetarian";
  m.setAttribute("aria-hidden", "true");
  return m;
}
function spiceDots(level) {
  const wrap = node("span", "", "spice-dots");
  wrap.title = "Heat " + level + "/5";
  wrap.setAttribute("aria-hidden", "true");
  for (let n = 1; n <= 5; n++) {
    wrap.append(node("i", "", n <= level ? "on" : ""));
  }
  return wrap;
}
function safetyPill(list) {
  const pill = node("span", "", "safety-pill " + (list.length ? "warn" : "ok"));
  pill.append(
    icon(list.length ? "alert" : "check"),
    document.createTextNode(
      list.length
        ? "Contains " + list.join(", ").replaceAll("_", " ")
        : "No allergens listed",
    ),
  );
  return pill;
}
let revision;
let token = sessionStorage.getItem("token"),
  profile,
  cart,
  busy = false,
  speak = false,
  watcher,
  timer;
const dietNames = {
  veg: "Vegetarian",
  nonveg: "Non-veg",
  jain: "Jain",
  eggetarian: "Eggetarian",
};
const cities = ["Bengaluru", "Mumbai", "Delhi", "Pune", "Hyderabad", "Chennai"];
const allergens = [
  "peanut",
  "tree_nut",
  "soy",
  "dairy",
  "egg",
  "gluten",
  "shellfish",
];
function error(message) {
  if ($("#dialog").open && $("#error")) {
    $("#error").textContent = message;
    return;
  }
  const toast = $("#toast");
  const dismiss = button("×", () => (toast.hidden = true), "");
  dismiss.setAttribute("aria-label", "Dismiss notification");
  toast.replaceChildren(document.createTextNode(message), dismiss);
  toast.hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => (toast.hidden = true), 5000);
}
async function api(path, body, method, signal) {
  const headers = {};
  if (token) headers.Authorization = "Bearer " + token;
  if (body) headers["Content-Type"] = "application/json";
  const res = await fetch("/api/" + path, {
    method: method || (body ? "POST" : "GET"),
    headers,
    body: body && JSON.stringify(body),
    signal: signal || AbortSignal.timeout(90000),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    const err = new Error(
      typeof data.detail == "string"
        ? data.detail
        : data.detail?.[0]?.msg || "Please check your details and retry.",
    );
    err.status = res.status;
    if (res.status === 401 && token && path !== "login") expire();
    throw err;
  }
  return res;
}
const json = async (...args) => (await api(...args)).json();
function session(value, member) {
  token = value;
  sessionStorage.setItem("token", value);
  sessionStorage.setItem("member", member ? "yes" : "no");
}
function expire() {
  watcher?.abort();
  window.speechSynthesis?.cancel();
  sessionStorage.removeItem("token");
  sessionStorage.removeItem("member");
  token = profile = cart = null;
  reset();
  for (const id of [
    "lines",
    "bill",
    "tracking",
    "tags",
    "address",
    "starters",
    "guardrails",
    "usualCard",
    "contextPill",
    "count",
    "announce",
    "basket span",
    "city span",
  ])
    $("#" + id).replaceChildren();
  $("#guardrails").hidden = true;
  $("#usualCard").hidden = true;
  $("#contextPill").hidden = true;
  $("#state").textContent = "Expired";
  $("#prompt").value = "";
  $("#account").textContent = "Sign in";
  $("#compose").inert = true;
  $("#basket").disabled = $("#past").disabled = true;
  modal("Session expired");
  content.append(
    node(
      "p",
      "Sign in again to recover saved orders or start a new guest session.",
    ),
    button("Sign in", () => account(), "dark"),
    button("Start as guest", () => location.reload(), "link"),
  );
}
async function loadContext() {
  if (!token || !profile) return;
  try {
    const ctx = await json("context");
    if (!profile || ctx.city !== profile.city) return;
    const pill = $("#contextPill");
    const weather =
      ctx.temp_c !== null && ctx.condition
        ? " · " + ctx.temp_c + "°C " + ctx.condition
        : "";
    pill.replaceChildren(
      icon("cloud"),
      document.createTextNode(ctx.period + " in " + ctx.city + weather),
    );
    pill.hidden = false;
    if (ctx.suggestion) renderStarters(ctx.suggestion);
  } catch {
    // Graceful fallback keeps local time-of-day starters visible.
  }
}
function updateUsual(orders) {
  const card = $("#usualCard");
  const last = (orders || []).find((o) => o.status !== "CANCELLED");
  if (!last || !last.items?.length) {
    card.hidden = true;
    card.replaceChildren();
    return;
  }
  const meta = node("div", "", "usual-meta");
  meta.append(
    icon("repeat"),
    document.createTextNode(
      "Your usual · " + last.restaurant + " · ₹" + last.total,
    ),
  );
  card.replaceChildren(meta, button("Reorder", () => say("My usual"), ""));
  card.hidden = false;
}
async function init() {
  try {
    if (!token) session((await json("eval/token", {})).token, false);
    profile = await json("profile");
    $("#account").textContent =
      sessionStorage.member === "yes" ? "Sign out" : "Sign in";
    preferences();
    $("#state").textContent =
      sessionStorage.member === "yes" ? "Genie" : "Genie · Guest";
    await refresh();
    const orders = await json("orders");
    updateUsual(orders);
    const latest = orders[0];
    if (latest && !["CANCELLED", "DELIVERED"].includes(latest.status))
      track(latest.order_id);
    loadContext();
  } catch (e) {
    if (e.status === 401) return;
    $("#state").textContent = "Disconnected";
    error("Connection failed. Reload to retry.");
  }
}
function renderStarters(ctxSuggestion) {
  const hour = Number(
    new Intl.DateTimeFormat("en-GB", {
      timeZone: "Asia/Kolkata",
      hour: "2-digit",
      hourCycle: "h23",
    }).format(new Date()),
  );
  const fallbackMeal =
    hour < 11
      ? "A light breakfast"
      : hour < 16
        ? "A light lunch"
        : hour < 19
          ? "A light snack"
          : "A mild dinner";
  const mealLabel = ctxSuggestion?.label || fallbackMeal;
  const mealMsg = ctxSuggestion?.prompt || fallbackMeal;
  $("#starters").replaceChildren();
  const entries = [
    ["flame", "t-spice", "Spicy under ₹300", "Heat 4–5 · under budget", "Something spicy under ₹300"],
    ["bowl", "t-meal", mealLabel, "Matched to time & weather", mealMsg],
    ["bolt", "t-fast", "Here in 30 minutes", "Fastest nearby kitchens", "Find food in 30 minutes"],
    [
      "star",
      "t-star",
      "Top picks near me",
      "Highest rated within ₹" + profile.budget,
      "Show highest rated food under ₹" + profile.budget,
    ],
  ];
  for (const [ic, tint, label, sub, msg] of entries) {
    const b = button("", () => say(msg), "");
    const badge = node("span", "", "starter-icon " + tint);
    badge.append(icon(ic));
    const copy = node("span", "", "starter-copy");
    copy.append(node("strong", label), node("small", sub));
    const go = icon("arrow");
    go.classList.add("go");
    b.append(badge, copy, go);
    $("#starters").append(b);
  }
  const h = $("#hinglishStrip");
  if (h) {
    const chip = button(
      "",
      () => say("Mujhe kuch teekha chahiye 300 ke andar, bina peanuts"),
      "hinglish-chip",
    );
    chip.append(
      icon("globe"),
      document.createTextNode("Try Hinglish · "),
      node("strong", "“teekha 300 ke andar, bina peanuts”"),
    );
    h.replaceChildren(chip);
  }
}
function preferences() {
  $("#city span").textContent = profile.city;
  $("#tags").replaceChildren(
    ...[
      dietNames[profile.diet],
      "₹" + profile.budget + " budget",
      ...profile.allergens.map((x) => "No " + x.replace("_", " ")),
    ].map((t) => node("span", t)),
  );
  $("#address").textContent = profile.address + ", " + profile.city;
  const gr = $("#guardrails");
  gr.replaceChildren();
  const chips = [
    dietNames[profile.diet],
    "₹" + profile.budget + " budget",
    ...profile.allergens.map((x) => "No " + x.replace("_", " ")),
  ];
  for (const text of chips) {
    const pill = button("", settings, "");
    pill.setAttribute("aria-label", "Edit preference: " + text);
    pill.append(icon("shield"), document.createTextNode(text));
    gr.append(pill);
  }
  gr.hidden = false;
  renderStarters();
}
function row(a, b) {
  const el = node("div", "", "receipt");
  el.append(node("span", a), node("strong", b));
  return el;
}
async function refresh() {
  cart = await json("tools/view_cart", {});
  const count = cart.items.reduce((n, i) => n + i.quantity, 0);
  $("#count").textContent = count + (count === 1 ? " item" : " items");
  $("#basket span").textContent = count;
  $("#basket").setAttribute(
    "aria-label",
    "Open cart, " + $("#count").textContent,
  );
  const lines = $("#lines"),
    bill = $("#bill");
  lines.replaceChildren();
  bill.replaceChildren();
  if (!count) {
    const empty = node("div");
    empty.id = "empty";
    empty.append(
      icon("bag"),
      node("h3", "Your cart is empty"),
      node("p", "Ask Genie for a dish to get started."),
      button("Browse top picks", () => say("Show three options"), "empty-cta"),
    );
    lines.append(empty);
    return;
  }
  lines.append(node("h3", cart.restaurant));
  for (const i of cart.items) {
    const line = node("div", "", "line"),
      info = node("div"),
      step = node("div", "", "step");
    const title = node("div", "", "line-title");
    title.append(dietMark(i.veg_type), node("strong", i.name));
    info.append(
      title,
      node(
        "small",
        i.veg_type + " · Heat " + i.spice_level + "/5 · ★ " + i.rating,
      ),
      safetyPill(i.allergens),
    );
    const modify = (n) =>
      say(
        n ? "Set " + i.id + " quantity " + n : "Remove " + i.id,
        revision,
        n ? n + " × " + i.name : "Remove " + i.name,
      );
    step.append(
      button("−", () => modify(i.quantity - 1), ""),
      node("span", i.quantity),
      button("+", () => modify(i.quantity + 1), ""),
    );
    step.firstChild.setAttribute(
      "aria-label",
      (i.quantity === 1 ? "Remove " : "Decrease quantity of ") + i.name,
    );
    step.lastChild.setAttribute("aria-label", "Increase quantity of " + i.name);
    info.append(node("small", "₹" + i.price + " each"), step);
    line.append(info, node("strong", "₹" + i.quantity * i.price));
    lines.append(line);
  }
  bill.append(
    node("small", cart.destination || $("#address").textContent),
    row("Estimated delivery", cart.eta_minutes + " min"),
    row("Total", "₹" + cart.total),
  );
  if (cart.over_budget) bill.append(node("small", "Above your saved budget"));
  bill.append(
    button("Review cart", () => say("Review cart"), "dark"),
    button("Clear cart", () => say("Clear cart"), "link"),
  );
}
function bottom() {
  $("#scroll").scrollTop = $("#scroll").scrollHeight;
}
function append(el) {
  $("#hello").hidden = true;
  $("#thread").hidden = false;
  $("#messages").append(el);
  bottom();
  return el;
}
async function stream(res, receive) {
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let end;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const [kind, data] = buffer.slice(0, end).split("\n");
      buffer = buffer.slice(end + 2);
      if (kind.startsWith("event: ") && data)
        receive(kind.slice(7), JSON.parse(data.slice(6)));
    }
  }
}
function receipt(c) {
  const card = node(
    "section",
    "",
    "preview" + (c.total > 2000 || c.over_budget ? " high-value" : ""),
  );
  const head = node("div", "", "preview-head");
  const eta = node("span", "", "eta-badge");
  eta.append(icon("clock"), document.createTextNode(c.eta_minutes + " min"));
  head.append(node("strong", "Review your order"), eta);
  card.append(head, node("h2", c.restaurant));
  for (const i of c.items) {
    const block = node("div", "", "preview-item");
    block.append(row(i.quantity + " × " + i.name, "₹" + i.price * i.quantity));
    const meta = node("div", "", "preview-item-meta");
    meta.append(
      dietMark(i.veg_type),
      document.createTextNode("₹" + i.price + " each · " + i.veg_type),
      spiceDots(i.spice_level),
      document.createTextNode("Heat " + i.spice_level + "/5 · ★ " + i.rating),
    );
    block.append(meta, safetyPill(i.allergens));
    card.append(block);
  }
  const totalRow = row("Total · " + c.eta_minutes + " min", "₹" + c.total);
  totalRow.classList.add("preview-total");
  card.append(totalRow);
  const pct = Math.min(100, Math.round((c.total / profile.budget) * 100));
  const meter = node("div", "", "meter");
  const fill = node(
    "div",
    "",
    "meter-fill" + (c.over_budget ? " over" : pct >= 80 ? " warn" : ""),
  );
  fill.style.width = pct + "%";
  meter.append(fill);
  card.append(meter);
  card.append(
    node(
      "small",
      dietNames[profile.diet] +
        " profile · ₹" +
        Math.abs(profile.budget - c.total) +
        (c.over_budget ? " over" : " left in") +
        " saved budget",
    ),
  );
  const dest = node("div", "", "dest-line");
  dest.append(
    icon("pin"),
    document.createTextNode(c.destination || $("#address").textContent),
  );
  card.append(dest);
  if (c.total > 2000 || c.over_budget) {
    const bar = node("div", "", "step-bar");
    bar.setAttribute("aria-hidden", "true");
    bar.append(node("span", "", "lit"), node("span", ""));
    const warn = node("div", "", "warning");
    warn.append(
      icon("alert"),
      document.createTextNode(
        (c.total > 2000 ? "Above ₹2,000. " : "") +
          (c.over_budget ? "Over budget. " : "") +
          "You’ll need to approve twice.",
      ),
    );
    card.append(bar, warn);
  }
  return card;
}
function traceRow(name, args) {
  const line = node("div", "", "trace-step");
  line.append(node("span", name, "trace-name"));
  for (const [k, v] of Object.entries(args || {})) {
    if (v === null || v === undefined || v === "") continue;
    const val = Array.isArray(v) ? v.join(",") : String(v);
    line.append(node("span", k + ": " + val, "trace-arg"));
  }
  return line;
}
function followUpChips(kind, rev) {
  const presets = {
    preview: [
      ["Make it two", "make it two"],
      ["Less spicy", "swap for something less spicy"],
    ],
    placed: [
      ["Where is it?", "track order"],
      ["Order again later", "show three options"],
    ],
    unavailable: [
      ["Show safe options", "Show three options"],
      ["Cheaper picks", "Show cheapest food under ₹" + profile.budget],
    ],
    clarify: [
      ["Something spicy", "Something spicy under ₹300"],
      ["Show 3 options", "Show three options"],
    ],
    declined: [["Show 3 options", "Show three options"]],
  };
  const items = presets[kind];
  if (!items?.length) return null;
  const wrap = node("div", "", "quick-chips");
  for (const [label, prompt] of items) {
    wrap.append(button(label, () => say(prompt, rev), "quick-chip"));
  }
  return wrap;
}
function optionCard(i, qty, rev) {
  const pick = button(
    "",
    () => say("Add " + i.id, rev, "Choose " + i.name),
    "choice pick",
  );
  const head = node("div", "", "pick-head");
  const title = node("span", "", "pick-title");
  title.append(dietMark(i.veg_type), document.createTextNode(
    (qty > 1 ? qty + " × " : "") + i.name,
  ));
  head.append(title, node("span", "₹" + i.price * qty, "pick-price"));
  const meta = node("div", "", "pick-meta");
  meta.append(
    document.createTextNode(i.eta_minutes + " min · "),
    spiceDots(i.spice_level),
    document.createTextNode("Heat " + i.spice_level + "/5 · ★ " + i.rating),
  );
  const fit = node("div", "", "fit-row");
  if (i.jain_friendly) fit.append(node("span", "✓ Jain", "fit-chip"));
  else if (i.veg_type === "veg") fit.append(node("span", "✓ Veg", "fit-chip"));
  if (i.price * qty <= profile.budget)
    fit.append(node("span", "✓ In budget", "fit-chip"));
  for (const a of profile.allergens.slice(0, 2))
    fit.append(node("span", "✓ No " + a.replace("_", " "), "fit-chip"));
  pick.append(head, meta, safetyPill(i.allergens), fit);
  return pick;
}
async function say(text, seen = revision, display = text) {
  if (busy || !text.trim() || !profile) return;
  busy = true;
  $("#sendBtn").disabled = true;
  revision = undefined;
  const typed = $("#prompt").value === text;
  if (typed) $("#prompt").value = "";
  $("#city").disabled = $("#edit").disabled = $("#fresh").disabled = true;
  drawer(false);
  $("#dialog").close();
  document
    .querySelectorAll(".actions, .quick-chips")
    .forEach((group) => group.remove());
  append(node("div", display, "user"));
  const trace = append(node("details", "", "trace")),
    summary = node("summary", "Checking your request…", "loading");
  trace.append(summary);
  const typing = append(node("div", "", "typing-dots"));
  typing.setAttribute("aria-hidden", "true");
  typing.append(node("i"), node("i"), node("i"));
  const bubble = append(node("div", "", "bottext"));
  bubble.hidden = true;
  const calls = [];
  let complete = false;
  try {
    await stream(
      await api("chat", { message: text, revision: seen }),
      (type, data) => {
        if (type === "tool") {
          calls.push(data.name);
          summary.textContent =
            calls.length +
            (calls.length === 1 ? " tool call · " : " tool calls · ") +
            calls.join(" → ");
          trace.append(traceRow(data.name, data.args));
        } else if (type === "delta") {
          typing.remove();
          bubble.hidden = false;
          bubble.textContent += data;
        } else if (type === "error") {
          throw new Error(data);
        } else if (type === "done") {
          complete = true;
          typing.remove();
          summary.classList.remove("loading");
          trace.hidden = !calls.length;
          bubble.hidden = false;
          revision = data.revision;
          bubble.textContent = data.text;
          if (data.kind === "preview" && data.cart) {
            bubble.classList.add("receipt-wrap");
            bubble.replaceChildren(receipt(data.cart));
          } else if (data.kind === "reconfirm") {
            const box = node("div", "", "reconfirm-card");
            const bar = node("div", "", "step-bar");
            bar.setAttribute("aria-hidden", "true");
            bar.append(node("span", "", "done"), node("span", "", "lit"));
            box.append(
              node("strong", "Step 2 of 2 · Final confirmation"),
              node("div", data.text),
              bar,
            );
            bubble.classList.add("receipt-wrap");
            bubble.replaceChildren(box);
          }
          $("#announce").textContent = data.text;
          const actions = append(node("div", "", "actions"));
          if (["preview", "reconfirm", "budget"].includes(data.kind)) {
            actions.append(
              button(
                data.kind === "budget"
                  ? "Yes, add for review"
                  : data.kind === "preview"
                    ? data.cart?.requires_second_confirmation
                      ? "Approve first step"
                      : "Place order"
                    : "Approve & place order",
                () => say("yes", data.revision),
                "dark",
              ),
              button("No thanks", () => say("no", data.revision)),
            );
          }
          if (data.kind === "reconfirm" || data.kind === "preview") {
            const approve = actions.firstChild;
            approve.disabled = true;
            setTimeout(
              () => (approve.disabled = false),
              data.kind === "reconfirm" ? 1100 : 550,
            );
          }
          for (const i of data.choices || []) {
            actions.append(optionCard(i, data.quantity || 1, data.revision));
          }
          if (!actions.childElementCount) actions.remove();
          const chips = followUpChips(data.kind, data.revision);
          if (chips) append(chips);
          if (data.order) track(data.order.order_id);
          if (speak && window.speechSynthesis) {
            speechSynthesis.cancel();
            const voice = new SpeechSynthesisUtterance(data.text);
            voice.lang = "en-IN";
            speechSynthesis.speak(voice);
          }
        }
        bottom();
      },
    );
    if (!complete)
      throw new Error("Chat interrupted. Check your cart and orders.");
  } catch (e) {
    typing.remove();
    summary.classList.remove("loading");
    bubble.hidden = false;
    bubble.classList.add("is-error");
    if (!token) return;
    if (typed && !$("#prompt").value) $("#prompt").value = text;
    trace.hidden = !calls.length;
    bubble.textContent =
      e instanceof TypeError || e.name === "TimeoutError"
        ? "Connection interrupted. Check Orders and your cart before retrying."
        : e.message;
    $("#announce").textContent = bubble.textContent;
    const retryWrap = append(node("div", "", "actions"));
    const retryBtn = button(
      "",
      () => say(text, seen, display),
      "retry-btn",
    );
    retryBtn.append(icon("refresh"), document.createTextNode("Retry"));
    retryWrap.append(retryBtn);
  } finally {
    try {
      if (token) await refresh();
    } catch (e) {
      error(e.message);
    }
    busy = false;
    $("#city").disabled = $("#edit").disabled = $("#fresh").disabled = false;
    $("#sendBtn").disabled = false;
    bottom();
  }
}
const stages = [
  "PLACED",
  "ACCEPTED",
  "PREPARING",
  "OUT_FOR_DELIVERY",
  "DELIVERED",
  "CANCELLED",
];
const stepLabels = ["Placed", "Accepted", "Kitchen", "Way", "Done"];
const stepMessages = [
  "Waiting for restaurant confirmation",
  "Kitchen accepted · preparing soon",
  "Chef is preparing your meal",
  "Rider is on the way to you",
  "Delivered · enjoy your meal!",
];
const seenStatuses = new Map();
function buildStepper(stage) {
  const wrap = node("div", "", "stepper");
  wrap.setAttribute("aria-hidden", "true");
  const fill = node("div", "", "stepper-fill");
  fill.style.width = Math.min(80, Math.max(0, (stage / 4) * 80)) + "%";
  wrap.append(fill);
  for (let idx = 0; idx < stepLabels.length; idx++) {
    const cls =
      idx < stage || stage === 4
        ? "done"
        : idx === stage
          ? "active"
          : "";
    const step = node("div", "", "stepper-step " + cls);
    const dot = node("span", "", "stepper-dot");
    if (cls === "done") dot.append(icon("check"));
    step.append(dot, node("span", stepLabels[idx]));
    wrap.append(step);
  }
  return wrap;
}
async function track(id) {
  watcher?.abort();
  const controller = new AbortController();
  watcher = controller;
  const signal = controller.signal;
  for (let attempt = 0; attempt < 4 && !signal.aborted; attempt++) {
    try {
      await stream(
        await api(
          "orders/" + encodeURIComponent(id) + "/events",
          null,
          "GET",
          signal,
        ),
        (type, o) => {
          if (signal.aborted) return;
          if (type === "error") {
            if (o === "Session expired") expire();
            throw new Error("Tracking unavailable");
          }
          if (type !== "status" || o.order_id !== id) return;
          const prev = seenStatuses.get(id) ?? -1;
          const stage = stages.indexOf(o.status);
          if (stage < prev || (prev >= 4 && stage !== prev)) return;
          const pretty = o.status.replaceAll("_", " ").toLowerCase();
          const label = o.order_id + " · " + pretty;
          const card = $("#tracking");
          card.classList.toggle("is-cancelled", o.status === "CANCELLED");
          const head = node("div", "", "track-head");
          head.append(
            node("strong", o.order_id),
            node("span", pretty, "track-badge"),
          );
          card.replaceChildren(head, row(o.restaurant, "₹" + o.total));
          if (o.status !== "CANCELLED") {
            card.append(
              buildStepper(stage),
              node("small", stepMessages[stage] || "", "track-sub"),
            );
          } else {
            card.append(
              node("small", "Order cancelled · no further updates", "track-sub"),
            );
          }
          if (stage < 2)
            card.append(
              button("Cancel order", () => say("Cancel " + id), "link"),
            );
          if (stage > prev) {
            seenStatuses.set(id, stage);
            const pill = append(
              node(
                "div",
                label,
                "status" + (o.status === "CANCELLED" ? " is-cancelled" : ""),
              ),
            );
            $("#announce").textContent = label;
            if (o.status !== "CANCELLED") {
              updateUsual([o]);
            }
            void pill;
          }
        },
      );
      if (seenStatuses.get(id) >= 4) return;
    } catch (e) {
      if (signal.aborted) return;
    }
    if (attempt < 3)
      await new Promise((resolve) => setTimeout(resolve, 1000 * 2 ** attempt));
  }
  if (!signal.aborted) error("Tracking paused. Open Orders to reconnect.");
}
const dialog = $("#dialog"),
  content = $("#content");
function modal(title) {
  content.replaceChildren(node("h2", title));
  content.firstChild.id = "title";
  if (!dialog.open) dialog.showModal();
}
function field(form, label, name, value = "", type = "text", options) {
  const box = node("label", label),
    input = node(options ? "select" : "input");
  input.name = name;
  if (options) {
    for (const [key, val] of Object.entries(options))
      input.add(new Option(val, key));
  } else input.type = type;
  input.value = value;
  box.append(input);
  form.append(box);
  return input;
}
function formEnd(form, label, fn) {
  const err = node("div");
  err.id = "error";
  err.setAttribute("role", "alert");
  const submit = node("button", label, "dark");
  form.append(err, submit);
  content.append(form);
  form.onsubmit = async (e) => {
    e.preventDefault();
    submit.disabled = true;
    submit.textContent = "Working…";
    try {
      await fn(Object.fromEntries(new FormData(form)));
      dialog.close();
    } catch (e) {
      error(e.message);
    } finally {
      submit.disabled = false;
      submit.textContent = label;
    }
  };
}
function settings() {
  if (!profile || busy) return;
  modal("Delivery & preferences");
  const form = node("form");
  field(
    form,
    "City",
    "city",
    profile.city,
    "text",
    Object.fromEntries(cities.map((c) => [c, c])),
  );
  field(form, "Delivery address", "address", profile.address).required = true;
  const coords = node("details");
  coords.append(node("summary", "Optional map coordinates"));
  for (const k of ["lat", "lng"])
    field(
      coords,
      k === "lat" ? "Latitude" : "Longitude",
      k,
      profile[k] ?? "",
      "number",
    ).step = "any";
  form.append(coords);
  field(form, "Diet", "diet", profile.diet, "text", dietNames);
  const budget = field(
    form,
    "Default budget (₹)",
    "budget",
    profile.budget,
    "number",
  );
  budget.min = 1;
  budget.max = 100000;
  budget.required = true;
  const presets = node("div", "", "budget-presets");
  const syncPresets = () => {
    presets.querySelectorAll("button").forEach((b) => {
      b.classList.toggle("selected", Number(budget.value) === Number(b.dataset.val));
    });
  };
  for (const amt of [300, 500, 1000, 2000, 5000]) {
    const b = button("₹" + amt, () => {
      budget.value = amt;
      syncPresets();
    }, "");
    b.dataset.val = String(amt);
    presets.append(b);
  }
  budget.oninput = syncPresets;
  syncPresets();
  form.append(presets);
  const choices = node("div");
  choices.id = "checks";
  for (const a of allergens) {
    const label = node("label"),
      input = node("input");
    input.type = "checkbox";
    input.checked = profile.allergens.includes(a);
    input.value = a;
    label.append(input, document.createTextNode(a.replace("_", " ")));
    choices.append(label);
  }
  form.append(
    node("strong", "Allergens to exclude"),
    choices,
    node(
      "small",
      "ETA uses the city centre unless you enter both coordinates. Saving clears your current cart.",
    ),
  );
  formEnd(form, "Save preferences", async (data) => {
    data.allergens = [...choices.querySelectorAll("input:checked")].map(
      (i) => i.value,
    );
    data.budget = Number(data.budget);
    for (const k of ["lat", "lng"])
      data[k] = data[k] === "" ? null : Number(data[k]);
    profile = await json("profile", data, "PUT");
    preferences();
    reset();
    await refresh();
    loadContext();
  });
}
function account(signup = false) {
  modal(signup ? "Create an account" : "Welcome back");
  const form = node("form");
  field(form, "Email", "email", "", "email").required = true;
  const pass = field(
    form,
    "Password · at least 10 characters",
    "password",
    "",
    "password",
  );
  pass.minLength = 10;
  pass.required = true;
  form.append(
    node(
      "small",
      signup
        ? "Uses your current preferences. Guest carts and orders stay separate."
        : "Sign in to access your saved profile and previous orders.",
    ),
  );
  formEnd(form, signup ? "Create account" : "Sign in", async (data) => {
    if (signup && profile) data.profile = profile;
    const result = await json(signup ? "signup" : "login", data);
    watcher?.abort();
    window.speechSynthesis?.cancel();
    session(result.token, true);
    location.reload();
  });
  content.append(
    button(
      signup ? "Already registered? Sign in" : "Create an account",
      () => account(!signup),
      "link",
    ),
  );
}
function reset() {
  revision = undefined;
  $("#messages").replaceChildren();
  $("#hello").hidden = false;
  $("#thread").hidden = true;
  drawer(false);
}
$("#edit").onclick = $("#city").onclick = settings;
$("#fresh").onclick = async () => {
  if (busy || !profile) return;
  try {
    await json("chat/reset", {});
    reset();
  } catch (e) {
    error(e.message);
  }
};
const compact = matchMedia("(max-width:800px)");
function drawer(open) {
  const panel = $("#cart");
  const wasOpen = panel.classList.contains("open");
  panel.classList.toggle("open", open);
  $("header").inert = $(".chat").inert = open;
  $("#basket").setAttribute("aria-expanded", String(open));
  if (open) {
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");
    panel.scrollTop = 0;
    $("#closeCart").focus();
  } else {
    panel.setAttribute("role", "complementary");
    panel.removeAttribute("aria-modal");
    if (wasOpen) $("#basket").focus();
  }
}
compact.onchange = () => drawer(false);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !dialog.open) drawer(false);
});
$("#basket").onclick = () => drawer(true);
$("#closeCart").onclick = () => drawer(false);
$("#exit").onclick = () => dialog.close();
$("#compose").onsubmit = (e) => {
  e.preventDefault();
  say($("#prompt").value);
};
$("#past").onclick = async () => {
  try {
    const orders = await json("orders");
    updateUsual(orders);
    modal("Recent orders");
    if (!orders.length) {
      const empty = node("div", "", "orders-empty");
      empty.append(
        icon("bag"),
        node("p", "No orders yet — try Genie to place your first simulated order."),
        button(
          "Browse top picks",
          () => {
            dialog.close();
            say("Show three options");
          },
          "empty-cta",
        ),
      );
      content.append(empty);
    }
    for (const o of orders) {
      const card = node("div", "", "order-card");
      const head = node("div", "", "order-card-head");
      const badgeCls =
        o.status === "CANCELLED"
          ? "is-cancelled"
          : o.status === "DELIVERED"
            ? ""
            : "is-active";
      head.append(
        node("strong", o.restaurant),
        node("span", o.status.replaceAll("_", " "), "order-badge " + badgeCls),
      );
      const itemsText = o.items
        .map((i) => i.quantity + " × " + i.name)
        .join(", ");
      const meta = node("div", "", "order-meta");
      meta.append(
        node("span", o.order_id + " · ₹" + o.total, "order-id"),
        button("Track " + o.order_id, () => say("Track " + o.order_id), "link"),
      );
      card.append(head, node("small", itemsText), meta);
      content.append(card);
    }
    if (orders.length)
      content.append(button("Get my usual", () => say("My usual"), "dark"));
  } catch (e) {
    error(e.message);
  }
};
$("#account").onclick = async () => {
  if (sessionStorage.member !== "yes") return account();
  try {
    await json("logout", {});
    watcher?.abort();
    window.speechSynthesis?.cancel();
    sessionStorage.removeItem("token");
    sessionStorage.removeItem("member");
    location.reload();
  } catch (e) {
    error(e.message);
  }
};
$("#audio").onclick = () => {
  if (!window.speechSynthesis)
    return error("Speech output unavailable in this browser.");
  speak = !speak;
  $("#audio").setAttribute("aria-pressed", String(speak));
  if (!speak) window.speechSynthesis?.cancel();
};
const Voice = window.SpeechRecognition || window.webkitSpeechRecognition;
$("#voice").onclick = () => {
  if (!Voice)
    return error("Speech input unavailable. Type your message instead.");
  const voice = new Voice();
  voice.lang = "en-IN";
  const oldPlaceholder = $("#prompt").placeholder;
  $("#prompt").placeholder = "Listening… speak English or Hinglish";
  voice.onresult = (e) => {
    $("#prompt").value = e.results[0][0].transcript;
    $("#prompt").focus();
  };
  voice.onend = () => {
    $("#voice").classList.remove("active");
    $("#prompt").placeholder = oldPlaceholder;
  };
  voice.onerror = () => {
    $("#prompt").placeholder = oldPlaceholder;
    error("Microphone unavailable. You can still type.");
  };
  try {
    voice.start();
  } catch {
    $("#prompt").placeholder = oldPlaceholder;
    return error("Microphone unavailable. You can still type.");
  }
  $("#voice").classList.add("active");
};
init();
const scroller = $("#scroll"),
  jumpBtn = $("#jumpBottom");
if (scroller && jumpBtn) {
  scroller.addEventListener("scroll", () => {
    const dist =
      scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
    jumpBtn.hidden = dist < 120;
  });
  jumpBtn.onclick = bottom;
}
if (window.visualViewport) {
  const fitKeyboard = () => {
    if (visualViewport.scale !== 1) return;
    document.body.style.height = visualViewport.height + "px";
    if (document.activeElement === $("#prompt")) bottom();
  };
  visualViewport.addEventListener("resize", fitKeyboard);
}
