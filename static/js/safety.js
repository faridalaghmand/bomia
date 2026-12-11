const safetyForm=document.querySelector('[data-safety-form]');
if(safetyForm){
  const reviewFields = safetyForm.querySelector('[data-review-fields]');
  function updateSelection(){
    for(const input of safetyForm.querySelectorAll('input[name=modules]')){
      const card=safetyForm.querySelector(`[data-module-card="${input.value}"]`);
      card.classList.toggle('is-disabled',!input.checked);
      card.querySelector('[data-module-state]').textContent=input.checked?'در مسیر بررسی':'خارج از مسیر';
      safetyForm.querySelector(`[data-flow="${input.value}"]`).classList.toggle('is-disabled',!input.checked);
      const reviewField = safetyForm.querySelector(`[data-review-field="${input.value}"]`);
      if (reviewField) {
        reviewField.hidden = !input.checked;
        reviewField.querySelector('select').disabled = !input.checked;
      }
    }
    reviewFields.hidden = !reviewFields.querySelector('select:enabled');
    const count=safetyForm.querySelectorAll('input[name=modules]:checked').length;
    safetyForm.querySelector('[data-selection-note]').textContent=count?
      'انتخاب‌ها در پیش‌نمایش به‌روز شدند. برای اعمال در این محیط، ذخیره کنید. آزمایش با انتخاب‌های فعلی فرم انجام می‌شود.':
      'هیچ ماژولی انتخاب نشده است. آزمایش، نتیجه «اجرا نشد» خواهد داشت.';
  }
  safetyForm.addEventListener('change', event => {
    if (event.target.name === 'modules') updateSelection();
    if (event.target.name === 'image') {
      for (const select of reviewFields.querySelectorAll('select')) select.selectedIndex = 0;
    }
  });
  updateSelection();
}
const safetyResult = document.querySelector('[data-safety-result]');
if (safetyResult) {
  safetyResult.focus({preventScroll: true});
  safetyResult.scrollIntoView({block: 'start', behavior: 'instant'});
}
