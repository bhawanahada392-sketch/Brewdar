document.querySelectorAll('form').forEach((form) => {
  if (form.querySelector('input[type="file"]')) {
    form.addEventListener('change', (event) => {
      const totalBytes = [...form.querySelectorAll('input[type="file"]')]
        .reduce((total, input) => total + [...input.files].reduce((sum, file) => sum + file.size, 0), 0);
      if (event.target.matches('input[type="file"]') && totalBytes > 8 * 1024 * 1024) {
        event.target.value = '';
        alert('The café photos must total 8 MB or less.');
      }
    });
  }
});


document.querySelectorAll('.photo-wrap img, .menu-item-detail img').forEach((image) => {
  image.addEventListener('error', () => {
    const placeholder = document.createElement('div');
    if (image.closest('.photo-wrap')) {
      placeholder.className = 'photo-placeholder';
      placeholder.innerHTML = '<i class="fa-solid fa-mug-hot"></i><span>Photo not available</span>';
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
