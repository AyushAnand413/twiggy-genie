const $ = (s) => document.querySelector(s),
  all = (s) => [...document.querySelectorAll(s)];
const icons = {
  mic: "M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5 10v1a7 7 0 0 0 14 0v-1M12 18v4M9 22h6",
  sound: "M3 9h4l5-4v14l-5-4H3zM16 9q3 3 0 6M19 6q6 6 0 12",
  search: "M18 10a8 8 0 1 1-16 0 8 8 0 1 1 16 0m-2 6 6 6",
  pin: "M20 10c0 6-8 12-8 12S4 16 4 10a8 8 0 1 1 16 0M15 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  down: "m6 9 6 6 6-6",
  receipt: "M5 3h14v18l-3.5-2-3.5 2-3.5-2L5 21zM9 8h6m-6 5h5",
  spark: "M10 3Q11 12 19 13Q11 14 10 22Q9 14 1 13Q9 12 10 3M19 1v7m-3.5-3.5h7",
  send: "M12 20V4M5 11l7-7 7 7",
  arrow: "M5 19 19 5M6 5h13v13",
  bag: "M4 7h16l1 14H3L4 7M8 10V6a4 4 0 0 1 8 0v4",
};
function icon(name) {
  return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="${icons[name]}"/></svg>`;
}
all("[data-icon]").forEach((i) => (i.innerHTML = icon(i.dataset.icon)));
const dialog = $("dialog"),
  panel = $("#panel"),
  feed = $("#feed"),
  input = $("#message"),
  aside = $("aside"),
  send = $("#miniComposer button:not(#dictate)");
const esc = (value) =>
  String(value).replace(/[&<>"']/g, (c) => "&#" + c.charCodeAt(0) + ";");
const names = (list) =>
  list.map((s) => s.replaceAll("_", " ")).join(", ") || "none";
const money = (n) => "₹" + n.toLocaleString("en-IN");
let profile,
  session,
  cart,
  orders = [],
  version,
  thread,
  revision = 0,
  busy = false,
  opening,
  source,
  poll,
  timer,
  toastTimer,
  refreshId = 0,
  verified = false;
function notify(message) {
  if (dialog.open) {
    $("#error").textContent = message;
    return;
  }
  $("#toast").textContent = message;
  $("#toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("#toast").hidden = true), 4500);
}
async function api(path, method = "GET", body) {
  const r = await fetch("/api/" + path, {
    method,
    headers: {
      "Content-Type": "application/json",
      "X-CSRF-Token": profile?.csrf_token || "",
    },
    body: JSON.stringify(body),
  });
  if (!r.ok) {
    if (profile && path !== "login" && [401, 403].includes(r.status)) {
      sessionStorage.removeItem("thread");
      location.reload();
    }
    const detail = await r.json().catch(() => null);
    if (detail?.code)
      throw Object.assign(
        new Error(
          detail.code.replaceAll("_", " ").toLowerCase() +
            ". Check your cart or preferences.",
        ),
        detail,
      );
    const msg = {
      401: "Check your username and password.",
      409:
        path === "signup"
          ? "Username already taken."
          : "This changed elsewhere. Refresh and try again.",
      422: "Check the required fields and try again.",
      429: "Please wait a minute before trying again.",
    };
    throw Error(msg[r.status] || "Unable to connect. Please try again.");
  }
  return path === "chat" ? r : r.status === 204 ? null : r.json();
}
function modal(title, html) {
  $("#title").textContent = title;
  panel.innerHTML = html;
  $("#error").textContent = "";
  dialog.showModal();
}
$("#close").onclick = () => dialog.close();
dialog.onclose = () => {
  panel.replaceChildren();
};
function account(mode = profile ? "profile" : "login") {
  const edit = mode === "profile",
    login = mode === "login",
    p = profile || {
      city: "Bengaluru",
      budget: 1000,
      diet: "veg",
      allergens: [],
    };
  const options = (items, key) =>
    items
      .map(
        (item) =>
          `<option ${p[key] === item ? "selected" : ""}>${item}</option>`,
      )
      .join("");
  modal(
    edit ? "Your profile" : login ? "Welcome back" : "Create account",
    `<form>
 ${
   edit
     ? ""
     : `<label>Username<input name="login" autocomplete="username" required pattern="[a-zA-Z0-9_.@+\\-]{3,128}" minlength="3" placeholder="At least 3 characters"></label>
 <label>Password<input name="password" type="password" autocomplete="${login ? "current" : "new"}-password" required minlength="10" maxlength="256" placeholder="At least 10 characters"></label>`
 }
 ${
   login
     ? ""
     : `<div class="row"><label>City<select name="city">${options(Object.keys(session.cities), "city")}</select></label>
 <label>Diet<select name="diet">${options(["veg", "jain", "eggetarian", "nonveg"], "diet")}</select></label>
 <label>Budget (₹)<input type="number" name="budget" min="1" max="2147483647" required value="${p.budget}"></label></div>
 <label>Delivery address<input name="address" required maxlength="500" placeholder="Use a sample address" value="${esc(p.address || "")}"></label>
 <small>Simulated delivery from your city’s centre point.</small>
 <fieldset><legend>Allergens to avoid</legend>${["peanut", "tree_nut", "dairy", "gluten", "egg", "soy", "shellfish"].map((a) => `<label><input type="checkbox" name="allergens" value="${a}" ${p.allergens.includes(a) ? "checked" : ""}>${names([a])}</label>`).join("")}</fieldset>
 <label><input type="checkbox" name="memory" ${p.memory_enabled ? "checked" : ""}> Remember my usual orders</label>`
 }
 <button class="primary">${edit ? "Save changes" : login ? "Sign in" : "Create account"}</button></form>
 ${edit ? '<button class="plain" id="connect">Connect an assistant</button><button class="plain" id="logout">Sign out</button>' : `<button class="plain" id="change">${login ? "New here? Create account" : "Already registered? Sign in"}</button>`}`,
  );
  if (!edit && profile && session.guest)
    panel.insertAdjacentHTML(
      "afterbegin",
      "<p class='note'>Your guest cart and orders stay separate. Signing in ends this guest session.</p>",
    );
  if (edit && session.guest) $("#logout").textContent = "End guest session";
  if (!edit) $("#change").onclick = () => account(login ? "signup" : "login");
  else {
    $("#logout").onclick = async () => {
      await api("logout", "POST");
      sessionStorage.removeItem("assistant");
      sessionStorage.removeItem("thread");
      location.reload();
    };
    $("#connect").onclick = connect;
  }
  panel.querySelector("form").onsubmit = async (e) => {
    e.preventDefault();
    const f = new FormData(e.target),
      data = Object.fromEntries(f);
    const [lat, lng] =
      data.city === p.city && edit
        ? [p.lat, p.lng]
        : session.cities[data.city || p.city];
    const details = {
      city: data.city,
      diet: data.diet,
      address: data.address,
      budget: Number(data.budget),
      allergens: f.getAll("allergens"),
      lat,
      lng,
      memory_enabled: f.has("memory"),
    };

    e.submitter.disabled = true;
    try {
      if (edit) {
        await api("profile", "PATCH", { ...details, revision: p.revision });
        location.reload();
        return;
      }
      await api(mode, "POST", {
        login: data.login,
        password: data.password,
        profile: login ? undefined : details,
      });
      sessionStorage.removeItem("thread");
      sessionStorage.removeItem("assistant");
      location.reload();
    } catch (err) {
      notify(err.message);
    } finally {
      e.submitter.disabled = false;
    }
  };
}
function connect() {
  modal(
    "Connect an assistant",
    `<p>Streamable HTTP</p><code>${esc(location.origin)}/mcp</code><p>Only share access with a trusted client. It can place orders on this account.</p><button class="primary" id="issue">Copy new bearer token</button><button class="plain" id="revoke" hidden>Revoke latest token</button>`,
  );
  const revoke = $("#revoke");
  revoke.hidden = !sessionStorage.assistant;
  $("#issue").disabled = !revoke.hidden;
  revoke.onclick = async () => {
    await api("me/tokens/" + sessionStorage.assistant, "DELETE");
    sessionStorage.removeItem("assistant");
    revoke.hidden = true;
    $("#issue").disabled = false;
    $("#issue").textContent = "Copy new bearer token";
    notify("Access revoked.");
  };
  $("#issue").onclick = async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const { token, id } = await api("me/tokens", "POST");
      sessionStorage.assistant = id;
      revoke.hidden = false;
      await navigator.clipboard.writeText(token);
      button.textContent = "Copied to clipboard";
    } catch (error) {
      button.disabled = !revoke.hidden;
      notify(
        revoke.hidden
          ? error.message
          : "Clipboard unavailable. Revoke the token before trying again.",
      );
    }
  };
}
// Defer creating an anonymous owner until a visitor starts shopping or uses Genie.
async function withSession(fn) {
  await ready;
  if (!profile) {
    opening ??= api("guest", "POST")
      .then(start)
      .finally(() => (opening = null));
    await opening;
  }
  return fn();
}
$("#account").onclick = async () => {
  await ready;
  account(session.guest ? "login" : "profile");
};
$("#location").onclick = () => withSession(() => account("profile"));
$("#orders").ariaLabel = "Orders";
$("#orders").onclick = () =>
  withSession(async () => {
    await refresh();
    modal(
      "Recent orders",
      orders.map(orderHTML).join("") || "<p>No orders yet.</p>",
    );
  });
$("#preferences").onclick = () => account();
$("#reset").onclick = () => {
  sessionStorage.removeItem("thread");
  location.reload();
};
$("#bar").onclick = () => withSession(showCart);
function showCart() {
  aside.hidden = false;
  $("#shade").hidden = false;
  if (!mini.hidden) closeMini(false);
  aside.classList.add("open");
  $("#closeCart").focus();
}
function hideCart() {
  aside.hidden = $("#shade").hidden = true;
  aside.classList.remove("open");
}
$("#closeCart").onclick = $("#shade").onclick = hideCart;
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !dialog.open) {
    hideCart();
    if (!mini.hidden) closeMini(false);
  }
});
function eta(item) {
  const { eta_minutes: n, prep_minutes: m } = item;
  return n == null
    ? "ETA unavailable"
    : n + " min" + (m != null ? ` (${m} prep + ${n - m} travel)` : "");
}
function lines(o) {
  return o.lines
    .map((l) => l.quantity + " × " + esc(l.name) + " · " + money(l.subtotal))
    .join("<br>");
}
function orderHTML(o) {
  const index = [
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
  ].indexOf(o.status);
  return `<article class="order" data-order-id="${esc(o.order_id)}"><strong>${esc(o.status.replaceAll("_", " "))} · ${money(o.total)}</strong>
 ${index < 0 ? "" : `<progress aria-label="Delivery stage" value="${index + 1}" max="5"></progress>`}
 <p>${lines(o)}</p><small>#${o.order_id.slice(0, 8)} · ${new Date(o.placed_at).toLocaleString()}</small>
 ${o.can_cancel ? `<button class="plain" data-cancel="${o.order_id}">Cancel order</button>` : ""}</article>`;
}
document.addEventListener("click", async (e) => {
  const id = e.target.closest("[data-cancel]")?.dataset.cancel;
  if (!id) return;
  modal(
    "Cancel this order?",
    `<p>Order #${id.slice(0, 8)}</p><button class="primary" id="cancel">Yes, cancel order</button>`,
  );
  $("#cancel").onclick = async (e) => {
    e.target.disabled = true;
    try {
      await api("orders/" + id + "/cancel", "POST", {
        request_id: crypto.randomUUID(),
      });
    } finally {
      dialog.close();
      await refresh();
    }
  };
});
function applySnapshot(next) {
  if (cart && next.version < cart.version) return;
  cart = next;
  const { lines, conflicts, total, constraints } = cart;
  const count = lines.reduce((n, l) => n + l.quantity, 0);
  $("#count").textContent = count;
  $("#cart").innerHTML = lines.length
    ? `
 ${lines.map((l) => `<div class="line"><strong>${esc(l.name)}</strong><div class="row"><small>${money(l.unit_price)} each</small><div class="step"><button aria-label="Decrease ${esc(l.name)}" data-line="${l.dish_id}" data-n="${l.quantity - 1}">−</button>${l.quantity}<button aria-label="Increase ${esc(l.name)}" data-line="${l.dish_id}" data-n="${l.quantity + 1}" ${l.quantity >= 99 ? "disabled" : ""}>+</button></div><b>${money(l.subtotal)}</b></div></div>`).join("")}
 <div class="row total">Total <span>${money(total)}</span></div>
 <small>${eta(cart)} · Limit ${money(Math.min(profile.budget, constraints.max_price ?? profile.budget))}</small>
 <p>${esc(conflicts.join(", "))}</p><button id="review" class="primary" ${conflicts.length ? "disabled" : ""}>Review order</button>`
    : '<div class="empty"><img src="/static/genie.svg" alt=""><h3>Your cart is empty</h3><small>Open a restaurant menu to add a dish.</small></div>';
  all("[data-line]").forEach(
    (b) =>
      (b.onclick = () =>
        editCart({
          dish_id: b.dataset.line,
          operation: +b.dataset.n ? "set" : "remove",
          quantity: +b.dataset.n || 1,
          expected_version: next.version,
        })),
  );
  if ($("#review")) $("#review").onclick = () => checkout(next.version);
  controls();
}
function controls() {
  send.disabled = busy || !!recording;
  mic.disabled = busy;
  for (const b of all("#cart button"))
    b.disabled =
      busy ||
      !verified ||
      (b.id === "review" ? !!cart.conflicts.length : +b.dataset.n > 99);
  for (const b of all("#feed button[data-rev]")) {
    const d = b.dataset;
    b.disabled =
      busy ||
      !verified ||
      Number(d.rev) !== revision ||
      (d.version != null &&
        (!version?.approval_available || +d.version !== cart?.version)) ||
      (d.expiry != null &&
        (+d.expiry <= Date.now() || +d.expiry !== Date.parse(version?.expiry)));
  }
}
function card(c, i, rev, offer) {
  // The offer message quotes the requested count. Its source card can be for one portion.
  if (offer)
    return `<button class="add" data-rev="${rev}" data-choice="0">Yes, update cart</button>`;
  const kind = ["dosa", "biryani", "paneer", "idli"].find((k) =>
    c.dish_name.toLowerCase().includes(k),
  );
  return `<article class="card">${kind ? `<div class="thumb ${kind}" title="Illustrative photo"></div>` : ""}<div><h3>${esc(c.dish_name)} · ${money(c.total)}</h3>
 <span>${esc(c.restaurant_name)} · ★ ${c.restaurant_rating}</span>
 <small>${c.quantity} × ${money(c.unit_price)} · ${eta(c)}</small>
 <small>${esc(c.veg_type)} · Spice ${c.spice_level}/5 · Within budget at search</small>
 <small>Listed allergens: ${esc(names(c.allergens))}</small></div>
 <button class="add" data-rev="${rev}" data-choice="${i + 1}">+ Add</button></article>`;
}
function render(box, events, rev) {
  const find = (name) => events.find((e) => e.event === name)?.data;
  const reply = find("text") || find("error"),
    review = find("review_ready"),
    order = find("order_status");
  const tools = events
    .filter((e) => e.event === "tool_finished")
    .map((e) => e.data);
  const text = reply?.message || reply || "Checking your request…";
  const msg = text.startsWith("STALE_REVIEW.")
    ? "Your cart changed. Review it again before placing the order."
    : text;
  box.innerHTML = `<strong><img src="/static/genie.svg" alt=""> Genie</strong>
 <p>${esc(msg)}</p>
 ${(reply?.restaurants || reply?.orders || []).map(esc).join(" · ")}
 ${(reply?.choices || [])
   .slice(0, 5)
   .map((c, i) => card(c, i, rev, /^(Add|Replace with) \d+ × /.test(msg)))
   .join("")}
 ${reply?.replacement ? `<div class="review">${lines(reply.current)} → ${lines(reply.replacement)}<br><button class="primary" data-rev="${rev}" data-version="${reply.current.version}">Yes, switch restaurants</button></div>` : ""}
 ${
   review
     ? `<div class="review"><h3>${review.stage === 2 ? "Second approval" : "Review your order"} · ${money(review.total)}</h3>${lines(review)}<small>${esc(review.destination)} · ${eta(review)}</small><small>Excluded: ${esc(names([...new Set([...profile.allergens, ...review.constraints.exclusions])]))} · Restaurant ${esc(review.restaurant_id)}</small>
 <button class="primary" data-rev="${rev}" data-version="${review.version}" data-expiry="${Date.parse(review.expires_at)}">Yes, ${review.stage === 2 ? "confirm again" : "place order"}</button></div>`
     : ""
 }
 ${order ? orderHTML(order) : ""}
 ${tools.length ? `<details><summary>${tools.length} tool call${tools.length === 1 ? "" : "s"}</summary>${tools.map((t) => (typeof t === "string" ? esc(t) : esc(t.name) + " · " + (t.ok ? "OK" : "Failed") + " · " + t.ms + " ms")).join("<br>")}</details>` : ""}`;
  const listen = document.createElement("button");
  listen.className = "plain";
  listen.setAttribute("aria-describedby", "voiceDisclosure");
  listen.textContent = "Listen";
  listen.onclick = () => {
    if (playback && activeListen === listen) return stopPlayback();
    readReply(box);
  };
  box.append(listen);
  if (
    reply?.retryable &&
    box.previousElementSibling.textContent !== "[private message]"
  ) {
    const retry = document.createElement("button");
    retry.className = "add";
    retry.textContent = "Try again";
    retry.dataset.rev = rev;
    retry.dataset.retry = "true";
    box.append(retry);
  }
  box.querySelectorAll("button[data-rev]").forEach(
    (b) =>
      (b.onclick = () => {
        if (b.dataset.retry)
          return chat(box.previousElementSibling.textContent);
        const n = +b.dataset.choice;
        if (n)
          chat("Add " + reply.choices[n - 1].dish_name, {
            selection: n,
            cart_version: cart.version,
          });
        else chat("yes");
      }),
  );
  controls();
}
function exchange(message) {
  $("#hello").hidden = true;

  feed.hidden = false;
  const user = document.createElement("div"),
    answer = document.createElement("div");
  user.className = "user";
  user.textContent = message;
  answer.className = "answer";
  feed.append(user, answer);
  return answer;
}
async function chat(text, extra = {}) {
  if (busy || recording) return;
  const spoken = dictated && text === input.value.trim();
  dictated = false;
  stopPlayback();
  voiceHint("");
  hideCart();
  busy = true;
  controls();
  input.value = "";
  const box = exchange(text),
    events = [];
  box.textContent = "Genie is thinking…";
  feed.scrollTop = feed.scrollHeight;
  try {
    const r = await api("chat", "POST", {
      text,
      thread,
      turn_id: crypto.randomUUID(),
      expected_revision: revision,
      cart_version: cart?.version,
      reply_revision: revision,
      ...extra,
    });
    let buffer = "";
    for await (const chunk of r.body.pipeThrough(new TextDecoderStream())) {
      buffer += chunk;
      const parts = buffer.split("\n\n");
      buffer = parts.pop();
      for (const frame of parts) {
        const event = JSON.parse(frame.split("data: ")[1]);
        if (event.event === "text_delta") {
          if (!box.dataset.streaming) {
            box.textContent = "";
            box.dataset.streaming = "true";
          }
          box.append(event.data);
          feed.scrollTop = feed.scrollHeight;
          continue;
        }
        events.push(event);
        revision = event.revision;
        if (event.event === "cart_updated") applySnapshot(event.data);
        if (event.event === "tool_started")
          box.textContent = "Genie · " + event.data.replaceAll("_", " ") + "…";
        if (["text", "error"].includes(event.event))
          render(box, events, revision);
        if (box.querySelector(".card")) {
          const offset =
            box.getBoundingClientRect().top - feed.getBoundingClientRect().top;
          feed.scrollTop += offset - 12;
        } else feed.scrollTop = feed.scrollHeight;
      }
    }
    if (!events.some((e) => ["text", "error"].includes(e.event)))
      throw Error("Interrupted. Refresh before retrying.");
    if (spoken && sound.getAttribute("aria-pressed") === "true") readReply(box);
  } catch (e) {
    box.textContent =
      e.message + " Check your cart and orders before retrying.";
  } finally {
    busy = false;
    verified = false;
    controls();
    await refresh();
  }
}

function tracking() {
  $("#tracking").innerHTML = orders.length ? orderHTML(orders[0]) : "";
  if (
    dialog.open &&
    $("#title").textContent === "Recent orders" &&
    orders.length
  )
    panel.innerHTML = orders.map(orderHTML).join("");
  all("#feed .order").forEach((el) => {
    const latest = orders.find((o) => el.dataset.orderId === o.order_id);
    if (latest) el.outerHTML = orderHTML(latest);
  });
}
async function refresh() {
  const id = ++refreshId;
  try {
    const v = await api(
      "web/version?thread=" + thread + "&revision=" + revision,
    );
    if (v.revision !== profile.revision) {
      location.reload();
      return;
    }
    const state = await api("web/snapshot", "POST");
    if (id !== refreshId || state.cart.version < (cart?.version ?? 0)) return;
    version = v;
    verified = true;
    orders = state.orders;
    applySnapshot(state.cart);
    tracking();
    $("#sync").textContent = source?.readyState === 1 ? "● Live" : "Synced";
  } catch {
    verified = false;
    controls();
    $("#sync").textContent = "Retrying…";
  }
}
function stop() {
  source?.close();
  clearInterval(poll);
  clearTimeout(timer);
}
function watch() {
  stop();
  if (document.hidden) return;
  refresh();
  source = new EventSource("/api/web/events?after=" + (cart?.version || 0));
  source.addEventListener("version", (e) => {
    const v = JSON.parse(e.data);
    $("#sync").textContent = "● Live";
    if (
      version &&
      Object.keys(v).some(
        (key) => JSON.stringify(v[key]) !== JSON.stringify(version[key]),
      )
    ) {
      verified = false;
      controls();
      refresh();
    }
  });
  source.addEventListener("reconnect", watch);
  source.onerror = () => {
    stop();
    $("#sync").textContent = "Polling";
    poll = setInterval(refresh, 5000);
    timer = setTimeout(watch, 25000);
  };
}
async function start() {
  profile = await api("profile");
  document.body.classList.add("signed");
  $("#location span").textContent = profile.city;
  if (matchMedia("(max-width:650px)").matches)
    input.placeholder = "Ask Genie for a meal…";
  $("#preferences").textContent = [
    session.guest ? "Guest · " + profile.diet : profile.diet,
    "≤ " + money(profile.budget),
    ...profile.allergens.map((x) => "No " + names([x])),
  ].join(" · ");
  $("#account").textContent = session.guest ? "Sign in" : "Profile";
  $("#extras").hidden = false;
  thread = sessionStorage.thread || crypto.randomUUID();
  sessionStorage.thread = thread;
  const history = await api("chat/" + thread);
  for (const item of history) {
    revision = item.revision;
    const box = exchange(item.message);
    if (item.events) render(box, item.events, revision);
    else box.textContent = "Interrupted turn. Check orders before retrying.";
  }
  feed.scrollTop = feed.scrollHeight;
  document.addEventListener("visibilitychange", watch);
  window.addEventListener("focus", watch);
  window.addEventListener("pagehide", stop);
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) location.reload();
  });
  watch();
  setInterval(() => {
    controls();
    if (!verified && !busy && !document.hidden && source?.readyState === 1)
      refresh();
  }, 5000);
}
window.addEventListener("unhandledrejection", (e) => notify(e.reason.message));
const mini = $("#mini"),
  launcher = $("#launcher");
function closeMini() {
  stopPlayback();
  recording?.abort();
  mini.hidden = true;
  launcher.hidden = false;
  launcher.setAttribute("aria-expanded", "false");
  launcher.focus({ preventScroll: true });
}
launcher.onclick = () => {
  hideCart();
  launcher.hidden = true;
  launcher.setAttribute("aria-expanded", "true");
  mini.hidden = false;
  feed.scrollTop = feed.scrollHeight;
  input.focus({ preventScroll: true });
};
$("#minimize").onclick = closeMini;
$("#miniComposer").onsubmit = (e) => {
  e.preventDefault();
  const msg = input.value.trim();
  if (msg) withSession(() => chat(msg));
};
all("#hello button").forEach(
  (button) =>
    (button.onclick = () => withSession(() => chat(button.textContent))),
);
const ready = api("web/session").then(async (info) => {
  session = info;
  if (session.active) await start();
});

// All prices and eligible variants come from the city catalogue. These labels
// only map illustrative photos to dishes present in the current results.
const photos = [
  "Dosa",
  "Gulab Jamun",
  "Paneer",
  "Noodles",
  "Pani Puri",
  "Idli",
  "Biryani",
  "Rasmalai",
  "Pav Bhaji",
  "Thali",
  "Chilli Paneer",
  "Salad",
];
const search = $("#search"),
  results = $("#results"),
  categories = $("#categories");
let dishes = [],
  filters = new Set(),
  saving = false;
const contains = (s, q) => s.toLowerCase().includes(q.toLowerCase());
const picture = (i) => `<div class="photo p${i}" aria-hidden="true"></div>`;
const byPrice = (a, b) => a.unit_price - b.unit_price;
const byTime = (a, b) => a.eta_minutes - b.eta_minutes;
const byRating = (a, b) =>
  b.restaurant_rating - a.restaurant_rating || byTime(a, b);
function renderMarket() {
  const query = search.value.trim(),
    active = location.hash.slice(1);
  const list = dishes.filter(
    (d) =>
      (!query ||
        [d.dish_name, d.restaurant_name, d.cuisine].some((v) =>
          contains(v, query),
        )) &&
      (!filters.has("fast") || d.eta_minutes < 30) &&
      (!filters.has("cheap") || d.unit_price < 250) &&
      (!filters.has("mild") || d.spice_level <= 2),
  );
  $("#clear").hidden = !filters.size && !query;
  all("[data-filter]").forEach((b) =>
    b.setAttribute("aria-pressed", filters.has(b.dataset.filter)),
  );
  all("[data-dish]").forEach((b) =>
    b.setAttribute("aria-pressed", query === b.dataset.dish),
  );
  $("#nearby").textContent = query
    ? "Results for “" + query + "”"
    : "Restaurants in " + (profile?.city || "Bengaluru");
  const menu = list.filter((d) => d.restaurant_id === active);
  $("#discovery").hidden = !!menu.length;
  if (menu.length) {
    const r = menu[0];
    results.innerHTML =
      `<a href="#" class="back">← All restaurants</a><h1>${esc(r.restaurant_name)}</h1><p>${esc(r.cuisine)} · ★ ${r.restaurant_rating} · From ${r.eta_minutes} min</p>
 <div class="heading menuTitle"><h2>${query || filters.size ? "Matching dishes" : "Menu"}</h2><button id="ask" class="plain">${icon("spark")} Ask Genie</button></div>` +
      menu
        .map(
          (
            d,
          ) => `<article class="dish"><div><small>${esc(d.veg_type)} · ★ ${d.dish_rating} · ${d.eta_minutes} min</small><h3>${esc(d.dish_name)}</h3><b>${money(d.unit_price)}</b><small>Spice ${d.spice_level}/5 · Listed allergens · ${esc(names(d.allergens))}</small></div>
 <button class="add" data-buy="${d.dish_id}" aria-label="Add ${esc(d.dish_name)}">ADD +</button></article>`,
        )
        .join("");
    $("#ask").onclick = () => {
      launcher.click();
      withSession(() =>
        chat("Show options from " + r.restaurant_name, {
          outlet: r.restaurant_name,
        }),
      );
    };
    all("[data-buy]").forEach(
      (b) =>
        (b.onclick = () =>
          withSession(async () => {
            if (!cart) await refresh();
            if (cart)
              await editCart({
                dish_id: b.dataset.buy,
                expected_version: cart.version,
              });
          })),
    );
    return;
  }
  const groups = new Map();
  for (const d of list) {
    if (!groups.has(d.restaurant_id)) groups.set(d.restaurant_id, []);
    groups.get(d.restaurant_id).push(d);
  }
  const sort = $("#sort").value,
    used = new Set();
  const stores = [...groups.values()].map((rows) => ({
    ...rows[0],
    unit_price: Math.min(...rows.map((d) => d.unit_price)),
    rows,
  }));
  results.innerHTML =
    '<div class="stores">' +
    stores
      .sort({ rating: byRating, price: byPrice, eta: byTime }[sort])
      .map((r) => {
        const matches = photos
          .map((name, i) => i)
          .filter((i) => r.rows.some((d) => contains(d.dish_name, photos[i])));
        const photo = matches.find((i) => !used.has(i)) ?? matches[0];
        used.add(photo);
        return `<a class="store" href="#${r.restaurant_id}"><div class="cover">${photo == null ? "" : picture(photo)}<strong>From ${money(r.unit_price)}</strong></div>
 <h3>${esc(r.restaurant_name)}</h3><div><b>★ ${r.restaurant_rating.toFixed(1)}</b> · ${r.eta_minutes} min</div><span>${esc(r.cuisine)}</span></a>`;
      })
      .join("") +
    "</div>" +
    (stores.length
      ? "<small>Photos are illustrative. Delivery times start at the fastest matching dish.</small>"
      : "<p>No matching dishes. Clear filters or check your profile.</p>");
}
function updateSearch() {
  if (location.hash) history.replaceState(null, "", location.pathname);
  renderMarket();
}
window.addEventListener("hashchange", () => {
  renderMarket();
  window.scrollTo(0, 0);
});
search.oninput = updateSearch;
$("#sort").onchange = updateSearch;
$("#clear").onclick = () => {
  search.value = "";
  filters.clear();
  updateSearch();
};
$("#diet").onclick = () => withSession(() => account("profile"));
all("[data-filter]").forEach(
  (b) =>
    (b.onclick = () => {
      const key = b.dataset.filter;
      if (filters.has(key)) filters.delete(key);
      else filters.add(key);
      updateSearch();
    }),
);
function scrollDishes(direction) {
  categories.scrollBy({
    left: direction * categories.clientWidth * 0.75,
    behavior: "smooth",
  });
}
$("#prev").onclick = () => scrollDishes(-1);
$("#next").onclick = () => scrollDishes(1);
ready
  .then(async () => {
    dishes = await api("web/catalogue");
    $("#diet").textContent = (profile?.diet || "veg") + " · Preferences";
    categories.innerHTML = [0, 6, 2, 3, 4, 1, 5, 8, 9, 7, 10, 11]
      .filter((i) => dishes.some((d) => contains(d.dish_name, photos[i])))
      .map(
        (i) =>
          `<button data-dish="${photos[i]}">${picture(i)}${photos[i]}</button>`,
      )
      .join("");
    all("[data-dish]").forEach(
      (b) =>
        (b.onclick = () => {
          search.value = search.value === b.dataset.dish ? "" : b.dataset.dish;
          updateSearch();
        }),
    );
    renderMarket();
  })
  .catch(() => {
    results.textContent = "Couldn’t load the menu. Refresh to try again.";
  });

async function editCart(command) {
  if (saving || busy) return;
  saving = true;
  try {
    const updated = await api("cart", "POST", {
      ...command,
      request_id: crypto.randomUUID(),
    });
    applySnapshot(updated);
    if (dialog.open) dialog.close();
    if (aside.hidden) notify("Cart updated · " + money(updated.total));
  } catch (e) {
    if (e.proposal && e.cart) {
      const { replacement, expected_version, proposal_id } = e.proposal;
      modal(
        "Switch restaurants?",
        `<p>Remove ${lines(e.cart)} and add ${lines(replacement)}?</p><button class="primary" id="switch">Replace cart · ${money(replacement.total)}</button>`,
      );
      $("#switch").onclick = () =>
        editCart({
          ...command,
          switch_restaurant: true,
          expected_version,
          proposal_id,
        });
    } else notify(e.message);
  } finally {
    saving = false;
    await refresh();
  }
}
async function checkout(expected_version, confirmation_id) {
  if (saving || busy) return;
  saving = true;
  const button = confirmation_id ? $("#place") : $("#review");
  button.disabled = true;
  try {
    const quote = await api(
      confirmation_id ? "orders" : "orders/preview",
      "POST",
      {
        request_id: crypto.randomUUID(),
        ...(confirmation_id ? { confirmation_id } : { expected_version }),
      },
    );
    hideCart();
    if (quote.status === "PLACED") {
      modal("Order placed", orderHTML(quote));
      return;
    }
    modal(
      quote.stage === 2 ? "Second approval" : "Review your order",
      `<p>${lines(quote)}</p><p>${esc(quote.destination)} · ${eta(quote)}</p><p>Excluded allergens · ${esc(names([...new Set([...profile.allergens, ...quote.constraints.exclusions])]))}</p>
 <button id="place" class="primary">${quote.stage === 2 ? "Confirm again" : "Place order"} · ${money(quote.total)}</button>`,
    );
    $("#place").onclick = () => checkout(quote.version, quote.confirmation_id);
  } catch (e) {
    if (dialog.open) dialog.close();
    notify(e.message);
  } finally {
    saving = false;
    await refresh();
  }
}

const mic = $("#dictate"),
  sound = $("#speak"),
  voiceStatus = $("#voiceStatus");
let recording = null;
function voiceHint(message) {
  voiceStatus.textContent = message;
  voiceStatus.hidden = !message;
}
mic.hidden = !navigator.mediaDevices?.getUserMedia || !window.MediaRecorder || !window.AudioContext || !window.OfflineAudioContext;
sound.hidden = false;
mic.onclick = async () => {
  if (recording) {
    recording.stop();
    return;
  }
  if (busy) return;
  const controller = new AbortController();
  const current = { abort: () => controller.abort(), stop: () => controller.abort() };
  recording = current;
  stopPlayback();
  input.readOnly = true;
  controls();
  mic.setAttribute("aria-pressed", "true");
  voiceHint("Preparing microphone...");
  try {
    const audio = audioContext();
    const { dictate } = await import("./voice.js");
    const pcm = await dictate(audio, controller.signal, voiceHint, (stop) => {
      current.stop = stop ?? current.abort;
    }, $("#wave"));
    if (!pcm) return voiceHint("No speech detected. Try again.");
    await withSession(() => {});
    const response = await voiceRequest("transcribe", pcm, controller.signal);
    const {text: transcript} = await response.json();
    if (controller.signal.aborted) return;
    if (!transcript) return voiceHint("No speech detected. Try again.");
    const value = [input.value.trim(), transcript].filter(Boolean).join(" ");
    if (value.length > input.maxLength)
      return voiceHint("Too long. Please dictate a shorter message.");
    input.value = value;
    dictated = true;
    voiceHint("Check the transcript before sending.");
  } catch (error) {
    voiceHint(error.name === "NotAllowedError" ? "Allow microphone access to dictate." :
      "Dictation unavailable. Retry or type instead.");
  } finally {
    if (controller.signal.aborted) voiceHint("");
    recording = null;
    input.readOnly = false;
    mic.setAttribute("aria-pressed", "false");
    controls();
  }
};
let playback, player, context, activeListen, dictated = false;
function audioContext() {
  context ??= new AudioContext();
  if (context.state === "suspended") context.resume().catch(() => {});
  return context;
}
function stopPlayback() {
  if (activeListen) activeListen.textContent = "Listen";
  activeListen = null;
  playback?.abort();
  playback = null;
  player?.stop();
  player = null;
  window.speechSynthesis?.cancel();
}
window.addEventListener("pagehide", () => {
  recording?.abort();
  stopPlayback();
});
async function voiceRequest(path, body, signal) {
  const response = await fetch("/api/voice/" + path, {
    method: "POST",
    headers: {
      "X-CSRF-Token": profile.csrf_token,
      "Content-Type": typeof body === "string" ? "text/plain" : "application/octet-stream",
    },
    body, signal,
  });
  if (!response.ok) throw Error("Voice unavailable");
  return response;
}
async function readReply(box) {
  if (!box || mini.hidden || recording) return;
  const full = [...box.querySelectorAll(":scope > p,.card h3,.review h3,.order strong")]
    .slice(0, 3).map(el => el.textContent).join(". ");
  const text = full.length <= 240 ? full : full.slice(0,210).replace(/\s+\S*$/, "") + "... See chat for details.";
  if (!text) return;
  stopPlayback();
  activeListen = box.querySelector(":scope > button.plain");
  if (activeListen) activeListen.textContent = "Stop";
  playback = new AbortController();
  const { signal } = playback;
  try {
    const audio = audioContext();
    const response = await voiceRequest("speak", text, signal);
    const buffer = await audio.decodeAudioData(await response.arrayBuffer());
    if (signal.aborted) return;
    if (audio.state !== "running") throw Error("Playback blocked");
    player = audio.createBufferSource();
    player.buffer = buffer;
    player.connect(audio.destination);
    player.onended = () => {
      if (!signal.aborted) stopPlayback();
    };
    player.start();
  } catch {
    if (signal.aborted) return;
    if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) {
      stopPlayback();
      return voiceHint("Audio unavailable. You can read the reply above.");
    }
    const speech = new SpeechSynthesisUtterance(text);
    speech.lang = /[\u0900-\u097f]/.test(text) ? "hi-IN" : "en-IN";
    speech.onend = () => { if (!signal.aborted) stopPlayback(); };
    speech.onerror = () => {
      if (signal.aborted) return;
      stopPlayback();
      voiceHint("Audio unavailable. Read the reply above.");
    };
    speechSynthesis.speak(speech);
  }
}
sound.onclick = () => {
  const enabled = sound.getAttribute("aria-pressed") !== "true";
  sound.setAttribute("aria-pressed", String(enabled));
  if (enabled) {
    if (window.AudioContext) audioContext();
    readReply($("#feed .answer:last-child"));
  } else stopPlayback();
};
input.addEventListener("input", () => { if (!input.value.trim()) dictated = false; });
