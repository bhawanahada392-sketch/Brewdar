// Fragments stay out of request URLs, browser referrers and server access logs.
(() => {
  const form = document.getElementById('exchange-link');
  if (!form || !location.hash) return;
  const token = location.hash.slice(1);
  history.replaceState(null, '', location.pathname);
  form.elements.token.value = token;
  const panel = form.closest('.auth-form');
  panel.setAttribute('aria-busy', 'true');
  const status = document.createElement('p');
  status.className = 'muted';
  status.setAttribute('role', 'status');
  status.textContent = 'Checking your link…';
  panel.replaceChildren(status, form);
  form.requestSubmit();
})();
