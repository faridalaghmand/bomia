(() => {
  const dialog = document.querySelector("#studio-style-picker");
  if (!dialog || typeof dialog.showModal !== "function") return;

  const field = document.querySelector("[data-style-field]");
  const select = document.querySelector("#studio-style");
  const upload = document.querySelector("[data-studio-upload]");
  const photo = upload.querySelector("#studio-photo");
  const uploadGuide = upload.querySelector("#studio-upload-guide");
  const generateButton = photo.form.querySelector('button[type="submit"]');
  const trigger = field.querySelector("button");
  const valueLabel = field.querySelector("[data-style-value]");
  const action = field.querySelector("[data-style-action]");
  const search = dialog.querySelector("#studio-style-search");
  const body = dialog.querySelector(".studio-picker-body");
  const featured = dialog.querySelector("[data-style-featured]");
  const featuredTrack = featured.querySelector("[data-featured-track]");
  const featuredControls = featured.querySelector("[data-featured-controls]");
  const featuredArrows = featuredControls.querySelectorAll("[data-featured-step]");
  const featuredTemplates = new Map(Array.from(featured.querySelectorAll("template"), (template) => [
    template.dataset.featuredGroup, template,
  ]));
  let featuredGroup;
  const categories = dialog.querySelector("[data-style-categories]");
  const results = dialog.querySelector("[data-style-results]");
  const resultsTitle = results.querySelector("h3");
  const empty = dialog.querySelector("[data-style-empty]");
  const preview = dialog.querySelector("#studio-example-preview");
  const previewTitle = preview.querySelector("h3");
  const previewViews = preview.querySelectorAll("[data-preview-view]");
  const previewPhotos = preview.querySelector("[data-preview-photos]");
  const previewImages = Array.from(previewPhotos.querySelectorAll("img"));
  const showcase = document.querySelector("[data-style-showcase]");
  const showcaseTitle = showcase.querySelector("#studio-showcase-title");
  const showcaseCaption = showcase.querySelector("[data-showcase-caption]");
  const showcasePair = showcase.querySelector("[data-showcase-pair]");
  const showcaseEmpty = showcase.querySelector("[data-showcase-empty]");
  const examples = new Map(Array.from(dialog.querySelectorAll("[data-preview-for]"), (button) => [
    button.dataset.previewFor, button,
  ]));
  let activePreview = null;
  let previewVersion = 0;
  let uploadReminder;
  const groupButtons = new Map(Array.from(dialog.querySelectorAll("[data-style-group]"), (button) => [
    button.dataset.styleGroup, button,
  ]));
  let group = "";

  const normalize = (value) => value.normalize("NFKC")
    .replace(/[يى]/g, "ی").replace(/ك/g, "ک").replace(/[\u064b-\u065f\u0670\u200c\u200d]/g, "").toLowerCase();

  const options = Array.from(dialog.querySelectorAll("[data-style-option]"), (button) => ({
    button,
    card: button.parentElement,
    terms: normalize(button.dataset.search),
  }));

  function updateFeaturedControls() {
    if (!featuredTrack.clientWidth) return;
    const extent = featuredTrack.scrollWidth - featuredTrack.clientWidth;
    const position = Math.abs(featuredTrack.scrollLeft);
    featuredControls.hidden = extent < 2;
    featuredArrows[0].setAttribute("aria-disabled", String(position < 2));
    featuredArrows[1].setAttribute("aria-disabled", String(position >= extent - 2));
  }

  function renderFeatured(searching) {
    if (searching) {
      featured.hidden = true;
      return;
    }
    if (featuredGroup !== group) {
      featuredGroup = group;
      featuredTrack.replaceChildren(featuredTemplates.get(group).content.cloneNode(true));
      featuredTrack.scrollLeft = 0;
    }
    featured.hidden = !featuredTrack.childElementCount;
    updateFeaturedControls();
  }

  function render() {
    hidePreview();
    const terms = normalize(search.value).trim().split(/\s+/).filter(Boolean);
    const searching = terms.length > 0;
    renderFeatured(searching);
    categories.hidden = searching || Boolean(group);
    results.hidden = !categories.hidden;
    results.classList.toggle("is-searching", searching);
    if (results.hidden) return;

    resultsTitle.textContent = searching ? "نتیجهٔ جست‌وجو" : groupButtons.get(group).querySelector("strong").textContent;
    let found = false;
    for (const option of options) {
      const { button, card } = option;
      card.hidden = searching ? !terms.every((term) => option.terms.includes(term)) : button.dataset.group !== group;
      button.setAttribute("aria-pressed", String(button.dataset.styleOption === select.value));
      found ||= !card.hidden;
    }
    empty.hidden = found;
  }

  function openPicker() {
    search.value = "";
    group = select.selectedOptions[0]?.dataset.group || "";
    render();
    dialog.returnValue = "";
    dialog.showModal();
    body.scrollTop = 0;
    dialog.querySelector("h2").focus();
  }

  function showCategories() {
    group = "";
    search.value = "";
    render();
    body.scrollTop = 0;
    categories.querySelector("h3").focus({ preventScroll: true });
  }

  function chooseStyle(id) {
    select.value = id;
    const option = select.selectedOptions[0];
    valueLabel.textContent = option.dataset.styleLabel || option.textContent;
    action.textContent = "تغییر";
    updateShowcase(option);
    dialog.close("style-selected");
  }

  function showUploadGuide(message) {
    if (uploadGuide.textContent === message) return;
    if (!message) {
      uploadGuide.replaceChildren();
      return;
    }
    const text = document.createElement("span");
    text.textContent = message;
    uploadGuide.replaceChildren(text);
  }

  function updateUploadGuide() {
    window.clearTimeout(uploadReminder);
    const hasStyle = Boolean(select.value);
    const needsPhoto = hasStyle && !photo.files.length;
    upload.classList.toggle("is-next-step", needsPhoto);
    if (needsPhoto) {
      showUploadGuide("حالا عکست را بارگذاری کن");
      uploadReminder = window.setTimeout(() => {
        if (!photo.files.length) showUploadGuide("روی دکمهٔ انتخاب فایل بزن و عکست را انتخاب کن");
      }, 4000);
    } else if (hasStyle) {
      showUploadGuide(generateButton
        ? "عکست آماده‌ست! حالا روی «اعمال سبک و ساخت تصویر» بزن"
        : "عکست انتخاب شد.");
    } else {
      showUploadGuide("");
    }
    return needsPhoto;
  }

  function loadExampleImages(panel, example) {
    for (const image of panel.querySelectorAll("[data-example-image]")) {
      const view = image.dataset.exampleImage;
      image.alt = example.dataset[`${view}Alt`];
      image.src = example.dataset[`${view}Src`];
    }
  }

  function updateShowcase(option) {
    const example = examples.get(option.value);
    if (example) {
      showcasePair.dataset.frame = example.dataset.exampleFrame;
      showcasePair.dataset.fit = example.dataset.exampleFit;
      loadExampleImages(showcase, example);
    }
    showcaseTitle.textContent = example ? example.dataset.exampleTitle : option.dataset.styleTitle;
    showcaseCaption.textContent = `نمونهٔ قبل و بعد · ${option.dataset.styleTitle}`;
    showcaseCaption.hidden = !example;
    showcasePair.hidden = !example;
    showcaseEmpty.hidden = Boolean(example);
  }

  function hidePreview() {
    previewVersion += 1;
    activePreview?.opener.setAttribute("aria-expanded", "false");
    activePreview = null;
    preview.hidden = true;
  }

  function showPreviewView(view) {
    preview.dataset.view = view;
    for (const button of previewViews) {
      button.setAttribute("aria-pressed", String(button.dataset.previewView === view));
    }
  }

  async function loadPreviewPhotos(example) {
    const version = ++previewVersion;
    previewPhotos.dataset.state = "loading";
    previewPhotos.dataset.frame = example.dataset.exampleFrame;
    previewPhotos.dataset.fit = example.dataset.exampleFit;
    loadExampleImages(previewPhotos, example);
    const images = await Promise.allSettled(previewImages.map(image => image.decode()));
    if (version !== previewVersion) return;
    previewPhotos.dataset.state = images.every(image => image.status === "fulfilled") ? "ready" : "error";
  }

  function openPreview(example, opener = example) {
    hidePreview();
    activePreview = { example, opener };
    opener.setAttribute("aria-expanded", "true");
    previewTitle.textContent = example.dataset.previewTitle;
    loadPreviewPhotos(example);
    showPreviewView("after");
    preview.hidden = false;
    body.scrollTop = 0;
    previewTitle.focus({ preventScroll: true });
  }

  trigger.addEventListener("click", openPicker);
  select.addEventListener("invalid", (event) => {
    event.preventDefault();
    if (!dialog.open) openPicker();
  });
  dialog.querySelector("[data-picker-close]").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    if (dialog.returnValue === "style-selected" && updateUploadGuide()) {
      photo.focus({ preventScroll: true });
      upload.scrollIntoView({ block: "nearest" });
    } else {
      trigger.focus();
    }
  });
  photo.addEventListener("change", updateUploadGuide);
  search.addEventListener("input", () => {
    render();
    body.scrollTop = 0;
  });
  featuredTrack.addEventListener("scroll", updateFeaturedControls, { passive: true });
  new ResizeObserver(updateFeaturedControls).observe(featuredTrack);
  featuredTrack.addEventListener("click", (event) => {
    const card = event.target.closest("[data-featured-style]");
    if (card) openPreview(examples.get(card.dataset.featuredStyle), card);
  });
  for (const arrow of featuredArrows) {
    arrow.addEventListener("click", () => {
      if (arrow.getAttribute("aria-disabled") === "true") return;
      const [first, second] = featuredTrack.children;
      const step = Math.abs(first.offsetLeft - second.offsetLeft);
      featuredTrack.scrollBy({
        left: -Number(arrow.dataset.featuredStep) * step,
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
      });
    });
  }
  for (const button of dialog.querySelectorAll("[data-category-back]")) {
    button.addEventListener("click", showCategories);
  }
  for (const [id, button] of groupButtons) {
    button.addEventListener("click", () => {
      group = id;
      render();
      body.scrollTop = 0;
      resultsTitle.focus();
    });
  }
  for (const { button } of options) {
    button.addEventListener("click", () => chooseStyle(button.dataset.styleOption));
  }
  for (const button of examples.values()) {
    button.addEventListener("click", () => openPreview(button));
  }
  for (const button of previewViews) {
    button.addEventListener("click", () => showPreviewView(button.dataset.previewView));
  }
  function closePreview() {
    const opener = activePreview?.opener;
    hidePreview();
    opener?.focus();
  }
  for (const button of preview.querySelectorAll("[data-preview-close]")) {
    button.addEventListener("click", closePreview);
  }
  preview.querySelector("[data-preview-choose]").addEventListener("click", () => chooseStyle(activePreview.example.dataset.previewFor));
  document.querySelector("[data-style-fallback]").hidden = true;
  field.hidden = false;
  updateUploadGuide();
})();
