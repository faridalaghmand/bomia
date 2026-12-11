document.querySelectorAll('.password-toggle').forEach((button) => {
  button.addEventListener('click', () => {
    const input = button.parentElement.querySelector('input');
    const visible = input.type === 'password';
    input.type = visible ? 'text' : 'password';
    button.setAttribute('aria-pressed', String(visible));
    const label = button.dataset.fieldLabel || 'رمز عبور';
    button.setAttribute('aria-label', `${visible ? 'پنهان کردن' : 'نمایش'} ${label}`);
  });
});

const botPanel = document.querySelector('[data-bot-status]');
if (botPanel) {
  const query = (selector) => botPanel.querySelector(selector);
  const formatDate = (value) => {
    if (!value) return 'هنوز متصل نشده';
    return new Intl.DateTimeFormat('fa-IR', {
      dateStyle: 'short', timeStyle: 'medium', timeZone: 'Asia/Tehran',
    }).format(new Date(value));
  };
  const initialTime = query('[data-last-success] time');
  if (initialTime) query('[data-last-success]').textContent = formatDate(initialTime.dateTime);

  const updateStatus = async () => {
    if (document.hidden) return;
    try {
      const response = await fetch(botPanel.dataset.botStatus, {
        headers: {Accept: 'application/json'}, signal: AbortSignal.timeout(10000),
      });
      if (response.redirected) {
        window.location.assign(response.url);
        return;
      }
      if (!response.ok) throw new Error('status unavailable');
      const status = await response.json();
      query('.bot-live-state').dataset.state = status.state;
      query('[data-status-label]').textContent = status.label;
      query('[data-status-caption]').textContent = status.name || 'اولین قدم، ذخیره مشخصات ربات است.';
      query('[data-bot-username]').textContent = status.username ? `@${status.username}` : '—';
      query('[data-bot-id]').textContent = status.bot_id || '—';
      query('[data-last-success]').textContent = formatDate(status.last_success);
      query('[data-runtime-error]').textContent = status.last_error;
      query('[data-runtime-error]').hidden = !status.last_error;
      query('[data-start-bot]').disabled = !status.configured || status.active;
      query('[data-stop-bot]').disabled = !status.active || status.state === 'stopping';
      query('[data-settings-fields]').disabled = status.active;
      query('[data-running-note]').hidden = !status.active;
      query('[data-token-saved]').hidden = !status.configured;
      query('[data-status-refresh]').textContent = 'وضعیت هر ۳ ثانیه تازه می‌شود.';
    } catch {
      query('[data-status-refresh]').textContent = 'وضعیت تازه نشد؛ اتصال به برنامه را بررسی کنید.';
    }
  };
  // Recursive scheduling prevents overlapping status requests on slow connections.
  const refresh = async () => {
    await updateStatus();
    window.setTimeout(refresh, 3000);
  };
  window.setTimeout(refresh, 3000);
  document.querySelectorAll('.bot-actions form, .bot-form').forEach((form) => {
    form.addEventListener('submit', () => {
      const submit = form.querySelector('[type="submit"]');
      if (submit) {
        submit.disabled = true;
        submit.textContent = 'لطفاً صبر کنید…';
      }
    });
  });
}

const welcomeEditor = document.querySelector('[data-welcome-editor]');
if (welcomeEditor) {
  const description = welcomeEditor.querySelector('[data-message-field="description"]');
  const welcome = welcomeEditor.querySelector('[data-message-field="welcome"]');
  const preview = welcomeEditor.querySelector('[data-message-preview]');
  const entryButton = welcomeEditor.querySelector('[data-preview-keyboard]');
  let previewMode = description ? 'description' : 'welcome';
  let showCategories = false;
  const renderMessages = () => {
    for (const field of [description, welcome].filter(Boolean)) {
      const length = Array.from(field.value).length;
      const limit = Number(field.dataset.limit);
      const counter = welcomeEditor.querySelector(`[data-count-for="${field.id}"]`);
      counter.textContent = `${length} / ${limit}`;
      counter.classList.toggle('over-limit', length > limit);
      field.setCustomValidity(length > limit ? `متن نباید بیشتر از ${limit} نویسه باشد.` : '');
    }
    const isDescription = previewMode === 'description';
    const isCategories = !isDescription && showCategories;
    preview.textContent = (isDescription ? description.value : welcome.value) ||
      (isDescription ? 'متن معرفی ربات اینجا نمایش داده می‌شود.' : 'پیام خوش‌آمدگویی اینجا نمایش داده می‌شود.');
    welcomeEditor.querySelector('[data-description-title]').hidden = !isDescription;
    welcomeEditor.querySelector('[data-preview-start]').hidden = !isDescription;
    entryButton.hidden = isDescription;
    entryButton.textContent = isCategories ? '↩️ بازگشت به خوش‌آمدگویی' : entryButton.dataset.entryLabel;
    welcomeEditor.querySelector('[data-welcome-time]').hidden = isDescription;
    preview.closest('.telegram-preview-chat').hidden = isCategories;
    welcomeEditor.querySelector('[data-preview-followup]').hidden = !isCategories;
  };
  entryButton.addEventListener('click', () => {
    showCategories = !showCategories;
    renderMessages();
  });
  for (const field of [description, welcome].filter(Boolean)) field.addEventListener('input', renderMessages);
  welcomeEditor.querySelectorAll('[data-preview-mode]').forEach((button) => {
    button.addEventListener('click', () => {
      previewMode = button.dataset.previewMode;
      showCategories = false;
      welcomeEditor.querySelectorAll('[data-preview-mode]').forEach((item) => {
        item.setAttribute('aria-pressed', String(item === button));
      });
      renderMessages();
    });
  });
  welcomeEditor.querySelector('[data-message-example]').addEventListener('click', () => {
    if (description) description.value = '🎨 به بومیا خوش آمدید!\n\nاینجا شروع یک تجربه تازه با عکس‌های شماست.\n\nبرای شروع، دکمه Start پایین صفحه را بزنید.';
    welcome.value = welcomeEditor.dataset.welcomeExample;
    showCategories = false;
    renderMessages();
  });
  welcomeEditor.querySelector('form').addEventListener('submit', (event) => {
    renderMessages();
    if (!event.currentTarget.reportValidity()) {
      event.preventDefault();
      return;
    }
    const submit = event.currentTarget.querySelector('[type="submit"]');
    submit.disabled = true;
    submit.textContent = 'در حال ذخیره…';
  });
  renderMessages();
}

const categoryForm = document.querySelector('[data-category-form]');
const categoryPreview = document.querySelector('[data-category-catalog]');
if (categoryForm && categoryPreview) {
  const catalog = JSON.parse(categoryPreview.dataset.categoryCatalog);
  const grid = categoryPreview.querySelector('[data-category-grid]');
  const response = categoryPreview.querySelector('[data-category-response]');
  const promptEditor = categoryPreview.querySelector('[data-style-prompt-form]');
  const savedPrompts = JSON.parse(promptEditor?.dataset.prompts || '{}');
  const categoryPromptSlot = categoryForm.querySelector('[data-category-prompt-slot]');
  const promptBlock = categoryForm.querySelector('[data-generation-prompt]');
  const photo = categoryPreview.querySelector('[data-category-photo]');
  const uploadPreview = categoryForm.querySelector('[data-upload-preview]');
  const intro = document.querySelector('#menu-intro');
  const field = name => categoryForm.elements.namedItem(name);
  const promptInput = field('generation_prompt');
  let styleId = '';
  let categoryPrompt = promptInput?.value || '';
  const promptDrafts = new Map();
  const original = catalog.find(item => String(item.id)===field('id').value);
  let localImage = '';
  let fileVersion = 0;
  const draft = () => {
    const removed = field('remove_image')?.checked;
    const url = field('image_url').value.trim();
    return {id:field('id').value || 'draft', title:field('title').value.trim(),
      emoji:field('emoji').value.trim(), response_text:field('response_text').value.trim(),
      generation_prompt:styleId ? categoryPrompt : (promptInput?.value || ''),
      image_url:localImage || removed ? '' : url,
      image_file:localImage || removed || url ? '' : (original?.image_file || ''),
      image_data:localImage, parent_id:field('parent_id').value || null,
      sort_order:Number(field('sort_order').value)||0,
      full_width:field('full_width').checked, enabled:field('enabled').checked};
  };
  const initial = JSON.stringify(draft());
  const initialIntro = intro?.value || categoryPreview.dataset.rootIntro;
  let previewParent = categoryPreview.dataset.currentParent || '';
  let currentItems = [];
  const menuImageDrafts = new Map();
  const categoryById = new Map(catalog.map(item => [String(item.id), item]));
  const parentKey = item => String(item.parent_id ?? '');
  const parentsWithChildren = new Set(catalog.map(parentKey));
  const isFinalOption = item => item.parent_id != null && !item.shortcut_target_id && !parentsWithChildren.has(String(item.id));
  const canEditCategoryPrompt = () => Boolean(field('parent_id').value)
    && (!original || (!original.shortcut_target_id && !parentsWithChildren.has(String(original.id))));
  const label = item => `${item.emoji} ${item.title}`.trim();
  const reply = item => {
    const hasChoices = catalog.some(child => child.enabled && parentKey(child) === String(item.id));
    const text = item.response_text || (hasChoices ? 'برای شروع، یکی از سبک‌های زیر رو انتخاب کن و عکست رو بفرست. ✨' : '');
    return text ? `${label(item)}\n\n${text}` : label(item);
  };
  const imageSource = item => item?.image_data || (item?.image_file
    ? categoryPreview.dataset.imageTemplate.replace('__file__',encodeURIComponent(item.image_file)) : '');
  function showImage(element,src) {
    element.hidden=!src;
    if(src) element.src=src; else element.removeAttribute('src');
  }
  function showPromptEditor(current) {
    if (!promptEditor || !promptInput) return;
    const saved = categoryById.get(String(current?.id));
    const next = saved && String(saved.id) !== field('id').value && isFinalOption(saved)
      ? String(saved.id) : '';
    if (next !== styleId) {
      if (styleId) promptDrafts.set(styleId, promptInput.value);
      else categoryPrompt = promptInput.value;
      styleId = next;
      if (styleId) {
        promptEditor.querySelector('[data-style-prompt-slot]').append(promptBlock);
        promptEditor.querySelector('[data-style-prompt-title]').textContent = `پرامپت ${saved.title}`;
        promptInput.value = promptDrafts.get(styleId) ?? savedPrompts[styleId] ?? '';
      } else {
        categoryPromptSlot.append(promptBlock);
        promptInput.value = categoryPrompt;
      }
      promptEditor.querySelector('[data-style-prompt-status]').textContent = '';
    }
    promptEditor.hidden = !styleId;
    promptBlock.hidden = !styleId && !canEditCategoryPrompt();
    promptInput.disabled = promptBlock.hidden;
  }
  promptEditor?.addEventListener('submit', async event => {
    event.preventDefault();
    if (!styleId) return;
    const id = styleId;
    const submitted = promptInput.value;
    const body = new FormData(promptEditor);
    body.set('previous', savedPrompts[id] || '');
    const status = promptEditor.querySelector('[data-style-prompt-status]');
    const button = promptEditor.querySelector('[data-style-prompt-save]');
    button.disabled = true;
    status.textContent = 'در حال ذخیره…';
    const failed = 'ذخیره انجام نشد. صفحه را تازه کنید یا دوباره تلاش کنید.';
    try {
      const url = promptEditor.dataset.saveTemplate.replace('/0/prompt', `/${id}/prompt`);
      const response = await fetch(url, {method:'POST', body, headers:{Accept:'application/json'}});
      const data = response.redirected ? {} : await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) {
        if (styleId === id) status.textContent = response.redirected
          ? 'نشست پنل پایان یافته است. دوباره وارد شوید.' : (data.message || failed);
        return;
      }
      savedPrompts[id] = data.prompt;
      if (promptDrafts.get(id) === submitted) promptDrafts.delete(id);
      if (styleId === id) {
        if (promptInput.value === submitted) promptInput.value = data.prompt;
        status.textContent = 'پرامپت ذخیره شد.';
      }
    } catch {
      if (styleId === id) status.textContent = failed;
    } finally {
      button.disabled = false;
    }
  });
  categoryForm.addEventListener('formdata', event => {
    if (styleId && canEditCategoryPrompt()) {
      event.formData.set('generation_prompt', categoryPrompt);
    }
  });
  function renderCategoryPreview() {
    const edited = draft();
    currentItems = catalog.filter(item => String(item.id)!==String(edited.id));
    if (edited.title) currentItems.push(edited);
    currentItems = currentItems.map(item => menuImageDrafts.has(String(item.id))
      ? {...item, image_data:menuImageDrafts.get(String(item.id)), image_url:''} : item);
    let current = currentItems.find(item => String(item.id)===previewParent);
    if (previewParent && previewParent!=='welcome' && !current) { previewParent=''; current=null; }
    const welcome = previewParent==='welcome';
    const active = welcome ? [] : currentItems.filter(item => item.enabled && parentKey(item)===previewParent)
      .sort((a,b)=>a.sort_order-b.sort_order || (Number(a.id)||1e9)-(Number(b.id)||1e9));
    const rows=[];
    let pending=[];
    for (const item of active) {
      if (item.full_width) { if(pending.length) rows.push(pending); pending=[]; rows.push([item]); }
      else { pending.push(item); if(pending.length===2) {rows.push(pending); pending=[];} }
    }
    if(pending.length) rows.push(pending);
    const content=document.createDocumentFragment();
    for(const row of rows) {
      const element=document.createElement('div');
      element.className='category-button-row'+(row[0].full_width?' full':'');
      for(const item of row) {
        const button=document.createElement('button'); button.type='button';
        button.dataset.categoryId=String(item.id); button.textContent=label(item);
        element.append(button);
      }
      content.append(element);
    }
    const row=document.createElement('div'); row.className='category-button-row full';
    const button=document.createElement('button'); button.type='button';
    button.dataset.previewBack=welcome?'':current?parentKey(current):'welcome';
    button.textContent=welcome?'🎨 ساخت تصویر':'↩️ بازگشت';
    row.append(button); content.append(row);
    grid.replaceChildren(content);
    categoryPreview.querySelector('[data-category-count]').textContent=`${active.length} دکمه فعال`;
    categoryPreview.querySelector('[data-category-intro]').textContent=welcome?categoryPreview.dataset.welcome:current?reply(current):(intro?.value || categoryPreview.dataset.rootIntro);
    showImage(photo,imageSource(current));
    showImage(uploadPreview,imageSource(edited));
    response.hidden=!current?.image_url;
    response.textContent=current?.image_url?`تصویر این مرحله در تلگرام: ${current.image_url}`:'';
    showPromptEditor(current);
    const dirty=initial!==JSON.stringify(edited)||(intro?.value || categoryPreview.dataset.rootIntro)!==initialIntro;
    categoryPreview.querySelector('[data-category-preview-status]').textContent=dirty
      ?'پیش‌نمایش تغییرات ذخیره‌نشده · برای اعمال در ربات، ذخیره کنید.'
      :'با زدن دکمه‌ها، مسیر دسته‌ها در فرم هم‌زمان تغییر می‌کند. پیام‌های قبلی در تلگرام باقی می‌مانند.';
  }
  categoryPreview.addEventListener('category-menu-image-preview',event=>{
    const {id,src,activate}=event.detail;
    if(src) menuImageDrafts.set(String(id),src); else menuImageDrafts.delete(String(id));
    if(activate) previewParent=String(id);
    renderCategoryPreview();
  });
  categoryPreview.addEventListener('category-menu-image-saved',event=>{
    const saved=event.detail;
    const item=catalog.find(item=>String(item.id)===String(saved.id));
    if(item) Object.assign(item,{image_file:saved.image_file,image_url:saved.image_url});
    menuImageDrafts.delete(String(saved.id));
    renderCategoryPreview();
  });
  field('image').addEventListener('change',()=>{
    const version=++fileVersion;
    const file=field('image').files[0]; localImage='';
    field('image').setCustomValidity('');
    if(!file) {renderCategoryPreview(); return;}
    if(file.size>5*1024*1024) {
      field('image').setCustomValidity('حجم تصویر باید حداکثر ۵ مگابایت باشد.');
      field('image').reportValidity(); renderCategoryPreview(); return;
    }
    const reader=new FileReader();
    reader.addEventListener('load',()=>{
      if(version!==fileVersion) return;
      localImage=String(reader.result);
      if(field('remove_image')) field('remove_image').checked=false;
      previewParent=String(draft().id);
      renderCategoryPreview();
    });
    reader.readAsDataURL(file);
  });
  grid.addEventListener('click',event=>{
    const button=event.target.closest('button'); if(!button) return;
    if(button.hasAttribute('data-preview-back')) previewParent=button.dataset.previewBack;
    else if(button.dataset.categoryId) previewParent=button.dataset.categoryId;
    else return;
    // Share the path before redrawing, so the form and preview move together.
    // The picker selects the deepest permitted parent (a final style cannot
    // itself be a parent, and an edited node cannot be moved into its subtree).
    const path=[];
    const seen=new Set();
    let node=currentItems.find(item=>String(item.id)===previewParent);
    while(node && !seen.has(String(node.id))) {
      seen.add(String(node.id));
      path.unshift(String(node.id));
      node=currentItems.find(item=>String(item.id)===parentKey(node));
    }
    categoryForm.querySelector('[data-parent-picker]')?.dispatchEvent(
      new CustomEvent('category-preview-navigate',{detail:{path}}));
    renderCategoryPreview();
  });
  categoryForm.addEventListener('change',event=>{
    if(event.target.name==='parent_id') {previewParent=field('parent_id').value; renderCategoryPreview();}
  });
  categoryForm.addEventListener('input',renderCategoryPreview);
  categoryForm.addEventListener('change',renderCategoryPreview);
  intro?.addEventListener('input',renderCategoryPreview);
  renderCategoryPreview();
}

const composeForm = document.querySelector('[data-compose-form]');
if (composeForm) {
  const audience = composeForm.querySelector('[name="audience"]');
  const text = composeForm.querySelector('[name="text"]');
  const target = composeForm.querySelector('[data-single-target]');
  const confirmation = composeForm.querySelector('[data-broadcast-confirm]');
  const renderComposer = () => {
    const single = audience.value === 'single';
    target.hidden = !single;
    target.querySelector('input').required = single;
    confirmation.hidden = single;
    confirmation.querySelector('input').required = !single;
    const length = Array.from(text.value).length;
    composeForm.querySelector('[data-compose-counter]').textContent = `${length} / 4096`;
    text.setCustomValidity(length > 4096 ? 'متن پیام نباید بیشتر از ۴۰۹۶ نویسه باشد.' : '');
  };
  audience.addEventListener('change', renderComposer);
  text.addEventListener('input', renderComposer);
  composeForm.addEventListener('submit', (event) => {
    renderComposer();
    if (!composeForm.reportValidity()) { event.preventDefault(); return; }
    const button = composeForm.querySelector('[type="submit"]');
    button.disabled = true;
    button.textContent = 'در حال ثبت پیام…';
  });
  renderComposer();
}

const jobProgress = document.querySelector('[data-job-progress]');
if (jobProgress && jobProgress.dataset.done !== 'yes') {
  const refreshJob = async () => {
    try {
      if (!document.hidden) {
        const response = await fetch(jobProgress.dataset.jobProgress, {headers:{Accept:'application/json'}, signal:AbortSignal.timeout(10000)});
        if (response.redirected) { window.location.assign(response.url); return; }
        if (!response.ok) throw new Error('unavailable');
        const job = await response.json();
        jobProgress.querySelectorAll('[data-job-count]').forEach((item) => { item.textContent = job[item.dataset.jobCount]; });
        jobProgress.querySelector('progress').value = job.sent + job.failed + job.unknown + (job.cancelled || 0);
        if (job.done) { window.location.reload(); return; }
        jobProgress.querySelector('[data-job-refresh]').textContent = 'وضعیت هر ۲ ثانیه تازه می‌شود.';
      }
    } catch {
      jobProgress.querySelector('[data-job-refresh]').textContent = 'اتصال به پنل برقرار نشد؛ دوباره تلاش می‌کنیم.';
    }
    window.setTimeout(refreshJob, 2000);
  };
  window.setTimeout(refreshJob, 1000);
}

const usersLive = document.querySelector('[data-users-live]');
if (usersLive) {
  const select = (selector) => usersLive.querySelector(selector);
  const create = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  };
  const formatSync = (value) => {
    if (!value || !Number.isFinite(new Date(value).getTime())) return 'هنوز متصل نشده';
    return new Intl.DateTimeFormat('fa-IR', {dateStyle:'short',timeStyle:'medium',timeZone:'Asia/Tehran'}).format(new Date(value));
  };
  const formatCredit = (value) => new Intl.NumberFormat('fa-IR').format(value);
  const sync = select('[data-users-last-sync]');
  sync.textContent = formatSync(sync.textContent);
  let lastRows = '';
  const refreshUsers = async () => {
    try {
      if (!document.hidden) {
        const response = await fetch(usersLive.dataset.usersLive, {headers:{Accept:'application/json'},signal:AbortSignal.timeout(10000)});
        if (response.redirected) { window.location.assign(response.url); return; }
        if (!response.ok) throw new Error('unavailable');
        const snapshot = await response.json();
        if (String(snapshot.bot.bot_id || '') !== usersLive.dataset.usersBot) { window.location.reload(); return; }
        usersLive.querySelectorAll('[data-user-stat]').forEach((node) => { node.textContent = snapshot.stats[node.dataset.userStat]; });
        select('[data-credit-requests]').textContent = formatCredit(snapshot.stats.credit_requests);
        select('[data-users-broadcast-count]').textContent = `همه کاربران قابل ارسال (${snapshot.stats.reachable} نفر)`;
        const deleteAll = select('[data-delete-all]');
        if (deleteAll) deleteAll.hidden = !snapshot.stats.telegram_total;
        const bot = snapshot.bot;
        select('[data-users-listener]').classList.toggle('connected', bot.state === 'running');
        select('[data-users-listener-label]').textContent = bot.label;
        select('[data-users-start]').disabled = bot.active || !bot.configured;
        const notes = {
          running:'کاربران جدید به‌صورت خودکار در فهرست ثبت می‌شوند.',
          starting:'در حال اتصال به تلگرام و دریافت پیام‌های جدید…',
          reconnecting:'ارتباط با تلگرام قطع شده؛ ربات برای اتصال دوباره تلاش می‌کند.',
          unconfigured:'ابتدا توکن ربات را در تنظیمات ذخیره کنید.',
        };
        select('[data-users-listener-note]').textContent = notes[bot.state] || bot.last_error || 'دریافت کاربران جدید متوقف است؛ ربات را راه‌اندازی کنید.';
        sync.textContent = formatSync(bot.last_success);
        const directory = snapshot.directory;
        const serialized = JSON.stringify(directory.rows);
        if (serialized !== lastRows) {
          const rows = document.createDocumentFragment();
          for (const user of directory.rows) {
            const row = create('tr');
            const person = create('td');
            person.append(create('strong', `${user.first_name} ${user.last_name}`.trim() || (user.chat_id ? 'بدون نام' : 'کاربر وب‌سایت')));
            if (user.username) {
              const username = create('small', `@${user.username}`);
              username.dir = 'ltr';
              person.append(username);
            }
            if (user.phone) {
              const phone = create('small', user.phone.replace(/[0-9]/g, digit => '۰۱۲۳۴۵۶۷۸۹'[Number(digit)]));
              phone.dir = 'ltr';
              person.append(phone);
            }
            const source = create('td');
            const sourceLabels = {web:'وب‌سایت',telegram:'تلگرام',linked:'وب‌سایت و تلگرام'};
            source.append(create('span', sourceLabels[user.source], `badge ${user.source === 'linked' ? 'badge-purple' : 'badge-neutral'}`));
            const id = create('td');
            id.append(create('bdi', user.chat_id || '—'));
            const state = create('td');
            if (user.chat_id) {
              state.append(create('span', user.blocked ? 'مسدود / غیرفعال' : 'قابل ارسال', `badge ${user.blocked ? 'badge-neutral' : 'badge-green'}`));
            } else {
              state.textContent = '—';
            }
            const credit = create('td');
            const balance = `${formatCredit(user.credit_balance)} اعتبار`;
            if (user.credits_url) {
              const wallet = create('a', balance, 'row-message-link');
              wallet.href = user.credits_url;
              credit.append(wallet);
            } else {
              credit.textContent = balance;
            }
            if (user.credit_requested && user.chat_id) credit.append(create('small', 'درخواست شارژ', 'badge badge-purple'));
            const images = create('td');
            const imageHistory = create('a', 'دیدن تصاویر', 'row-message-link');
            imageHistory.href = user.images_url;
            images.append(imageHistory);
            const action = create('td');
            if (user.message_url) {
              const actions = create('div', undefined, 'user-row-actions');
              const link = create('a', 'ارسال پیام ←', 'row-message-link');
              link.href = user.message_url;
              const remove = create('a','حذف','user-delete-link');
              remove.href = user.delete_url;
              actions.append(link, remove);
              action.append(actions);
            } else {
              action.textContent = '—';
            }
            row.append(person,source,id,create('td',user.joined_display),create('td',user.seen_display),state,credit,images,action);
            rows.append(row);
          }
          if (!directory.rows.length) {
            const row = create('tr');
            const empty = create('td', undefined, 'empty-users');
            empty.colSpan = 9;
            empty.append(create('strong','کاربری در این فهرست پیدا نشد.'));
            row.append(empty);
            rows.append(row);
          }
          select('[data-users-rows]').replaceChildren(rows);
          lastRows = serialized;
        }
        select('[data-users-summary]').textContent = `${directory.total} کاربر · صفحه ${directory.page} از ${directory.pages}`;
        const pages = document.createDocumentFragment();
        for (const [url,label] of [[directory.previous_url,'صفحه قبل'],[directory.next_url,'صفحه بعد']]) {
          if (url) { const link=create('a',label); link.href=url; pages.append(link); }
        }
        select('[data-users-pages]').replaceChildren(pages);
        select('[data-users-refresh]').textContent = 'فهرست و تعداد کاربران هر ۳ ثانیه تازه می‌شوند.';
      }
    } catch {
      select('[data-users-refresh]').textContent = 'فهرست تازه نشد؛ اتصال به پنل را بررسی کنید.';
    }
    window.setTimeout(refreshUsers,3000);
  };
  window.setTimeout(refreshUsers,1000);
}
