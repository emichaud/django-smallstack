// The approval decision card, an MCP App view (SEP-1865).
//
// A host (Claude, ChatGPT, VS Code…) renders this page in a sandboxed iframe
// beside the result of the `review_approvals` tool and talks to it over
// postMessage JSON-RPC. The page never reaches SmallStack itself: every
// `tools/call` it makes travels through the host, under the user's token, and
// lands in the same `decide_approval` service checks as any other surface.
//
// Every value from the server goes into the DOM through textContent: titles,
// descriptions and context are written by agents and must never become markup.
(() => {
  "use strict";

  const PROTOCOL_VERSION = "2026-01-26";
  const app = document.getElementById("app");
  const pendingCalls = new Map();
  const decisions = []; // what this card decided, for ui/update-model-context
  let nextId = 1;
  let entries = [];

  // ---- JSON-RPC over postMessage ---------------------------------------

  function send(message) {
    window.parent.postMessage(message, "*");
  }

  function request(method, params) {
    const id = nextId++;
    return new Promise((resolve, reject) => {
      pendingCalls.set(id, { resolve, reject });
      send({ jsonrpc: "2.0", id, method, params: params || {} });
    });
  }

  function notify(method, params) {
    send({ jsonrpc: "2.0", method, params: params || {} });
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window.parent) return;
    const msg = event.data;
    if (!msg || msg.jsonrpc !== "2.0") return;

    // A response to one of our requests.
    if (!msg.method && msg.id !== undefined && pendingCalls.has(msg.id)) {
      const call = pendingCalls.get(msg.id);
      pendingCalls.delete(msg.id);
      if (msg.error) call.reject(new Error(msg.error.message || "Request failed"));
      else call.resolve(msg.result);
      return;
    }

    switch (msg.method) {
      case "ui/notifications/tool-result":
        render(resultData(msg.params));
        break;
      case "ui/notifications/host-context-changed":
        applyHostContext(msg.params);
        break;
      case "ui/resource-teardown":
      case "ping":
        if (msg.id !== undefined) send({ jsonrpc: "2.0", id: msg.id, result: {} });
        break;
      default:
        break;
    }
  });

  // A CallToolResult → the tool's JSON value. structuredContent when the host
  // passes it through; otherwise the JSON text block every result also carries.
  function resultData(result) {
    if (!result) return null;
    if (result.structuredContent) return result.structuredContent;
    const block = (result.content || []).find((c) => c.type === "text");
    if (!block) return null;
    try {
      return JSON.parse(block.text);
    } catch (_) {
      return { error: { message: block.text } };
    }
  }

  function applyHostContext(ctx) {
    if (!ctx) return;
    const root = document.documentElement;
    if (ctx.theme === "light" || ctx.theme === "dark") root.dataset.theme = ctx.theme;
    const vars = ctx.styles && ctx.styles.variables;
    if (vars) {
      for (const [name, value] of Object.entries(vars)) {
        if (name.startsWith("--") && typeof value === "string") root.style.setProperty(name, value);
      }
    }
  }

  // ---- rendering ---------------------------------------------------------

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function ago(iso) {
    if (!iso) return "";
    const seconds = Math.round((new Date(iso).getTime() - Date.now()) / 1000);
    const fmt = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
    const steps = [
      ["year", 31536000],
      ["month", 2592000],
      ["day", 86400],
      ["hour", 3600],
      ["minute", 60],
    ];
    for (const [unit, size] of steps) {
      if (Math.abs(seconds) >= size) return fmt.format(Math.round(seconds / size), unit);
    }
    return fmt.format(seconds, "second");
  }

  function contextList(context) {
    if (!context || typeof context !== "object") return null;
    const keys = Object.keys(context).slice(0, 8);
    if (!keys.length) return null;
    const dl = el("dl", "context");
    for (const key of keys) {
      const value = context[key];
      let shown = value !== null && typeof value === "object" ? JSON.stringify(value) : String(value);
      if (shown.length > 200) shown = shown.slice(0, 199) + "…";
      dl.append(el("dt", "", key), el("dd", "", shown));
    }
    return dl;
  }

  function render(data) {
    app.replaceChildren();
    if (!data) {
      app.append(el("p", "error", "No result to show."));
      return;
    }
    if (data.error) {
      app.append(el("p", "error", data.error.message || String(data.error)));
      return;
    }
    entries = data.requests || [];

    const bar = el("div", "toolbar");
    bar.append(el("h1", "heading"));
    const refresh = el("button", "link", "Refresh");
    refresh.type = "button";
    refresh.addEventListener("click", reload);
    bar.append(refresh);
    app.append(bar);

    updateHeading();
    if (!entries.length) {
      app.append(el("p", "muted", "Nothing is waiting on you."));
      return;
    }
    for (const entry of entries) app.append(card(entry));
  }

  function updateHeading() {
    const heading = app.querySelector("h1.heading");
    if (!heading) return;
    const waiting = entries.filter((e) => e.can_decide).length;
    heading.textContent = waiting ? `${waiting} waiting on you` : "All decided";
  }

  function card(entry) {
    const node = el("section", "card");
    node.setAttribute("aria-label", entry.title || `Request ${entry.id}`);

    const head = el("div", "head");
    head.append(el("span", "title", entry.title));
    head.append(el("span", `pill ${entry.status}`, entry.status));
    node.append(head);

    const bits = [entry.kind_label || entry.kind];
    if (entry.requested_by) bits.push(`from ${entry.requested_by}`);
    if (entry.created_at) bits.push(ago(entry.created_at));
    if (entry.status === "pending" && entry.expires_at) bits.push(`expires ${ago(entry.expires_at)}`);
    node.append(el("div", "meta", bits.join(" · ")));

    if (entry.description) node.append(el("p", "desc", entry.description));
    if (entry.target_repr) node.append(el("div", "meta", `About: ${entry.target_repr}`));
    const ctx = contextList(entry.context);
    if (ctx) node.append(ctx);

    if (entry.can_decide) {
      node.append(decisionControls(entry, node));
    } else if (entry.status === "pending") {
      node.append(el("p", "refusal", entry.refusal || "You can't decide this request."));
    } else {
      let text = entry.status.charAt(0).toUpperCase() + entry.status.slice(1);
      if (entry.decided_by) text += ` by ${entry.decided_by}`;
      if (entry.decision_note) text += ` — “${entry.decision_note}”`;
      node.append(el("div", "outcome", text));
      if (entry.callback_error) node.append(el("p", "error", `The follow-up action failed: ${entry.callback_error}`));
    }

    if (entry.url) {
      const open = el("button", "link", "Open in SmallStack");
      open.type = "button";
      open.addEventListener("click", () => openLink(entry.url));
      node.append(open);
    }
    return node;
  }

  function decisionControls(entry, cardNode) {
    const box = el("div", "actions");
    const note = el("input");
    note.type = "text";
    note.placeholder = "Note (optional)";
    note.setAttribute("aria-label", `Note for “${entry.title}”`);
    const approve = el("button", "approve", "Approve");
    const reject = el("button", "reject", "Reject");
    approve.type = reject.type = "button";
    const error = el("p", "error");
    error.hidden = true;

    const go = async (approved) => {
      approve.disabled = reject.disabled = note.disabled = true;
      error.hidden = true;
      try {
        const result = await request("tools/call", {
          name: "decide_approval",
          arguments: { id: entry.id, approved, note: note.value.trim() },
        });
        const data = resultData(result) || {};
        if (result.isError || data.error) {
          const err = data.error || {};
          error.textContent = err.message || "The decision was refused.";
          error.hidden = false;
          // A conflict means someone else already decided: don't offer the buttons again.
          if (err.code !== "conflict") approve.disabled = reject.disabled = note.disabled = false;
          return;
        }
        const decided = { ...entry, ...data, can_decide: false, refusal: "" };
        entries = entries.map((e) => (e.id === entry.id ? decided : e));
        cardNode.replaceWith(card(decided));
        updateHeading();
        recordDecision(decided);
      } catch (e) {
        error.textContent = `Couldn't reach SmallStack: ${e.message}`;
        error.hidden = false;
        approve.disabled = reject.disabled = note.disabled = false;
      }
    };
    approve.addEventListener("click", () => go(true));
    reject.addEventListener("click", () => go(false));

    box.append(note, approve, reject, error);
    return box;
  }

  // Tell the model what the human decided, so the conversation can carry on
  // from it. A host without ui/update-model-context just won't know; fine.
  function recordDecision(entry) {
    const note = entry.decision_note ? ` with the note “${entry.decision_note}”` : "";
    decisions.push(`The user ${entry.status} approval request #${entry.id} (“${entry.title}”)${note}.`);
    request("ui/update-model-context", {
      content: [{ type: "text", text: decisions.join("\n") }],
    }).catch(() => {});
  }

  function openLink(url) {
    request("ui/open-link", { url }).catch(() => window.open(url, "_blank", "noopener"));
  }

  async function reload() {
    try {
      render(resultData(await request("tools/call", { name: "review_approvals", arguments: {} })));
    } catch (e) {
      app.replaceChildren(el("p", "error", `Couldn't refresh: ${e.message}`));
    }
  }

  // ---- size + handshake --------------------------------------------------

  let lastHeight = 0;
  new ResizeObserver(() => {
    const height = Math.ceil(document.documentElement.getBoundingClientRect().height);
    if (height !== lastHeight) {
      lastHeight = height;
      notify("ui/notifications/size-changed", { height });
    }
  }).observe(document.documentElement);

  request("ui/initialize", {
    protocolVersion: PROTOCOL_VERSION,
    appInfo: { name: "smallstack-approvals", version: "1.0.0" },
    appCapabilities: {},
  })
    .then((result) => applyHostContext(result && result.hostContext))
    .catch(() => {})
    .finally(() => notify("ui/notifications/initialized"));
})();
