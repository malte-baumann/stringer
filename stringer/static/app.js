// @ts-check

const ownerFields = document.querySelector("[data-owner-fields]");
if (ownerFields) {
  const firstName = ownerFields.querySelector("input[name=first_name]");
  const lastName = ownerFields.querySelector("input[name=last_name]");
  const suggestions = ownerFields.querySelector("[data-owner-list]");
  if (firstName instanceof HTMLInputElement && lastName instanceof HTMLInputElement &&
      suggestions instanceof HTMLElement) {
    const choices = Array.from(suggestions.querySelectorAll("button"));
    ownerFields.addEventListener("input", () => {
      const first = firstName.value.trim().toLocaleLowerCase();
      const last = lastName.value.trim().toLocaleLowerCase();
      let shown = 0;
      for (const choice of choices) {
        const matches = (first || last) &&
          choice.dataset.first?.toLocaleLowerCase().startsWith(first) &&
          choice.dataset.last?.toLocaleLowerCase().startsWith(last);
        choice.hidden = !matches || shown >= 5;
        if (!choice.hidden) shown++;
      }
      suggestions.hidden = shown === 0;
    });
    for (const choice of choices) {
      choice.addEventListener("click", () => {
        firstName.value = choice.dataset.first ?? "";
        lastName.value = choice.dataset.last ?? "";
        suggestions.hidden = true;
        lastName.focus();
      });
    }
  }
}

const copyLink = document.querySelector("[data-copy-link]");
const copyResult = document.querySelector("[data-copy-result]");
if (copyLink instanceof HTMLButtonElement && copyResult instanceof HTMLOutputElement) {
  copyLink.addEventListener("click", async () => {
    const link = copyLink.dataset.copyLink ?? "";
    try {
      await navigator.clipboard.writeText(link);
      copyResult.textContent = "Link kopiert.";
    } catch {
      copyResult.textContent = "Markiere und kopiere den Link. " + link;
    }
  });
}

/**
 * @param {HTMLFieldSetElement} racket
 * @param {number} kidsPrice
 */
function setupPricePreview(racket, kidsPrice) {
  const string = racket.querySelector("select[name^=string_id]");
  const child = racket.querySelector("input[name^=child]");
  const suggestion = racket.querySelector("[data-suggested-charge]");
  const shownPrice = racket.querySelector("input[name^=shown_price]");
  if (!(string instanceof HTMLSelectElement) || !(child instanceof HTMLInputElement) ||
      !(suggestion instanceof HTMLOutputElement) || !(shownPrice instanceof HTMLInputElement)) return;

  const euros = new Intl.NumberFormat("de-DE", { style: "currency", currency: "EUR" });
  const updateSuggestion = () => {
    const original = string.value === racket.dataset.originalString &&
      Number(child.checked).toString() === racket.dataset.originalChild;
    const price = original ? racket.dataset.originalPrice :
      child.checked ? (kidsPrice / 100).toFixed(2) : string.selectedOptions[0]?.dataset.price;
    suggestion.value = price ? euros.format(Number(price)) : "Offen";
    shownPrice.value = price || "open";
  };
  racket.addEventListener("change", updateSuggestion);
  updateSuggestion();
}

const priceForm = document.querySelector("[data-price-form]");
if (priceForm instanceof HTMLFormElement) {
  const kidsPrice = Number(priceForm.dataset.kidsPrice);
  for (const racket of priceForm.querySelectorAll("[data-price-fields]")) {
    if (racket instanceof HTMLFieldSetElement) setupPricePreview(racket, kidsPrice);
  }

  const rackets = priceForm.querySelector("[data-rackets]");
  const template = priceForm.querySelector("[data-new-racket]");
  const count = priceForm.querySelector("input[name=racket_count]");
  const add = priceForm.querySelector("[data-add-racket]");
  const remove = priceForm.querySelector("[data-remove-racket]");
  if (rackets instanceof HTMLElement && template instanceof HTMLTemplateElement &&
      count instanceof HTMLInputElement && add instanceof HTMLButtonElement &&
      remove instanceof HTMLButtonElement) {
    const max = Number(count.dataset.maxRackets);
    const updateControls = () => {
      const total = rackets.childElementCount;
      count.value = String(total);
      add.disabled = total >= max;
      remove.hidden = total < 2;
    };

    add.hidden = false;
    add.addEventListener("click", () => {
      const position = rackets.childElementCount + 1;
      const racket = template.content.firstElementChild?.cloneNode(true);
      if (position > max || !(racket instanceof HTMLFieldSetElement)) return;
      const number = racket.querySelector("[data-racket-number]");
      if (number) number.textContent = String(position);
      for (const field of racket.querySelectorAll("[name]")) {
        field.setAttribute("name", field.getAttribute("name") + "_" + position);
      }
      rackets.append(racket);
      setupPricePreview(racket, kidsPrice);
      updateControls();
      racket.querySelector("select")?.focus();
    });
    remove.addEventListener("click", () => {
      if (rackets.childElementCount > 1) rackets.lastElementChild?.remove();
      updateControls();
      add.focus();
    });
    updateControls();
  }
}
