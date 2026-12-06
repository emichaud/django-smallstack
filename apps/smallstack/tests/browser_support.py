"""Shared support for the browser tests (marker ``ui``, ``make ui-test``).

**One rule keeps them deterministic: the test thread touches the database only
while the page is quiet.** Under ``live_server`` the test database is SQLite in
memory and every request thread uses the test thread's own connection (the root
``conftest.py`` runs one request's view at a time). A request still running when
the test writes is "database table is locked"; one still running at teardown
races the flush and the next test meets the remains.

    context.add_init_script(COUNT_REQUESTS)   # before the first page loads
    quiet = Quiet(page, busy=".dash-cell-loading")
    quiet.settle()   # before the test reads or writes the database
    quiet.stop()     # at teardown: no new requests, and the last ones answered

Settling waits for the condition itself, never for a fixed time.
"""

from __future__ import annotations

from typing import Any

#: Counts the page's own requests (htmx's XHRs, scripts' fetches) until each
#: one's response has fully arrived; ``window.__frozen`` drops new ones
#: (teardown: a debounced live apply mustn't start a request after the last
#: wait).
COUNT_REQUESTS = """
(() => {
  window.__inflight = 0;
  window.__frozen = false;
  const done = () => { window.__inflight -= 1; };
  const send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function (...args) {
    if (window.__frozen) return;
    window.__inflight += 1;
    this.addEventListener("loadend", done, { once: true });
    return send.apply(this, args);
  };
  const realFetch = window.fetch;
  window.fetch = function (...args) {
    if (window.__frozen) return new Promise(() => {});
    window.__inflight += 1;
    return realFetch.apply(this, args).then(
      (resp) => resp.clone().arrayBuffer().then(() => { done(); return resp; }, () => { done(); return resp; }),
      (err) => { done(); throw err; },
    );
  };
})();
"""


class Quiet:
    """The page, and a way to wait until it has stopped talking to the server.

    ``busy`` is a CSS selector for "still drawing" (a lazy card's loading
    state); the page isn't quiet while it matches anything."""

    def __init__(self, page: Any, busy: str | None = None) -> None:
        self.page = page
        self.busy = busy

    def settle(self, *, drawn: bool = True) -> None:
        """Return once the page is loaded and every request it made has its
        whole response (so the live server is running no view for it); with
        ``drawn``, also once htmx has nothing swapping or settling and nothing
        matches ``busy``."""
        self.page.wait_for_load_state("load")
        busy = f" && !document.querySelector({self.busy!r})" if self.busy else ""
        drawing = " && !document.querySelector('.htmx-request, .htmx-swapping, .htmx-settling')" + busy
        self.page.wait_for_function(
            "() => document.readyState === 'complete' && (window.__inflight || 0) === 0" + (drawing if drawn else "")
        )

    def stop(self) -> None:
        """Teardown: let no new request start (a debounced apply, a timer),
        then wait for the ones in flight. After this the server is idle for
        good, so the database may be flushed."""
        if self.page.is_closed():
            return
        self.page.evaluate("() => { window.__frozen = true; }")
        # Only the server matters now: a request dropped by the freeze leaves
        # htmx's in-flight class on the page for good, so don't wait on it.
        self.settle(drawn=False)
