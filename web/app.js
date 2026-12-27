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
  toast.textContent = message;
  toast.hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => (toast.hidden = true), 4500);
}
async function api(path, body, method, signal) {
  const headers = {};
  if (token) headers.Authorization = "Bearer " + token;
  if (body) headers["Content-Type"] = "application/json";
  const res = await fetch("/api/" + path, {
    method: method || (body ? "POST" : "GET"),
    headers,
    body: body && JSON.stringify(body),
    signal,
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    const err = new Error(
      typeof data.detail == "string"
        ? data.detail
        : data.detail?.[0]?.msg || "Please check your details and retry.",
    );
    err.status = res.status;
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
async function init() {
  try {
    if (!token) session((await json("eval/token", {})).token, false);
    profile = await json("profile");
    $("#account").textContent =
      sessionStorage.member === "yes" ? "Sign out" : "Sign in";
    preferences();
    await refresh();
    const latest = (await json("orders"))[0];
    if (latest && !["CANCELLED", "DELIVERED"].includes(latest.status))
      track(latest.order_id);
  } catch (e) {
    if (e.status === 401 && token) {
      sessionStorage.clear();
      token = null;
      return init();
    }
    error("Connection failed. Reload to retry.");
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
  const hour = Number(
    new Intl.DateTimeFormat("en-GB", {
      timeZone: "Asia/Kolkata",
      hour: "2-digit",
      hourCycle: "h23",
    }).format(new Date()),
  );
  const light =
    hour < 11
      ? "A light breakfast"
      : hour < 16
        ? "A light lunch"
        : hour < 19
          ? "A light snack"
          : "A mild dinner";
  $("#starters").replaceChildren();
  for (const [emoji, label, msg] of [
    ["🌶️", "Spicy under ₹300", "Something spicy under ₹300"],
    ["🥗", light, light],
    ["⏱️", "Here in 30 minutes", "Find food in 30 minutes"],
    [
      "🍽️",
      "Top picks near me",
      "Show highest rated food under ₹" + profile.budget,
    ],
  ]) {
    const b = button("", () => say(msg), "");
    b.append(
      node("span", emoji),
      document.createTextNode(label),
      icon("arrow"),
    );
    $("#starters").append(b);
  }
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
    );
    lines.append(empty);
    return;
  }
  lines.append(node("h4", cart.restaurant));
  for (const i of cart.items) {
    const line = node("div", "", "line"),
      info = node("div"),
      step = node("div", "", "step");
    info.append(
      node("strong", i.name),
      node(
        "small",
        i.veg_type + " · Heat " + i.spice_level + "/5 · ★ " + i.rating,
      ),
      node(
        "small",
        i.allergens.length
          ? "Contains " + i.allergens.join(", ").replaceAll("_", " ")
          : "No allergens listed",
      ),
    );
    const modify = (n) =>
      say(n ? "Set " + i.id + " quantity " + n : "Remove " + i.id);
    step.append(
      button("−", () => modify(i.quantity - 1), ""),
      node("span", i.quantity),
      button("+", () => modify(i.quantity + 1), ""),
    );
    info.append(step);
    line.append(info, node("strong", "₹" + i.quantity * i.price));
    lines.append(line);
  }
  bill.append(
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
async function say(text) {
  if (busy || !text.trim() || !profile) return;
  busy = true;
  $("#sendBtn").disabled = true;
  $("#prompt").value = "";
  $("aside").classList.remove("open");
  $("#dialog").close();
  document.querySelectorAll(".actions").forEach((group) => group.remove());
  append(node("div", text, "user"));
  const trace = append(node("details", "", "trace")),
    summary = node("summary", "Checking your request…");
  trace.append(summary);
  const bubble = append(node("div", "", "bottext"));
  bubble.hidden = true;
  const calls = [];
  let complete = false;
  try {
    await stream(await api("chat", { message: text }), (type, data) => {
      if (type === "tool") {
        calls.push(data.name);
        summary.textContent =
          calls.length +
          (calls.length === 1 ? " tool call · " : " tool calls · ") +
          calls.join(" → ");
        trace.append(node("div", data.name + " " + JSON.stringify(data.args)));
      } else if (type === "delta") {
        bubble.hidden = false;
        bubble.textContent += data;
      } else if (type === "error") {
        throw new Error(data);
      } else if (type === "done") {
        complete = true;
        trace.hidden = !calls.length;
        bubble.hidden = false;
        bubble.textContent = data.text;
        const actions = append(node("div", "", "actions"));
        if (["preview", "reconfirm", "budget"].includes(data.kind)) {
          actions.append(
            button(
              data.kind === "budget"
                ? "Yes, add for review"
                : data.kind === "preview"
                  ? "Yes, confirm"
                  : "Yes, approve total",
              () => say("yes"),
              "dark",
            ),
            button("No thanks", () => say("no")),
          );
        }
        for (const i of data.choices || [])
          actions.append(
            button(
              (data.quantity > 1 ? data.quantity + " × " : "") +
                i.name +
                " · ₹" +
                i.price * (data.quantity || 1) +
                " · " +
                i.eta_minutes +
                " min",
              () => say("Add " + i.id),
            ),
          );
        if (data.order) track(data.order.order_id);
        if (speak && window.speechSynthesis) {
          speechSynthesis.cancel();
          const voice = new SpeechSynthesisUtterance(data.text);
          voice.lang = "en-IN";
          speechSynthesis.speak(voice);
        }
      }
      bottom();
    });
    if (!complete)
      throw new Error("Chat interrupted. Check your cart and orders.");
  } catch (e) {
    bubble.hidden = false;
    bubble.textContent = e.message;
  } finally {
    try {
      await refresh();
    } catch (e) {
      error(e.message);
    }
    busy = false;
    $("#sendBtn").disabled = false;
    bottom();
  }
}
async function track(id) {
  watcher?.abort();
  const controller = new AbortController();
  watcher = controller;
  let last = "";
  try {
    await stream(
      await api(
        "orders/" + encodeURIComponent(id) + "/events",
        null,
        "GET",
        controller.signal,
      ),
      (type, o) => {
        if (type !== "status" || last === o.status) return;
        last = o.status;
        const label = o.status.replaceAll("_", " ").toLowerCase();
        const card = $("#tracking");
        card.replaceChildren(
          node("strong", o.order_id + " · " + label),
          row(o.restaurant, "₹" + o.total),
        );
        if (["PLACED", "ACCEPTED"].includes(last))
          card.append(
            button("Cancel order", () => say("Cancel " + o.order_id), "link"),
          );
        append(node("div", o.order_id + " · " + label, "status"));
      },
    );
  } catch (e) {
    if (e.name !== "AbortError")
      error("Tracking paused. Open Orders to reconnect.");
  }
}
const dialog = $("#dialog"),
  content = $("#content");
function modal(title) {
  content.replaceChildren(node("h2", title));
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
  const submit = node("button", label, "dark");
  form.append(err, submit);
  content.append(form);
  form.onsubmit = async (e) => {
    e.preventDefault();
    submit.disabled = true;
    try {
      await fn(Object.fromEntries(new FormData(form)));
      dialog.close();
    } catch (e) {
      error(e.message);
    } finally {
      submit.disabled = false;
    }
  };
}
function settings() {
  if (!profile) return;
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
    if (signup) data.profile = profile;
    const result = await json(signup ? "signup" : "login", data);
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
  $("#messages").replaceChildren();
  $("#hello").hidden = false;
  $("aside").classList.remove("open");
}
$("#edit").onclick = $("#city").onclick = settings;
$("#fresh").onclick = async () => {
  if (busy) return;
  try {
    await json("chat/reset", {});
    reset();
  } catch (e) {
    error(e.message);
  }
};
$("#basket").onclick = () => $("aside").classList.add("open");
$("#closeCart").onclick = () => $("aside").classList.remove("open");
$("#exit").onclick = () => dialog.close();
$("#compose").onsubmit = (e) => {
  e.preventDefault();
  say($("#prompt").value);
};
$("#past").onclick = async () => {
  try {
    const orders = await json("orders");
    modal("Recent orders");
    if (!orders.length) content.append(node("p", "No orders yet."));
    for (const o of orders) {
      content.append(
        row(o.restaurant, "₹" + o.total),
        node(
          "small",
          o.items.map((i) => i.quantity + " × " + i.name).join(", "),
        ),
        node("p", o.status.replaceAll("_", " ")),
        button("Track " + o.order_id, () => say("Track " + o.order_id), "link"),
      );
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
    sessionStorage.clear();
    location.reload();
  } catch (e) {
    error(e.message);
  }
};
$("#audio").onclick = () => {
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
  voice.onresult = (e) => {
    $("#prompt").value = e.results[0][0].transcript;
    $("#prompt").focus();
  };
  voice.onend = () => $("#voice").classList.remove("active");
  voice.onerror = () => error("Microphone unavailable. You can still type.");
  voice.start();
  $("#voice").classList.add("active");
};
init();
