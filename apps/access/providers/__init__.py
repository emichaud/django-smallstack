"""Sign-in behind a trusted proxy (:mod:`.proxy`: the middleware, the
:class:`~.proxy.Principal` contract) and preset principal readers for proxies
whose header shape is fixed: :mod:`.easyauth` (Azure App Service / Container
Apps) and :mod:`.headers` (oauth2-proxy, Pomerium, Authelia, Cloudflare
Access-style plain headers). Each reader hands the middleware a subject and a
roles list; the middleware calls
:func:`apps.access.directory.sign_in_or_refuse`."""
