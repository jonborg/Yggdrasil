const familyListForm = document.querySelector(".search-form");

if (familyListForm) {
  const sortSelect = familyListForm.querySelector("#people-sort");
  const directionInput = familyListForm.querySelector("#people-direction");
  const directionToggle = familyListForm.querySelector("#people-direction-toggle");
  const peopleSearch = familyListForm.querySelector("#people-search");
  const suggestionList = familyListForm.querySelector("#people-suggestions");
  const searchStatus = familyListForm.querySelector("#people-search-status");

  if (sortSelect && directionInput && directionToggle) {
    sortSelect.addEventListener("change", () => familyListForm.requestSubmit());
    directionToggle.addEventListener("click", () => {
      directionInput.value = directionInput.value === "asc" ? "desc" : "asc";
      familyListForm.requestSubmit();
    });
  }

  if (peopleSearch && suggestionList && searchStatus) {
    let debounceTimer;
    let requestController;
    let suggestions = [];
    let activeIndex = -1;

    const hideSuggestions = () => {
      suggestionList.hidden = true;
      suggestionList.replaceChildren();
      peopleSearch.setAttribute("aria-expanded", "false");
      peopleSearch.removeAttribute("aria-activedescendant");
      suggestions = [];
      activeIndex = -1;
    };

    const setActiveSuggestion = (index) => {
      if (!suggestions.length) return;

      activeIndex = index;
      const options = suggestionList.querySelectorAll('[role="option"]');
      options.forEach((option, optionIndex) => {
        option.setAttribute("aria-selected", String(optionIndex === activeIndex));
      });
      peopleSearch.setAttribute(
        "aria-activedescendant",
        `people-suggestion-${activeIndex}`,
      );
      options[activeIndex].scrollIntoView({ block: "nearest" });
    };

    const renderSuggestions = (items) => {
      suggestions = items;
      suggestionList.replaceChildren();
      items.forEach((person, index) => {
        const option = document.createElement("li");
        option.id = `people-suggestion-${index}`;
        option.setAttribute("role", "option");
        option.setAttribute("aria-selected", "false");

        const link = document.createElement("a");
        link.href = person.url;
        link.textContent = person.name;
        link.tabIndex = -1;
        option.appendChild(link);
        option.addEventListener("mouseenter", () => setActiveSuggestion(index));
        suggestionList.appendChild(option);
      });
      suggestionList.hidden = items.length === 0;
      peopleSearch.setAttribute("aria-expanded", String(items.length > 0));
    };

    peopleSearch.addEventListener("input", () => {
      window.clearTimeout(debounceTimer);
      if (requestController) requestController.abort();
      requestController = null;
      hideSuggestions();

      const query = peopleSearch.value.trim();
      if (!query) {
        searchStatus.textContent = "";
        return;
      }

      searchStatus.textContent = "Searching names.";
      debounceTimer = window.setTimeout(async () => {
        const controller = new AbortController();
        requestController = controller;
        try {
          const response = await fetch(
            `${peopleSearch.dataset.suggestionsUrl}?q=${encodeURIComponent(query)}`,
            { signal: controller.signal },
          );
          if (!response.ok) {
            throw new Error(`Person suggestions request failed (${response.status}).`);
          }
          const result = await response.json();
          if (query !== peopleSearch.value.trim()) return;

          renderSuggestions(result.suggestions);
          if (result.total === 0) {
            searchStatus.textContent = "No matching people.";
          } else if (result.total > result.suggestions.length) {
            searchStatus.textContent =
              `Showing ${result.suggestions.length} of ${result.total} matching people.`;
          } else {
            searchStatus.textContent = `${result.total} matching people.`;
          }
        } catch (error) {
          if (error.name === "AbortError") return;
          console.error("Could not load person suggestions.", error);
          searchStatus.textContent =
            "Suggestions could not be loaded. You can still submit your search.";
        } finally {
          if (requestController === controller) requestController = null;
        }
      }, 180);
    });

    peopleSearch.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown" && suggestions.length) {
        event.preventDefault();
        setActiveSuggestion((activeIndex + 1) % suggestions.length);
      } else if (event.key === "ArrowUp" && suggestions.length) {
        event.preventDefault();
        setActiveSuggestion(
          activeIndex <= 0 ? suggestions.length - 1 : activeIndex - 1,
        );
      } else if (event.key === "Enter" && activeIndex >= 0) {
        event.preventDefault();
        suggestionList
          .querySelectorAll("a")[activeIndex]
          .click();
      } else if (event.key === "Escape" && !suggestionList.hidden) {
        hideSuggestions();
      }
    });

    peopleSearch.addEventListener("blur", () => {
      window.setTimeout(() => {
        if (!suggestionList.contains(document.activeElement)) {
          hideSuggestions();
        }
      }, 120);
    });
  }
}
