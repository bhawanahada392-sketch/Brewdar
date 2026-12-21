// Hide the old availability result as soon as the customer edits the visit.
const visitForm = document.querySelector('.visit-booking-form');
visitForm?.addEventListener('input', (event) => {
  if (!['date', 'time', 'party_size'].includes(event.target.name)) return;
  const result = document.querySelector('[data-visit-summary] [data-checked-visit]');
  if (result) result.textContent = 'Visit changed. The cafe will check the new time.';
});

// Let the existing confirmation dialog handle the first submit.
document.addEventListener('submit', (event) => {
  const form = event.target;
  if (event.defaultPrevented || form.method !== 'post' || !form.closest('main')) return;
  if (form.matches('[data-confirm]') && form.dataset.confirmed !== 'true') return;
  if (form.hasAttribute('aria-busy')) {
    event.preventDefault();
    return;
  }
  const button = event.submitter || form.querySelector('button:not([type=button])');
  if (!button) return;
  form.setAttribute('aria-busy', 'true');
  const status = document.createElement('span');
  status.setAttribute('role', 'status');
  status.className = 'small';
  status.textContent = Array.from(form.querySelectorAll('input[type=file]')).some(el => el.files.length)
    ? 'Uploading…' : 'Saving…';
  form.appendChild(status);
  form.addEventListener('formdata', () => { button.disabled = true; }, {once:true});
  window.addEventListener('pageshow', () => {
    status.remove();
    button.disabled = false;
    form.removeAttribute('aria-busy');
    delete form.dataset.confirmed;
  }, {once:true});
});
