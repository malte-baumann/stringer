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

const priceForm = document.querySelector("[data-price-form]");
if (priceForm instanceof HTMLFormElement) {
  const string = priceForm.querySelector("select[name=string_id]");
  const child = priceForm.querySelector("input[name=child]");
  const suggestion = priceForm.querySelector("[data-suggested-charge]");
  const shownPrice = priceForm.querySelector("input[name=shown_price]");
  if (string instanceof HTMLSelectElement && child instanceof HTMLInputElement &&
      suggestion instanceof HTMLOutputElement && shownPrice instanceof HTMLInputElement) {
    const euros = new Intl.NumberFormat("de-DE", { style: "currency", currency: "EUR" });
    const updateSuggestion = () => {
      const original = string.value === priceForm.dataset.originalString &&
        Number(child.checked).toString() === priceForm.dataset.originalChild;
      const price = original ? priceForm.dataset.originalPrice :
        child.checked ? (Number(priceForm.dataset.kidsPrice) / 100).toFixed(2) :
        string.selectedOptions[0]?.dataset.price;
      suggestion.value = price ? euros.format(Number(price)) : "Offen";
      shownPrice.value = price || "open";
    };
    priceForm.addEventListener("change", updateSuggestion);
    updateSuggestion();
  }
}
