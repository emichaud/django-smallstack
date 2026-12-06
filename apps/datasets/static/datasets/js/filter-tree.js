/* Filter tree editor — the visual editor for a dataset filter tree.
 *
 * One editor serves every page that filters a dataset (the metric builder, the
 * dataset browser). It draws nested ALL/ANY groups of conditions over a
 * dataset's ``schema()["filters"]`` and writes the JSON tree (filter_tree.py's
 * shape) into a hidden input, which stays the source of truth: a form posts
 * it, REST/MCP write the same JSON. The JSON itself isn't shown.
 *
 *   var editor = SmallStackFilterTree.create({
 *       mount: document.getElementById("my-tree"),   // where the controls draw
 *       input: form.querySelector('[name="filter_tree"]'),  // hidden JSON
 *       onChange: function (tree) { ... },            // after every edit
 *       placeholder: "Pick a dataset to start filtering.",  // shown with no schema
 *   });
 *   editor.setSchema(schema);   // a dataset's schema() — re-reads the input
 *   editor.value();             // the tree as JSON ({} = no filter)
 *   editor.reset();             // an empty filter
 *
 * A tree the editor can't draw (NOT, written over the API) is kept as it is:
 * the editor says so and offers to start over. Theme classes only (ft-*).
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
    function toJSON(node, top) {
        if (node.kind === "leaf") {
            if (!node.field) return null;  // a condition still being picked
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

    // -- a date: a day, or one relative to today (filter_tree.relative_day) ---
    var RELATIVE = /^\s*today\s*(?:([+-])\s*(\d{1,5})\s*([dwmy]))?\s*$/i;
    var WHEN = [
        ["date", "on a date"], ["today", "today"],
        ["-d", "days ago"], ["-w", "weeks ago"], ["-m", "months ago"], ["-y", "years ago"],
        ["+d", "days from now"], ["+w", "weeks from now"], ["+m", "months from now"], ["+y", "years from now"],
    ];
    var DEFAULT_COUNT = { d: 30, w: 1, m: 1, y: 1 };

    function dateControl(t, value, onChange) {
        var text = value == null ? "" : String(value);
        var rel = RELATIVE.exec(text);
        var mode = "date", count = "";
        if (rel) {
            if (!rel[1] || Number(rel[2]) === 0) mode = "today";
            else { mode = rel[1] + rel[3].toLowerCase(); count = String(Number(rel[2])); }
        }
        var wrap = el("span", { class: "ft-when" });
        var when = el("select", { class: "vTextField", "aria-label": "When" });
        WHEN.forEach(function (w) { opt(when, w[0], w[1], w[0] === mode); });
        // A stored instant keeps its time; a day is picked as a day (it means the whole day).
        var precise = !rel && t === "datetime" && /\d[T ]\d/.test(text);
        var day = el("input", { type: precise ? "datetime-local" : "date", class: "vTextField", "aria-label": "Date" });
        day.value = rel ? "" : text;
        // No theme stepper: a one- or two-digit count beside a dropdown has no room for one.
        var n = el("input", { type: "number", min: "1", step: "1", class: "vTextField ft-count", "aria-label": "How many", "data-no-stepper": "" });
        n.value = count;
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
        n.addEventListener("input", emit);
        show();
        // Reads left to right: "30 | days ago", or "on a date | 2026-01-31".
        wrap.appendChild(n);
        wrap.appendChild(when);
        wrap.appendChild(day);
        return wrap;
    }

    // -- choices as buttons (styled as the ALL/ANY joiner, pressed = picked) ---
    function choiceButton(c, pressed) {
        return el("button", { type: "button", "aria-pressed": String(pressed), title: String(c[1]) }, c[1]);
    }

    // One value from a few: every option visible, one click to pick.
    function segmented(f, choices, value, onChange) {
        var bar = el("span", { class: "ft-segmented", role: "group", "aria-label": "Value" });
        choices.forEach(function (c) {
            var b = choiceButton(c, value != null && value !== "" && String(value) === String(c[0]));
            b.addEventListener("click", function () {
                bar.querySelectorAll("button").forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
                onChange(coerce(f, c[0]));
            });
            bar.appendChild(b);
        });
        return bar;
    }

    // Any of a known set: each chip switches its value on or off. A stored
    // value that isn't one of the choices stays, marked, until switched off.
    function chipSet(f, choices, value, onChange) {
        var picked = (Array.isArray(value) ? value : (value === "" || value == null ? [] : [value])).map(String);
        var known = choices.map(function (c) { return String(c[0]); });
        var all = choices.concat(picked.filter(function (v) { return known.indexOf(v) < 0; })
            .map(function (v) { return [v, v + " (not a value)"]; }));
        var set = el("span", { class: "ft-chips", role: "group", "aria-label": "Values" });
        all.forEach(function (c) {
            var key = String(c[0]);
            var b = choiceButton(c, picked.indexOf(key) >= 0);
            b.addEventListener("click", function () {
                var at = picked.indexOf(key);
                if (at >= 0) picked.splice(at, 1); else picked.push(key);
                b.setAttribute("aria-pressed", String(at < 0));
                onChange(picked.map(function (v) { return coerce(f, v); }));
            });
            set.appendChild(b);
        });
        return set;
    }

    function valueControl(f, op, value, onChange) {
        var t = f ? f.column_type : "string";
        if (op === "isnull") return el("span", { class: "ft-none" });  // the operator says it all
        if (op === "period") {
            var p = el("select", { class: "vTextField", "aria-label": "Period" });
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
            return segmented(f, choices, value, onChange);
        }
        if (op === "in" && choices.length && choices.length <= CHIP_MAX) return chipSet(f, choices, value, onChange);
        if (t === "boolean" || (choices.length && (op === "=" || op === "!="))) {
            var c = el("select", { class: "vTextField", "aria-label": "Value" });
            if (t === "boolean" && !choices.length) choices = [["true", "Yes"], ["false", "No"]];
            opt(c, "", "— pick —", value === "" || value == null);
            choices.forEach(function (ch) { opt(c, ch[0], ch[1], String(value) === String(ch[0])); });
            c.addEventListener("change", function () { onChange(coerce(f, c.value)); });
            return c;
        }
        if (op === "in") {
            var i = el("input", { type: "text", class: "vTextField", placeholder: "a, b, c", "aria-label": "Values, comma separated" });
            i.value = Array.isArray(value) ? value.join(", ") : (value || "");
            i.addEventListener("input", function () {
                onChange(i.value.split(",").map(function (v) { return coerce(f, v.trim()); }).filter(function (v) { return v !== ""; }));
            });
            return i;
        }
        if (t === "date" || t === "datetime") return dateControl(t, value, onChange);
        var type = (t === "integer" || t === "float" || t === "decimal") ? "number" : (t === "time") ? "time" : "text";
        var x = el("input", { type: type, class: "vTextField", "aria-label": "Value" });
        if (type === "number") x.step = "any";
        x.value = value == null ? "" : value;
        x.addEventListener("input", function () { onChange(coerce(f, x.value)); });
        return x;
    }

    function create(opts) {
        var mount = opts.mount, input = opts.input;
        var onChange = opts.onChange || function () {};
        var placeholder = opts.placeholder || "Pick a dataset to start filtering.";
        var schema = null, fields = {}, tree = null;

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

        function renderLeaf(node, parent) {
            var row = el("div", { class: "ft-leaf" });
            var fsel = el("select", { class: "vTextField", "aria-label": "Field" });
            opt(fsel, "", "— field —", !node.field);
            Object.keys(fields).forEach(function (name) { opt(fsel, name, fields[name].label || name, name === node.field); });
            if (node.field && !fields[node.field]) opt(fsel, node.field, node.field + " (unknown)", true);
            var f = fields[node.field];
            var osel = el("select", { class: "vTextField", "aria-label": "Operator" });
            var notEmpty = node.op === "isnull" && node.value === false;
            (f ? f.ops : ["="]).forEach(function (o) {
                opt(osel, o, OP_LABELS[o] || o, o === node.op && !notEmpty);
                if (o === "isnull") opt(osel, NOT_EMPTY, NOT_EMPTY_LABEL, notEmpty);
            });
            if (f && f.ops.indexOf(node.op) < 0) { node.op = f.ops[0]; }
            var values = el("div", { class: "ft-values" });
            values.appendChild(valueControl(f, node.op, node.value, function (v, silent) { node.value = v; if (!silent) write(); }));
            if (node.op === "between") {
                // "and" travels with the high end, so a wrapped line starts with it.
                values.classList.add("ft-between");
                var high = el("span", { class: "ft-high" });
                high.appendChild(el("span", { class: "ft-and" }, "and"));
                high.appendChild(valueControl(f, "between", node.value2, function (v) { node.value2 = v; write(); }));
                values.appendChild(high);
            }
            var rm = el("button", { type: "button", class: "ft-btn ft-danger", "aria-label": "Remove condition" }, "✕");
            rm.addEventListener("click", function () {
                parent.children.splice(parent.children.indexOf(node), 1);
                render(); write();
            });
            fsel.addEventListener("change", function () {
                node.field = fsel.value; node.value = ""; node.value2 = undefined;
                var nf = fields[node.field];
                node.op = nf ? nf.ops[0] : "=";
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
            row.appendChild(fsel); row.appendChild(osel); row.appendChild(values); row.appendChild(rm);
            return row;
        }

        function renderGroup(node, parent) {
            var box = el("div", { class: "ft-group" });
            var head = el("div", { class: "ft-head" });
            head.appendChild(el("span", {}, "Match"));
            var joiner = el("span", { class: "ft-joiner", role: "group", "aria-label": "Match all or any" });
            [["and", "ALL"], ["or", "ANY"]].forEach(function (j) {
                var b = el("button", { type: "button", "aria-pressed": String(node.joiner === j[0]) }, j[1]);
                b.addEventListener("click", function () { node.joiner = j[0]; render(); write(); });
                joiner.appendChild(b);
            });
            head.appendChild(joiner);
            head.appendChild(el("span", {}, "of these"));
            head.appendChild(el("span", { class: "ft-spacer" }));
            var addLeaf = el("button", { type: "button", class: "ft-btn" }, "+ condition");
            addLeaf.addEventListener("click", function () {
                node.children.push(leaf());
                render();
            });
            var addGroup = el("button", { type: "button", class: "ft-btn" }, "+ group");
            addGroup.addEventListener("click", function () {
                node.children.push(group(node.joiner === "and" ? "or" : "and", [leaf()]));
                render();
            });
            head.appendChild(addLeaf); head.appendChild(addGroup);
            if (parent) {
                var rm = el("button", { type: "button", class: "ft-btn ft-danger", "aria-label": "Remove group" }, "✕");
                rm.addEventListener("click", function () {
                    parent.children.splice(parent.children.indexOf(node), 1);
                    render(); write();
                });
                head.appendChild(rm);
            }
            box.appendChild(head);
            if (!node.children.length && !parent) {
                box.appendChild(el("p", { class: "ft-help" }, "No conditions: every row counts."));
            }
            node.children.forEach(function (child) {
                box.appendChild(child.kind === "group" ? renderGroup(child, node) : renderLeaf(child, node));
            });
            return box;
        }

        function render() {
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
            mount.appendChild(renderGroup(tree, null));
        }

        var editor = {
            // A dataset's schema() (or null for none). Re-reads the input, so a
            // page that swaps the stored tree before calling this shows the new one.
            setSchema: function (s) {
                schema = s || null;
                fields = {};
                ((schema && schema.filters) || []).forEach(function (f) { fields[f.name] = f; });
                read();
                render();
            },
            // The tree as JSON. A tree the editor can't draw comes back as stored.
            value: function () {
                if (tree) return toJSON(tree, true);
                try { return JSON.parse((input && input.value.trim()) || "{}"); } catch (e) { return {}; }
            },
            reset: function () {
                tree = group("and", []);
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

    window.SmallStackFilterTree = { create: create, OP_LABELS: OP_LABELS };
})();
