const familyListForm = document.querySelector(".search-form");

if (familyListForm) {
  const sortSelect = familyListForm.querySelector("#people-sort");
  const directionInput = familyListForm.querySelector("#people-direction");
  const directionToggle = familyListForm.querySelector("#people-direction-toggle");

  if (sortSelect && directionInput && directionToggle) {
    sortSelect.addEventListener("change", () => familyListForm.requestSubmit());
    directionToggle.addEventListener("click", () => {
      directionInput.value = directionInput.value === "asc" ? "desc" : "asc";
      familyListForm.requestSubmit();
    });
  }
}
