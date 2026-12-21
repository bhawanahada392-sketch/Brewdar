(() => {
  const screen = document.querySelector('[data-student-entry]');
  if (!screen) return;

  let busy = false;

  async function showPanel(url, options, historyMethod) {
    busy = true;
    const current = screen.querySelector('[data-entry-panel]');
    const button = options?.submitter;
    current.setAttribute('aria-busy', 'true');
    if (button) button.disabled = true;
    // Only navigation waits for a different layout. Keep entered data visible on submit.
    if (!options?.request) {
      const panel = document.createElement('div');
      panel.className = 'entry-skeleton';
      panel.setAttribute('role', 'status');
      panel.setAttribute('aria-label', 'Loading form');
      const fields = new URL(url, location.href).pathname.endsWith('/register') ? 4 : 2;
      panel.innerHTML = '<span></span>' + '<div></div>'.repeat(fields) + '<span></span>';
      current.replaceChildren(panel);
    }
    try {
      const response = await fetch(url, options?.request);
      if (!response.ok && response.status !== 409) throw new Error('Panel unavailable');
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const panel = page.querySelector('[data-entry-panel]');
      if (!panel || new URL(response.url).origin !== location.origin) throw new Error('Invalid panel');
      if (historyMethod) history[historyMethod](null, '', response.url);
      document.title = page.title;
      panel.setAttribute('data-entry-motion', '');
      current.replaceWith(panel);
      panel.dispatchEvent(new Event('entry:loaded', { bubbles: true }));
      const heading = panel.querySelector('h1');
      panel.closest('.auth-panel').scrollTop = 0;
      heading?.focus({preventScroll: true});
    } catch {
      if (!options?.request) {
        location.assign(url);
      } else {
        const previous = current.querySelector('[data-entry-error]');
        previous?.remove();
        const message = document.createElement('p');
        message.className = 'alert alert-warning';
        message.setAttribute('role', 'alert');
        message.setAttribute('data-entry-error', '');
        message.textContent = 'Could not finish loading the response. Try again, or sign in if your account was created.';
        current.prepend(message);
      }
    } finally {
      current.removeAttribute('aria-busy');
      if (button) button.disabled = false;
      busy = false;
    }
  }

  screen.addEventListener('click', (event) => {
    const link = event.target.closest('[data-entry-link]');
    if (!link || event.defaultPrevented || event.button !== 0 ||
        event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (!busy) showPanel(link.href, null, 'pushState');
  });

  screen.addEventListener('submit', (event) => {
    const form = event.target;
    if (!form.matches('[data-entry-start], [data-entry-signup]')) return;
    event.preventDefault();
    if (busy) return;
    if (form.matches('[data-entry-start]')) {
      const url = new URL(form.action);
      url.search = new URLSearchParams(new FormData(form));
      showPanel(url.href, {submitter: event.submitter}, 'pushState');
      return;
    }
    showPanel(form.action, {
      submitter: event.submitter,
      request: {method: 'POST', body: new FormData(form)}
    }, 'replaceState');
  });

  window.addEventListener('popstate', () => {
    if (busy) location.reload();
    else showPanel(location.href, null, null);
  });
})();
