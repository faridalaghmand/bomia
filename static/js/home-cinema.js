const cinema = document.querySelector('[data-home-cinema]');

if (cinema) {
  const tabs = [...cinema.querySelectorAll('[data-cinema-tab]')];
  const panels = [...cinema.querySelectorAll('[data-cinema-panel]')];
  cinema.querySelector('[data-cinema-tabs]').setAttribute('role', 'tablist');
  cinema.querySelector('[data-cinema-tabs]').setAttribute('aria-label', 'نمونه‌های قاب سینمایی');

  function showScene(index) {
    tabs.forEach((tab, position) => {
      const selected = position === index;
      tab.tabIndex = selected ? 0 : -1;
      tab.setAttribute('aria-selected', String(selected));
      panels[position].hidden = !selected;
    });
  }

  tabs.forEach((tab, index) => {
    const panel = panels[index];
    tab.setAttribute('role', 'tab');
    tab.setAttribute('aria-controls', panel.id);
    panel.setAttribute('role', 'tabpanel');
    panel.setAttribute('aria-labelledby', tab.id);
    panel.tabIndex = 0;

    tab.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
      event.preventDefault();
      showScene(index);
    });

    tab.addEventListener('keydown', event => {
      let next;
      switch (event.key) {
        case 'ArrowLeft': next = (index + 1) % tabs.length; break;
        case 'ArrowRight': next = (index + tabs.length - 1) % tabs.length; break;
        case 'Home': next = 0; break;
        case 'End': next = tabs.length - 1; break;
        case ' ': next = index; break;
        default: return;
      }
      event.preventDefault();
      showScene(next);
      tabs[next].focus();
    });
  });

  showScene(0);
}
