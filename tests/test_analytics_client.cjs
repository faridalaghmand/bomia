const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../static/js/analytics.js'), 'utf8');

function visitor(saved = null, blockedStorage = false, pageLocation = 'https://bomia.ir/gallery') {
  const handlers = {};
  const scripts = [];
  const cookieWrites = [];
  let stored = saved && JSON.stringify({choice:saved,time:Date.now()});
  let reloaded = false;
  const button = name => ({addEventListener:(event, callback) => { handlers[name + ':' + event] = callback; }});
  const banner = {hidden:true, querySelector:selector => button(selector)};
  const document = {
    currentScript:{dataset:{measurementId:'G-1234567890',pageLocation}},
    title:'Bomia gallery',referrer:'https://source.example/private?email=someone@example.com',
    documentElement:{scrollHeight:3000},head:{appendChild:script => scripts.push(script)},
    createElement:() => ({}),
    querySelector:selector => selector === '[data-analytics-consent]' ? banner : selector === '#analytics-consent-title' ? {focus(){}} : null,
    querySelectorAll:selector => selector === '[data-analytics-preferences]' ? [button('preferences')] : [],
    addEventListener:(event, callback) => { handlers['document:' + event] = callback; },
  };
  Object.defineProperty(document, 'cookie', {get:() => '_ga=old; _ga_123=old; bomia_session=private',set:value => cookieWrites.push(value)});
  const window = {addEventListener:(event, callback) => { handlers['window:' + event] = callback; }};
  const context = {window,document,URL,Date,JSON,encodeURIComponent,setTimeout,clearTimeout,
    innerHeight:800,scrollY:0,location:{hostname:'bomia.ir',origin:'https://bomia.ir',href:'https://bomia.ir/gallery?q=private',reload:() => {reloaded=true;}},
    localStorage:{getItem:() => {if(blockedStorage) throw Error('blocked'); return stored;},setItem:(_,value) => {if(blockedStorage) throw Error('blocked');stored=value;}},
  };
  vm.runInNewContext(source, context);
  return {banner,scripts,cookieWrites,window,handlers,
    click:name => handlers[name + ':click'](), stored:() => stored,reloaded:() => reloaded,
    link:href => handlers['document:click']({target:{closest:() => ({href,hasAttribute:() => false})}})};
}

test('no Google request or cookie before a visitor chooses', () => {
  const v=visitor();
  assert.equal(v.banner.hidden,false);
  assert.equal(v.scripts.length,0);
  assert.equal(v.stored(),null);
  v.click('[data-analytics-deny]');
  assert.equal(v.scripts.length,0);
  assert.equal(v.banner.hidden,true);
  assert.equal(JSON.parse(v.stored()).choice,'denied');
});
test('a declined preference survives navigation and can be changed', () => {
  const v=visitor('denied');
  assert.equal(v.banner.hidden,true);
  assert.equal(v.scripts.length,0);
  v.click('preferences');
  assert.equal(v.banner.hidden,false);
});
test('opt-in loads once, sanitizes URLs and records Telegram clicks without query data', () => {
  const v=visitor();
  v.click('[data-analytics-accept]');
  v.click('[data-analytics-accept]');
  assert.equal(v.scripts.length,1);
  assert.match(v.scripts[0].src,/gtag\/js\?id=G-1234567890$/);
  const config=v.window.dataLayer.find(args => args[0]==='config')[2];
  assert.equal(config.page_location,'https://bomia.ir/gallery');
  assert.equal(config.page_referrer,'https://source.example');
  assert.equal(config.allow_google_signals,false);
  v.link('https://t.me/BomiaAIBot?start=private-user-value');
  const event=v.window.dataLayer.find(args => args[0]==='event');
  assert.equal(event[1],'telegram_click');
  assert.equal(JSON.stringify(event).includes('private-user-value'),false);
});
test('withdrawal disables Analytics, clears only its cookies, and reloads cleanly', () => {
  const v=visitor('granted');
  v.click('[data-analytics-deny]');
  assert.equal(v.window['ga-disable-G-1234567890'],true);
  assert.equal(v.reloaded(),true);
  assert.ok(v.cookieWrites.length>0);
  assert.ok(v.cookieWrites.every(value => value.startsWith('_ga')));
  assert.equal(JSON.parse(v.stored()).choice,'denied');
});
test('records canonical Persian Studio and occasion links without query or fragment data', () => {
  const v=visitor('granted', false, 'https://bomia.ir/blog/sample');
  v.link('/شروع');
  v.link('/شروع/پرتره-مجله-ای?q=private#private');
  v.link('/شروع/ایده/عکس-تولد');
  v.link('/start');
  v.link('/ایده/عکس-تولد');
  v.link('https://outside.example/شروع');
  v.link('/%xx');
  const events=Array.from(v.window.dataLayer).filter(args => args[0]==='event').map(args => [args[1], {...args[2]}]);
  assert.deepEqual(events, [
    ['start_click', {entry_point:'article'}],
    ['start_click', {entry_point:'article'}],
    ['start_click', {entry_point:'article'}],
    ['start_click', {entry_point:'article'}],
    ['select_content', {content_type:'occasion', item_id:'عکس-تولد'}],
  ]);
});
test('blocked browser storage does not prevent a choice or site navigation', () => {
  const v=visitor(null,true);
  v.click('[data-analytics-accept]');
  assert.equal(v.scripts.length,1);
});
