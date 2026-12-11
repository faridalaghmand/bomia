/* Basic consent mode: no Google code or requests until a visitor opts in. */
(() => {
  'use strict';
  const script = document.currentScript;
  const id = script?.dataset.measurementId || '';
  const pageLocation = script?.dataset.pageLocation || '';
  if (!/^G-[A-Z0-9]{4,20}$/.test(id)) return;
  const banner = document.querySelector('[data-analytics-consent]');
  if (!banner) return;
  const storageKey = 'bomia_analytics_consent_v1';
  const duration = 180 * 24 * 60 * 60 * 1000;
  let consent = null;
  let loaded = false;
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey));
    if (saved && Date.now() - saved.time < duration && ['granted', 'denied'].includes(saved.choice)) consent = saved.choice;
  } catch (_) { /* Visitors may disable browser storage. */ }

  const remember = choice => {
    consent = choice;
    try { localStorage.setItem(storageKey, JSON.stringify({choice, time: Date.now()})); } catch (_) {}
  };
  const event = (name, params = {}) => {
    if (consent === 'granted' && loaded && !window['ga-disable-' + id]) window.gtag('event', name, params);
  };
  const load = () => {
    if (loaded || consent !== 'granted') return;
    loaded = true;
    window['ga-disable-' + id] = false;
    window.dataLayer = window.dataLayer || [];
    window.gtag = function () { window.dataLayer.push(arguments); };
    window.gtag('consent', 'default', {analytics_storage:'denied',ad_storage:'denied',ad_user_data:'denied',ad_personalization:'denied'});
    window.gtag('consent', 'update', {analytics_storage:'granted'});
    window.gtag('js', new Date());
    let referrer = '';
    try { referrer = document.referrer ? new URL(document.referrer).origin : ''; } catch (_) {}
    window.gtag('config', id, {page_location:pageLocation,page_referrer:referrer,page_title:document.title,
      allow_google_signals:false,allow_ad_personalization_signals:false,cookie_flags:'SameSite=Lax;Secure'});
    const tag = document.createElement('script');
    tag.async = true;
    tag.src = 'https://www.googletagmanager.com/gtag/js?id=' + encodeURIComponent(id);
    document.head.appendChild(tag);
  };
  document.querySelectorAll('[data-analytics-preferences]').forEach(button => button.addEventListener('click', () => {
    banner.hidden = false;
    document.querySelector('#analytics-consent-title').focus();
  }));
  banner.querySelector('[data-analytics-accept]').addEventListener('click', () => {
    remember('granted'); banner.hidden = true; load();
  });
  banner.querySelector('[data-analytics-deny]').addEventListener('click', () => {
    remember('denied'); banner.hidden = true;
    if (!loaded) return;
    window['ga-disable-' + id] = true;
    const names = document.cookie.split(';').map(c => c.split('=')[0].trim()).filter(n => n === '_ga' || n.startsWith('_ga_'));
    const host = location.hostname;
    const domains = ['', host, '.' + host, '.' + host.replace(/^www\./, '')];
    for (const name of names) for (const domain of domains) {
      document.cookie = name + '=; Max-Age=0; Path=/; SameSite=Lax; Secure' + (domain ? '; Domain=' + domain : '');
    }
    location.reload();
  });

  const groups = {'all':'all','مناسبت‌ها':'occasions','آدم‌ها':'people','محصول':'business','نوستالژی':'nostalgia','پوستر':'posters'};
  const publicPath = pathname => {
    try { return decodeURIComponent(pathname); } catch (_) { return ''; }
  };
  const entryPoint = new URL(pageLocation || location.href, location.origin).pathname.startsWith('/blog/') ? 'article' : 'site';
  document.addEventListener('click', e => {
    const anchor = e.target.closest('a[href]');
    if (!anchor) return;
    let url;
    try { url = new URL(anchor.href, location.href); } catch (_) { return; }
    if (url.hostname === 't.me') {
      event('telegram_click', {link_domain:'t.me'});
    } else if (url.origin === location.origin) {
      const path = publicPath(url.pathname);
      if (path === '/start' || /^\/شروع(?:\/[^/]+|\/ایده\/[^/]+)?\/?$/.test(path)) {
        event('start_click', {entry_point:entryPoint});
      } else {
        const occasion = path.match(/^\/(?:ایده|occasions)\/([\p{L}\p{N}-]+)\/?$/u);
        if (occasion) event('select_content', {content_type:'occasion',item_id:occasion[1]});
      }
    }
    if (anchor.hasAttribute('data-filter')) event('gallery_filter', {category_id:groups[anchor.dataset.filter] || 'all'});
  });
  const search = document.querySelector('[data-gallery] form');
  let searchTimer;
  const searchEvent = () => event('gallery_search', {results_count:document.querySelectorAll('[data-art-card]:not([hidden])').length});
  search?.addEventListener('submit', () => { clearTimeout(searchTimer); searchEvent(); });
  search?.querySelector('input[type=search]')?.addEventListener('input', () => {
    clearTimeout(searchTimer); searchTimer = setTimeout(searchEvent, 1200);
  });
  let scrolled = false;
  window.addEventListener('scroll', () => {
    if (!scrolled && consent === 'granted' && document.documentElement.scrollHeight > innerHeight * 1.5 &&
      (scrollY + innerHeight) / document.documentElement.scrollHeight >= .9) {
      scrolled = true; event('scroll', {percent_scrolled:90});
    }
  }, {passive:true});
  if (consent === 'granted') load(); else if (consent !== 'denied') banner.hidden = false;
})();
