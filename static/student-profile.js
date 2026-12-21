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

  const single = root.querySelector('[data-single-choice]');
  if (single) {
    const next = single.form.querySelector('[value="next"]');
    const update = () => { next.disabled = !single.querySelector(':checked'); };
    single.addEventListener('change', update);
    window.addEventListener('pageshow', update);
    update();
  }

  const total = root.querySelector('[data-taste-count]');
  if (total) {
    const form = total.closest('form');
    const choices = [...form.querySelectorAll('.facet-options input[type=checkbox]')];
    const submit = form.querySelector('button[type=submit]:not([form])');
    const help = form.querySelector('[data-taste-help]');
    const update = () => {
      const checked = choices.filter(item => item.checked);
      const groups = new Set(checked.map(item => item.name));
      total.textContent = checked.length + ' of 3 selected';
      submit.disabled = checked.length !== 3 || groups.size !== 2;
      if (checked.length > 3) help.textContent = 'Remove extra choices to continue.';
      else if (checked.length === 3 && groups.size === 1) {
        help.textContent = 'Replace one choice with a ' + (groups.has('vibe') ? 'cuisine.' : 'vibe.');
      } else if (checked.length === 3) help.textContent = 'Deselect an option to change it.';
      else if (groups.size === 1) help.textContent = groups.has('vibe') ? 'Add a cuisine.' : 'Add a vibe.';
      else help.textContent = checked.length ? 'Choose one more.' : '';
      choices.forEach(item => { item.disabled = !item.checked && checked.length >= 3; });
    };
    form.addEventListener('change', update);
    window.addEventListener('pageshow', update);
    update();
  }

  const file = root.querySelector('#student-photo');
  if (file) {
    const preview = root.querySelector('[data-preview]');
    const original = () => root.querySelector('[data-original]');
    const clear = root.querySelector('[data-clear]');
    const feedback = root.querySelector('#photo-feedback');
    const reset = (message) => {
      if (preview.src) URL.revokeObjectURL(preview.src);
      preview.removeAttribute('src');
      preview.hidden = clear.hidden = true;
      original().hidden = false;
      feedback.textContent = message;
    };
    // A file selection is a preview, separate from the name and preference forms.
    if (file.form.id !== 'question') {
      root.addEventListener('submit', event => {
        if (!file.files.length || event.target === file.form) return;
        event.preventDefault();
        event.stopPropagation();
        feedback.textContent = 'Upload or discard your selected photo before saving other changes.';
        file.focus();
      });
    }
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
        original().hidden = true;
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
