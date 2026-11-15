document.querySelectorAll('form').forEach((form) => {
  if (form.querySelector('input[type="file"]')) {
    form.addEventListener('change', (event) => {
      if (event.target.matches('input[type="file"]') && event.target.files[0]?.size > 8 * 1024 * 1024) {
        event.target.value = '';
        alert('Please choose an image smaller than 8 MB.');
      }
    });
  }
});
