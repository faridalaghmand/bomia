const heroCarousel = document.querySelector('[data-hero-carousel]');

if (heroCarousel) {
  const hero = heroCarousel;
  const heroMotionToggle = hero.querySelector('[data-hero-motion-toggle]');
  const artwork = hero.querySelector('.hero-visual');
  const scenes = Array.from(artwork.querySelectorAll('[data-hero-scene]'));
  const copy = hero.querySelector('.hero-copy');
  const message = copy.querySelector('.hero-slide-message');
  const title = hero.querySelector('[data-hero-title]');
  const accent = hero.querySelector('[data-hero-accent]');
  const description = hero.querySelector('[data-hero-description]');
  const action = hero.querySelector('[data-hero-action]');
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  let visible = false;
  let paused = false;
  let hovered = false;
  let activeIndex = 0;
  let rotationTimer;
  let touchStart;
  let messageReveal;

  function showSlide(index) {
    const nextIndex = (index + scenes.length) % scenes.length;
    if (nextIndex === activeIndex) return;
    const current = scenes[activeIndex];
    const next = scenes[nextIndex];
    current.classList.remove('is-active');
    current.setAttribute('aria-hidden', 'true');
    next.classList.add('is-active');
    next.setAttribute('aria-hidden', 'false');
    activeIndex = nextIndex;
    hero.dataset.activeTheme = next.dataset.heroScene;

    title.textContent = next.dataset.title;
    accent.textContent = next.dataset.accent;
    description.textContent = next.dataset.description;
    action.href = next.dataset.actionUrl;
    action.querySelector('span').textContent = next.dataset.action;

    messageReveal?.cancel();
    if (!reducedMotion.matches) {
      messageReveal = message.animate([
        {opacity: .15, transform: 'translateY(8px)'},
        {opacity: 1, transform: 'translateY(0)'},
      ], {duration: 350, easing: 'cubic-bezier(.22, .65, .35, 1)'});
    }
  }

  function scheduleRotation() {
    window.clearTimeout(rotationTimer);
    if (!visible || paused || reducedMotion.matches || hovered || touchStart ||
        document.hidden || hero.contains(document.activeElement)) return;
    rotationTimer = window.setTimeout(() => {
      showSlide(activeIndex + 1);
      scheduleRotation();
    }, 5500);
  }

  function updateHeroMotion() {
    if (reducedMotion.matches) messageReveal?.cancel();
    heroMotionToggle.hidden = reducedMotion.matches;
    hero.classList.toggle('is-motion-running', visible && !paused && !reducedMotion.matches && !document.hidden);
    hero.dataset.motion = paused ? 'paused' : 'enabled';
    const label = paused ? 'پخش حرکت قاب' : 'توقف حرکت قاب';
    heroMotionToggle.setAttribute('aria-label', label);
    heroMotionToggle.title = label;
    scheduleRotation();
  }

  heroMotionToggle.addEventListener('click', () => {
    paused = !paused;
    updateHeroMotion();
  });
  hero.addEventListener('focusin', scheduleRotation);
  hero.addEventListener('focusout', () => window.requestAnimationFrame(scheduleRotation));
  copy.addEventListener('pointerenter', (event) => {
    if (event.pointerType !== 'mouse') return;
    hovered = true;
    scheduleRotation();
  });
  copy.addEventListener('pointerleave', (event) => {
    if (event.pointerType !== 'mouse') return;
    hovered = false;
    scheduleRotation();
  });
  artwork.addEventListener('pointerdown', (event) => {
    if (event.pointerType !== 'touch' || !event.isPrimary) return;
    touchStart = {id: event.pointerId, x: event.clientX, y: event.clientY};
    scheduleRotation();
  });
  artwork.addEventListener('pointerup', (event) => {
    if (touchStart?.id !== event.pointerId) return;
    const dx = event.clientX - touchStart.x;
    const dy = event.clientY - touchStart.y;
    touchStart = undefined;
    if (Math.abs(dx) >= 48 && Math.abs(dx) > Math.abs(dy) * 1.25) {
      showSlide(activeIndex + (dx > 0 ? 1 : -1));
    }
    scheduleRotation();
  });
  artwork.addEventListener('pointercancel', (event) => {
    if (touchStart?.id !== event.pointerId) return;
    touchStart = undefined;
    scheduleRotation();
  });
  reducedMotion.addEventListener('change', updateHeroMotion);
  document.addEventListener('visibilitychange', updateHeroMotion);
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    updateHeroMotion();
  }).observe(hero);
  updateHeroMotion();
}
