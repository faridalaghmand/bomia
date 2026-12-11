const accountProfile = document.querySelector(".account-profile");

document.addEventListener("click", (event) => {
  if (accountProfile.open && !accountProfile.contains(event.target)) {
    accountProfile.open = false;
  }
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && accountProfile.open) {
    accountProfile.open = false;
    accountProfile.querySelector("summary").focus();
  }
});
