(() => {
  const layout = document.querySelector('.discovery-layout');
  const form = document.querySelector('#discover-filters');
  const grid = document.querySelector('#discover-grid');
  const count = document.querySelector('#discover-count');
  const message = document.querySelector('#discover-message');
  if (!layout || !form || !grid) return;

  const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  })[char]);

  const detailUrl = (id) => layout.dataset.detailTemplate.replace(/0\/?$/, `${encodeURIComponent(id)}`);

  const renderCard = (cafe) => {
    const image = cafe.image
      ? `<img src="${escapeHtml(cafe.image)}" alt="Photo of ${escapeHtml(cafe.name)}" loading="lazy">`
      : '<div class="discover-photo-placeholder" aria-label="Photo not available">☕</div>';
    const features = (cafe.features || []).slice(0, 3).map((feature) => `<span class="tag">${escapeHtml(feature)}</span>`).join('');
    const budget = cafe.average_cost_for_two == null ? 'Cost not available' : `₹${Number(cafe.average_cost_for_two).toLocaleString('en-IN')} for two`;
    return `<article class="discover-card">
      <a class="discover-photo" href="${detailUrl(cafe.id)}">${image}${cafe.demo_data ? '<span class="demo-badge">Demo listing</span>' : ''}</a>
      <div class="discover-card-body">
        <div class="discover-card-meta"><span>${escapeHtml(cafe.locality || cafe.location || 'Location not available')}</span><span>${escapeHtml(cafe.price_range || 'Price range not available')}</span></div>
        <h2><a href="${detailUrl(cafe.id)}">${escapeHtml(cafe.name)}</a></h2>
        <p class="discover-budget">${escapeHtml(budget)}</p>
        <p class="discover-vibe">${escapeHtml(cafe.category || 'Café')} · ${escapeHtml(cafe.vibe || 'Vibe not specified')}</p>
        <p class="discover-description">${escapeHtml(cafe.description || 'Description not available.')}</p>
        <div class="discover-tags">${features}</div>
        <a class="btn btn-outline-coffee discover-details" href="${detailUrl(cafe.id)}">View Details <span aria-hidden="true">→</span></a>
      </div>
    </article>`;
  };

  async function loadCafes() {
    const params = new URLSearchParams(new FormData(form));
    for (const [key, value] of [...params.entries()]) if (!value.trim()) params.delete(key);
    count.textContent = 'Finding cafés…';
    message.textContent = '';
    grid.replaceChildren();
    try {
      const response = await fetch(`${layout.dataset.apiUrl}?${params.toString()}`, { headers: { Accept: 'application/json' } });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Cafés could not be loaded.');
      const cafes = result.cafes || [];
      count.textContent = `${cafes.length} café${cafes.length === 1 ? '' : 's'} found`;
      if (cafes.length) {
        grid.innerHTML = cafes.map(renderCard).join('');
        grid.querySelectorAll('img').forEach((image) => image.addEventListener('error', () => {
          const placeholder = document.createElement('div');
          placeholder.className = 'discover-photo-placeholder';
          placeholder.textContent = '☕ Photo unavailable';
          image.replaceWith(placeholder);
        }, { once: true }));
      } else {
        message.textContent = 'No cafés match these filters. Try a broader search.';
      }
    } catch (error) {
      count.textContent = 'Café list unavailable';
      message.textContent = error.message || 'Could not connect to the café directory. Please try again.';
    }
  }

  form.addEventListener('submit', (event) => { event.preventDefault(); loadCafes(); });
  form.addEventListener('reset', () => window.setTimeout(loadCafes, 0));
  let debounce;
  form.querySelectorAll('input').forEach((input) => input.addEventListener('input', () => {
    window.clearTimeout(debounce);
    debounce = window.setTimeout(loadCafes, 250);
  }));
  form.querySelectorAll('select').forEach((select) => select.addEventListener('change', loadCafes));
  loadCafes();
})();
