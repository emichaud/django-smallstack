// Moved from apps/smallstack/templates/smallstack/includes/cookie_banner.html (inline <script>) so the CSP needs no 'unsafe-inline'.
function rememberConsent() {
    try { localStorage.setItem('cookie_consent', 'accepted'); } catch (e) { /* storage blocked: the cookie still counts */ }
    document.cookie = 'cookie_consent=accepted; path=/; max-age=31536000; SameSite=Lax';
}
// The server leaves the banner out once the cookie_consent cookie comes back. Accepted
// here before, but the cookie has since expired or been cleared: hide it, and set it again.
(function() {
    var banner = document.getElementById('cookie-banner');
    var accepted = false;
    try { accepted = !!localStorage.getItem('cookie_consent'); } catch (e) { /* storage blocked */ }
    if (banner && accepted) {
        rememberConsent();
        banner.remove();
    }
})();
function acceptCookies() {
    rememberConsent();
    var banner = document.getElementById('cookie-banner');
    if (banner) banner.remove();
}
// Exposed to data-ss-action="…" in the markup (see theme.js: declarative behaviours).
window.SmallStack = window.SmallStack || {};
window.SmallStack.actions = Object.assign(window.SmallStack.actions || {}, { acceptCookies: window.acceptCookies });
