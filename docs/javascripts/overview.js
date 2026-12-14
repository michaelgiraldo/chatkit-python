// The disclosure remains usable without JavaScript or clipboard permission.
const details = document.querySelector(".ts-install details");
const command = details.querySelector("pre code").textContent.trim();
const controls = document.querySelector("#ts-copy").content.firstElementChild.cloneNode(true);
const button = controls.querySelector("button");
const status = controls.querySelector('[role="status"]');
details.before(controls);

let clearStatus;
button.addEventListener("click", async () => {
  clearTimeout(clearStatus);
  try {
    await navigator.clipboard.writeText(command);
    controls.setAttribute("data-copied", "");
    status.textContent = "Copied";
    clearStatus = setTimeout(() => {
      controls.removeAttribute("data-copied");
      status.textContent = "";
    }, 2500);
  } catch {
    controls.removeAttribute("data-copied");
    details.open = true;
    status.textContent = "Select the command below and copy it manually.";
  }
});
