/* Line money math, the browser twin of services/pricing.py: keep them in step.
   Every discount comes off before GST, so a discount lowers the tax too. */
window.Pricing = (function () {
  const r2 = v => Math.round((v + Number.EPSILON) * 100) / 100;
  /* the line's discount amount: a percent wins when given, else the amount;
     never more than the gross, never negative */
  function lineDiscount(gross, pct, value) {
    const d = pct > 0 ? gross * pct / 100 : (value || 0);
    return r2(Math.min(Math.max(d, 0), Math.max(gross, 0)));
  }
  /* split a bill-level discount over lines by net value; the last line takes
     the rounding remainder */
  function spread(nets, amount) {
    amount = r2(Math.max(amount || 0, 0));
    const base = nets.reduce((a, n) => a + Math.max(n, 0), 0);
    if (amount <= 0 || base <= 0) return nets.map(() => 0);
    amount = Math.min(amount, r2(base));
    const live = nets.map((n, i) => n > 0 ? i : -1).filter(i => i >= 0);
    let left = amount;
    return nets.map((n, i) => {
      if (n <= 0) return 0;
      const s = i === live[live.length - 1] ? r2(Math.min(left, n)) : r2(Math.min(amount * n / base, n));
      left = r2(left - s);
      return s;
    });
  }
  /* incl: the rate is the MRP with GST inside it, so the customer pays just
     that; without it (lines saved before that rule) GST comes on top */
  function amounts(gross, disc, taxRate, incl) {
    gross = r2(gross);
    disc = r2(Math.min(Math.max(disc, 0), Math.max(gross, 0)));
    const pay = r2(gross - disc), r = taxRate || 0;
    const tax = r2(incl ? pay * r / (1 + r) : pay * r), net = incl ? r2(pay - tax) : pay;
    return {gross, disc, pay, net, tax, total: r2(net + tax)};
  }
  return {lineDiscount, spread, amounts, r2};
})();
