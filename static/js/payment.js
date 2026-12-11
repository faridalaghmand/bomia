const connectForm = document.querySelector("[data-connect-form]");
if (connectForm) {
  const link = window.location.hash.slice(1);
  if (window.location.hash) {
    window.history.replaceState(null, "", window.location.pathname);
  }
  if (/^[A-Za-z0-9_-]{43}$/.test(link)) {
    connectForm.elements.link.value = link;
    connectForm.hidden = false;
    document.querySelector("[data-missing-link]").hidden = true;
  }
}

document.querySelector("[data-gateway-form]")?.requestSubmit();

const gatewayLink = document.querySelector("[data-gateway-link]");
if (gatewayLink) {
  window.location.replace(gatewayLink.href);
}

const telegramLink = document.querySelector("[data-telegram-return]");
if (telegramLink) {
  const timer = window.setTimeout(() => window.location.replace(telegramLink.href), 2000);
  telegramLink.addEventListener("click", () => window.clearTimeout(timer), {once: true});
}
if (document.querySelector("[data-payment-refresh]")) {
  window.setTimeout(() => window.location.reload(), 5000);
}
