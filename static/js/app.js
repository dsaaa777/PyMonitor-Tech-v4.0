// PyMonitor Tech 4.0 client helpers
// Historical status bars will be populated from real check records in the next UI iteration.
document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('[data-confirm]').forEach((el) => {
    el.addEventListener('click', (event) => {
      if (!window.confirm(el.dataset.confirm)) event.preventDefault();
    });
  });
});
