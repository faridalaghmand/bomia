const studioLive = document.querySelector("[data-studio-live]");

if (studioLive) {
  const announcement = studioLive.querySelector("[data-studio-announcement]");
  const banner = document.querySelector(".studio-job-banner");
  let panel = studioLive.querySelector("[data-studio-state]");
  let timer;
  let checking = false;
  let unavailable = false;

  const pending = () => !unavailable && ["queued", "generating"].includes(panel.dataset.studioState);
  function schedule() {
    window.clearTimeout(timer);
    if (pending() && !document.hidden) timer = window.setTimeout(checkStatus, 6000);
  }

  async function checkStatus(manual = false) {
    if (checking || !pending()) return;
    checking = true;
    window.clearTimeout(timer);
    try {
      const response = await fetch(studioLive.dataset.studioLive, { signal: AbortSignal.timeout(10000) });
      if (response.status === 404) {
        unavailable = true;
        if (manual) window.location.assign(window.location.pathname);
        return;
      }
      if (!response.ok) throw new Error("Status unavailable");
      const html = new DOMParser().parseFromString(await response.text(), "text/html");
      const next = html.querySelector("[data-studio-state]");
      if (!next) throw new Error("Status unavailable");
      if (next.dataset.studioState !== panel.dataset.studioState) {
        const hadFocus = panel.contains(document.activeElement);
        panel.replaceWith(next);
        panel = next;
        const heading = panel.querySelector("h1");
        document.title = `${heading.textContent.trim()} | بومیا`;
        announcement.textContent = heading.textContent.trim();
        if (hadFocus) heading.focus({ preventScroll: true });
        if (next.dataset.studioState === "ready" && !banner.contains(document.activeElement)) banner.hidden = true;
      } else if (manual) {
        announcement.textContent = panel.querySelector("h1").textContent.trim();
      }
    } catch {
      if (manual) window.location.assign(window.location.pathname);
    } finally {
      checking = false;
      schedule();
    }
  }

  studioLive.addEventListener("click", (event) => {
    const dialog = panel.querySelector("[data-studio-image-dialog]");
    if (dialog && event.target === dialog) {
      dialog.close();
      return;
    }

    const preview = event.target.closest("[data-studio-preview]");
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.defaultPrevented) return;
    if (preview && typeof dialog?.showModal === "function") {
      event.preventDefault();
      dialog.showModal();
      return;
    }

    const check = event.target.closest("[data-studio-check]");
    if (!check || unavailable) return;
    event.preventDefault();
    checkStatus(true);
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) window.clearTimeout(timer);
    else checkStatus();
  });
  schedule();
}
