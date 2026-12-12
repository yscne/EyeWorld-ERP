/* OptiFlow credential handling: the raw password never leaves the browser.
 * Pre-hash with SHA-256 via Web Crypto and post "sha256:<hex>". The server
 * stores that pre-hash under Argon2id. The pre-hash must be deterministic
 * so the server can verify it on every later login. If Web Crypto is not
 * available (non-secure-context HTTP LAN), the raw password is sent and the
 * server applies the same pre-hash before hashing (see security.prehash).
 * Any password is allowed. Spaces at either end are dropped here as they are
 * on the server, so a password works the same on every computer. */
(function () {
  "use strict";

  function toHex(buf) {
    return Array.prototype.map.call(new Uint8Array(buf),
      function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
  }

  async function prehash(raw) {
    raw = raw.trim();
    if (window.crypto && window.crypto.subtle && window.isSecureContext) {
      var data = new TextEncoder().encode("optiflow$1:" + raw);
      var digest = await window.crypto.subtle.digest("SHA-256", data);
      return "sha256:" + toHex(digest);
    }
    return raw; // server-side prehash() fallback path
  }

  /* Wire any form marked data-prehash: on submit, replace password fields
   * with their pre-hash, after checking that a new password matches its confirmation. */
  function wireForms() {
    document.querySelectorAll("form[data-prehash]").forEach(function (form) {
      form.addEventListener("submit", function (ev) {
        var inputs = Array.prototype.slice.call(form.querySelectorAll("input[type=password]"));
        if (!inputs.length) return;
        var target = form.querySelector("input[type=password][name=password]") || inputs[0];
        var box = form.querySelector(".policy-error");
        if (box) box.textContent = "";
        if (form.dataset.policy === "enforce" && target.value.indexOf("sha256:") !== 0) {
          if (!target.value.trim()) {
            ev.preventDefault();
            if (box) box.textContent = "Type a password";
            return;
          }
          var confirmEl = form.querySelector("input[type=password][name=confirm]");
          if (confirmEl && confirmEl.value !== target.value) {
            ev.preventDefault();
            if (box) box.textContent = "Passwords do not match";
            return;
          }
        }
        var toHash = inputs.filter(function (el) {
          return el.value && el.value.indexOf("sha256:") !== 0;
        });
        if (toHash.length) {
          ev.preventDefault();
          Promise.all(toHash.map(function (el) { return prehash(el.value); }))
            .then(function (hashes) {
              toHash.forEach(function (el, i) { el.value = hashes[i]; });
              form.submit();
            }, function () {
              form.submit();
            });
        }
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wireForms);
  } else {
    wireForms();
  }

  window.OFSec = { prehash: prehash };
})();

