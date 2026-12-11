const selectedCategoryDeleteForm = document.querySelector('[data-category-delete-form]');
if (selectedCategoryDeleteForm) {
  const editor = document.querySelector('[data-category-form]');
  const picker = editor.querySelector('[data-parent-picker]');
  const catalog = JSON.parse(document.querySelector('[data-category-catalog]').dataset.categoryCatalog);
  const button = picker.querySelector('[data-category-delete-button]');
  const targetLabel = picker.querySelector('[data-category-delete-target]');
  const help = picker.querySelector('[data-category-delete-help]');
  let selected = null;
  function selectForDeletion(id) {
    selected = catalog.find(item => String(item.id) === String(id)) || null;
    const hasChildren = selected && catalog.some(item => item.parent_id === selected.id);
    button.disabled = !selected || hasChildren;
    button.textContent = selected ? `حذف «${selected.title}»` : 'حذف دکمه انتخاب‌شده';
    targetLabel.textContent = selected ? `${selected.emoji} ${selected.title}`.trim() : 'دکمه‌ای انتخاب نشده است.';
    help.textContent = hasChildren ? 'این دسته زیرمجموعه دارد؛ ابتدا زیرمجموعه‌ها را جابه‌جا یا حذف کنید.'
      : selected ? 'این گزینه با تأیید شما حذف می‌شود.' : 'برای حذف، یک دکمه ذخیره‌شده را از فهرست یا پیش‌نمایش انتخاب کنید.';
    selectedCategoryDeleteForm.setAttribute('action', selectedCategoryDeleteForm.dataset.deleteUrl.replace('/0/delete', `/${selected?.id || 0}/delete`));
  }
  picker.addEventListener('category-preview-navigate', event => {
    // A final style is the actual selected button, even though the parent
    // dropdowns correctly stop at its subcategory.
    selectForDeletion(event.detail?.path?.at(-1) || '');
  });
  editor.addEventListener('change', event => {
    if (event.target.name === 'parent_id') selectForDeletion(event.target.value);
  });
  selectedCategoryDeleteForm.addEventListener('submit', event => {
    if (button.disabled || !selected || !window.confirm(`دکمه «${selected.title}» حذف شود؟`)) event.preventDefault();
  });
  selectForDeletion(editor.elements.namedItem('id').value || editor.elements.namedItem('parent_id').value);
}
