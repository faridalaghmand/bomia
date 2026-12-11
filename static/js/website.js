const menuToggle = document.querySelector('[data-menu-toggle]');
const navigation = document.querySelector('#site-navigation');
if (menuToggle && navigation) {
  const closeMenu = () => {
    navigation.classList.remove('is-open');
    menuToggle.setAttribute('aria-expanded', 'false');
    menuToggle.setAttribute('aria-label', 'باز کردن منو');
  };
  menuToggle.addEventListener('click', () => {
    const open = !navigation.classList.contains('is-open');
    navigation.classList.toggle('is-open', open);
    menuToggle.setAttribute('aria-expanded', String(open));
    menuToggle.setAttribute('aria-label', open ? 'بستن منو' : 'باز کردن منو');
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && navigation.classList.contains('is-open')) {
      closeMenu();
      menuToggle.focus();
    }
  });
  document.addEventListener('click', (event) => {
    if (!navigation.contains(event.target) && !menuToggle.contains(event.target)) closeMenu();
  });
  navigation.querySelectorAll('a').forEach((link) => link.addEventListener('click', closeMenu));
  window.matchMedia('(min-width: 681px)').addEventListener('change', closeMenu);
}

const normalize = (text) => text.toLocaleLowerCase('fa').replace(/ي/g, 'ی').replace(/ك/g, 'ک').replace(/[\u200c\u200f]/g, ' ').replace(/\s+/g, ' ').trim();
const gallery = document.querySelector('[data-gallery]');
if (gallery) {
  const input = gallery.querySelector('#gallery-search');
  const searchForm = gallery.querySelector('.gallery-search');
  const cards = [...gallery.querySelectorAll('[data-art-card]')];
  const filters = [...gallery.querySelectorAll('[data-filter]')];
  let group = gallery.dataset.initialGroup;
  const render = (updateUrl = false) => {
    const words = normalize(input.value).split(' ').filter(Boolean);
    let count = 0;
    for (const card of cards) {
      const matches = (group === 'all' || card.dataset.group === group) && words.every((word) => normalize(card.dataset.search).includes(word));
      card.hidden = !matches;
      if (matches) count += 1;
    }
    for (const filter of filters) {
      const selected = filter.dataset.filter === group;
      filter.classList.toggle('selected', selected);
      filter.setAttribute('aria-pressed', String(selected));
    }
    gallery.querySelector('[data-empty-gallery]').hidden = count !== 0;
    gallery.querySelector('[data-results-count]').textContent = `${count.toLocaleString('fa-IR')} ایده برای الهام گرفتن`;
    searchForm.elements.group.value = group;
    if (updateUrl) {
      const url = new URL(window.location.href);
      if (group === 'all') url.searchParams.delete('group'); else url.searchParams.set('group', group);
      if (input.value.trim()) url.searchParams.set('q', input.value.trim()); else url.searchParams.delete('q');
      window.history.replaceState({}, '', url);
    }
  };
  filters.forEach((filter) => filter.addEventListener('click', (event) => {
    event.preventDefault();
    group = filter.dataset.filter;
    render(true);
  }));
  input.addEventListener('input', () => render(true));
  searchForm.addEventListener('submit', (event) => { event.preventDefault(); render(true); });
  gallery.querySelector('[data-reset-gallery]').addEventListener('click', (event) => {
    event.preventDefault();
    input.value = '';
    group = 'all';
    render(true);
    input.focus();
  });
  render();
}

const faqSearch = document.querySelector('[data-faq-search]');
if (faqSearch) {
  const input = faqSearch.querySelector('#faq-search');
  const questions = [...faqSearch.querySelectorAll('.faq-item')];
  input.addEventListener('input', () => {
    const words = normalize(input.value).split(' ').filter(Boolean);
    let count = 0;
    for (const question of questions) {
      const matches = words.every((word) => normalize(question.textContent).includes(word));
      question.hidden = !matches;
      if (matches) count += 1;
    }
    faqSearch.querySelector('[data-faq-empty]').hidden = count !== 0;
  });
}

const homeFaqItems = document.querySelectorAll('.home-faq .faq-item');
if (homeFaqItems.length && typeof Element.prototype.animate === 'function') {
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  for (const item of homeFaqItems) {
    let animation;
    let expanded = item.open;

    item.querySelector('summary').addEventListener('click', (event) => {
      if (event.defaultPrevented || (reducedMotion.matches && !animation)) return;
      event.preventDefault();

      const start = item.getBoundingClientRect().height;
      expanded = !(animation ? expanded : item.open);
      animation?.cancel();
      item.open = expanded;
      const end = item.getBoundingClientRect().height;

      if (reducedMotion.matches || start === end) {
        animation = undefined;
        delete item.dataset.faqMotion;
        return;
      }

      // Keep native details content visible while the closing transition runs.
      item.open = true;
      item.dataset.faqMotion = expanded ? 'opening' : 'closing';
      const transition = item.animate([{height: `${start}px`}, {height: `${end}px`}], {
        duration: expanded ? 300 : 250,
        easing: 'cubic-bezier(.22, .61, .36, 1)',
      });
      animation = transition;
      transition.onfinish = () => {
        if (animation !== transition) return;
        item.open = expanded;
        animation = undefined;
        delete item.dataset.faqMotion;
      };
    });
  }
}
