document.querySelector('[data-copy-article]')?.addEventListener('click',async()=>{
  const status=document.querySelector('[data-copy-status]');
  try{await navigator.clipboard.writeText(decodeURI(document.querySelector('link[rel=canonical]').href));status.textContent='پیوند کپی شد.';}
  catch{status.textContent='پیوند صفحه را از نوار آدرس کپی کنید.';}
});

const journalImageDialog = document.querySelector('[data-article-image-dialog]');

if (typeof journalImageDialog?.showModal === 'function') {
  const fullImage = journalImageDialog.querySelector('[data-article-image-full]');
  const caption = journalImageDialog.querySelector('[data-article-image-caption]');
  const originalLink = journalImageDialog.querySelector('[data-article-image-original]');
  let trigger;

  document.querySelector('.journal-article').addEventListener('click', (event) => {
    const link = event.target.closest('[data-article-image-open]');
    if (!link || event.defaultPrevented || event.button !== 0 || event.ctrlKey ||
        event.metaKey || event.shiftKey || event.altKey || journalImageDialog.open) return;

    event.preventDefault();
    trigger = link;
    fullImage.alt = link.querySelector('img').alt;
    fullImage.src = link.href;
    originalLink.href = link.href;
    caption.textContent = link.closest('figure').querySelector('figcaption')?.textContent ?? '';
    caption.hidden = !caption.textContent;
    journalImageDialog.showModal();
  });

  journalImageDialog.addEventListener('click', (event) => {
    if (event.target !== journalImageDialog) return;
    const bounds = journalImageDialog.getBoundingClientRect();
    if (event.clientX < bounds.left || event.clientX > bounds.right ||
        event.clientY < bounds.top || event.clientY > bounds.bottom) {
      journalImageDialog.close();
    }
  });

  journalImageDialog.addEventListener('close', () => {
    if (journalImageDialog.open) return;
    fullImage.removeAttribute('src');
    trigger?.focus({preventScroll: true});
    trigger = undefined;
  });
}
