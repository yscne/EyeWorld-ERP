namespace SilvanEyeWorld
{
    static class PageScripts
    {
        /// <summary>Runs in every page: tells it that this app prints tags (static/js/tag-print.js), remembers what
        /// was right-clicked, and works out where a Search or Filter button would lead. Buttons that save something
        /// give nothing.</summary>
        public const string OnOpen = @"
(function () {
  if (!window.SilvanApp) Object.defineProperty(window, 'SilvanApp', { value: Object.freeze({ tags: 1 }) });
  var clicked = null;
  addEventListener('contextmenu', function (e) { clicked = e.target; }, true);
  Object.defineProperty(window, '__silvanButtonAddress', { value: function () {
    var b = clicked && clicked.closest && clicked.closest('button, input[type=submit]');
    if (!b || b.disabled || !b.form || b.type !== 'submit') return null;
    var f = b.form;
    if ((b.getAttribute('formmethod') || f.getAttribute('method') || 'get').toLowerCase() !== 'get') return null;
    var to = new URL(b.getAttribute('formaction') || f.getAttribute('action') || location.pathname, location.href);
    var values = new URLSearchParams();
    new FormData(f).forEach(function (v, k) { if (typeof v === 'string') values.append(k, v); });
    if (b.name) values.append(b.name, b.value);
    to.search = values.toString();
    return to.href;
  } });
})();";

        public const string ButtonAddress = "window.__silvanButtonAddress ? window.__silvanButtonAddress() : null";

        /// <summary>Asks the page what a browser asks it before leaving: is anything not saved?</summary>
        public const string HasUnsaved = @"
(function () {
  var e = new Event('beforeunload', { cancelable: true });
  window.dispatchEvent(e);
  return e.defaultPrevented;
})()";
    }
}
