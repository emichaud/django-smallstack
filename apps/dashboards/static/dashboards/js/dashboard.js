/* Dashboards — the grid, edit mode, the "Add card" dialog, each card's menu
 * and the "Edit card" dialog.
 *
 * View mode: gridstack positions the cells (static grid); each cell's body
 * loads itself over htmx (hx-trigger="dash-start, dash-refresh[, every Ns]"):
 * this file only fires dash-start, once the page has painted (startCards), and
 * on any body it puts in the page itself (startCell).
 *
 * Edit mode: the grid becomes draggable/resizable; Remove mutates a local
 * copy of the layout; Save posts the WHOLE layout to d/<slug>/layout/, where
 * Dashboard.clean() validates it (one write, client state authoritative), and
 * reloads so every cell re-renders from the saved state. Add card saves the
 * moves made so far the same way (with the layout's version: a 409 if someone
 * changed it), then adds the card on its own (POST .../cells/), and reloads
 * back into edit mode at the new card (?arrange=<id>).
 *
 * A card's menu (the ⋯ at its corner) works without edit mode: Edit card opens
 * the component builder for that one card in a dialog (d/<slug>/cards/<id>/edit/)
 * and reloads when it saves; Remove saves the layout without the card; Make a
 * unique copy (d/<slug>/cards/<id>/copy/) makes a placed saved card this
 * dashboard's own, where it sits.
 *
 * The page's controls (Refresh, Edit layout…) live in the page header, outside
 * #dash-page; everything here finds them by id.
 */
(function () {
    "use strict";
    // Loaded by full pages and by the list displays, which htmx re-renders
    // (and so re-executes) — document-level listeners must attach once.
    if (window.__smallstackDashboardsJs) return;
    window.__smallstackDashboardsJs = true;

    function csrf() {
        var el = document.querySelector("#dash-page [name=csrfmiddlewaretoken]");
        return el ? el.value : "";
    }

    // What went wrong, above the cards. The heading is a save's unless the caller
    // names what didn't happen: a failed load saved nothing either way (G4-5), and
    // an add, a removal or a copy says so (G5-6).
    function showErrors(list, reload, heading) {
        var box = document.getElementById("dash-errors");
        if (!box) return;
        box.textContent = "";
        if (!list || !list.length) { box.classList.remove("open"); return; }
        var title = document.createElement("strong");
        title.textContent = heading || "The layout wasn't saved:";
        var ul = document.createElement("ul");
        list.forEach(function (msg) {
            var li = document.createElement("li");
            li.textContent = msg;
            ul.appendChild(li);
        });
        box.appendChild(title);
        box.appendChild(ul);
        if (reload) {
            // The dashboard changed since the page loaded (a 409): the way on is its current state.
            var again = document.createElement("button");
            again.type = "button";
            again.className = "btn-primary btn-sm";
            again.textContent = "Reload the dashboard";
            again.addEventListener("click", function () { window.location.reload(); });
            box.appendChild(again);
        }
        box.classList.add("open");
        box.scrollIntoView({ block: "nearest" });
    }

    function initGrid() {
        var page = document.getElementById("dash-page");
        var gridEl = document.getElementById("dash-grid");
        if (!page || !gridEl || typeof GridStack === "undefined") return null;
        return GridStack.init({
            column: 12,
            cellHeight: 70,
            margin: 6,
            staticGrid: true,
            float: false,
            animate: true,
            // One column in reading order (top row first, left to right) when the grid
            // narrows to it too, as on load (the view sends the cards in that order).
            // The default ("moveScale") restacks by collision, bottom card first.
            columnOpts: { breakpoints: [{ w: 700, c: 1, layout: "list" }] },
        }, gridEl);
    }

    // What a card's menu may ask of the editor (set by initEditor, for someone who can edit).
    var editorApi = null;

    // The page links only its own cards' files ({% component_media cells %}). Edit
    // mode and the card builder can place or preview any type, so the rest come in
    // the first time either opens: stylesheets, then scripts in order, as the
    // page's own deferred ones ran (a type's script registers its option editors).
    // A file that fails (a flaky link, a deploy that renamed it) rejects the
    // promise and is taken off the page, so the next open asks for it again
    // rather than drawing an editor that can't start (G2-3).
    var cardMediaReady = null;
    // Said under the editor that didn't open (Edit layout, Add card, Edit card): the
    // files they share are what failed, not "the card editor" (G5-5).
    var MEDIA_FAILED = "The editor's styles and scripts couldn't load. Check your connection and try again.";
    function loadCardMedia() {
        if (cardMediaReady) return cardMediaReady;
        var el = document.getElementById("dash-card-media");
        var files = el ? JSON.parse(el.textContent) : {};
        var have = {};
        document.querySelectorAll("link[href], script[src]").forEach(function (n) {
            have[n.getAttribute("href") || n.getAttribute("src")] = true;
        });
        var waits = [];
        function add(node) {
            waits.push(new Promise(function (done, fail) {
                node.onload = done;
                node.onerror = function () { node.remove(); fail(new Error("media")); };
            }));
            document.head.appendChild(node);
        }
        // Stylesheets base.html links ahead of the theme's, which the dashboard page
        // leaves out (admin/css/forms.css): back in that place in the cascade.
        var after = document.querySelector('link[rel="stylesheet"][href*="admin/css/base"]');
        (files.base_css || []).forEach(function (href) {
            if (have[href]) return;
            var link = document.createElement("link");
            link.rel = "stylesheet";
            link.href = href;
            waits.push(new Promise(function (done, fail) {
                link.onload = done;
                link.onerror = function () { link.remove(); fail(new Error("media")); };
            }));
            if (after) { after.after(link); after = link; } else document.head.insertBefore(link, document.head.querySelector('link[rel="stylesheet"]'));
        });
        (files.css || []).forEach(function (href) {
            if (have[href]) return;
            var link = document.createElement("link");
            link.rel = "stylesheet";
            link.href = href;
            add(link);
        });
        (files.js || []).forEach(function (src) {
            if (have[src]) return;
            var script = document.createElement("script");
            script.src = src;
            script.async = false;
            add(script);
        });
        cardMediaReady = Promise.all(waits).catch(function (err) {
            cardMediaReady = null;
            throw err;
        });
        return cardMediaReady;
    }

    // Switch a card's sending on (PATCH …/cells/<id>/, options merged): Add card's
    // "listen to" a card that didn't send yet, and the card editor's save.
    function wireSender(wire) {
        var page = document.getElementById("dash-page");
        if (!wire || !page) return Promise.resolve({ ok: true });
        return fetch(page.dataset.cardApiUrl.replace("CELL", encodeURIComponent(wire.id)), {
            method: "PATCH",
            headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
            body: JSON.stringify({ options: { publish: wire.channel } }),
            credentials: "same-origin",
        }).then(function (resp) {
            return resp.json().then(function (data) { return { ok: resp.ok, data: data }; });
        });
    }

    // Edit mode, for someone who can edit the dashboard (#dash-page carries
    // data-editor-url). What it offers (the layout as stored, the card types,
    // metrics, saved cards, widgets, channels) isn't written into the page: it is
    // fetched, with the card editor's files, the first time arranging opens (Edit
    // layout, a card's Move or resize, the way back from Add card). PX-4: 18 KB of
    // JSON on every view, used by few. A failure says so and the next try fetches again.
    function initEditor(grid) {
        var page = document.getElementById("dash-page");
        var url = page && page.getAttribute("data-editor-url");
        if (!url || !grid) return;
        var started = null;
        function start() {
            if (started) return started;
            var data = fetch(url, { credentials: "same-origin", headers: { "Accept": "application/json" } })
                .then(function (resp) {
                    if (!resp.ok) throw new Error("editor");
                    return resp.json();
                });
            started = Promise.all([data, loadCardMedia()]).then(function (got) {
                return startEditor(grid, page, got[0]);
            }, function (err) {
                started = null;
                throw err;
            });
            return started;
        }
        function arrange() {
            showErrors([]);
            return start().then(function (editor) { editor.arrange(); }, function (err) {
                showErrors([err && err.message === "media" ? MEDIA_FAILED
                    : "The dashboard's layout couldn't load. Check your connection and try again."], false, "Edit layout didn't open:");
            });
        }

        editorApi = {
            arrange: arrange,
            // Straight from the menu: take away this one card on the server and
            // leave the rest as stored now, not as this page loaded them (V3-1).
            removeNow: function (id) {
                showErrors([]);
                var removeUrl = page.dataset.removeUrl.replace("CELL", encodeURIComponent(id));
                return fetch(removeUrl, {
                    method: "POST",
                    headers: { "X-CSRFToken": csrf(), "X-Requested-With": "XMLHttpRequest" },
                    credentials: "same-origin",
                }).then(function (resp) {
                    return resp.json().then(function (data) { return { ok: resp.ok, data: data }; });
                }).then(function (r) {
                    if (r.ok) { window.location.reload(); return true; }
                    showErrors(r.data.errors || ["Unknown error"], false, "The card wasn't removed:");
                    return false;
                }).catch(function () { showErrors(["Network error — try again."], false, "The card wasn't removed:"); return false; });
            },
        };
        if (window.SmallStackDashboards) window.SmallStackDashboards.wireSender = wireSender;

        var editBtn = document.getElementById("dash-edit");
        if (editBtn) editBtn.addEventListener("click", arrange);
        // Back from adding a card (?arrange=<id>): arranging again, at the new card.
        if (new URL(window.location.href).searchParams.has("arrange")) arrange();
    }

    function startEditor(grid, page, editor) {
        var layout = JSON.parse(JSON.stringify(editor.layout || []));
        var removed = {};

        // A phone: below the breakpoint (columnOpts, on the grid's own width: so a
        // tablet with the sidebar open too) the grid is one column, a list. Its
        // nodes' places are the list's (x 0, w 1), and saving them stored
        // every card 1/12 wide on a desktop (G4-9). So there, arranging is adding
        // and removing only: the cards don't move or resize, a note says so, and a
        // save sends each card's place from the 12-column grid, as stored or as last
        // moved there (wide, kept on each change while the grid has 12 columns).
        var WIDE = 12;
        function narrow() { return grid.getColumn() !== WIDE; }
        // Each card's place from its own node, not grid.save(): that strips a
        // width or height of 1 as "the default", and the server then fills in
        // the design's default size, so a note squeezed to one row posted as
        // two and "overlapped" the card below it.
        function readNodes() {
            var pos = {};
            grid.engine.nodes.forEach(function (n) {
                if (n.id) pos[n.id] = { x: n.x || 0, y: n.y || 0, w: n.w || 1, h: n.h || 1 };
            });
            return pos;
        }
        var wide = {};
        layout.forEach(function (cell) {
            wide[cell.id] = { x: cell.x || 0, y: cell.y || 0, w: cell.w || 1, h: cell.h || 1 };
        });
        // Back to 12 columns (a window widened, a tablet rotated), gridstack lays
        // the cards out from its own memory of the wide grid; after a removal in
        // one column that is the list's order, and a save stored it (G5-2). So the
        // cards go back to their 12-column places, and that re-layout isn't a move.
        var cols = grid.getColumn();
        function widened() {
            if (narrow()) { cols = grid.getColumn(); return false; }
            if (cols === WIDE) return false;
            cols = WIDE;
            return true;
        }
        function restoreWide() {
            grid.load(grid.engine.nodes.filter(function (n) { return wide[n.id]; }).map(function (n) {
                return Object.assign({ id: n.id }, wide[n.id]);
            }), false);
        }
        grid.on("change", function () {
            if (widened()) { setTimeout(restoreWide, 0); return; }
            if (!narrow()) wide = readNodes();
        });
        var narrowNote = document.getElementById("dash-edit-narrow");
        var dragHint = document.getElementById("dash-edit-drag");   // only the text that applies (G5-3)
        var editing = false;
        function fitEditing() {
            if (widened()) restoreWide();
            grid.setStatic(!editing || narrow());
            if (narrowNote) narrowNote.hidden = !(editing && narrow());
            if (dragHint) dragHint.hidden = editing && narrow();
        }
        window.addEventListener("resize", function () {
            // After gridstack has changed its columns for the new width.
            if (editing) setTimeout(fitEditing, 200);
        });

        function setEditing(on) {
            editing = on;
            fitEditing();
            page.classList.toggle("dash-editing", on);
            document.body.classList.toggle("dash-editing-page", on);
        }

        // Linked cards while arranging: a card's badge (← listens, sends →) or a
        // Links panel chip, hovered or focused, outlines every card on its channel.
        function lightLinks(channel) {
            page.querySelectorAll(".is-link-lit").forEach(function (n) { n.classList.remove("is-link-lit"); });
            if (!channel) return;
            page.querySelectorAll(".dash-cell, [data-link-channel]").forEach(function (n) {
                if (n.getAttribute("data-publish") === channel || n.getAttribute("data-listen") === channel
                    || n.getAttribute("data-link-channel") === channel) n.classList.add("is-link-lit");
            });
        }
        ["mouseover", "focusin"].forEach(function (name) {
            page.addEventListener(name, function (ev) {
                var on = ev.target.closest && ev.target.closest("[data-link-channel]");
                lightLinks(on ? on.getAttribute("data-link-channel") : null);
            });
        });

        // One column (a phone): the 12-column places, never the list's (G4-9).
        function positions() {
            return narrow() ? Object.assign({}, wide) : readNodes();
        }

        function collect(extra) {
            var pos = positions();
            var out = [];
            layout.forEach(function (cell) {
                if (removed[cell.id]) return;
                var p = pos[cell.id];
                var c = Object.assign({}, cell);
                if (p) { c.x = p.x; c.y = p.y; c.w = p.w; c.h = p.h; }
                out.push(c);
            });
            if (extra) out.push(extra);
            return out;
        }

        // Has the person moved or resized anything since the page loaded?
        function arranged() {
            var pos = positions();
            return layout.some(function (cell) {
                var p = pos[cell.id];
                return removed[cell.id] || (p && (p.x !== cell.x || p.y !== cell.y || p.w !== cell.w || p.h !== cell.h));
            });
        }

        // One new card, on its own (POST .../cells/): it lands after the cards as
        // they are now, whatever changed since the page loaded (W3-9).
        function addOne(cell) {
            var body = Object.assign({}, cell);
            delete body.x; delete body.y;
            return fetch(page.dataset.addUrl, {
                method: "POST",
                headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
                body: JSON.stringify(body),
                credentials: "same-origin",
            }).then(function (resp) {
                return resp.json().then(function (data) { return { ok: resp.ok, data: data }; });
            });
        }

        // After adding a card the page reloads back in edit mode at it
        // (?arrange=<id>; resumeArranging), so arranging goes on until Save layout.
        function markArrange(cellId) {
            var url = new URL(window.location.href);
            url.searchParams.set("arrange", cellId || "1");
            history.replaceState(history.state, "", url.pathname + url.search + url.hash);
        }

        function save(extra) {
            showErrors([]);
            return fetch(page.dataset.layoutUrl, {
                method: "POST",
                headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
                // The layout's version when the page loaded: a 409 if it changed since (V3-1).
                body: JSON.stringify({ layout: collect(extra), version: page.dataset.layoutVersion || "" }),
                credentials: "same-origin",
            }).then(function (resp) {
                return resp.json().then(function (data) { return { ok: resp.ok, data: data }; });
            }).then(function (r) {
                if (r.ok) { window.location.reload(); return true; }
                showErrors(r.data.errors || ["Unknown error"], !!r.data.conflict);
                return false;
            }).catch(function () { showErrors(["Network error — try again."]); return false; });
        }

        // Back from adding a card: edit mode on, the new card in view. The
        // marker leaves the address at once, so Cancel or a refresh shows the
        // dashboard as saved.
        function resumeArranging() {
            var url = new URL(window.location.href);
            var added = url.searchParams.get("arrange");
            if (added === null) return;
            url.searchParams.delete("arrange");
            history.replaceState(history.state, "", url.pathname + url.search + url.hash);
            setEditing(true);
            var item = added && added !== "1" && gridEl().querySelector('.grid-stack-item[gs-id="' + CSS.escape(added) + '"]');
            if (!item) return;
            item.classList.add("dash-just-added");
            item.scrollIntoView({ block: "center", behavior: "smooth" });
            setTimeout(function () { item.classList.remove("dash-just-added"); }, 2400);
        }

        var api = { arrange: function () { setEditing(true); } };

        var cancelBtn = document.getElementById("dash-cancel");
        if (cancelBtn) cancelBtn.addEventListener("click", function () { window.location.reload(); });
        var saveBtn = document.getElementById("dash-save");
        if (saveBtn) saveBtn.addEventListener("click", function () { save(null); });

        page.addEventListener("click", function (ev) {
            var btn = ev.target.closest("[data-remove]");
            if (!btn) return;
            var id = btn.getAttribute("data-remove");
            var item = gridEl().querySelector('.grid-stack-item[gs-id="' + CSS.escape(id) + '"]');
            removed[id] = true;
            if (item) grid.removeWidget(item);
        });

        function gridEl() { return document.getElementById("dash-grid"); }

        resumeArranging();

        // -- Add card dialog -------------------------------------------------
        var dialog = document.getElementById("dash-add-dialog");
        var form = document.getElementById("dash-add-form");
        if (!dialog || !form) return api;
        var typeSel = document.getElementById("dash-add-type");
        var metricSel = document.getElementById("dash-add-metric");
        var widgetSel = document.getElementById("dash-add-widget");
        var typeHelp = document.getElementById("dash-add-type-help");
        var types = {};

        function option(sel, value, label) {
            var o = document.createElement("option");
            o.value = value;
            o.textContent = label;
            sel.appendChild(o);
        }

        // "Saved card" places a component from the builder by key; the server
        // copies its design in (normalize_layout) and keeps it in step.
        var compSel = document.getElementById("dash-add-component");
        var savedCards = editor.components || [];
        var typeSizes = {};
        (editor.types || []).forEach(function (t) { typeSizes[t.type] = t.default_size; });
        if (savedCards.length) {
            types.__component = { type: "__component", label: "Saved card", description: "A card from the component builder.", default_size: { w: 3, h: 2 }, options: [] };
            option(typeSel, "__component", "Saved card");
            savedCards.forEach(function (c) { if (compSel) option(compSel, c.key, c.name); });
        }
        // A split or a chart filters a dataset of its own, which takes the
        // builder: those designs are placed as saved cards (or any card here,
        // then Edit card). The quick picks are a metric's number and the
        // designs that draw no data.
        var builderOnly = [];
        (editor.types || []).forEach(function (t) {
            if (t.type === "widget" && !(editor.widgets || []).length) return;
            if (t.needs_metric && !t.single_value) { builderOnly.push(t.label.toLowerCase()); return; }
            types[t.type] = t;
            option(typeSel, t.type, t.label);
        });
        var builderNote = document.getElementById("dash-add-builder");
        if (builderNote) {
            builderNote.hidden = !builderOnly.length;
            builderNote.querySelector("[data-designs]").textContent = builderOnly.join(", ");
        }
        (editor.metrics || []).forEach(function (m) { option(metricSel, m.key, m.name + "  (" + m.key + ")"); });
        // Widgets under their headings (this app's, then SmallStack's) when
        // the list holds both kinds; each brings the size a new card takes.
        var widgetGroups = {}, widgetSizes = {};
        (editor.widgets || []).forEach(function (w) {
            widgetSizes[w.key] = w.size;
            if (!w.group) { option(widgetSel, w.key, w.title); return; }
            if (!widgetGroups[w.group]) {
                widgetGroups[w.group] = document.createElement("optgroup");
                widgetGroups[w.group].label = w.group;
                widgetSel.appendChild(widgetGroups[w.group]);
            }
            option(widgetGroups[w.group], w.key, w.title);
        });

        function field(name) { return form.querySelectorAll('[data-for="' + name + '"]'); }
        function toggle(name, on) { field(name).forEach(function (el) { el.hidden = !on; }); }

        // The built-in types have hand-built fields above; any other type (one an
        // app registered) gets its fields from its options_schema:
        // [{name, label, type: choice|multichoice|integer|number|text|boolean, choices?, default?, min?, max?, help?}].
        // The dialog's own fields for the framework types' first options (the
        // metric, the widget, the note's markdown); any other option a type has
        // is drawn from its schema like an app type's. A split by a column
        // (metric_group) filters a dataset of its own, so it isn't offered here:
        // the builder makes one (REF25: its group-by fields here were dead).
        var BUILTIN = { metric: 1, widget: 1, text: 1, __component: 1 };
        var OWN_FIELDS = { metric: 1, widget: 1, markdown: 1 };
        var optionsBox = document.getElementById("dash-add-options");
        var customValues = {};   // what a project's own option editors set (readOptions adds them)
        function renderOptions(t) {
            optionsBox.textContent = "";
            customValues = {};
            if (t.type === "__component") return;
            (t.options || []).forEach(function (spec) {
                if (BUILTIN[t.type] && OWN_FIELDS[spec.name]) return;
                var custom = (window.SmallStackDashboards && window.SmallStackDashboards.optionEditors || {})[spec.type];
                if (custom) {
                    var node = custom({
                        spec: spec,
                        value: spec.default,
                        set: function (v) { if (v == null || v === "") delete customValues[spec.name]; else customValues[spec.name] = v; },
                    });
                    if (node) optionsBox.appendChild(node);
                    return;
                }
                if (spec.type === "multichoice") {
                    // A tick-list; readOptions joins the ticked values with commas.
                    var group = document.createElement("fieldset");
                    group.className = "dash-multi";
                    var legend = document.createElement("legend");
                    legend.textContent = spec.label;
                    group.appendChild(legend);
                    var list = document.createElement("div");
                    list.className = "dash-multi-list";
                    group.appendChild(list);
                    (spec.choices || []).forEach(function (c) {
                        var pair = Array.isArray(c) ? c : [c, c];
                        var item = document.createElement("label");
                        item.className = "dash-multi-item";
                        var box = document.createElement("input");
                        box.type = "checkbox";
                        box.value = pair[0];
                        box.dataset.multi = spec.name;
                        item.appendChild(box);
                        item.appendChild(document.createTextNode(" " + pair[1]));
                        list.appendChild(item);
                    });
                    if (spec.help) {
                        var note = document.createElement("p");
                        note.className = "dash-hint";
                        note.textContent = spec.help;
                        group.appendChild(note);
                    }
                    optionsBox.appendChild(group);
                    return;
                }
                var picker = spec.type === "choice" && window.SmallStackDashboards && window.SmallStackDashboards.choiceWidget
                    ? window.SmallStackDashboards.choiceWidget(spec, spec.default, function () {}, "dash-opt-" + spec.name)
                    : null;
                if (picker) {   // pills or swatches: radios named opt:<name>, read like any input
                    picker.querySelectorAll("input").forEach(function (r) { r.name = "opt:" + spec.name; r.dataset.optType = "choice"; });
                    var field = document.createElement("div");
                    field.className = "dash-opt-field";
                    var caption = document.createElement("span");
                    caption.className = "dash-opt-label";
                    caption.textContent = spec.label;
                    field.appendChild(caption);
                    field.appendChild(picker);
                    if (spec.help) {
                        var hint = document.createElement("p");
                        hint.className = "dash-hint";
                        hint.textContent = spec.help;
                        field.appendChild(hint);
                    }
                    optionsBox.appendChild(field);
                    return;
                }
                var label = document.createElement("label");
                var input;
                if (spec.type === "choice") {
                    input = document.createElement("select");
                    (spec.choices || []).forEach(function (c) {
                        var pair = Array.isArray(c) ? c : [c, c];
                        option(input, pair[0], pair[1]);
                    });
                } else if (spec.type === "boolean") {
                    input = document.createElement("input");
                    input.type = "checkbox";
                    input.checked = !!spec.default;
                } else if (spec.type === "links") {
                    // One link a line: "Words | /where | new" (the builder has the row editor).
                    input = document.createElement("textarea");
                    input.rows = 4;
                    input.placeholder = "Runbook | /smallstack/runbook/\nStatus | https://status.example.com | new";
                } else {
                    input = document.createElement("input");
                    input.type = (spec.type === "number" || spec.type === "integer") ? "number" : "text";
                    if (spec.min != null) input.min = spec.min;
                    if (spec.max != null) input.max = spec.max;
                }
                if (spec.type !== "boolean" && spec.default != null) input.value = spec.default;
                input.name = "opt:" + spec.name;
                input.className = spec.type === "boolean" ? "" : "vTextField";
                input.dataset.optType = spec.type || "text";
                if (spec.type === "boolean") { label.appendChild(input); label.appendChild(document.createTextNode(" " + spec.label)); }
                else { label.appendChild(document.createTextNode(spec.label)); label.appendChild(input); }
                // The hint sits inside the field, so a small field keeps its hint beside it in the flow.
                var field2 = document.createElement("div");
                field2.className = "dash-opt-field" + ((spec.type === "markdown" || spec.type === "links" || spec.type === "text") ? " dash-opt-field--wide" : "");
                field2.appendChild(label);
                if (spec.help || spec.type === "links") {
                    var help = document.createElement("p");
                    help.className = "dash-hint";
                    help.textContent = (spec.help || "") + (spec.type === "links" ? " One a line: words | address | new (for a new window)." : "");
                    field2.appendChild(help);
                }
                optionsBox.appendChild(field2);
            });
            renderLinkFields(t);
        }

        // Linked cards (the builder's block, in short). "Listen to" picks a card
        // on this dashboard, not a name: one that sends already (its channel),
        // or one that could (editor.idle_senders: picking it switches its
        // sending on, under the name it would take, once this card is added).
        // "Other channel name…" types one. A calendar's "Send clicks" starts
        // from the column it sends (date). The server checks both on save
        // (components.link_problems); a column match is the builder's job.
        function listenPicker(id) {
            var sel = document.createElement("select");
            sel.id = id;
            sel.className = "vTextField";
            sel.appendChild(new Option("Nothing: show everything", ""));
            var sending = document.createElement("optgroup");
            sending.label = "Cards that send clicks";
            (editor.channels || []).forEach(function (c) {
                if (!(c.senders || []).length) return;
                var names = c.senders.map(function (x) { return x.name; }).join(", ");
                var cols = c.senders.map(function (x) { return x.column; }).filter(Boolean);
                sending.appendChild(new Option(names + (cols.length ? " — a " + cols[0] : "") + " (“" + c.channel + "”)", "ch:" + c.channel));
            });
            if (sending.children.length) sel.appendChild(sending);
            var idle = document.createElement("optgroup");
            idle.label = "Cards that could send (this turns it on)";
            (editor.idle_senders || []).forEach(function (c) {
                idle.appendChild(new Option(c.name + (c.column ? " — a " + c.column : "") + " (“" + c.channel + "”)", "wire:" + c.id));
            });
            if (idle.children.length) sel.appendChild(idle);
            sel.appendChild(new Option("Other channel name…", "other"));
            return sel;
        }
        function cleanChannel(v) {
            return v.trim().toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[-_]+|[-_]+$/g, "").slice(0, 40);
        }
        function nameInput(id, placeholder) {
            var input = document.createElement("input");
            input.type = "text";
            input.id = id;
            input.className = "vTextField";
            input.maxLength = 40;
            input.placeholder = placeholder;
            input.autocomplete = "off";
            input.addEventListener("change", function () { input.value = cleanChannel(input.value); });
            return input;
        }
        function hintLine(text) {
            var p = document.createElement("p");
            p.className = "dash-hint";
            p.textContent = text;
            return p;
        }
        // A name no card on this dashboard uses yet, from *base*.
        function freshChannel(base) {
            var used = {};
            (editor.channels || []).forEach(function (c) { used[c.channel] = true; });
            (editor.idle_senders || []).forEach(function (c) { used[c.channel] = true; });
            var name = base, n = 2;
            while (used[name]) { name = base.slice(0, 37) + "-" + n; n += 1; }
            return name;
        }
        function renderLinkFields(t) {
            if (!t || t.type === "__component" || !(t.publishes || t.needs_metric)) return;
            // Folded, as in the builder: a new card has no link yet, and most never do.
            var group = document.createElement("details");
            group.className = "dash-multi dash-link-fields";
            var legend = document.createElement("summary");
            legend.textContent = "Linked cards (optional)";
            group.appendChild(legend);
            var row = document.createElement("div");
            row.className = "dash-link-row";
            if (t.publishes && !t.needs_metric) {   // the calendar; charts link in the builder
                var field = document.createElement("div");
                field.className = "dash-opt-field";
                var on = document.createElement("label");
                on.className = "dash-check";
                var box = document.createElement("input");
                box.type = "checkbox";
                box.id = "dash-add-publish-on";
                on.appendChild(box);
                on.appendChild(document.createTextNode(" Send clicks on a day to other cards"));
                field.appendChild(on);
                var pub = nameInput("dash-add-publish", "date");
                pub.setAttribute("aria-label", "Channel name");
                pub.hidden = true;
                field.appendChild(pub);
                field.appendChild(hintLine("A click on a day narrows the cards listening to it, on their own date column."));
                box.addEventListener("change", function () {
                    pub.hidden = !box.checked;
                    if (box.checked && !pub.value) pub.value = freshChannel("date");
                    if (!box.checked) pub.value = "";
                });
                row.appendChild(field);
            }
            if (t.needs_metric) {
                var lf = document.createElement("div");
                lf.className = "dash-opt-field";
                var label = document.createElement("label");
                label.setAttribute("for", "dash-add-listen-pick");
                label.textContent = "Narrowed by clicks on";
                lf.appendChild(label);
                var pick = listenPicker("dash-add-listen-pick");
                lf.appendChild(pick);
                var other = nameInput("dash-add-listen", "channel name");
                other.setAttribute("aria-label", "Channel name");
                other.hidden = true;
                lf.appendChild(other);
                var said = hintLine("This card shows only what's clicked there. To match a different column, use Edit card.");
                lf.appendChild(said);
                pick.addEventListener("change", function () {
                    other.hidden = pick.value !== "other";
                    if (pick.value !== "other") other.value = "";
                    var wire = pick.value.indexOf("wire:") === 0;
                    said.textContent = wire
                        ? "Adding this card also switches on sending clicks from that card."
                        : "This card shows only what's clicked there. To match a different column, use Edit card.";
                });
                row.appendChild(lf);
            }
            group.appendChild(row);
            optionsBox.appendChild(group);
        }
        // What "Listen to" picked: {channel, wire?: {id, channel}} or null.
        function pickedListen() {
            var pick = document.getElementById("dash-add-listen-pick");
            if (!pick || !pick.value) return null;
            if (pick.value === "other") {
                var typed = cleanChannel(document.getElementById("dash-add-listen").value || "");
                return typed ? { channel: typed } : null;
            }
            if (pick.value.indexOf("ch:") === 0) return { channel: pick.value.slice(3) };
            var id = pick.value.slice(5);
            var idle = (editor.idle_senders || []).filter(function (c) { return c.id === id; })[0];
            return idle ? { channel: idle.channel, wire: { id: idle.id, channel: idle.channel } } : null;
        }
        function readOptions(cell) {
            optionsBox.querySelectorAll("[name^='opt:']").forEach(function (input) {
                var name = input.name.slice(4), kind = input.dataset.optType;
                if (input.type === "radio") { if (input.checked && input.value !== "") cell.options[name] = input.value; return; }
                if (kind === "boolean") cell.options[name] = input.checked;
                else if (kind === "links") {
                    cell.options[name] = input.value.split("\n").map(function (line) {
                        var parts = line.split("|").map(function (p) { return p.trim(); });
                        if (!parts[0] && !parts[1]) return null;
                        var item = { label: parts[0] || parts[1] || "", url: parts[1] || "" };
                        if (/^new/i.test(parts[2] || "")) item.new_window = true;
                        return item;
                    }).filter(Boolean);
                }
                else if (kind === "number" || kind === "integer") { if (input.value !== "") cell.options[name] = Number(input.value); }
                else if (input.value !== "") cell.options[name] = input.value;
            });
            var ticked = {};
            optionsBox.querySelectorAll("[data-multi]:checked").forEach(function (box) {
                (ticked[box.dataset.multi] = ticked[box.dataset.multi] || []).push(box.value);
            });
            Object.keys(ticked).forEach(function (name) { cell.options[name] = ticked[name].join(","); });
            var pub = document.getElementById("dash-add-publish"), heard = pickedListen();
            if (pub && pub.value.trim()) cell.options.publish = cleanChannel(pub.value);
            if (heard) {
                cell.options.listen = { channel: heard.channel };
                if (heard.wire) Object.defineProperty(cell, "wire", { value: heard.wire, enumerable: false });
            }
            Object.keys(customValues).forEach(function (name) { cell.options[name] = customValues[name]; });
        }

        function syncType() {
            var t = types[typeSel.value] || {};
            renderOptions(t);
            typeHelp.textContent = t.description || "";
            toggle("component", t.type === "__component");
            toggle("metric", !!t.needs_metric);
            toggle("widget", t.type === "widget");
            toggle("markdown", t.type === "text");
        }

        typeSel.addEventListener("change", syncType);

        document.getElementById("dash-add").addEventListener("click", function () {
            loadCardMedia().then(function () {
                syncType();
                dialog.showModal();
            }, function () { showErrors([MEDIA_FAILED], false, "Add card didn't open:"); });
        });
        document.getElementById("dash-add-cancel").addEventListener("click", function () { dialog.close(); });

        form.addEventListener("submit", function (ev) {
            ev.preventDefault();
            var t = types[typeSel.value];
            if (!t) return;
            var data = new FormData(form);
            var bottom = 0;
            collect(null).forEach(function (c) { bottom = Math.max(bottom, (c.y || 0) + (c.h || 1)); });
            if (t.type === "__component") {
                var saved = savedCards.find(function (c) { return c.key === data.get("component"); });
                if (!saved) return;
                var size = typeSizes[saved.type] || { w: 3, h: 2 };
                var placed = { component: saved.key, x: 0, y: bottom, w: size.w, h: size.h };
                if (data.get("title")) placed.title = data.get("title");
                dialog.close();
                place(placed);
                return;
            }
            var cell = { type: t.type, x: 0, y: bottom, w: t.default_size.w, h: t.default_size.h, options: {} };
            if (data.get("title")) cell.title = data.get("title");
            if (t.needs_metric) cell.metric = data.get("metric");
            if (t.type === "widget") {
                cell.options.widget = data.get("widget");
                var wsize = widgetSizes[cell.options.widget];
                if (wsize) { cell.w = wsize.w; cell.h = wsize.h; }
            }
            if (t.type === "text") cell.options.markdown = data.get("markdown") || "";
            readOptions(cell);
            dialog.close();
            place(cell);
        });

        // Nothing rearranged: add just the card. Rearranged too: save the layout
        // with it (a stale layout still keeps the card: see save).
        // Adding a card: any unsaved moves are saved first, with the layout's
        // version (a stale one is a 409 and the reload message), then the card is
        // added on its own (POST .../cells/), so it never undoes someone else's
        // change and is never lost to a 409. The page reloads back in edit mode,
        // at the new card (resumeArranging).
        function place(cell) {
            showErrors([]);
            var first = arranged() ? saveArrangement() : Promise.resolve({ ok: true });
            return first.then(function (moved) {
                if (!moved.ok && !moved.conflict) {
                    showErrors(moved.errors || ["Unknown error"]);
                    return false;
                }
                return addOne(cell).then(function (r) {
                    // Listening to a card that didn't send yet: switch its sending on too.
                    if (!r.ok || !cell.wire) return r;
                    return wireSender(cell.wire).then(function (w) {
                        if (!w.ok) r.wireErrors = w.data.problems || [(w.data.error && w.data.error.message) || w.data.error || "That card's sending wasn't switched on."];
                        return r;
                    });
                }).then(function (r) {
                    if (r.ok) markArrange(r.data.cell && r.data.cell.id);
                    if (r.wireErrors) { showErrors(r.wireErrors, false, "The card was added, but:"); return false; }
                    if (moved.conflict) {
                        // The moves were stale; the card isn't lost, and the reload
                        // still lands at it in edit mode.
                        var note = r.ok
                            ? "Your new card was added; your other changes to the layout weren't saved."
                            : "Your new card wasn't added either: " + (r.data.problems || [(r.data.error && r.data.error.message) || r.data.error]).join(" ");
                        showErrors([].concat(moved.errors || [], [note]), true);
                        return false;
                    }
                    if (r.ok) { window.location.reload(); return true; }
                    showErrors(r.data.problems || [(r.data.error && r.data.error.message) || r.data.error || "Unknown error"], false, "The card wasn't added:");
                    return false;
                });
            }).catch(function () {
                // Lost on the way, the moves' save or the add: either way, no card (G6-2).
                showErrors(["Network error — try again."], false, "The card wasn't added:");
                return false;
            });
        }

        // The moves made so far, saved as the layout with its version: {ok} or
        // {ok: false, conflict, errors}. No reload: the add comes next.
        function saveArrangement() {
            return fetch(page.dataset.layoutUrl, {
                method: "POST",
                headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
                body: JSON.stringify({ layout: collect(null), version: page.dataset.layoutVersion || "" }),
                credentials: "same-origin",
            }).then(function (resp) {
                return resp.json().then(function (data) {
                    return { ok: resp.ok, conflict: !!data.conflict, errors: data.errors };
                });
            });
        }
        return api;
    }

    // -- Edit card: the component builder, for one card, in a dialog ---------
    // The fragment is the builder's own form (includes/component_builder.html);
    // component-builder.js starts on it as it does on its page. A save answers
    // JSON and the page reloads; a refusal answers the form again (422).
    function cardEditor() {
        var dialog = document.getElementById("dash-card-dialog");
        var body = document.getElementById("dash-card-dialog-body");
        if (!dialog || !body) return null;

        function note(text, alert) {
            var p = document.createElement("p");
            p.className = "dash-card-dialog-note";
            if (alert) p.setAttribute("role", "alert");
            p.textContent = text;
            body.replaceChildren(p);
        }
        function mount(html, refused) {
            body.innerHTML = html;  // our own template, from our own server
            body.scrollTop = 0;
            var start = window.SmallStackDashboards && window.SmallStackDashboards.startComponentBuilder;
            if (start) start();
            var form = body.querySelector("#cb-form");
            if (!form) return;
            if (refused) {
                // Back with why it wasn't saved: keyboard focus goes to the reason, not
                // to the page behind the dialog (X2-4).
                var reason = form.querySelector(".crud-form-errors") || form.querySelector("input, select, textarea");
                if (reason) {
                    if (!reason.matches("input, select, textarea")) reason.setAttribute("tabindex", "-1");
                    reason.focus();
                }
            }
            body.querySelectorAll("[data-card-cancel]").forEach(function (b) {
                b.addEventListener("click", function () { dialog.close(); });
            });
            form.addEventListener("submit", function (ev) {
                ev.preventDefault();
                var saveBtn = form.querySelector('[type="submit"]');
                if (saveBtn) saveBtn.disabled = true;
                fetch(form.action, {
                    method: "POST",
                    body: new FormData(form),
                    credentials: "same-origin",
                    headers: { "X-Requested-With": "XMLHttpRequest" },
                }).then(function (resp) {
                    var json = (resp.headers.get("Content-Type") || "").indexOf("json") >= 0;
                    if (resp.ok && json) {
                        // Listen to a card that didn't send yet (the builder's pick, form.dataset.wire):
                        // its sending goes on now this card is saved; a refusal shows after the reload.
                        var wire = form.dataset.wire ? JSON.parse(form.dataset.wire) : null;
                        var api = window.SmallStackDashboards || {};
                        var wired = wire && api.wireSender ? api.wireSender(wire) : Promise.resolve({ ok: true });
                        return wired.catch(function () { return { ok: false }; }).then(function (w) {
                            if (!w.ok) {   // back in arranging, where the one-ended channel is listed
                                var back = new URL(window.location.href);
                                back.searchParams.set("arrange", "1");
                                history.replaceState(history.state, "", back.pathname + back.search + back.hash);
                            }
                            window.location.reload();
                            return null;
                        });
                    }
                    // 422: what was wrong; 409: the card changed meanwhile (W3-3). Either way the
                    // dialog comes back with what was typed and the reason.
                    if (resp.status === 422 || resp.status === 409) {
                        return resp.text().then(function (html) { mount(html, true); });
                    }
                    // 404: the card itself went away while the dialog was open (X2-3).
                    throw new Error(resp.status === 404 ? "removed" : "not saved");
                }).catch(function (err) {
                    if (saveBtn) saveBtn.disabled = false;
                    var line = form.querySelector(".cb-dialog-failed") || document.createElement("p");
                    line.className = "crud-error cb-dialog-failed";
                    line.setAttribute("role", "alert");
                    line.textContent = err && err.message === "removed"
                        ? "This card was removed from the dashboard while you edited it, so there is nothing to save it to. Close this and reload the dashboard."
                        : "The card wasn't saved. Check your connection and try again.";
                    var actions = form.querySelector(".cb-dialog-actions");
                    if (actions) actions.appendChild(line);
                });
            });
        }

        document.getElementById("dash-card-dialog-x").addEventListener("click", function () { dialog.close(); });
        // Closed: the builder goes, so its ids are free for the next card.
        dialog.addEventListener("close", function () { body.replaceChildren(); });

        return function open(url) {
            note("Loading the card…");
            dialog.showModal();
            var html = fetch(url, { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" } })
                .then(function (resp) {
                    if (!resp.ok) throw new Error("not found");
                    return resp.text();
                });
            Promise.all([html, loadCardMedia()])
                .then(function (got) { mount(got[0]); })
                .catch(function (err) {
                    note(err && err.message === "media" ? MEDIA_FAILED : "This card couldn't be opened for editing.", true);
                });
        };
    }

    // -- a card's menu (the ⋯ at its corner) --------------------------------
    // One menu for the page, moved to the card that opened it: a card clips
    // what's drawn inside it, and a menu is often taller than a card. Entries
    // are shown by what the opening button carries (data-edit-url,
    // data-metric-url, data-copy-url…); the rest by who's looking (the template
    // leaves out what a viewer can't do). An action that changes the dashboard
    // asks first, in the menu itself.
    function cardMenu(openEditor) {
        var page = document.getElementById("dash-page");
        var menu = document.getElementById("dash-card-menu");
        if (!page || !menu) return;
        var opener = null;
        var pending = null;   // what the question on screen does when answered yes
        var confirm = menu.querySelector("[data-card-confirm]");
        var note = menu.querySelector("[data-card-note]");

        function entry(name) { return menu.querySelector('[data-card-action="' + name + '"]'); }
        function show(name, on) { var n = entry(name); if (n) n.hidden = !on; }
        function attr(name) { return opener.getAttribute(name) || ""; }
        function link(name, url) {
            var a = entry(name);
            if (!a) return;
            a.hidden = !url;
            a.setAttribute("href", url || "#");
        }
        function entries() {
            return Array.prototype.filter.call(menu.querySelectorAll('[role="menuitem"]'), function (n) {
                return n.offsetParent !== null;
            });
        }
        function place() {
            var r = opener.getBoundingClientRect();
            var w = menu.offsetWidth, h = menu.offsetHeight;
            var left = Math.min(Math.max(8, r.right - w), window.innerWidth - w - 8);
            var top = r.bottom + 4;
            if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 4);
            menu.style.left = left + "px";
            menu.style.top = top + "px";
        }
        function settle() {
            pending = null;
            menu.classList.remove("is-asking");
            if (confirm) confirm.hidden = true;
        }
        function close(refocus) {
            if (menu.hidden) return;
            menu.hidden = true;
            settle();
            var was = opener;
            opener = null;
            if (was) {
                was.setAttribute("aria-expanded", "false");
                if (refocus) was.focus();
            }
        }
        function open(btn) {
            close(false);
            opener = btn;
            var linked = !!attr("data-saved-name"), copy = !!attr("data-copy-url");
            show("edit", !!attr("data-edit-url"));
            link("metric", attr("data-metric-url"));
            link("metric-edit", attr("data-metric-edit-url"));
            link("export", attr("data-export-url"));
            link("export-rows", attr("data-rows-export-url"));
            // A saved card other dashboards show can be made this one's own; a card
            // that is already this dashboard's can be given a metric of its own.
            show("unique", copy && linked);
            show("own-metric", copy && !linked);
            if (note) {
                note.hidden = !linked;
                note.textContent = linked ? "A saved card, on " + attr("data-saved-count") + " dashboards" : "";
            }
            menu.hidden = false;
            btn.setAttribute("aria-expanded", "true");
            place();
            var first = entries()[0];
            if (first) first.focus();
        }
        // Ask before changing the dashboard: {text, option?, yes, run(optionTicked)}.
        function ask(question, back) {
            pending = { run: question.run, back: back };
            menu.querySelector("[data-card-confirm-text]").textContent = question.text;
            var option = menu.querySelector("[data-card-confirm-option]");
            option.hidden = !question.option;
            option.querySelector("span").textContent = question.option || "";
            option.querySelector("input").checked = true;
            entry("yes").textContent = question.yes;
            menu.classList.add("is-asking");
            confirm.hidden = false;
            place();
            entry("keep").focus();
        }
        function quoted(text) { return "“" + text + "”"; }
        function copyCard(url, withMetric) {
            var body = new URLSearchParams();
            if (withMetric) body.set("metric", "1");
            fetch(url, {
                method: "POST",
                body: body,
                credentials: "same-origin",
                headers: { "X-CSRFToken": csrf(), "X-Requested-With": "XMLHttpRequest" },
            }).then(function (resp) {
                return resp.json().then(function (data) { return { ok: resp.ok, data: data }; });
            }).then(function (r) {
                if (r.ok) window.location.reload();
                else showErrors(r.data.errors || ["Unknown error"], false, "The card wasn't copied:");
            }).catch(function () { showErrors(["Network error — try again."], false, "The card wasn't copied:"); });
        }

        page.addEventListener("click", function (ev) {
            var btn = ev.target.closest("[data-cell-menu]");
            if (!btn) return;
            if (opener === btn) close(true); else open(btn);
        });
        document.addEventListener("click", function (ev) {
            if (menu.hidden || menu.contains(ev.target) || ev.target.closest("[data-cell-menu]")) return;
            close(false);
        });
        window.addEventListener("resize", function () { close(false); });
        window.addEventListener("scroll", function () { close(false); }, true);

        menu.addEventListener("keydown", function (ev) {
            var list = entries(), at = list.indexOf(document.activeElement);
            if (ev.key === "Escape") { ev.preventDefault(); close(true); }
            else if (ev.key === "Tab" && !pending) close(false);  // a question keeps its checkbox reachable
            else if (ev.key === "ArrowDown") { ev.preventDefault(); list[(at + 1) % list.length].focus(); }
            else if (ev.key === "ArrowUp") { ev.preventDefault(); list[(at - 1 + list.length) % list.length].focus(); }
            else if (ev.key === "Home") { ev.preventDefault(); list[0].focus(); }
            else if (ev.key === "End") { ev.preventDefault(); list[list.length - 1].focus(); }
        });

        menu.addEventListener("click", function (ev) {
            var item = ev.target.closest("[data-card-action]");
            if (!item || !opener) return;
            var action = item.getAttribute("data-card-action");
            var id = attr("data-cell-menu");
            var copyUrl = attr("data-copy-url"), metricName = attr("data-metric-name");
            if (action === "edit") {
                var url = attr("data-edit-url");
                close(false);
                if (openEditor && url) openEditor(url);
            } else if (action === "arrange") {
                close(false);
                if (editorApi) editorApi.arrange();
            } else if (action === "refresh") {
                var body = page.querySelector('.dash-cell[data-cell-id="' + CSS.escape(id) + '"] .dash-cell-body');
                close(true);
                if (body && window.htmx) window.htmx.trigger(body, "dash-refresh");
            } else if (action === "metric" || action === "metric-edit" || action === "export" || action === "export-rows") {
                close(false);  // the link goes on: to the metric, or the download
            } else if (action === "remove") {
                ask({
                    text: "Remove this card? Its metric stays.",
                    yes: "Remove",
                    run: function () { if (editorApi) editorApi.removeNow(id); },
                }, "remove");
            } else if (action === "unique") {
                ask({
                    text: quoted(attr("data-saved-name")) + " is a saved card on " + attr("data-saved-count")
                        + " dashboards. This one becomes this dashboard's own copy. The saved card and the other dashboards don't change.",
                    option: metricName ? "Copy its metric too (" + quoted(metricName) + "), so its filter can change here alone." : "",
                    yes: "Make the copy",
                    run: function (withMetric) { copyCard(copyUrl, !!metricName && withMetric); },
                }, "unique");
            } else if (action === "own-metric") {
                ask({
                    text: "Copies " + quoted(metricName) + " for this dashboard and points this card at the copy, so its filter can change here alone. The original metric doesn't change.",
                    yes: "Copy the metric",
                    run: function () { copyCard(copyUrl, true); },
                }, "own-metric");
            } else if (action === "keep") {
                var back = pending && pending.back;
                settle();
                place();
                if (back && entry(back)) entry(back).focus();
            } else if (action === "yes") {
                var run = pending && pending.run;
                var ticked = menu.querySelector("[data-card-confirm-option] input").checked;
                close(false);
                if (run) run(ticked);
            }
        });
    }

    // A search box that hides list items whose data-filter-text doesn't match.
    // On the document, so a box swapped in by htmx (a sort, a period) still works.
    function listFilters() {
        document.addEventListener("input", function (ev) {
            var input = ev.target;
            if (!input.matches || !input.matches("[data-filter-list]")) return;
            var list = document.getElementById(input.getAttribute("data-filter-list"));
            var empty = document.getElementById(input.getAttribute("data-filter-list") + "-empty");
            if (!list) return;
            var q = input.value.trim().toLowerCase(), shown = 0;
            list.querySelectorAll("[data-filter-text]").forEach(function (li) {
                var hit = !q || li.getAttribute("data-filter-text").indexOf(q) >= 0;
                li.hidden = !hit;
                if (hit) shown += 1;
            });
            if (empty) empty.hidden = shown > 0;
        });
    }

    // The header's ⋯ menu (dashboard_controls.html): a <details>, so it opens
    // without script; here it also closes on Escape (focus back on its button),
    // on a click outside, and once an entry is chosen (a dialog may open).
    function headerMenu() {
        var menu = document.querySelector("[data-dash-more]");
        if (!menu) return;
        var toggle = menu.querySelector("summary");
        document.addEventListener("click", function (ev) {
            if (menu.open && !menu.contains(ev.target)) menu.open = false;
        });
        menu.addEventListener("keydown", function (ev) {
            if (ev.key === "Escape" && menu.open) {
                ev.preventDefault();
                menu.open = false;
                toggle.focus();
            }
        });
        menu.querySelector(".dash-header-menu").addEventListener("click", function (ev) {
            if (ev.target.closest("a, button")) menu.open = false;
        });
        // Keep the open menu on screen. CSS anchors it at one edge of ⋯, but where ⋯
        // sits depends on the row (a viewer's ends it, an editor's is followed by
        // Edit layout, a narrow screen wraps it): shift by whatever runs over.
        var panel = menu.querySelector(".dash-header-menu");
        var keepOnScreen = function () {
            panel.style.transform = "";
            var gap = 8, r = panel.getBoundingClientRect();
            var room = document.documentElement.clientWidth;
            var dx = r.right > room - gap ? room - gap - r.right : 0;
            if (r.left + dx < gap) dx = gap - r.left;
            if (dx) panel.style.transform = "translateX(" + Math.round(dx) + "px)";
        };
        // The page keeps moving after a resize (the grid relays its cards for a few
        // hundred ms, shifting the header): place the menu again on each frame the
        // ⋯ moves, until it has kept still for 10 frames (at most 2 s).
        var following = 0;
        var followLayout = function () {
            cancelAnimationFrame(following);
            var last = null, still = 0, start = performance.now();
            var step = function () {
                if (!menu.open) return;
                var x = Math.round(toggle.getBoundingClientRect().left);
                if (x === last) still += 1; else { still = 0; last = x; keepOnScreen(); }
                if (still < 10 && performance.now() - start < 2000) following = requestAnimationFrame(step);
            };
            following = requestAnimationFrame(step);
        };
        window.addEventListener("resize", function () {
            if (!menu.open) return;
            keepOnScreen();
            followLayout();
        });
        menu.addEventListener("toggle", function () {
            if (!menu.open) return;
            keepOnScreen();
            followLayout();
            var first = menu.querySelector(".dash-header-menu a, .dash-header-menu button");
            if (first) first.focus();
        });
    }

    // -- the wall screen ------------------------------------------------------
    // body.dash-wall: the dashboard without the site's menus, its grid stretched
    // to the screen's height, refreshing on its own, with a strip saying what's
    // on and the time. ?kiosk=1 opens the page so (a TV: no click needed); the
    // ⛶ beside Refresh, or F, enters it on this device in the browser's full
    // screen, and leaving full screen (Esc) leaves it. While it's on the pointer
    // hides when idle, and the screen is asked to stay awake where it can be.
    var WALL_REFRESH = 60;   // seconds, unless the dashboard refreshes on its own
    var MIN_ROW = 40;        // px: below it the screen scrolls rather than squash a card
    function wallScreen(grid) {
        var body = document.body;
        var page = document.getElementById("dash-page");
        var btn = document.getElementById("dash-wall");
        if (!page) return;
        var kiosk = body.classList.contains("dash-wall--kiosk");
        var timers = [], lock = null, idle = null;

        function fit() {
            if (!grid || !body.classList.contains("dash-wall")) return;
            var rows = 0;
            grid.engine.nodes.forEach(function (n) { rows = Math.max(rows, n.y + n.h); });
            if (!rows || grid.getColumn() === 1) { grid.cellHeight(70); return; }
            var top = page.getBoundingClientRect().top + window.scrollY;
            var room = window.innerHeight - top - 12;
            grid.cellHeight(Math.max(MIN_ROW, Math.floor(room / rows)));
        }
        function clock() {
            var t = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
            document.querySelectorAll("[data-dash-clock]").forEach(function (n) { n.textContent = t; });
        }
        function awake() {
            if (!navigator.wakeLock || lock) return;
            navigator.wakeLock.request("screen").then(function (l) {
                lock = l;
                lock.addEventListener("release", function () { lock = null; });
            }).catch(function () {});
        }
        function stir() {
            body.classList.remove("is-idle");
            clearTimeout(idle);
            idle = setTimeout(function () { body.classList.add("is-idle"); }, 3000);
        }
        function on() {
            body.classList.add("dash-wall");
            clock();
            timers.push(setInterval(clock, 15000));
            // A dashboard with its own refresh already re-fetches (hx-trigger "every Ns").
            if (!page.hasAttribute("data-refresh-seconds")) {
                timers.push(setInterval(function () {
                    document.querySelectorAll(".dash-cell-body").forEach(function (el) {
                        if (window.htmx) window.htmx.trigger(el, "dash-refresh");
                    });
                }, WALL_REFRESH * 1000));
            }
            awake();
            document.addEventListener("mousemove", stir);
            stir();
            fit();
        }
        function off() {
            if (kiosk) return;   // the page is the wall screen; its Exit link leaves
            body.classList.remove("dash-wall", "is-idle");
            timers.forEach(clearInterval);
            timers = [];
            clearTimeout(idle);
            document.removeEventListener("mousemove", stir);
            if (lock) lock.release().catch(function () {});
            if (grid) grid.cellHeight(70);
            if (btn) btn.focus();
        }
        function enter() {
            if (body.classList.contains("dash-editing-page")) return;
            on();
            var root = document.documentElement;
            if (root.requestFullscreen) root.requestFullscreen().catch(function () {});
        }
        function leave() {
            if (document.fullscreenElement) document.exitFullscreen().catch(function () {});
            else off();
        }

        if (btn) btn.addEventListener("click", enter);
        var exit = document.querySelector("[data-dash-wall-exit]");
        if (exit) exit.addEventListener("click", leave);
        document.addEventListener("fullscreenchange", function () {
            if (!document.fullscreenElement && body.classList.contains("dash-wall")) off();
            else fit();
        });
        document.addEventListener("visibilitychange", function () {
            if (document.visibilityState === "visible" && body.classList.contains("dash-wall")) awake();
        });
        window.addEventListener("resize", fit);
        document.addEventListener("keydown", function (ev) {
            if (ev.key !== "f" && ev.key !== "F") return;
            if (ev.metaKey || ev.ctrlKey || ev.altKey || ev.defaultPrevented) return;
            var t = ev.target;
            if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
            if (document.querySelector("dialog[open]")) return;
            if (body.classList.contains("dash-wall")) leave(); else enter();
        });
        if (kiosk) on();
    }

    // "Updated 10:42" follows the cells' own loads (initial, auto-refresh,
    // or the Refresh button, which re-fires every cell's hx-trigger).
    function freshness() {
        var stamp = document.getElementById("dash-updated");
        var btn = document.getElementById("dash-refresh");
        if (!stamp) return;
        var fmt = function () {
            return new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
        };
        document.body.addEventListener("htmx:afterSwap", function (ev) {
            if (ev.target.classList && ev.target.classList.contains("dash-cell-body")) {
                stamp.textContent = "Updated " + fmt();
                // The wall screen's strip says it too.
                document.querySelectorAll("[data-dash-updated]").forEach(function (n) { n.textContent = stamp.textContent; });
            }
        });
        if (btn) btn.addEventListener("click", function () {
            stamp.textContent = "Refreshing…";
            document.querySelectorAll(".dash-cell-body").forEach(function (el) {
                if (window.htmx) window.htmx.trigger(el, "dash-refresh");
            });
        });
    }

    // The metrics list's toolbar (search, filters, sort) and paginator send only
    // their own inputs over htmx; carry the chosen ?period= along so searching
    // doesn't reset it. hx-get="" (the toolbar) resolves to this page's URL,
    // which already carries it.
    document.addEventListener("htmx:configRequest", function (e) {
        var period = new URLSearchParams(window.location.search).get("period");
        var path = e.detail.path || "";
        var already = ("period" in e.detail.parameters) || /[?&]period=/.test(path) || path === "" || path === window.location.href;
        if (period && e.detail.verb === "get" && !already) e.detail.parameters.period = period;
    });

    // -- changing the period without reloading the page ----------------------
    // A dashboard's period links re-point each card at the new period and let
    // it refresh in place: the old value stays until the new one arrives, so
    // nothing collapses to "Loading…" and the grid doesn't jump. The links keep
    // a real href (and the select a Go button), so it all works without JS.
    function periodInPlace() {
        var page = document.getElementById("dash-page");
        var nav = page && page.querySelector(".dash-toolbar .md-periods");
        if (!nav) return;
        var select = document.getElementById("dash-period-select");
        var quick = {};
        nav.querySelectorAll("a.md-period").forEach(function (a) { quick[keyOf(a.href)] = a; });
        var current = nav.querySelector('a.md-period[aria-current="true"]');
        var initial = current ? keyOf(current.href) : ((select && select.value) || "all");

        function keyOf(href) { return new URL(href, location.href).searchParams.get("period") || "all"; }

        function apply(key, push) {
            page.querySelectorAll(".dash-cell-body[hx-get]").forEach(function (body) {
                var url = new URL(body.getAttribute("hx-get"), location.href);
                url.searchParams.set("period", key);
                var fresh = body.cloneNode(true);   // keeps showing the current value
                fresh.setAttribute("hx-get", url.pathname + url.search);
                body.replaceWith(fresh);
                startCell(fresh);   // fetches the new period's value (G4-1)
            });
            Object.keys(quick).forEach(function (k) {
                if (k === key) quick[k].setAttribute("aria-current", "true");
                else quick[k].removeAttribute("aria-current");
            });
            if (select) {
                select.value = quick[key] ? "" : key;
                select.classList.toggle("is-current", !quick[key]);
            }
            if (push) history.pushState({ dashPeriod: key }, "", "?period=" + encodeURIComponent(key));
        }

        nav.addEventListener("click", function (ev) {
            var a = ev.target.closest("a.md-period");
            if (!a || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.button !== 0) return;  // new-tab clicks still work
            ev.preventDefault();
            apply(keyOf(a.href), true);
        });
        if (select) {
            select.addEventListener("change", function () { if (select.value) apply(select.value, true); });
        }
        window.addEventListener("popstate", function () {
            apply(new URLSearchParams(location.search).get("period") || initial, false);
        });
    }

    // After a period swap elsewhere (index, metrics list, metric page) the
    // clicked link was replaced — put focus back on the newly current one.
    document.addEventListener("htmx:afterSettle", function (ev) {
        var elt = ev.detail && ev.detail.requestConfig && ev.detail.requestConfig.elt;
        if (!elt || !elt.matches) return;
        if (elt.matches("a.md-period")) {
            var now = document.querySelector('.md-periods a.md-period[aria-current="true"]');
            if (now) now.focus({ preventScroll: true });
        } else if (elt.matches("form.md-more")) {
            var sel = document.getElementById(elt.querySelector("select") ? elt.querySelector("select").id : "md-more-period");
            if (sel) sel.focus({ preventScroll: true });
        }
    });


    function onReady(fn) {
        // A script loaded by an htmx swap runs after DOMContentLoaded has fired.
        if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", fn);
        else fn();
    }

    // A refused correction of a hand-entered value lands at its form (#me-value);
    // the reason, said on the form (metric_entries.html), takes focus, so a phone
    // shows it and a screen reader reads it (G2-6). After load: the browser's own
    // jump to #me-value comes first.
    function refusedCorrection() {
        var reason = document.getElementById("me-refused");
        if (!reason) return;
        function show() { reason.focus({ preventScroll: true }); reason.scrollIntoView({ block: "start" }); }
        if (document.readyState === "complete") show();
        else window.addEventListener("load", function () { requestAnimationFrame(show); });
        // What htmx draws above the form after load (the chart) pushes it down: keep
        // the reason in view until the person scrolls, types or taps themselves.
        var theirs = false;
        ["wheel", "touchstart", "keydown", "pointerdown"].forEach(function (name) {
            window.addEventListener(name, function () { theirs = true; }, { once: true, passive: true });
        });
        document.addEventListener("htmx:afterSettle", function () {
            if (!theirs) requestAnimationFrame(show);
        });
    }

    // Each card's HTML is its own request (hx-trigger "dash-start"), started once the
    // page's first contentful paint is on screen. Started with the page (hx-trigger
    // "load"), seventeen of them on /smallstack/ were in flight before its heading
    // painted, and a phone's LCP waited on them (PX-4). A browser without paint
    // timing, or a hidden tab (no paint), starts them on the timer.
    //
    // Whatever puts a card's body in the page after that (the period bar's clones,
    // a project's own script) starts it with startCell, the one place that knows
    // the trigger's name: htmx.process alone leaves it waiting (G4-1).
    var CELLS = "#dash-grid .dash-cell-body[hx-trigger^='dash-start']";
    function startCell(body) {
        if (!window.htmx || !body) return;
        body.__dashStarted = true;   // a property, so a clone of it isn't marked
        window.htmx.process(body);
        window.htmx.trigger(body, "dash-start");
    }
    window.SmallStackDashboards = window.SmallStackDashboards || {};
    window.SmallStackDashboards.startCell = startCell;

    function startCards() {
        if (!document.querySelector(CELLS)) return;
        var started = false;
        function go() {
            if (started || !window.htmx) return;
            started = true;
            // The bodies there now: one the period bar replaced before this ran is started already.
            document.querySelectorAll(CELLS).forEach(function (body) {
                if (!body.__dashStarted) startCell(body);
            });
        }
        function painted() { return performance.getEntriesByName("first-contentful-paint").length > 0; }
        if (window.PerformanceObserver && performance.getEntriesByName) {
            if (painted()) setTimeout(go, 0);
            else {
                try {
                    new PerformanceObserver(function (list, observer) {
                        if (!painted()) return;
                        observer.disconnect();
                        setTimeout(go, 0);
                    }).observe({ type: "paint", buffered: true });
                } catch (e) { requestAnimationFrame(function () { setTimeout(go, 0); }); }
            }
        } else requestAnimationFrame(function () { setTimeout(go, 0); });
        setTimeout(go, 1500);
    }

    onReady(function () {
        refusedCorrection();
        startCards();
        listFilters();
        freshness();
        headerMenu();
        periodInPlace();
        var grid = initGrid();
        wallScreen(grid);
        initEditor(grid);
        cardMenu(cardEditor());
    });
})();
