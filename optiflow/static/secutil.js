/* OptiFlow credential handling: the raw password never leaves the browser.
 * Pre-hash with SHA-256 via Web Crypto and post "sha256:<hex>". The server
 * stores that pre-hash under Argon2id. The pre-hash must be deterministic
 * so the server can verify it on every later login. If Web Crypto is not
 * available (non-secure-context HTTP LAN), the raw password is sent and the
 * server applies the same pre-hash before hashing (see security.prehash).
 * Complexity rules are mirrored here so weak passwords are rejected before
 * the (irreversible) pre-hash hides them from server-side policy checks. */
(function () {
  "use strict";

  var COMMON = ["password", "password1", "password123", "123456", "12345678",
    "123456789", "1234567890", "qwerty", "qwerty123", "abc123", "letmein",
    "welcome", "welcome1", "iloveyou", "admin123", "admin@123", "optiflow",
    "p@ssword", "p@ssw0rd", "changeme", "monkey", "dragon", "sunshine"];

  function toHex(buf) {
    return Array.prototype.map.call(new Uint8Array(buf),
      function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
  }

  async function prehash(raw) {
    if (window.crypto && window.crypto.subtle && window.isSecureContext) {
      var data = new TextEncoder().encode("optiflow$1:" + raw);
      var digest = await window.crypto.subtle.digest("SHA-256", data);
      return "sha256:" + toHex(digest);
    }
    return raw; // server-side prehash() fallback path
  }

  function validate(raw) {
    if (raw.length < 10) return "at least 10 characters";
    if (COMMON.indexOf(raw.toLowerCase()) !== -1) return "not a common password";
    if (/\s/.test(raw)) return "no spaces";
    if (!(/[A-Z]/.test(raw) && /[a-z]/.test(raw) && /\d/.test(raw)))
      return "upper case + lower case + a digit";
    return "";
  }

  /* Wire any form marked data-prehash: on submit, replace password fields
   * with their pre-hash and run client policy (only when the field is raw). */
  function wireForms() {
    document.querySelectorAll("form[data-prehash]").forEach(function (form) {
      form.addEventListener("submit", function (ev) {
        var pw = form.querySelector("input[type=password]");
        var err = validate(pw.value);
        if (err && form.dataset.policy === "enforce") {
          ev.preventDefault();
          var box = form.querySelector(".policy-error");
          if (box) box.textContent = "Password needs: " + err;
          return;
        }
        if (pw.value.indexOf("sha256:") !== 0) {
          ev.preventDefault();
          prehash(pw.value).then(function (hashed) {
            pw.value = hashed;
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

  window.OFSec = { prehash: prehash, validate: validate };
})();

