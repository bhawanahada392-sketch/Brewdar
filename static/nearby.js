(() => {
  const button = document.querySelector('#nearby-device');
  if (!button) return;

  const stop = document.querySelector('#nearby-clear');
  const mode = document.querySelector('#nearby-mode');
  const locality = button.closest('[data-locality]').dataset.locality;
  const notice = document.querySelector('#nearby-notice');
  const summary = document.querySelector('[data-nearby-summary]');
  const availabilitySummary = document.querySelector('[data-availability-summary]');
  const heading = document.querySelector('[data-cafe-count] h2');
  const grid = document.querySelector('[data-nearby-grid]');
  const cards = grid ? [...grid.querySelectorAll('.cafe-card')] : [];
  const storageKey = 'brewdar:nearby';
  const radiusKm = 5;
  const originalHeading = heading.textContent;

  function remember(position) {
    try {
      if (position) sessionStorage.setItem(storageKey, JSON.stringify(position));
      else sessionStorage.removeItem(storageKey);
    } catch {
      // Location can still be used for the current page if storage is disabled.
    }
  }

  function previousPosition() {
    try {
      const position = JSON.parse(sessionStorage.getItem(storageKey));
      if (position && Date.now() - position.time < 10 * 60 * 1000 &&
          validPoint(position.lat, position.lon)) return position;
    } catch {
      // Missing data and storage errors use the normal locality filter.
    }
    remember(null);
    return null;
  }

  function validPoint(lat, lon) {
    return Number.isFinite(lat) && Math.abs(lat) <= 90 &&
           Number.isFinite(lon) && Math.abs(lon) <= 180;
  }

  function distanceKm(a, lat, lon) {
    const radians = degrees => degrees * Math.PI / 180;
    const h = Math.sin(radians(lat - a.lat) / 2) ** 2 +
      Math.cos(radians(a.lat)) * Math.cos(radians(lat)) *
      Math.sin(radians(lon - a.lon) / 2) ** 2;
    return 6371 * 2 * Math.asin(Math.sqrt(Math.min(1, h)));
  }

  function reset(message = '') {
    mode.value = '';
    stop.hidden = true;
    button.disabled = false;
    summary.hidden = true;
    if (availabilitySummary) availabilitySummary.hidden = false;
    heading.textContent = originalHeading;
    notice.textContent = message;
    remember(null);
    for (const card of cards) {
      card.hidden = false;
      card.querySelector('[data-distance]').hidden = true;
      grid.append(card);
    }
  }

  function show(position) {
    const ranked = cards.map(card => {
      const lat = Number(card.dataset.latitude);
      const lon = Number(card.dataset.longitude);
      return {card, km: validPoint(lat, lon) ? distanceKm(position, lat, lon) : null};
    });
    if (!ranked.some(result => result.km !== null)) {
      reset('There are no map pins for the current results. Use the locality filter to browse.');
      return;
    }

    const selected = ranked.filter(({km}) => km !== null ? km <= radiusKm : Boolean(locality));
    const near = selected.filter(({km}) => km !== null).length;
    const unknown = selected.length - near;
    mode.value = 'device';
    stop.hidden = false;
    button.disabled = false;
    notice.textContent = 'Using device location for this tab.';
    summary.hidden = false;
    const messages = [
      near ? near + (near === 1 ? ' cafe' : ' cafes') + ' within 5 km, straight-line distance.'
           : 'No cafes with a known distance are within 5 km.'
    ];
    if (unknown) messages.push('Also showing ' + unknown + ' from the selected locality without map pins.');
    else if (ranked.some(({km}) => km === null)) messages.push('Choose a locality to include cafes without map pins.');
    if (availabilitySummary) {
      availabilitySummary.hidden = true;
      const open = selected.filter(({card}) => card.dataset.availability === 'Can request this time').length;
      const full = selected.some(({card}) => card.dataset.availability === 'No matching table at this time');
      const requestOnly = selected.filter(({card}) => card.dataset.availability === 'Availability not provided').length;
      if (open) messages.push(open + (open === 1 ? ' cafe can' : ' cafes can') + ' accept a request for this visit.');
      else if (full) messages.push('No matching table at this time.');
      if (requestOnly) messages.push(requestOnly + (requestOnly === 1 ? ' cafe has' : ' cafes have') + ' no configured availability.');
    }
    summary.textContent = messages.join(' ');
    heading.textContent = selected.length + (selected.length === 1 ? ' cafe found' : ' cafes found');
    for (const {card} of ranked) {
      card.hidden = true;
      card.querySelector('[data-distance]').hidden = true;
    }
    selected.sort((a, b) => (a.km ?? Infinity) - (b.km ?? Infinity));
    for (const {card, km} of selected) {
      const label = card.querySelector('[data-distance]');
      label.textContent = km === null ? 'Distance unavailable · selected locality'
        : km < 0.1 ? 'Less than 0.1 km away' : km.toFixed(1) + ' km away';
      label.hidden = false;
      card.hidden = false;
      grid.append(card);
    }
  }

  button.hidden = false;
  button.addEventListener('click', () => {
    const failure = () => reset('Device location unavailable. You can keep browsing with the locality filter.');
    if (!navigator.geolocation) {
      failure();
      return;
    }
    button.disabled = true;
    stop.hidden = true;
    notice.textContent = 'Waiting for location permission…';
    navigator.geolocation.getCurrentPosition(({coords}) => {
      const position = {lat: coords.latitude, lon: coords.longitude, time: Date.now()};
      if (!validPoint(position.lat, position.lon)) {
        failure();
        return;
      }
      remember(position);
      show(position);
    }, failure, {enableHighAccuracy: false, timeout: 8000, maximumAge: 60000});
  });
  stop.addEventListener('click', () => {
    reset('Device location cleared. Use the locality filter to browse.');
    button.focus();
  });

  if (mode.value === 'device') {
    const position = previousPosition();
    if (position) show(position);
    else reset('Device location is no longer available. Use the locality filter or enable it again.');
  }
})();

