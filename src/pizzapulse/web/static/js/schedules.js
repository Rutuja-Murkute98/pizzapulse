// Schedules page: show only the fields for the chosen kind (report / alert) and frequency.
// Without JavaScript every field shows and the server ignores the ones that don't apply.
(function () {
  "use strict";
  const form = document.getElementById("schedule-form");
  if (!form) return;

  function sync() {
    const kind = form.querySelector('input[name="kind"]:checked');
    const chosen = kind ? kind.value : "report";
    form.querySelectorAll("[data-kind]").forEach((el) => { el.hidden = el.dataset.kind !== chosen; });
    const question = form.querySelector('textarea[name="question"]');
    const threshold = form.querySelector('input[name="threshold"]');
    if (question) question.required = chosen === "report";
    if (threshold) threshold.required = chosen === "alert";
    const frequency = form.querySelector('select[name="frequency"]');
    form.querySelectorAll("[data-frequency]").forEach((el) => {
      el.hidden = !frequency || el.dataset.frequency !== frequency.value;
    });
  }

  form.addEventListener("change", sync);
  sync();
})();
