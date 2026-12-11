const comparisonDialog = document.querySelector('[data-comparison-dialog]');
const comparisonRotation = document.querySelector('[data-comparison-rotation]');

if (comparisonRotation) {
  const catalog = Array.from(comparisonRotation.querySelector('[data-rotation-catalog]').content.children,
    (example) => example.dataset);
  const toggle = comparisonRotation.querySelector('[data-rotation-toggle]');
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  const pointerHover = window.matchMedia('(hover: hover)');
  const tickLength = 200;
  const slots = Array.from(comparisonRotation.querySelectorAll('.comparison-featured-grid .comparison-card'),
    (card, index) => ({
      card,
      before: card.querySelector('[data-rotation-before]'),
      after: card.querySelector('[data-rotation-after]'),
      link: card.querySelector('[data-open-comparison]'),
      title: card.querySelector('h3'),
      step: 0,
      remaining: 2400 + index * 800,
      stagger: (index % 3) * 400,
      pending: null,
    }));
  let cursor = slots.length;
  let timer;
  let inView = !('IntersectionObserver' in window);
  let playing = !reducedMotion.matches;

  async function loadFrame(source, url, alt = '') {
    const frame = source.cloneNode(true);
    const [backdrop, photo] = frame.querySelectorAll('img');
    photo.alt = alt;
    for (const image of [backdrop, photo]) {
      image.loading = 'eager';
      image.src = url;
    }
    await photo.decode();
    return frame;
  }

  function nextExample() {
    for (let count = 0; count < catalog.length; count += 1) {
      const example = catalog[cursor % catalog.length];
      cursor += 1;
      if (!slots.some((slot) => slot.card.dataset.example === example.example ||
          slot.pending?.example === example)) return example;
    }
    return null;
  }

  function replaceExample(slot) {
    const {example, frames: [before, after]} = slot.pending;
    slot.before.replaceWith(before);
    slot.after.replaceWith(after);
    slot.before = before;
    slot.after = after;
    slot.card.dataset.example = example.example;
    slot.card.dataset.format = example.format;
    slot.link.href = example.href;
    slot.link.setAttribute('aria-label', `دیدن قبل و بعد، ${example.title}`);
    slot.title.textContent = example.title;
    slot.pending = null;
    slot.step = 0;
    slot.remaining = 4400 + slot.stagger;
    if (!reducedMotion.matches) after.animate?.([{opacity: .68}, {opacity: 1}], {duration: 400, easing: 'ease-out'});
  }

  function tick() {
    if (comparisonDialog?.open) return;
    for (const slot of slots) {
      if (slot.card.matches(':focus-within') || (pointerHover.matches && slot.card.matches(':hover'))) continue;
      slot.remaining -= tickLength;
      if (slot.remaining > 0) continue;
      if (slot.step === 0) {
        const before = slot.before.querySelector('.comparison-frame-photo');
        const after = slot.after.querySelector('.comparison-frame-photo');
        if (!before.complete || !after.complete) continue;
        if (before.naturalWidth && after.naturalWidth) {
          slot.card.dataset.phase = 'before';
          slot.step = 1;
          slot.remaining = 2600 + slot.stagger;
        } else {
          slot.step = 2;
        }
      } else if (slot.step === 1) {
        slot.card.dataset.phase = 'after';
        slot.step = 2;
        slot.remaining = 3600 + slot.stagger;
      } else if (slot.pending?.frames) {
        replaceExample(slot);
      } else if (!slot.pending) {
        const example = nextExample();
        if (!example) continue;
        const pending = {example};
        slot.pending = pending;
        Promise.all([loadFrame(slot.before, example.before), loadFrame(slot.after, example.after, example.alt)])
          .then((frames) => { pending.frames = frames; })
          .catch(() => {
            slot.pending = null;
            slot.remaining = 1600;
          });
      }
    }
  }

  function syncTimer() {
    window.clearInterval(timer);
    if (playing && inView && !document.hidden) timer = window.setInterval(tick, tickLength);
    toggle.textContent = playing ? 'توقف نمایش' : 'ادامهٔ نمایش';
  }

  if ('IntersectionObserver' in window) {
    const observer = new IntersectionObserver(([entry]) => {
      inView = entry.isIntersecting;
      syncTimer();
    });
    observer.observe(comparisonRotation.querySelector('.comparison-featured-grid'));
  }
  toggle.hidden = false;
  toggle.addEventListener('click', () => { playing = !playing; syncTimer(); });
  document.addEventListener('visibilitychange', syncTimer);
  reducedMotion.addEventListener('change', () => { playing = !reducedMotion.matches; syncTimer(); });
  syncTimer();
}

if (comparisonDialog && typeof comparisonDialog.showModal === 'function') {
  const content = comparisonDialog.querySelector('[data-comparison-content]');
  const permalink = comparisonDialog.querySelector('[data-comparison-permalink]');
  const closeButton = comparisonDialog.querySelector('[data-comparison-close]');
  let request;
  let trigger;

  document.addEventListener('click', async (event) => {
    const link = event.target.closest('[data-open-comparison]');
    if (!link || event.defaultPrevented || event.button !== 0 || event.ctrlKey ||
        event.metaKey || event.shiftKey || event.altKey) return;

    event.preventDefault();
    trigger = link;
    const loading = document.createElement('p');
    loading.className = 'comparison-dialog-loading';
    loading.setAttribute('role', 'status');
    loading.textContent = 'در حال بارگذاری نمونه…';
    content.replaceChildren(loading);
    permalink.href = link.href;
    comparisonDialog.showModal();
    comparisonDialog.scrollTop = 0;

    const controller = new AbortController();
    request = controller;
    try {
      const response = await fetch(link.href, {signal: controller.signal});
      if (!response.ok) throw new Error('Comparison unavailable');
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const detail = page.querySelector('[data-comparison-detail]');
      if (!detail) throw new Error('Comparison unavailable');
      if (request !== controller || !comparisonDialog.open) return;

      const heading = detail.querySelector('h1');
      const title = document.createElement('h2');
      title.textContent = heading.textContent;
      heading.replaceWith(title);
      content.replaceChildren(detail);
    } catch (error) {
      if (error.name !== 'AbortError' && request === controller && comparisonDialog.open) {
        window.location.assign(link.href);
      }
    }
  });

  closeButton.addEventListener('click', () => comparisonDialog.close());
  comparisonDialog.addEventListener('click', (event) => {
    if (event.target === comparisonDialog) comparisonDialog.close();
  });
  comparisonDialog.addEventListener('close', () => {
    request?.abort();
    request = undefined;
    content.replaceChildren();
    trigger?.focus({preventScroll: true});
  });
}
