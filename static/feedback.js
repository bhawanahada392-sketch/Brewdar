(() => {
  const region = document.querySelector('[data-notice]');
  let timeout;
  function notify(text) {
    clearTimeout(timeout);
    region.textContent = text;
    // Keep the toast off controls, including the mobile menu and focused action.
    region.classList.remove('notice-bottom');
    const box = region.getBoundingClientRect();
    const overlaps = [...document.querySelectorAll('button, a, input, select, textarea')].some(el => {
      const r = el.getBoundingClientRect();
      return r.width && r.left < box.right && r.right > box.left && r.top < box.bottom && r.bottom > box.top;
    });
    const bar = document.querySelector('.mobile-shell-bar');
    const tooTall = bar?.offsetHeight && box.bottom > bar.getBoundingClientRect().bottom;
    region.classList.toggle('notice-bottom', overlaps || tooTall);
    timeout = setTimeout(() => { region.textContent = ''; }, document.querySelector('.student-account') ? 2500 : 3000);
  }
  function announce(root) {
    const items = [...root.querySelectorAll('[data-routine-notice]')];
    if (items.length) notify(items.map(item => item.textContent).join(' '));
  }
  announce(document);
  document.addEventListener('entry:loaded', e => announce(e.target));
  window.addEventListener('pagehide', () => { region.textContent = ''; });

  document.querySelectorAll('[data-avatar-image]').forEach(image => {
    function fallback() {
      image.hidden = true;
      const replacement = image.nextElementSibling;
      replacement.hidden = false;
      if (image.hasAttribute('data-original')) {
        image.removeAttribute('data-original');
        replacement.setAttribute('data-original', '');
      }
    }
    if (image.complete && !image.naturalWidth) fallback();
    else image.addEventListener('error', fallback, { once: true });
  });

  function render(form, saved) {
    const button = form.querySelector('button');
    const label = saved ? 'Remove from favorites' : 'Save to favorites';
    button.setAttribute('aria-pressed', String(saved));
    button.setAttribute('aria-label', label);
    button.title = label;
    const icon = button.querySelector('i');
    icon.classList.toggle('fa-solid', saved);
    icon.classList.toggle('fa-regular', !saved);
    const caption = button.querySelector('[data-favourite-label]');
    if (caption) caption.textContent = label;
  }

  function removeFromShortlist(form) {
    const grid = form.closest('[data-shortlist]');
    if (!grid) return;
    const card = form.closest('.cafe-card');
    const next = card.nextElementSibling || card.previousElementSibling;
    const focused = form.contains(document.activeElement);
    card.remove();
    if (!next) {
      grid.hidden = true;
      document.querySelector('.favorites-empty').hidden = false;
    }
    if (focused) {
      const target = next?.querySelector('.heart-btn') || document.querySelector('.favorites-empty a');
      target.focus({ preventScroll: true });
    }
  }

  document.addEventListener('submit', async event => {
    const form = event.target.closest('[data-favourite]');
    if (!form || event.defaultPrevented) return;
    event.preventDefault();
    if (form.hasAttribute('aria-busy')) return;
    const id = form.dataset.favourite;
    const controls = document.querySelectorAll('[data-favourite="' + id + '"]');
    const saved = form.querySelector('button').getAttribute('aria-pressed') === 'true';
    const body = new FormData(form);
    body.set('saved', saved ? '0' : '1');
    controls.forEach(control => {
      control.setAttribute('aria-busy', 'true');
      control.querySelector('button').setAttribute('aria-disabled', 'true');
      render(control, !saved);
    });
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(form.action, {
        method: 'POST', headers: {Accept: 'application/json'}, body, redirect: 'error', signal: controller.signal
      });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (String(data.cafe_id) !== id || typeof data.saved !== 'boolean' || !Number.isInteger(data.count)) throw new Error();
      controls.forEach(control => render(control, data.saved));
      document.querySelectorAll('[data-saved-count]').forEach(el => { el.textContent = data.count; });
      if (!data.saved) removeFromShortlist(form);
      notify(data.saved ? 'Saved to favorites.' : 'Removed from favorites.');
    } catch {
      controls.forEach(control => render(control, saved));
      notify('Couldn’t update favorites. Try again.');
    } finally {
      clearTimeout(timer);
      controls.forEach(control => {
        control.removeAttribute('aria-busy');
        control.querySelector('button').removeAttribute('aria-disabled');
      });
    }
  });
})();
