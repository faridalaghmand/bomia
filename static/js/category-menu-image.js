// This editor changes the existing selected menu, independently of a new item.
const menuImageForm = document.querySelector('[data-menu-image-form]');
if (menuImageForm) {
  const editor = document.querySelector('[data-category-form]');
  const preview = document.querySelector('[data-category-catalog]');
  const catalog = JSON.parse(preview.dataset.categoryCatalog);
  const input = menuImageForm.elements.namedItem('image');
  const targetField = menuImageForm.elements.namedItem('category_id');
  const save = menuImageForm.querySelector('[data-menu-image-save]');
  const remove = menuImageForm.querySelector('[data-menu-image-remove]');
  const status = menuImageForm.querySelector('[data-menu-image-status]');
  const pasteArea = menuImageForm.querySelector('[data-menu-image-paste]');
  const drafts = new Map();
  const readVersions = new Map();
  let target = '';
  let saving = false;
  const itemFor = id => catalog.find(item => String(item.id) === id);
  const emit = (name, detail) => preview.dispatchEvent(new CustomEvent(name, {detail}));
  function pathFor(item) {
    const names = [], seen = new Set();
    while (item && !seen.has(item.id)) {
      seen.add(item.id); names.unshift(item.title);
      item = itemFor(String(item.parent_id));
    }
    return names.join(' / ');
  }
  function renderControls() {
    const item = itemFor(target), draft = drafts.get(target);
    targetField.value = target;
    menuImageForm.querySelector('[data-menu-image-path]').textContent = item
      ? pathFor(item) : 'ابتدا دسته اصلی و زیردسته را انتخاب کنید.';
    menuImageForm.querySelector('[data-menu-image-filename]').textContent = draft ? (draft.file.name || 'clipboard-image.png') : '';
    input.disabled = !item || saving;
    pasteArea.setAttribute('aria-disabled', String(!item || saving));
    save.disabled = !item || !draft?.src || saving;
    remove.hidden = !item || !(item.image_file || item.image_url || draft);
    remove.disabled = saving;
  }
  function setTarget() {
    const next = editor.elements.namedItem('parent_id').value;
    if (next !== target) {
      target = next; input.value = ''; status.textContent = '';
    }
    renderControls();
  }
  function attachImage(file) {
    const id = target;
    if (!itemFor(id) || !file || saving) return;
    const version = (readVersions.get(id) || 0) + 1;
    readVersions.set(id, version);
    drafts.delete(id);
    emit('category-menu-image-preview', {id,src:null,activate:false});
    if (file.size > 5 * 1024 * 1024 || (file.type && !['image/jpeg','image/png','image/webp'].includes(file.type))) {
      status.textContent = 'یک تصویر JPG، PNG یا WebP تا ۵ مگابایت انتخاب کنید.';
      input.value = ''; renderControls(); return;
    }
    const reader = new FileReader();
    status.textContent = 'در حال آماده‌سازی پیش‌نمایش…';
    reader.addEventListener('load', () => {
      if (readVersions.get(id) !== version) return;
      const src = String(reader.result);
      drafts.set(id, {file,src});
      emit('category-menu-image-preview', {id,src,activate:target === id});
      if (target === id) status.textContent = 'پیش‌نمایش آماده است؛ برای نمایش در ربات، «ذخیره تصویر همین منو» را بزنید.';
      renderControls();
    });
    reader.addEventListener('error', () => {
      if (readVersions.get(id) !== version) return;
      if (target === id) status.textContent = 'خواندن تصویر ممکن نشد؛ دوباره انتخاب کنید.';
      renderControls();
    });
    renderControls();
    reader.readAsDataURL(file);
  }
  input.addEventListener('change', () => attachImage(input.files[0]));
  document.addEventListener('paste', event => {
    if (event.defaultPrevented || saving) return;
    // Preserve normal pasting into the separate category text fields.
    const textField = event.target?.closest?.('textarea,input:not([type="file"]),[contenteditable]:not([contenteditable="false"])');
    if (textField && !menuImageForm.contains(textField)) return;
    const clipboard = event.clipboardData;
    const item = Array.from(clipboard?.items || []).find(item => item.kind === 'file' && item.type.startsWith('image/'));
    const image = item?.getAsFile() || Array.from(clipboard?.files || []).find(file => file.type.startsWith('image/'));
    if (!image) return;
    if (!itemFor(target)) {
      status.textContent = 'ابتدا منوی موردنظر را انتخاب کنید و سپس تصویر را بچسبانید.';
      return;
    }
    event.preventDefault();
    input.value = '';
    attachImage(image);
  });
  menuImageForm.addEventListener('submit', async event => {
    event.preventDefault();
    const id = target, draft = drafts.get(id), action = event.submitter?.value || 'save';
    if (saving || !itemFor(id) || (action === 'save' && !draft?.src)) return;
    readVersions.set(id, (readVersions.get(id) || 0) + 1);
    const body = new FormData(menuImageForm);
    body.set('category_id', id); body.set('action', action); body.delete('image');
    if (action === 'save') body.set('image', draft.file, draft.file.name || 'clipboard-image.png');
    saving = true; status.textContent = 'در حال ذخیره تصویر منو…'; renderControls();
    try {
      // Buttons named "action" mask form.action through named DOM access.
      const response = await fetch(menuImageForm.getAttribute('action'), {method:'POST',body,credentials:'same-origin',headers:{Accept:'application/json'}});
      if (!response.headers.get('content-type')?.includes('application/json')) {
        if (response.status === 401 || (response.redirected && response.url?.split('?')[0].endsWith('/admin/login'))) {
          throw new Error('نشست شما پایان یافته است؛ دوباره وارد پنل شوید.');
        }
        if (response.status === 413) throw new Error('تصویر باید حداکثر ۵ مگابایت باشد.');
        if (response.status === 404 || response.status === 405) throw new Error('مسیر ذخیره تصویر در نسخه در حال اجرای سرور در دسترس نیست.');
        throw new Error(`سرور هنگام ذخیره تصویر پاسخ نامعتبر داد (${response.status}). تصویر هنوز ذخیره نشده است.`);
      }
      const result = await response.json();
      if (!response.ok || !result.ok) throw new Error(result.message || 'تصویر ذخیره نشد؛ دوباره تلاش کنید.');
      if (String(result.category?.id) !== id) throw new Error('پاسخ ذخیره معتبر نیست. صفحه را تازه کنید.');
      Object.assign(itemFor(id), {image_file:result.category.image_file,image_url:result.category.image_url});
      drafts.delete(id);
      emit('category-menu-image-saved', result.category);
      if (target === id) {
        input.value = '';
        status.textContent = action === 'remove' ? 'تصویر این منو حذف شد.' : 'تصویر همین منو ذخیره شد و بالای دکمه‌های آن در ربات نمایش داده می‌شود.';
      }
    } catch (error) {
      if (target === id) status.textContent = error.message || 'ارتباط برقرار نشد؛ دوباره تلاش کنید.';
    } finally { saving = false; renderControls(); }
  });
  editor.addEventListener('change', event => {if (event.target.name === 'parent_id') setTarget();});
  editor.querySelector('[data-parent-picker]').addEventListener('category-preview-navigate', setTarget);
  setTarget();
}
