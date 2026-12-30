'use strict';

document.addEventListener('click', (event) => {
  const button = event.target.closest('[data-close]');
  if (button) button.closest('dialog').close();
});

document.addEventListener('keydown', (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') event.preventDefault();
});

Gate.open().then(guarded((state) => Flow.start(state)));
