// Each dropdown contains only the children of the preceding selection.
const parentPicker = document.querySelector('[data-parent-picker]');
if (parentPicker) {
  const groups = JSON.parse(parentPicker.dataset.parentGroups);
  const rootSelect = parentPicker.querySelector('[data-parent-root]');
  const childSelect = parentPicker.querySelector('[data-parent-child]');
  const parentField = parentPicker.querySelector('[name="parent_id"]');
  const childHelp = parentPicker.querySelector('[data-parent-child-help]');
  const selectedRoot = () => groups.find(group => String(group.id) === rootSelect.value);
  const selectedChild = group => group?.children.find(child => String(child.id) === childSelect.value);

  function updateSelection(notify = true) {
    const group = selectedRoot();
    const child = selectedChild(group);
    const selected = child || group;
    parentField.value = selected ? String(selected.id) : '';
    parentPicker.querySelector('[data-parent-selection]').textContent = selected?.path_label || 'منوی اصلی';
    const level = child ? '۳' : group ? '۲' : '۱';
    parentPicker.querySelector('[data-parent-level]').textContent = `این گزینه در سطح ${level} قرار می‌گیرد.`;
    if (notify) parentField.dispatchEvent(new Event('change', {bubbles:true}));
  }

  function refreshChildren(preserve = false) {
    const previous = preserve ? childSelect.value : '';
    const group = selectedRoot();
    const placeholder = document.createElement('option');
    placeholder.value = '';
    placeholder.textContent = group ? 'بدون زیردسته — زیرمجموعه مستقیم دسته اصلی' : 'ابتدا دسته اصلی را انتخاب کنید';
    childSelect.replaceChildren(placeholder);
    for (const child of group?.children || []) {
      const option = document.createElement('option');
      option.value = String(child.id);
      option.textContent = `${child.emoji} ${child.title}${child.enabled ? '' : ' (پنهان)'}`.trim();
      childSelect.append(option);
    }
    childSelect.value = group?.children.some(child => String(child.id) === previous) ? previous : '';
    childSelect.disabled = !group?.children.length;
    childHelp.textContent = !group
      ? 'با انتخاب دسته اصلی، زیردسته‌های همان دسته در این فهرست نمایش داده می‌شوند.'
      : !group.children.length
        ? 'این دسته زیردسته قابل انتخاب ندارد؛ گزینه مستقیماً زیر آن قرار می‌گیرد.'
        : 'فقط زیردسته‌های دسته اصلی انتخاب‌شده نمایش داده می‌شوند.';
  }

  rootSelect.addEventListener('change', () => {refreshChildren(); updateSelection();});
  childSelect.addEventListener('change', () => updateSelection());
  parentPicker.addEventListener('category-preview-navigate', event => {
    const path = Array.isArray(event.detail?.path) ? event.detail.path.map(String) : [];
    let selection = null;
    for (const id of path) {
      for (const group of groups) {
        if (String(group.id) === id) selection = {group, child:null};
        const child = group.children.find(item => String(item.id) === id);
        if (child) selection = {group, child};
      }
    }
    rootSelect.value = selection ? String(selection.group.id) : '';
    refreshChildren();
    childSelect.value = selection?.child ? String(selection.child.id) : '';
    // Do not emit another form-change event: it would send the preview back
    // to this parent when the user is viewing a final style or welcome page.
    updateSelection(false);
  });
  refreshChildren(true);
  updateSelection(false);
}
