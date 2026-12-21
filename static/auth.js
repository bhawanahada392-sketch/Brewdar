document.addEventListener('click', (event) => {
  const button = event.target.closest('[data-toggle-password]');
  if (!button) return;
  const input = document.getElementById(button.dataset.togglePassword);
  if (!input) return;
  const visible = input.type === 'password';
  input.type = visible ? 'text' : 'password';
  button.setAttribute('aria-label', visible ? 'Hide password' : 'Show password');
  button.innerHTML = `<i class="fa-regular fa-eye${visible ? '-slash' : ''}"></i>`;
});

// Vanilla JS spotlight shared by the full login background and café hero images.
document.querySelectorAll('[data-spotlight-root]').forEach((spotlightRoot) => {
  const spotlightImage = spotlightRoot.querySelector('.spotlight-surface') || spotlightRoot;
  const spotlightVeil = spotlightRoot.querySelector('.spotlight-veil');
  if (!spotlightImage || !spotlightVeil) return;
  const target = { x: 0, y: 0 };
  const current = { x: 0, y: 0 };
  const touchMode = window.matchMedia('(pointer: coarse)').matches;
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  let active = true;
  let raf = 0;
  const revealSize = 150;

  const setPoint = (event) => {
    const bounds = spotlightImage.getBoundingClientRect();
    target.x = Math.max(0, Math.min(bounds.width, event.clientX - bounds.left));
    target.y = Math.max(0, Math.min(bounds.height, event.clientY - bounds.top));
    if (!active) {
      current.x = target.x;
      current.y = target.y;
    }
  };

  const animate = () => {
    const follow = reducedMotion ? 1 : 0.22;
    current.x += (target.x - current.x) * follow;
    current.y += (target.y - current.y) * follow;
    const radius = active ? revealSize : 0;
    const mask = radius
      ? `radial-gradient(circle ${radius}px at ${current.x}px ${current.y}px, rgba(48,20,21,0) 0, rgba(48,20,21,1) ${radius}px)`
      : 'none';
    spotlightVeil.style.maskImage = mask;
    spotlightVeil.style.webkitMaskImage = mask;
    if (active && Math.abs(target.x - current.x) + Math.abs(target.y - current.y) > 0.5) {
      raf = requestAnimationFrame(animate);
    } else {
      raf = 0;
    }
  };

  const begin = (event) => {
    setPoint(event);
    active = true;
    if (!raf) raf = requestAnimationFrame(animate);
  };
  spotlightRoot.addEventListener('pointerenter', begin);
  spotlightRoot.addEventListener('pointerdown', (event) => {
    setPoint(event);
    active = true;
    if (!raf) raf = requestAnimationFrame(animate);
  });
  spotlightRoot.addEventListener('pointermove', (event) => {
    setPoint(event);
    if (!raf) raf = requestAnimationFrame(animate);
  });
  spotlightRoot.addEventListener('pointerleave', () => {
    if (touchMode) return;
    active = false;
    spotlightVeil.style.maskImage = 'none';
    spotlightVeil.style.webkitMaskImage = 'none';
    cancelAnimationFrame(raf);
    raf = 0;
  });
  target.x = current.x = spotlightImage.clientWidth * 0.5;
  target.y = current.y = spotlightImage.clientHeight * 0.5;
  raf = requestAnimationFrame(animate);
});

document.querySelectorAll('form[data-recovery]').forEach((form) => {
  const button = form.querySelector('button[type="submit"]');
  const status = document.querySelector('[data-recovery-status]');
  form.addEventListener('submit', (event) => {
    if (button.disabled) {
      event.preventDefault();
      return;
    }
    button.disabled = true;
    form.setAttribute('aria-busy', 'true');
    status.textContent = form.elements.email ? 'Requesting a link…' : 'Saving your password…';
  });
  window.addEventListener('pageshow', () => {
    button.disabled = false;
    form.removeAttribute('aria-busy');
    status.textContent = '';
  });
});
