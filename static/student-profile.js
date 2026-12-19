(() => {
  const root = document.querySelector('.account-page');
  const presets = root.querySelector('[data-presets]');
  if (presets) {
    presets.hidden = false;
    presets.addEventListener('click', (event) => {
      const button = event.target.closest('button[data-low]');
      if (!button) return;
      root.querySelector('[name=budget_min]').value = button.dataset.low;
      root.querySelector('[name=budget_max]').value = button.dataset.high;
      root.querySelector('[data-budget-status]').textContent = button.textContent + ' per person selected';
    });
  }
  root.querySelectorAll('.recommendation-facet').forEach((group) => {
    const count = () => {
      group.querySelector('summary span').textContent =
        group.querySelectorAll('input:checked').length + ' selected';
    };
    group.addEventListener('change', count);
    count();
  });

  const file = root.querySelector('#student-photo');
  if (file) {
    const preview = root.querySelector('[data-preview]');
    const original = root.querySelector('[data-original]');
    const clear = root.querySelector('[data-clear]');
    const feedback = root.querySelector('#photo-feedback');
    const reset = (message) => {
      if (preview.src) URL.revokeObjectURL(preview.src);
      preview.removeAttribute('src');
      preview.hidden = clear.hidden = true;
      original.hidden = false;
      feedback.textContent = message;
    };
    clear.addEventListener('click', () => {
      file.value = '';
      reset('Selection discarded.');
      file.focus();
    });
    file.addEventListener('change', () => {
      reset('');
      const selected = file.files[0];
      if (!selected) return;
      if (!['image/jpeg', 'image/png', 'image/webp'].includes(selected.type) ||
          selected.size > 2 * 1024 * 1024) {
        file.value = '';
        reset('Choose a JPG, PNG or WebP up to 2 MB.');
        return;
      }
      const url = URL.createObjectURL(selected);
      preview.onload = () => {
        if (preview.src !== url) return;
        original.hidden = true;
        preview.hidden = clear.hidden = false;
        feedback.textContent = file.form.id === 'question'
          ? 'Select Finish to use this photo.' : 'Preview only. Submit the photo to save it.';
      };
      preview.onerror = () => {
        if (preview.src !== url) return;
        file.value = '';
        reset('Cannot preview this photo. Try a different image.');
      };
      preview.src = url;
    });
  }

  const status = root.querySelector('[data-save-status]');
  // Run after the shared confirmation dialog has accepted a removal.
  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (!form.matches('[data-student-form]') || event.defaultPrevented) return;
    if (root.hasAttribute('aria-busy')) {
      event.preventDefault();
      return;
    }
    root.setAttribute('aria-busy', 'true');
    const submit = event.submitter;
    const uploading = form.querySelector('input[type=file]')?.files.length;
    status.textContent = uploading ? 'Uploading photo…' : 'Saving…';
    if (submit) {
      submit.dataset.originalText = submit.textContent;
      submit.textContent = status.textContent;
    }
    // Keep the submitter's action in the browser's form data.
    form.addEventListener('formdata', () => {
      root.querySelectorAll('button[type=submit]:not(:disabled)').forEach((button) => {
        button.dataset.waiting = 'true';
        button.disabled = true;
      });
    }, {once: true});
  });
  window.addEventListener('pageshow', () => {
    root.removeAttribute('aria-busy');
    status.textContent = '';
    root.querySelectorAll('[data-waiting]').forEach((button) => {
      button.disabled = false;
      delete button.dataset.waiting;
    });
    root.querySelectorAll('[data-original-text]').forEach((button) => {
      button.textContent = button.dataset.originalText;
      delete button.dataset.originalText;
    });
  });
})();
