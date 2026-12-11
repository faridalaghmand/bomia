(() => {
  const offer = document.querySelector('#offer');
  if (!offer) return;

  const toggle = offer.querySelector('[data-offer-motion]');
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  let visible = false;
  let paused = false;

  function updateMotion() {
    toggle.hidden = reducedMotion.matches;
    offer.classList.toggle('is-motion-running', visible && !paused && !reducedMotion.matches);
    offer.dataset.motion = paused ? 'paused' : 'enabled';
    toggle.setAttribute('aria-label', paused ? 'پخش پویانمایی' : 'توقف پویانمایی');
  }

  toggle.addEventListener('click', () => {
    paused = !paused;
    updateMotion();
  });
  reducedMotion.addEventListener('change', updateMotion);
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    updateMotion();
  }).observe(offer);
  updateMotion();
})();
