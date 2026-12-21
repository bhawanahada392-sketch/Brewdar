document.querySelectorAll('form').forEach((form) => {
  if (form.querySelector('input[type="file"]') && !form.matches('[data-student-form]')) {
    form.addEventListener('change', (event) => {
      const totalBytes = [...form.querySelectorAll('input[type="file"]')]
        .reduce((total, input) => total + [...input.files].reduce((sum, file) => sum + file.size, 0), 0);
      if (!event.target.matches('input[type="file"]')) return;
      form.querySelector('[data-size-error]')?.remove();
      if (totalBytes > 8 * 1024 * 1024) {
        event.target.value = '';
        const error = document.createElement('p');
        error.dataset.sizeError = '';
        error.className = 'field-feedback';
        error.setAttribute('role', 'alert');
        error.textContent = 'Select files totaling 8 MB or less.';
        event.target.after(error);
      }
    });
  }
});


document.querySelectorAll('.photo-wrap img, .menu-item-detail img').forEach((image) => {
  image.addEventListener('error', () => {
    const placeholder = document.createElement('div');
    if (image.closest('.photo-wrap')) {
      placeholder.className = 'photo-placeholder';
      placeholder.innerHTML = '<i class="fa-regular fa-image"></i><span>Photo not available</span>';
    } else {
      placeholder.className = 'discover-photo-placeholder';
      placeholder.textContent = '? Photo not available';
    }
    image.replaceWith(placeholder);
  }, { once: true });
});

document.querySelectorAll('.detail-cover-image').forEach((image) => {
  image.addEventListener('error', () => {
    const cover = image.parentElement;
    cover.classList.add('detail-placeholder');
    cover.style.backgroundImage = 'none';
    image.remove();
    const label = document.createElement('span');
    label.textContent = 'Photo not available';
    cover.append(label);
  }, { once: true });
});

document.querySelectorAll('.photo-gallery img, .compare-card img, .owner-photo img').forEach((image) => {
  image.addEventListener('error', () => {
    const placeholder = document.createElement('div');
    placeholder.className = 'photo-placeholder';
    placeholder.innerHTML = '<i class="fa-regular fa-image"></i><span>Photo not available</span>';
    image.replaceWith(placeholder);
  }, { once: true });
});

// Soft entrance reveals and restrained pointer tilt for editorial café cards.
const revealTargets = document.querySelectorAll(
  'main .page-hero, main .section, main .detail-grid, main .review-box, main .promo-grid, main .customer-recommendations, main .owner-card, main .admin-row'
);
if ('IntersectionObserver' in window && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
  const revealObserver = new IntersectionObserver((entries, observer) => {
    entries.forEach((entry) => {
      if (entry.isIntersecting) {
        entry.target.classList.add('is-visible');
        observer.unobserve(entry.target);
      }
    });
  }, { threshold: 0.08, rootMargin: '0px 0px -30px 0px' });
  revealTargets.forEach((element) => {
    element.classList.add('reveal-on-scroll');
    revealObserver.observe(element);
  });
} else {
  revealTargets.forEach((element) => element.classList.add('is-visible'));
}

if (window.matchMedia('(hover: hover) and (pointer: fine)').matches
  && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
  document.querySelectorAll('.cafe-card, .discover-card, .promo-card, .compare-card').forEach((card) => {
    card.addEventListener('pointermove', (event) => {
      const bounds = card.getBoundingClientRect();
      const x = (event.clientX - bounds.left) / bounds.width - 0.5;
      const y = (event.clientY - bounds.top) / bounds.height - 0.5;
      card.style.transform = `perspective(900px) rotateY(${x * 2.4}deg) rotateX(${-y * 2.4}deg) translateY(-3px)`;
    });
    card.addEventListener('pointerleave', () => { card.style.transform = ''; });
  });
}

// The small-screen sidebar is the same primary navigation, opened as a drawer.
const appShell = document.querySelector('.app-shell');
if (appShell) {
  const sidebarToggle = appShell.querySelector('.sidebar-toggle');
  const backdrop = appShell.querySelector('.sidebar-backdrop');
  const sidebar = appShell.querySelector('.app-sidebar');
  const content = appShell.querySelector('.app-content');
  const mobile = window.matchMedia('(max-width: 900px)');
  const setSidebarOpen = (requested) => {
    const open = mobile.matches && requested;
    const wasOpen = appShell.classList.contains('nav-open');
    appShell.classList.toggle('nav-open', open);
    document.body.classList.toggle('sidebar-open', open);
    sidebarToggle.setAttribute('aria-expanded', String(open));
    sidebarToggle.setAttribute('aria-label', open ? 'Close navigation' : 'Open navigation');
    sidebar.inert = mobile.matches && !open;
    content.inert = open;
    sidebarToggle.parentElement.inert = open;
    if (open) {
      // Move focus after the browser has made the drawer visible.
      requestAnimationFrame(() => {
        if (appShell.classList.contains('nav-open')) sidebar.querySelector('a')?.focus({ preventScroll: true });
      });
    } else if (wasOpen && mobile.matches) sidebarToggle.focus({ preventScroll: true });
  };
  setSidebarOpen(false);
  mobile.addEventListener('change', () => setSidebarOpen(false));
  sidebarToggle.addEventListener('click', () => setSidebarOpen(true));
  backdrop.addEventListener('click', () => setSidebarOpen(false));
  sidebar.querySelectorAll('a').forEach((link) => link.addEventListener('click', () => setSidebarOpen(false)));
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && appShell.classList.contains('nav-open')) setSidebarOpen(false);
  });
}

// Use one accessible, theme-matched confirmation dialog for destructive actions.
const actionConfirm = document.getElementById('action-confirm');
if (actionConfirm) {
  let pendingForm = null;
  document.addEventListener('submit', (event) => {
    const form = event.target.closest('form[data-confirm]');
    if (!form || form.dataset.confirmed === 'true') return;
    event.preventDefault();
    pendingForm = form;
    actionConfirm.querySelector('#action-confirm-message').textContent = form.dataset.confirm || 'Are you sure you want to continue?';
    actionConfirm.showModal();
  });
  actionConfirm.querySelector('[data-confirm-cancel]')?.addEventListener('click', () => {
    pendingForm = null;
    actionConfirm.close();
  });
  actionConfirm.querySelector('[data-confirm-accept]')?.addEventListener('click', () => {
    if (!pendingForm) return actionConfirm.close();
    const form = pendingForm;
    pendingForm = null;
    form.dataset.confirmed = 'true';
    actionConfirm.close();
    form.requestSubmit();
  });
}
