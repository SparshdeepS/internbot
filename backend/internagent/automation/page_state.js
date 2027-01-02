// Facts about the page that decide whether automation may continue.
() => {
  const seen = (e) => {
    const r = e.getBoundingClientRect();
    if (r.width < 20 || r.height < 20 || r.right <= 0 || r.bottom + scrollY <= 0) return false;
    for (let x = e; x; x = x.parentElement) {
      const s = getComputedStyle(x);
      if (s.visibility === "hidden" || s.display === "none" || Number(s.opacity) === 0) return false;
    }
    return true;
  };
  let captcha = "none";
  for (const f of document.querySelectorAll("iframe")) {
    const src = f.src || "", r = f.getBoundingClientRect();
    if (!/recaptcha|hcaptcha|challenges\.cloudflare|arkoselabs|funcaptcha|geetest|captcha-delivery|px-captcha|mock-captcha/i.test(src)) continue;
    if (captcha === "none") captcha = "passive";
    if (!seen(f)) continue;
    const badge = /size=invisible/.test(src) || (/\/anchor/.test(src) && r.width <= 260);
    const challenge = /bframe|frame=challenge|challenge|arkose|funcaptcha|geetest|captcha-delivery|px-captcha|mock-captcha/i.test(src) && r.height > 200;
    const checkbox = /(\/anchor|frame=checkbox|challenges\.cloudflare)/.test(src) && !badge && r.height >= 60;
    if (challenge || checkbox) captcha = "challenge";
  }
  const body = (document.body?.innerText || "").slice(0, 20000);
  if (/verify (that )?you are (a )?human|are you a robot|checking your browser|unusual traffic|complete the security check|security check\s+support id/i.test(body) && body.length < 3000) captcha = "challenge";
  const errors = [...document.querySelectorAll("[role=alert],[aria-invalid=true],[class*=error i],[data-automation-id*=error i]")]
    .filter(seen).map((e) => (e.getAttribute("aria-invalid") ? e.getAttribute("aria-label") || e.labels?.[0]?.innerText || "" : e.innerText || "").replace(/\s+/g, " ").trim())
    .filter((t) => t && t.length < 300);
  const invalid = [...document.querySelectorAll("[aria-invalid=true]")].filter(seen).length;
  return { captcha, body, errors: [...new Set(errors)].slice(0, 12), invalid,
    password: [...document.querySelectorAll("input[type=password]")].some(seen), otp: !!document.querySelector("input[autocomplete=one-time-code]") };
}
