// Small progressive enhancements. Every page also works without JavaScript.
(function () {
  function rupees(paise) {
    return "₹" + (paise / 100).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  // Seat picker: live summary and the max-seats limit.
  document.querySelectorAll("[data-seat-form]").forEach(function (form) {
    if (form.hasAttribute("data-closed")) return;
    var max = parseInt(form.dataset.max, 10) || 8;
    var summary = form.querySelector("[data-seat-summary]");
    var submit = form.querySelector("[data-seat-submit]");
    var boxes = form.querySelectorAll('input[name="seat_ids"]');
    function update() {
      var picked = Array.prototype.filter.call(boxes, function (b) { return b.checked; });
      var total = picked.reduce(function (sum, b) { return sum + parseInt(b.dataset.price, 10); }, 0);
      boxes.forEach(function (b) {
        if (!b.checked && b.dataset.taken !== "1") {
          b.disabled = picked.length >= max || b.closest(".seat-taken") !== null;
        }
      });
      if (summary) {
        summary.textContent = picked.length
          ? picked.length + (picked.length === 1 ? " seat" : " seats") + " selected, " + rupees(total) + " before fees."
          : "No seats selected. You can pick up to " + max + ".";
      }
      if (submit) submit.disabled = picked.length === 0;
    }
    boxes.forEach(function (b) { b.addEventListener("change", update); });
    update();
  });

  // Checkout countdown.
  document.querySelectorAll("[data-countdown]").forEach(function (el) {
    var left = parseInt(el.dataset.countdown, 10);
    var text = el.querySelector("[data-countdown-text]");
    function tick() {
      if (left <= 0) {
        text.textContent = "expired";
        el.classList.add("urgent");
        return;
      }
      var m = Math.floor(left / 60), s = left % 60;
      text.textContent = m + ":" + (s < 10 ? "0" : "") + s;
      if (left < 60) el.classList.add("urgent");
      left -= 1;
      setTimeout(tick, 1000);
    }
    tick();
  });

  // Confirm destructive actions.
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (!window.confirm(form.dataset.confirm)) e.preventDefault();
    });
  });

  // Prevent double submission of payment forms.
  document.querySelectorAll("[data-once]").forEach(function (button) {
    button.form.addEventListener("submit", function () {
      setTimeout(function () { button.disabled = true; button.textContent = "Processing…"; }, 0);
    });
  });

  document.querySelectorAll("[data-print]").forEach(function (b) {
    b.addEventListener("click", function () { window.print(); });
  });
})();
