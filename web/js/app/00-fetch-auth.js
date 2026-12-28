// Injected by the local backend into index.html as <meta name="mcsc-token" content="...">.
// Attach X-MCSC-Token only to same-origin /api/ fetch calls; leave other URLs untouched.
// No-op when served by older backends (empty token).
(() => {
  const meta = document.querySelector('meta[name="mcsc-token"]');
  const token = meta ? String(meta.getAttribute('content') || '').trim() : '';
  if (!token) return;
  const origFetch = window.fetch.bind(window);
  const isLocalApi = (input) => {
    try {
      const raw = typeof input === 'string' ? input : (input && input.url) || '';
      if (!raw) return false;
      const u = new URL(raw, window.location.href);
      return u.origin === window.location.origin && u.pathname.startsWith('/api/');
    } catch (e) {
      return false;
    }
  };
  window.fetch = function patchedFetch(input, init) {
    if (!isLocalApi(input)) return origFetch(input, init);
    try {
      const baseHeaders = (init && init.headers) || (input && input.headers) || undefined;
      const headers = new Headers(baseHeaders);
      headers.set('X-MCSC-Token', token);
      const next = Object.assign({}, init || {}, { headers });
      return origFetch(input, next);
    } catch (e) {
      return origFetch(input, init);
    }
  };
})();
