/* Filter tree editor — the visual editor for a dataset filter tree.
 *
 * One editor serves every page that filters a dataset (the metric builder, the
 * card builder, the dataset browser). It draws nested ALL/ANY groups of
 * conditions over a dataset's ``schema()["filters"]`` and writes the JSON tree
 * (filter_tree.py's shape) into a hidden input, which stays the source of
 * truth: a form posts it, REST/MCP write the same JSON. The JSON itself isn't
 * shown.
 *
 *   var editor = SmallStackFilterTree.create({
 *       mount: document.getElementById("my-tree"),   // where the controls draw
 *       input: form.querySelector('[name="filter_tree"]'),  // hidden JSON
 *       onChange: function (tree) { ... },            // after every edit
 *       placeholder: "Pick a dataset to start filtering.",  // shown with no schema
 *       guardSubmit: true,   // stop the enclosing form's submit while a condition is unfinished
 *   });
 *   editor.setSchema(schema);   // a dataset's schema() — re-reads the input
 *   editor.setSchema(schema, { carry: true });  // another dataset: keep the conditions it can hold
 *   editor.value();             // the tree as JSON ({} = no filter)
 *   editor.reset();             // an empty filter
 *
 * A tree the editor can't draw (NOT, written over the API) is kept as it is:
 * the editor says so and offers to start over. Theme classes only (ft-*).
 *
 * Keyboard focus survives a redraw: every control carries its condition's
 * path (data-ft-path) and its role (data-ft-role), and render() puts focus
 * back on the same one, or on the nearest thing that's still there.
 */
(function () {
    "use strict";

    var OP_LABELS = {
        "=": "is", "!=": "is not", ">": ">", ">=": "≥", "<": "<", "<=": "≤",
        between: "between", "in": "is any of", contains: "contains", isnull: "is empty", period: "in period",
    };
    // "is not empty" is isnull with value false: its own entry in the operator
    // list, so neither needs a second control to say which.
    var NOT_EMPTY = "isnull:false", NOT_EMPTY_LABEL = "is not empty";
    // Choices shown as buttons instead of a dropdown: one value from up to
    // SEGMENT_MAX short labels (a segmented bar); any of up to CHIP_MAX (chips).
    var SEGMENT_MAX = 4, SEGMENT_LABEL_MAX = 12, CHIP_MAX = 12;
    // A dropdown's "(empty)" choice (core.EMPTY_CHOICE): the builder says it with "is empty".
    var EMPTY_CHOICE = "__empty__";
    var TRUE_WORDS = /^(true|1|yes|y|on)$/i, FALSE_WORDS = /^(false|0|no|n|off)$/i;

    function el(tag, attrs, text) {
        var n = document.createElement(tag);
        Object.keys(attrs || {}).forEach(function (k) {
            if (k === "class") n.className = attrs[k];
            else n.setAttribute(k, attrs[k]);
        });
        if (text != null) n.textContent = text;
        return n;
    }
    function opt(sel, value, label, selected) {
        var o = el("option", { value: value }, label);
        if (selected) o.selected = true;
        sel.appendChild(o);
        return o;
    }
    function labelOf(f, name) { return (f && f.label) || name || "Value"; }

    // -- the tree model: {kind:"group", joiner, children} | {kind:"leaf", field, op, value, value2}
    function group(joiner, children) { return { kind: "group", joiner: joiner, children: children }; }
    function leaf() { return { kind: "leaf", field: "", op: "=", value: "" }; }
    function fromJSON(node) {
        if (!node || (typeof node === "object" && !Object.keys(node).length)) return group("and", []);
        if (node.and || node.or) {
            var j = node.and ? "and" : "or";
            return group(j, (node[j] || []).map(fromJSON));
        }
        if (node.not) throw new Error("not");
        return { kind: "leaf", field: node.field || "", op: node.op || "=", value: node.value, value2: node.value2 };
    }
    // A condition with a field but no value yet (an empty "is any of", a day
    // not picked, one end of a between): not a condition yet, as one with no
    // field. It's left out of the JSON, and a guarded form won't save it.
    function blank(v) { return v === "" || v == null || (Array.isArray(v) && !v.length); }
    function unfinished(node) {
        if (!node.field || node.op === "isnull") return false;
        return blank(node.value) || (node.op === "between" && blank(node.value2));
    }
    function toJSON(node, top) {
        if (node.kind === "leaf") {
            if (!node.field || unfinished(node)) return null;  // a condition still being picked
            var out = { field: node.field, op: node.op };
            if (node.op !== "isnull" || node.value === false) out.value = node.value;
            if (node.op === "isnull") out.value = node.value !== false;
            if (node.op === "between") out.value2 = node.value2;
            return out;
        }
        var kids = node.children.map(function (c) { return toJSON(c, false); }).filter(Boolean);
        if (!kids.length) return top ? {} : null;
        if (kids.length === 1 && top) return kids[0];
        var o = {};
        o[node.joiner] = kids;
        return o;
    }

    // -- value coercion for the JSON (numbers stay numbers) ------------------
    function coerce(f, raw) {
        if (raw === "" || raw == null) return "";
        var t = f && f.column_type;
        if (t === "integer" || t === "float" || t === "decimal") {
            var n = Number(raw);
            return isNaN(n) ? raw : n;
        }
        if (t === "boolean") return raw === "true";
        if (t === "fk" && /^\d+$/.test(String(raw))) return parseInt(raw, 10);
        return raw;
    }
    // The choice key a stored value stands for ("yes" on a boolean is "true").
    function keyOf(f, value) {
        if (value === "" || value == null) return "";
        if (f && f.column_type === "boolean") {
            if (value === true || TRUE_WORDS.test(String(value).trim())) return "true";
            if (value === false || FALSE_WORDS.test(String(value).trim())) return "false";
        }
        return String(value);
    }
    // What a stored value that isn't one of the choices is called: a declared
    // list says it isn't a value; values found in the data just haven't got rows.
    function strayLabel(f, v) { return v + (f && f.probed ? " (no rows yet)" : " (not a value)"); }
    // "is empty" means something only where a value can be missing: a column
    // that allows NULL, or text ("" counts as empty).
    function canBeEmpty(f) { return !f || f.nullable !== false || f.column_type === "string"; }
    function opsFor(f, current) {
        if (!f) return ["="];
        return f.ops.filter(function (o) { return o !== "isnull" || canBeEmpty(f) || current === "isnull"; });
    }

    // -- a date: a day, or one relative to today (filter_tree.relative_day) ---
    var RELATIVE = /^\s*today\s*(?:([+-])\s*(\d{1,5})\s*([dwmy]))?\s*$/i;
    var WHEN = [
        ["date", "on a date"], ["today", "today"],
        ["-d", "days ago"], ["-w", "weeks ago"], ["-m", "months ago"], ["-y", "years ago"],
        ["+d", "days from now"], ["+w", "weeks from now"], ["+m", "months from now"], ["+y", "years from now"],
    ];
    var ONE = { "-d": "day ago", "-w": "week ago", "-m": "month ago", "-y": "year ago",
        "+d": "day from now", "+w": "week from now", "+m": "month from now", "+y": "year from now" };
    var DEFAULT_COUNT = { d: 30, w: 1, m: 1, y: 1 };
    // An instant with a zone (…Z, …+02:00), as an agent or the API writes it.
    // The site's time zone, from the schema (setSchema keeps it here).
    var ZONE = { name: null };
    var ZONED = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})$/i;

    function pad(n) { return (n < 10 ? "0" : "") + n; }
    // A stored date-and-time as a datetime-local input takes it: "T", no zone,
    // and an instant with a zone as the wall time in the SITE's zone
    // (schema()["time_zone"]), since that's how the server reads the naive
    // value the box saves. The browser's own zone plays no part.
    function wallTime(d, zone) {
        try {
            var parts = {};
            new Intl.DateTimeFormat("en-CA", { timeZone: zone || undefined, hourCycle: "h23",
                year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" })
                .formatToParts(d).forEach(function (p) { parts[p.type] = p.value; });
            var s = parts.year + "-" + parts.month + "-" + parts.day + "T" + parts.hour + ":" + parts.minute;
            return parts.second !== "00" ? s + ":" + parts.second : s;
        } catch (e) {
            return null;  // an unknown zone name: leave the stored text as it is
        }
    }
    function localInput(text, zone) {
        if (ZONED.test(text)) {
            var d = new Date(text.replace(" ", "T"));
            var w = isNaN(d.getTime()) ? null : wallTime(d, zone);
            if (w) return w;
        }
        return text.replace(" ", "T").replace(/(\.\d+)$/, "");
    }
    // The day a stored value means (a Date at local midnight, or the instant), or null.
    function resolveDay(value) {
        var text = value == null ? "" : String(value).trim();
        if (!text) return null;
        var rel = RELATIVE.exec(text);
        var now = new Date(); now.setHours(0, 0, 0, 0);
        if (rel) {
            if (!rel[1]) return now;
            var k = Number(rel[2]) * (rel[1] === "-" ? -1 : 1), u = rel[3].toLowerCase();
            if (u === "d") now.setDate(now.getDate() + k);
            else if (u === "w") now.setDate(now.getDate() + 7 * k);
            else if (u === "m") now.setMonth(now.getMonth() + k);
            else now.setFullYear(now.getFullYear() + k);
            return now;
        }
        var d = /^\d{4}-\d{2}-\d{2}$/.test(text) ? new Date(text + "T00:00") : new Date(localInput(text, ZONE.name));
        return isNaN(d.getTime()) ? null : d;
    }

    function dateControl(t, value, onChange, name) {
        var text = value == null ? "" : String(value);
        var rel = RELATIVE.exec(text);
        var mode = "date", count = "";
        if (rel) {
            if (!rel[1] || Number(rel[2]) === 0) mode = "today";
            else { mode = rel[1] + rel[3].toLowerCase(); count = String(Number(rel[2])); }
        }
        var wrap = el("span", { class: "ft-when", role: "group", "aria-label": name });
        var when = el("select", { class: "vTextField", "aria-label": name + ": when", "data-ft-role": "value" });
        WHEN.forEach(function (w) { opt(when, w[0], w[1], w[0] === mode); });
        // A stored instant keeps its time; a day is picked as a day (it means the whole day).
        var precise = !rel && t === "datetime" && /\d[T ]\d/.test(text);
        var day = el("input", { type: precise ? "datetime-local" : "date", class: "vTextField", "aria-label": name + ": date", "data-ft-role": "day" });
        day.value = rel ? "" : (precise ? localInput(text, ZONE.name) : text);
        // No theme stepper: a one- or two-digit count beside a dropdown has no room for one.
        var n = el("input", { type: "number", min: "1", step: "1", class: "vTextField ft-count", "aria-label": name + ": how many", "data-no-stepper": "", "data-ft-role": "count" });
        n.value = count;
        // "1 week ago", not "1 weeks ago".
        function relabel() {
            var one = n.value.trim() === "1";
            Array.prototype.forEach.call(when.options, function (o, i) {
                o.textContent = one && ONE[o.value] ? ONE[o.value] : WHEN[i][1];
            });
        }
        function show() {
            day.hidden = when.value !== "date";
            n.hidden = when.value === "date" || when.value === "today";
        }
        function emit() {
            var m = when.value;
            if (m === "date") return onChange(day.value);
            if (m === "today") return onChange("today");
            var k = parseInt(n.value, 10);
            if (!(k > 0)) { k = DEFAULT_COUNT[m.charAt(1)]; n.value = String(k); }
            relabel();
            onChange("today" + m.charAt(0) + k + m.charAt(1));
        }
        var previous = when.value;
        when.addEventListener("change", function () {
            // 30 days → weeks reads as 1 week, not 30: a count still at the old
            // unit's default takes the new one's; a typed count stays.
            var was = previous.length === 2 ? DEFAULT_COUNT[previous.charAt(1)] : null;
            if (when.value.length === 2 && String(was) === n.value) n.value = String(DEFAULT_COUNT[when.value.charAt(1)]);
            previous = when.value;
            show(); emit();
        });
        day.addEventListener("input", emit);
        n.addEventListener("input", function () { relabel(); emit(); });
        show(); relabel();
        // Reads left to right: "30 | days ago", or "on a date | 2026-01-31".
        wrap.appendChild(n);
        wrap.appendChild(when);
        wrap.appendChild(day);
        return wrap;
    }

    // -- choices as buttons (pressed = picked, as the ALL/ANY joiner) ---------
    function choiceButton(c, pressed, stray) {
        var b = el("button", { type: "button", "aria-pressed": String(pressed), title: String(c[1]), "data-ft-role": "value:" + c[0] }, c[1]);
        if (stray) b.classList.add("ft-stray");
        return b;
    }

    // One value from a few: every option visible, one click to pick. A stored
    // value that isn't one of them stays, pressed and marked, as chips do.
    function segmented(f, choices, value, onChange, name) {
        var bar = el("span", { class: "ft-segmented", role: "group", "aria-label": name });
        var key = keyOf(f, value);
        var known = choices.some(function (c) { return String(c[0]) === key; });
        var all = choices.map(function (c) { return [c, false]; });
        if (key !== "" && !known) all.push([[key, strayLabel(f, key)], true]);
        all.forEach(function (pair) {
            var c = pair[0];
            var b = choiceButton(c, key !== "" && String(c[0]) === key, pair[1]);
            b.addEventListener("click", function () {
                bar.querySelectorAll("button").forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
                if (!pair[1]) onChange(coerce(f, c[0]));
            });
            bar.appendChild(b);
        });
        return bar;
    }

    // Any of a known set: each chip switches its value on or off. A stored
    // value that isn't one of the choices stays, marked, until switched off.
    // When the choices are the values found in the data, "other…" adds one.
    function chipSet(f, choices, value, onChange, name, redraw) {
        var picked = (Array.isArray(value) ? value : (value === "" || value == null ? [] : [value])).map(String);
        var known = choices.map(function (c) { return String(c[0]); });
        var stray = picked.filter(function (v) { return known.indexOf(v) < 0; });
        var all = choices.concat(stray.map(function (v) { return [v, strayLabel(f, v)]; }));
        var set = el("span", { class: "ft-chips", role: "group", "aria-label": name });
        function emit() { onChange(picked.map(function (v) { return coerce(f, v); })); }
        all.forEach(function (c) {
            var key = String(c[0]);
            var b = choiceButton(c, picked.indexOf(key) >= 0, stray.indexOf(key) >= 0);
            b.addEventListener("click", function () {
                var at = picked.indexOf(key);
                if (at >= 0) picked.splice(at, 1); else picked.push(key);
                b.setAttribute("aria-pressed", String(at < 0));
                emit();
            });
            set.appendChild(b);
        });
        if (f && f.probed) {
            var other = el("input", { type: "text", class: "vTextField ft-other", placeholder: "other…",
                "aria-label": name + ": another value (Enter adds it)", "data-ft-role": "other" });
            var add = function () {
                var v = other.value.trim();
                if (!v) return;
                if (picked.indexOf(v) < 0) picked.push(v);
                other.value = "";
                emit();
                redraw();
            };
            other.addEventListener("keydown", function (e) {
                if (e.key === "Enter") { e.preventDefault(); add(); }
            });
            other.addEventListener("change", add);
            set.appendChild(other);
        }
        return set;
    }

    // Any of a longer known set (a link to up to 100 named rows, 20 carriers):
    // a list to pick several from, by name. A stored stranger stays, marked.
    function multiSelect(f, choices, value, onChange, name) {
        var picked = (Array.isArray(value) ? value : (blank(value) ? [] : [value])).map(String);
        var known = choices.map(function (c) { return String(c[0]); });
        var sel = el("select", { class: "vTextField ft-multi", multiple: "", size: String(Math.min(6, choices.length + 1)),
            "aria-label": name + " (pick one or more: Ctrl or Cmd to add)", "data-ft-role": "value" });
        choices.concat(picked.filter(function (v) { return known.indexOf(v) < 0; }).map(function (v) { return [v, strayLabel(f, v)]; }))
            .forEach(function (c) { opt(sel, c[0], c[1], picked.indexOf(String(c[0])) >= 0); });
        sel.addEventListener("change", function () {
            onChange(Array.prototype.filter.call(sel.options, function (o) { return o.selected; })
                .map(function (o) { return coerce(f, o.value); }));
        });
        return sel;
    }


    // -- a linked row found by its name (schema "search", T2-9) ---------------
    // A combobox (ARIA 1.2 list autocomplete): type part of a name, ↓/↑ move
    // through the matches, Enter picks, Escape closes (then restores the
    // picked name). The value stays the row's id; its name is looked up
    // through the same endpoint (?id=) to draw it.
    var comboSeq = 0;
    function fetchRows(url, params) {
        var q = Object.keys(params).map(function (k) { return k + "=" + encodeURIComponent(params[k]); }).join("&");
        return fetch(url + (url.indexOf("?") < 0 ? "?" : "&") + q, { credentials: "same-origin", headers: { Accept: "application/json" } })
            .then(function (r) { return r.ok ? r.json() : { results: [] }; })
            .then(function (d) {
                var rows = d.results || [];
                rows.by = d.by || "name";  // "id": names can't be searched for this column
                return rows;
            }, function () { return []; });
    }
    function labelsFor(url, ids) {
        ids = ids.filter(function (v) { return v !== "" && v != null; }).map(String);
        if (!ids.length) return Promise.resolve({});
        return fetchRows(url, { id: ids.join(",") }).then(function (rows) {
            var out = {};
            rows.forEach(function (r) { out[String(r.value)] = r.label; });
            return out;
        });
    }
    function combobox(opts) {
        var id = "ft-combo-" + (++comboSeq);
        var wrap = el("span", { class: "ft-combo" });
        var input = el("input", { type: "text", class: "vTextField", role: "combobox", "aria-autocomplete": "list",
            "aria-expanded": "false", "aria-controls": id + "-list", autocomplete: "off", "aria-label": opts.label,
            placeholder: "type part of a name…", "data-ft-role": opts.role || "value" });
        var list = el("ul", { class: "ft-combo-list", role: "listbox", id: id + "-list", "aria-label": opts.label + ": matches" });
        list.hidden = true;
        var status = el("span", { class: "sr-only", role: "status" });
        // Said, not hidden: where names can't be searched (too many rows to read
        // their names, and no label fields declared) the box takes an id.
        var more = el("span", { class: "ft-combo-more", id: id + "-note" },
            "Names can't be searched for this column: type the row's id (its number).");
        function byId(on) {
            more.hidden = !on;
            input.placeholder = on ? "row id" : "type part of a name…";
            if (on) { input.setAttribute("inputmode", "numeric"); input.setAttribute("aria-describedby", id + "-note"); }
            else { input.removeAttribute("inputmode"); input.removeAttribute("aria-describedby"); }
        }
        byId(opts.by === "id");
        var rows = [], active = -1, picked = opts.picked || "", timer = null, seq = 0;
        input.value = opts.text || "";
        function close() {
            list.hidden = true; input.setAttribute("aria-expanded", "false");
            input.removeAttribute("aria-activedescendant"); active = -1;
        }
        function mark(i) {
            active = i;
            Array.prototype.forEach.call(list.children, function (li, n) {
                li.setAttribute("aria-selected", String(n === i));
            });
            if (i >= 0 && list.children[i]) {
                input.setAttribute("aria-activedescendant", list.children[i].id);
                list.children[i].scrollIntoView({ block: "nearest" });
            } else input.removeAttribute("aria-activedescendant");
        }
        function pick(i) {
            var r = rows[i];
            if (!r) return;
            picked = r.label;
            input.value = opts.keepText === false ? "" : r.label;
            close();
            opts.onPick(r.value, r.label);
        }
        function draw(found) {
            rows = found;
            list.textContent = "";
            found.forEach(function (r, n) {
                var li = el("li", { role: "option", id: id + "-" + n, "aria-selected": "false" }, r.label);
                // mousedown, not click: the input keeps focus (and doesn't blur-close first).
                li.addEventListener("mousedown", function (e) { e.preventDefault(); pick(n); });
                list.appendChild(li);
            });
            var open = found.length > 0;
            list.hidden = !open;
            input.setAttribute("aria-expanded", String(open));
            status.textContent = found.length ? found.length + (found.length === 1 ? " match" : " matches") : "No matches";
            if (found.by) byId(found.by === "id");
            mark(open ? 0 : -1);
        }
        function search() {
            var q = input.value.trim(), mine = ++seq;
            if (!q) { draw([]); status.textContent = ""; return; }
            fetchRows(opts.url, { q: q }).then(function (found) { if (mine === seq) draw(found); });
        }
        input.addEventListener("input", function () {
            clearTimeout(timer);
            timer = setTimeout(search, 200);
        });
        input.addEventListener("keydown", function (e) {
            if (e.key === "ArrowDown") {
                e.preventDefault();
                if (list.hidden) search(); else mark(Math.min(active + 1, rows.length - 1));
            } else if (e.key === "ArrowUp") {
                e.preventDefault();
                if (!list.hidden) mark(Math.max(active - 1, 0));
            } else if (e.key === "Enter") {
                e.preventDefault();  // never submits the form
                if (!list.hidden && active >= 0) pick(active);
            } else if (e.key === "Escape") {
                if (!list.hidden) { e.preventDefault(); e.stopPropagation(); close(); }
                else if (opts.keepText !== false) input.value = picked;
            }
        });
        // Its own text isn't a value: the page hears a pick (onPick), not a typed name.
        input.addEventListener("change", function (e) { e.stopPropagation(); });
        input.addEventListener("blur", function () {
            close();
            if (opts.keepText === false) { input.value = ""; return; }
            // Emptied and left: no row. Left with half a name: the picked row
            // stays, and shows (text that means nothing isn't a value).
            if (!input.value.trim()) {
                if (picked && opts.onClear) { picked = ""; opts.onClear(); }
            } else input.value = picked;
        });
        wrap.appendChild(input); wrap.appendChild(list); wrap.appendChild(status); wrap.appendChild(more);
        wrap.ftInput = input;
        wrap.ftSetText = function (t) { picked = t; if (document.activeElement !== input) input.value = t; };
        return wrap;
    }

    // One linked row (is / is not).
    function fkOne(f, value, onChange, name) {
        var c = combobox({ url: f.search, by: f.search_by, label: name, onPick: function (v) { onChange(coerce(f, v)); },
            onClear: function () { onChange(""); } });
        if (value !== "" && value != null) {
            c.ftSetText("#" + value);
            labelsFor(f.search, [value]).then(function (m) {
                c.ftSetText(m[String(value)] || String(value) + " (not a value)");
            });
        }
        return c;
    }

    // Any of several linked rows: the picked ones as removable chips, and a
    // combobox that adds one.
    function fkMany(f, value, onChange, name) {
        var picked = (Array.isArray(value) ? value : (value === "" || value == null ? [] : [value])).map(String);
        var labels = {};
        var box = el("span", { class: "ft-fk-many" });
        var chips = el("span", { class: "ft-chips", role: "group", "aria-label": name + ": picked" });
        function emit() { onChange(picked.map(function (v) { return coerce(f, v); })); }
        function drawChips() {
            chips.textContent = "";
            picked.forEach(function (v) {
                var text = labels[v] || "#" + v;
                var b = el("button", { type: "button", class: "ft-fk-chip", "aria-label": "Remove " + text, title: "Remove " + text,
                    "data-ft-role": "value:" + v }, text + " ✕");
                b.addEventListener("click", function () {
                    picked.splice(picked.indexOf(v), 1);
                    drawChips(); emit();
                    c.ftInput.focus();
                });
                chips.appendChild(b);
            });
        }
        var c = combobox({ url: f.search, by: f.search_by, label: name + ": add one", keepText: false, role: "value",
            onPick: function (v, label) {
                v = String(v);
                labels[v] = label;
                if (picked.indexOf(v) < 0) picked.push(v);
                drawChips(); emit();
            } });
        box.appendChild(chips); box.appendChild(c);
        drawChips();
        labelsFor(f.search, picked).then(function (m) {
            picked.forEach(function (v) { labels[v] = m[v] || v + " (not a value)"; });
            drawChips();
        });
        return box;
    }

    function valueControl(f, op, value, onChange, name, redraw) {
        var t = f ? f.column_type : "string";
        if (op === "isnull") return el("span", { class: "ft-none" });  // the operator says it all
        if (op === "period") {
            var p = el("select", { class: "vTextField", "aria-label": name, "data-ft-role": "value" });
            (f && f.periods || []).forEach(function (pp) { opt(p, pp.key, pp.label, pp.key === value); });
            if (!value && p.options.length) onChange(p.options[0].value, true);
            p.addEventListener("change", function () { onChange(p.value); });
            return p;
        }
        var choices = (f && f.choices || []).filter(function (c) { return c[0] !== "" && c[0] !== EMPTY_CHOICE; });
        if (f && f.is_date) choices = [];  // a date's choices are presets, not values
        if (t === "boolean" && !choices.length) choices = [["true", "Yes"], ["false", "No"]];
        var short = choices.every(function (c) { return String(c[1]).length <= SEGMENT_LABEL_MAX; });
        if ((op === "=" || op === "!=") && choices.length && (t === "boolean" || (choices.length <= SEGMENT_MAX && short))) {
            return segmented(f, choices, value, onChange, name);
        }
        if (op === "in" && choices.length && choices.length <= CHIP_MAX) return chipSet(f, choices, value, onChange, name, redraw);
        if (op === "in" && choices.length) return multiSelect(f, choices, value, onChange, name);
        if (t === "boolean" || (choices.length && (op === "=" || op === "!="))) {
            var c = el("select", { class: "vTextField", "aria-label": name, "data-ft-role": "value" });
            var key = keyOf(f, value);
            opt(c, "", "— pick —", key === "");
            choices.forEach(function (ch) { opt(c, ch[0], ch[1], key === String(ch[0])); });
            if (key !== "" && !choices.some(function (ch) { return String(ch[0]) === key; })) {
                opt(c, key, strayLabel(f, key), true);
            }
            c.addEventListener("change", function () { onChange(coerce(f, c.value)); });
            return c;
        }
        // A link to a table too big to list: found by name when the schema
        // offers a search, else its row id, said in words.
        var fk = t === "fk";
        if (fk && f.search && (op === "=" || op === "!=")) return fkOne(f, value, onChange, name);
        if (fk && f.search && op === "in") return fkMany(f, value, onChange, name);
        if (op === "in") {
            var i = el("input", { type: "text", class: "vTextField", placeholder: fk ? "row ids: 3, 7, 12" : "a, b, c",
                "aria-label": name + (fk ? ", row ids, comma separated" : ", comma separated"), "data-ft-role": "value" });
            if (fk) i.setAttribute("inputmode", "numeric");
            i.value = Array.isArray(value) ? value.join(", ") : (value || "");
            i.addEventListener("input", function () {
                onChange(i.value.split(",").map(function (v) { return coerce(f, v.trim()); }).filter(function (v) { return v !== ""; }));
            });
            return i;
        }
        if (t === "date" || t === "datetime") return dateControl(t, value, onChange, name);
        var type = (t === "integer" || t === "float" || t === "decimal") ? "number" : (t === "time") ? "time" : "text";
        var x = el("input", { type: type, class: "vTextField", "aria-label": name + (fk ? ", row id" : ""), "data-ft-role": "value" });
        if (type === "number") x.step = "any";
        if (fk) { x.setAttribute("inputmode", "numeric"); x.placeholder = "row id"; }
        x.value = value == null ? "" : value;
        x.addEventListener("input", function () { onChange(coerce(f, x.value)); });
        return x;
    }

    // -- what a condition's hint line says ----------------------------------
    function timeKey(v) {
        var m = /^(\d{1,2}):(\d{2})(?::(\d{2}))?/.exec(String(v == null ? "" : v));
        return m ? pad(Number(m[1])) + ":" + m[2] + ":" + (m[3] || "00") : null;
    }
    // [text, tone, action] for a leaf, or null.
    function hintFor(f, node) {
        if (!node.field) return null;
        var t = f && f.column_type;
        var later = " Until then this condition is left out.";
        // A link to a table too big to list: say what to type, before anything else.
        if (t === "fk" && !f.search && !(f.choices || []).some(function (c) { return c[0] !== ""; }) && node.op !== "isnull") {
            return [labelOf(f) + " links to another table: enter the linked row's id (its number), not its name." +
                (unfinished(node) ? later : ""), ""];
        }
        if (unfinished(node)) {
            var what = (t === "fk" && f.search) ? (f.search_by === "id" ? "Type a row's id and pick " : "Type part of a name and pick ") +
                (node.op === "in" ? "at least one" : "one")
                : node.op === "in" ? "Pick at least one value"
                : (t === "date" || t === "datetime") ? (node.op === "between" ? "Pick both days" : "Pick a day")
                : node.op === "between" ? "Fill in both ends" : "Give it a value";
            return [what + ":" + later.replace(" Until", " until"), ""];
        }
        if (node.op !== "between") return null;
        if (t === "time") {
            var a = timeKey(node.value), b = timeKey(node.value2);
            if (a && b && a > b) {
                return ["Overnight: from " + a.slice(0, 5) + " until " + b.slice(0, 5) + " the next morning.", ""];
            }
            return null;
        }
        if (t === "date" || t === "datetime") {
            var lo = resolveDay(node.value), hi = resolveDay(node.value2);
            if (lo && hi && lo > hi) return ["The first date is after the second, so no row can match.", "warn", "swap"];
            return null;
        }
        if (t === "integer" || t === "float" || t === "decimal") {
            if (node.value !== "" && node.value2 !== "" && node.value != null && node.value2 != null && Number(node.value) > Number(node.value2)) {
                return ["The first number is larger than the second, so no row can match.", "warn", "swap"];
            }
        }
        return null;
    }

    function create(opts) {
        var mount = opts.mount, input = opts.input;
        var onChange = opts.onChange || function () {};
        var placeholder = opts.placeholder || "Pick a dataset to start filtering.";
        var schema = null, fields = {}, tree = null, notice = "";

        function write() {
            var json = toJSON(tree, true);
            if (input) input.value = JSON.stringify(json, null, 2);
            onChange(json);
        }
        // The input → the model. False when the stored tree uses what the editor can't draw.
        function read() {
            var raw = (input && input.value.trim()) || "{}";
            try {
                tree = fromJSON(JSON.parse(raw));
                // A single stored condition is a leaf at the root; the editor
                // always edits a group, so wrap it (toJSON unwraps it again).
                if (tree.kind !== "group") tree = group("and", [tree]);
                return true;
            } catch (e) {
                tree = null;
                return false;
            }
        }

        // -- focus across redraws --------------------------------------------
        function find(path, role) {
            var hit = null;
            mount.querySelectorAll("[data-ft-path]").forEach(function (box) {
                if (hit || box.getAttribute("data-ft-path") !== path) return;
                var all = box.querySelectorAll(role ? '[data-ft-role="' + role + '"]' : "[data-ft-role]");
                for (var i = 0; i < all.length; i++) {
                    var mine = all[i].closest("[data-ft-path]") === box;
                    if (mine && all[i].offsetParent !== null && !all[i].disabled) { hit = all[i]; break; }
                }
            });
            return hit;
        }
        function where() {
            var a = document.activeElement;
            if (!a || !mount.contains(a)) return null;
            var box = a.closest("[data-ft-path]");
            return box ? { path: box.getAttribute("data-ft-path"), role: a.getAttribute("data-ft-role") } : null;
        }
        // Each target is {path, role}; the first one still on the page wins,
        // then anything in that condition or group.
        function refocus(targets) {
            for (var i = 0; i < targets.length; i++) {
                var t = targets[i];
                if (!t) continue;
                var e = (t.role && find(t.path, t.role)) || find(t.path, null);
                if (e) { e.focus(); return; }
            }
        }

        function renderLeaf(node, parent, path) {
            var f = fields[node.field];
            var row = el("div", { class: "ft-leaf", role: "group", "data-ft-path": path,
                "aria-label": node.field ? "Condition on " + labelOf(f, node.field) : "New condition" });
            var cond = el("div", { class: "ft-cond" });
            var fsel = el("select", { class: "vTextField ft-field", "aria-label": "Field", "data-ft-role": "field" });
            opt(fsel, "", "— field —", !node.field);
            Object.keys(fields).forEach(function (name) { opt(fsel, name, fields[name].label || name, name === node.field); });
            if (node.field && !fields[node.field]) opt(fsel, node.field, node.field + " (unknown)", true);
            var osel = el("select", { class: "vTextField ft-op", "aria-label": "Operator", "data-ft-role": "op" });
            var notEmpty = node.op === "isnull" && node.value === false;
            var ops = opsFor(f, node.op);
            ops.forEach(function (o) {
                opt(osel, o, OP_LABELS[o] || o, o === node.op && !notEmpty);
                if (o === "isnull") opt(osel, NOT_EMPTY, NOT_EMPTY_LABEL, notEmpty);
            });
            if (f && ops.indexOf(node.op) < 0) { node.op = ops[0]; }
            var hint = el("p", { class: "ft-hint", "aria-live": "polite" });
            function showHint(urgent) {
                var h = hintFor(f, node);
                hint.textContent = "";
                hint.hidden = !h;
                if (!h) return;
                hint.className = "ft-hint" + (h[1] === "warn" || urgent ? " ft-hint--warn" : "");
                hint.appendChild(document.createTextNode(h[0]));
                if (h[2] === "swap") {
                    var swap = el("button", { type: "button", class: "ft-btn", "data-ft-role": "swap" }, "Swap them");
                    swap.addEventListener("click", function () {
                        var lo = node.value; node.value = node.value2; node.value2 = lo;
                        render({ path: path, role: "value" }); write();
                    });
                    hint.appendChild(swap);
                }
            }
            row.ftShowHint = showHint;
            var label = labelOf(f, node.field);
            function redraw() { render(); }
            var values = el("div", { class: "ft-values" });
            values.appendChild(valueControl(f, node.op, node.value, function (v, silent) {
                node.value = v; showHint(); if (!silent) write();
            }, node.op === "between" ? label + ", from" : label, redraw));
            if (node.op === "between") {
                // "and" travels with the high end, so a wrapped line starts with it.
                values.classList.add("ft-between");
                var high = el("span", { class: "ft-high" });
                high.appendChild(el("span", { class: "ft-and" }, "and"));
                var hiCtl = valueControl(f, "between", node.value2, function (v) { node.value2 = v; showHint(); write(); }, label + ", to", redraw);
                // Its controls are told apart from the low end's (focus comes back to the right one).
                var roled = hiCtl.hasAttribute("data-ft-role") ? [hiCtl] : Array.prototype.slice.call(hiCtl.querySelectorAll("[data-ft-role]"));
                roled.forEach(function (e) { e.setAttribute("data-ft-role", "high-" + e.getAttribute("data-ft-role")); });
                high.appendChild(hiCtl);
                values.appendChild(high);
            }
            var rm = el("button", { type: "button", class: "ft-btn ft-danger ft-rm", "aria-label": "Remove condition", "data-ft-role": "remove" }, "✕");
            rm.addEventListener("click", function () { removeChild(parent, node, path); });
            fsel.addEventListener("change", function () {
                node.field = fsel.value; node.value = ""; node.value2 = undefined;
                var nf = fields[node.field];
                node.op = nf ? opsFor(nf)[0] : "=";
                render(); write();
            });
            osel.addEventListener("change", function () {
                var wasEmpty = node.op === "isnull";
                node.op = osel.value === NOT_EMPTY ? "isnull" : osel.value;
                if (node.op === "isnull") { node.value = osel.value !== NOT_EMPTY; render(); write(); return; }
                if (wasEmpty) node.value = "";  // its true/false isn't a value of the column
                if (node.op === "in") node.value = node.value === "" || node.value == null ? [] : [node.value];
                else if (Array.isArray(node.value)) node.value = node.value[0] || "";
                render(); write();
            });
            cond.appendChild(fsel); cond.appendChild(osel); cond.appendChild(values);
            row.appendChild(cond); row.appendChild(rm); row.appendChild(hint);
            showHint();
            return row;
        }

        // Take a condition or group out; focus goes to what took its place.
        function removeChild(parent, node, path) {
            var at = parent.children.indexOf(node);
            parent.children.splice(at, 1);
            var base = path.slice(0, path.lastIndexOf("."));
            render([{ path: base + "." + at, role: "field" }, { path: base + "." + at, role: "add-leaf" },
                { path: base + "." + (at - 1), role: "remove" }, { path: base + "." + (at - 1), role: "remove-group" },
                { path: base, role: "add-leaf" }]);
            write();
        }

        function renderGroup(node, parent, path) {
            var box = el("div", { class: "ft-group", "data-ft-path": path });
            if (parent) { box.setAttribute("role", "group"); box.setAttribute("aria-label", "Group of conditions"); }
            var head = el("div", { class: "ft-head" });
            head.appendChild(el("span", {}, "Match"));
            var joiner = el("span", { class: "ft-joiner", role: "group", "aria-label": "Match all or any" });
            [["and", "ALL"], ["or", "ANY"]].forEach(function (j) {
                var b = el("button", { type: "button", "aria-pressed": String(node.joiner === j[0]), "data-ft-role": "join-" + j[0] }, j[1]);
                b.addEventListener("click", function () { node.joiner = j[0]; render(); write(); });
                joiner.appendChild(b);
            });
            head.appendChild(joiner);
            head.appendChild(el("span", {}, "of these"));
            head.appendChild(el("span", { class: "ft-spacer" }));
            var addLeaf = el("button", { type: "button", class: "ft-btn", "data-ft-role": "add-leaf" }, "+ condition");
            addLeaf.addEventListener("click", function () {
                node.children.push(leaf());
                render({ path: path + "." + (node.children.length - 1), role: "field" });
            });
            var addGroup = el("button", { type: "button", class: "ft-btn", "data-ft-role": "add-group" }, "+ group");
            addGroup.addEventListener("click", function () {
                node.children.push(group(node.joiner === "and" ? "or" : "and", [leaf()]));
                render({ path: path + "." + (node.children.length - 1) + ".0", role: "field" });
            });
            head.appendChild(addLeaf); head.appendChild(addGroup);
            if (parent) {
                var rm = el("button", { type: "button", class: "ft-btn ft-danger", "aria-label": "Remove group", "data-ft-role": "remove-group" }, "✕");
                rm.addEventListener("click", function () { removeChild(parent, node, path); });
                head.appendChild(rm);
            }
            box.appendChild(head);
            if (!node.children.length && !parent) {
                box.appendChild(el("p", { class: "ft-help" }, "No conditions: every row counts."));
            }
            node.children.forEach(function (child, i) {
                var p = path + "." + i;
                box.appendChild(child.kind === "group" ? renderGroup(child, node, p) : renderLeaf(child, node, p));
            });
            return box;
        }

        // focus: {path, role} or a list of them to try in turn; by default
        // the control that had focus before the redraw.
        function render(focus) {
            var targets = focus ? [].concat(focus) : [where()];
            mount.textContent = "";
            if (!schema) { mount.appendChild(el("p", { class: "ft-help" }, placeholder)); return; }
            if (!tree) {
                // Written through the API or by an agent (NOT has no control here).
                // It still works and is saved unchanged; Start over replaces it.
                mount.appendChild(el("p", { class: "ft-help" },
                    "This filter was written through the API and uses conditions the editor can't show, such as NOT. " +
                    "It still works, and saving keeps it as it is."));
                var reset = el("button", { type: "button", class: "ft-btn" }, "Start over with an empty filter");
                reset.addEventListener("click", function () { editor.reset(); });
                mount.appendChild(reset);
                return;
            }
            if (notice) mount.appendChild(el("p", { class: "ft-help ft-notice", role: "status" }, notice));
            mount.appendChild(renderGroup(tree, null, "r"));
            refocus(targets);
        }

        // Another dataset: keep each condition on a column it has, of the same
        // type, with an operator it takes; say what went.
        function carryOver(next) {
            var dropped = [];
            function keep(node) {
                if (node.kind === "group") {
                    node.children = node.children.filter(keep);
                    return node.children.length > 0;
                }
                if (!node.field) return true;
                var was = fields[node.field], now = next[node.field];
                var ok = now && (!was || was.column_type === now.column_type) && opsFor(now, node.op).indexOf(node.op) >= 0;
                if (!ok) dropped.push((was && was.label) || node.field);
                return ok;
            }
            var had = JSON.stringify(toJSON(tree, true)) !== "{}";
            tree.children = tree.children.filter(keep);
            var left = JSON.stringify(toJSON(tree, true)) !== "{}";
            if (!dropped.length) notice = had ? "The conditions carried over: this dataset has the same columns." : "";
            else notice = (left ? "Kept the conditions on columns this dataset also has. " : "") +
                "Removed " + (dropped.length === 1 ? "one" : dropped.length) + " it can't hold: " + dropped.join(", ") + ".";
        }

        // Unfinished conditions stop a save: say so on the condition.
        function firstUnfinished(node, path) {
            if (node.kind === "leaf") return node.field && unfinished(node) ? path : null;
            for (var i = 0; i < node.children.length; i++) {
                var hit = firstUnfinished(node.children[i], path + "." + i);
                if (hit) return hit;
            }
            return null;
        }
        // Enter in a field, operator or value box would submit the enclosing
        // form with the condition half built (implicit submission): it doesn't.
        mount.addEventListener("keydown", function (e) {
            if (e.key === "Enter" && e.target.matches && e.target.matches("select, input")) e.preventDefault();
        });
        var form = opts.guardSubmit && mount.closest ? mount.closest("form") : null;
        if (form) {
            form.addEventListener("keydown", function (e) {
                if (e.key === "Enter" && e.target.tagName === "SELECT") e.preventDefault();
            });
            form.addEventListener("submit", function (e) {
                if (!schema || !tree) return;
                var path = firstUnfinished(tree, "r");
                if (!path) return;
                e.preventDefault();
                e.stopImmediatePropagation();
                var row = mount.querySelector('[data-ft-path="' + path + '"]');
                if (row && row.ftShowHint) row.ftShowHint(true);
                var target = row && (row.querySelector(".ft-values [data-ft-role]:not([hidden])") || row.querySelector("[data-ft-role]"));
                if (target) { target.focus(); target.scrollIntoView({ block: "center" }); }
            }, true);
        }

        var editor = {
            // A dataset's schema() (or null for none). Re-reads the input, so a
            // page that swaps the stored tree before calling this shows the new
            // one. With {carry: true} (the person picked another dataset) the
            // conditions being edited stay, less those the new one can't hold.
            setSchema: function (s, how) {
                var next = {};
                ZONE.name = (s && s.time_zone) || null;
                ((s && s.filters) || []).forEach(function (f) { next[f.name] = f; });
                notice = "";
                if (how && how.carry && s && schema && tree) {
                    carryOver(next);
                    schema = s; fields = next;
                    write();
                } else {
                    schema = s || null; fields = next;
                    read();
                }
                render();
            },
            // The tree as JSON. A tree the editor can't draw comes back as stored.
            value: function () {
                if (tree) return toJSON(tree, true);
                try { return JSON.parse((input && input.value.trim()) || "{}"); } catch (e) { return {}; }
            },
            reset: function () {
                tree = group("and", []);
                notice = "";
                write();
                render();
            },
            render: render,
            fields: function () { return fields; },
        };
        read();
        render();
        return editor;
    }

    window.SmallStackFilterTree = { create: create, OP_LABELS: OP_LABELS, combobox: combobox, labelsFor: labelsFor };
})();
