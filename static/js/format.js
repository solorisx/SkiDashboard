// Same number rule as the `num` template filter (core/templatetags/sl_format.py):
// thousands grouped with a narrow no-break space, "." decimals, "" for anything that is not a number.
window.SlopelogFormat = {
  number(n, decimals = 0) {
    if (n === null || n === undefined || n === '' || !Number.isFinite(Number(n))) return '';
    return Number(n)
      .toLocaleString('en-US', { minimumFractionDigits: decimals, maximumFractionDigits: decimals })
      .replace(/,/g, '\u202f');
  },
};
