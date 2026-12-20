(function () {
  "use strict";

  window.__aiyoriSetStatus = function (text) {
    var status = document.getElementById("status-text");
    if (status && typeof text === "string") {
      status.textContent = text;
    }
  };

  window.__aiyoriShowError = function (title, detail) {
    var root = document.querySelector(".splash");
    var loadingRow = document.getElementById("loading-row");
    var errorBox = document.getElementById("error-box");
    var errorTitle = document.getElementById("error-title");
    var errorDetail = document.getElementById("error-detail");

    if (root) {
      root.classList.add("is-error");
    }
    if (loadingRow) {
      loadingRow.hidden = true;
    }
    if (errorTitle) {
      errorTitle.textContent = typeof title === "string" ? title : "Aiyori Hub";
    }
    if (errorDetail) {
      errorDetail.textContent = typeof detail === "string" ? detail : "";
    }
    if (errorBox) {
      errorBox.hidden = false;
    }
  };
})();
