(function () {
  function syncLainnya() {
    var boxes = document.querySelectorAll(".tech-cb");
    var lainnya = Array.prototype.find.call(boxes, function (el) {
      return el.value === "Lainnya";
    });
    var input = document.getElementById("teknologi_lainnya");
    if (!lainnya || !input) return;
    input.required = lainnya.checked;
    if (!lainnya.checked) input.value = "";
  }

  document.querySelectorAll(".tech-cb").forEach(function (el) {
    el.addEventListener("change", syncLainnya);
  });
  syncLainnya();

  var form = document.getElementById("reg-form");
  if (form) {
    form.addEventListener("submit", function (e) {
      var checked = form.querySelectorAll(".tech-cb:checked");
      if (!checked.length) {
        e.preventDefault();
        alert("Pilih minimal satu teknologi yang diminati.");
      }
    });
  }
})();
