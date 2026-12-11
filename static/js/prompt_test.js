const promptTest = document.querySelector('[data-prompt-test]');
if (promptTest) {
  const form = promptTest.querySelector('form');
  const style = form.elements.namedItem('category_id');
  const prompt = form.elements.namedItem('prompt');
  const previous = form.elements.namedItem('previous_prompt');
  const savedStyles = JSON.parse(promptTest.dataset.styles);
  const save = form.querySelector('[data-save-prompt]');
  const loadSaved = form.querySelector('[data-load-saved]');
  const generate = form.querySelector('[data-generate]');
  const status = promptTest.querySelector('[data-test-status]');
  const output = promptTest.querySelector('[data-test-output]');
  const empty = promptTest.querySelector('[data-output-empty]');
  const messages = {
    queued: 'آزمایش در صف ساخت است…',
    generating: 'در حال ساخت تصویر…',
    ready: 'نتیجه آماده است.',
    failed: 'آزمایش کامل نشد.',
  };
  const isBusy = state => state === 'queued' || state === 'generating';
  const selectStyle = () => {
    const saved = savedStyles[style.value];
    prompt.value = saved?.prompt || '';
    previous.value = prompt.value;
    save.hidden = loadSaved.hidden = !saved;
  };
  style.addEventListener('change', selectStyle);
  loadSaved.addEventListener('click', () => {
    selectStyle();
    prompt.focus();
  });

  let submitting = false;
  form.addEventListener('submit', event => {
    if (submitting) {
      event.preventDefault();
      return;
    }
    submitting = true;
    if (event.submitter === generate) status.textContent = 'در حال آماده‌سازی عکس…';
  });
  window.addEventListener('pageshow', () => { submitting = false; });

  async function poll(url) {
    try {
      const response = await fetch(url, {headers: {Accept: 'application/json'}});
      if (response.redirected || response.status === 404) {
        status.textContent = 'آزمایش در این صفحه در دسترس نیست. صفحه را تازه کنید.';
        return;
      }
      if (!response.ok) throw new Error('Status unavailable');
      const job = await response.json();
      status.textContent = job.error || messages[job.state];
      if (isBusy(job.state)) {
        setTimeout(() => poll(url), 2200);
        return;
      }
      generate.disabled = promptTest.dataset.available !== 'yes';
      if (job.output_url) {
        output.href = job.output_url;
        output.querySelector('img').src = job.output_url;
        output.hidden = false;
        empty.hidden = true;
      }
    } catch {
      status.textContent = 'دریافت وضعیت با وقفه روبه‌رو شد. دوباره بررسی می‌شود…';
      setTimeout(() => poll(url), 4000);
    }
  }
  const job = JSON.parse(promptTest.dataset.view);
  if (job && isBusy(job.state)) setTimeout(() => poll(job.status_url), 1000);
}
