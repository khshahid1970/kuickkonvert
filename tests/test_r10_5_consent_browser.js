// Release 10.5 consent gate (adviser, 30 Nov 2026: test the four consent combinations
// and GPC independently, and record the consent states actually given to Google).
// Run: node tests/test_r10_5_consent_browser.js  (Flask app on 127.0.0.1:5055 with
// KK_OFFICIAL_SITE=1, or KK_BASE=...).
// For each scenario this records:
//   - the stored choice (localStorage kk_consent);
//   - the final Consent Mode state given to gtag (every gtag('consent', ...) replayed in order);
//   - every later consent update, to prove no update re-grants advertising after a denial;
//   - which Google tag IDs were configured (G- = Analytics, AW- = Google Ads);
//   - the "gcs" consent parameter of any request that reached Google, where the network allows it.
// Google signals needs Analytics running AND ad_storage granted (Google: with ad_storage
// 'denied', "Google signals features will not accumulate data for this traffic").
const { chromium } = require('playwright');
const BASE = process.env.KK_BASE || 'http://127.0.0.1:5055';
const GA = 'G-K0VJLC113K', AW = 'AW-18473004328';
const NEW_VERSION = process.env.KK_CONSENT_VERSION || '2026-11-30.1';
const OLD_VERSION = '2026-10-11.1';
const GPC_INIT = () => Object.defineProperty(Navigator.prototype, 'globalPrivacyControl', { get: () => true, configurable: true });
const GOOGLE = /google-analytics\.com|googletagmanager\.com|googleadservices\.com|doubleclick\.net|google\.com\/(pagead|ccm)/;

function consentTrail(dl) {
  return dl.filter(a => a && a[0] === 'consent' && a[2] && !a[2].region).map(a => ({ type: a[1], ...a[2] }));
}
function finalState(dl) {
  const st = {}; for (const u of consentTrail(dl)) { const { type, ...v } = u; Object.assign(st, v); } return st;
}
function configured(dl) { return dl.filter(a => a && a[0] === 'config').map(a => a[1]); }
function gcsOf(reqs) {
  return [...new Set(reqs.filter(u => GOOGLE.test(u)).map(u => { const m = u.match(/[?&]gcs=([^&]+)/); return m ? m[1] : null; }).filter(Boolean))];
}
async function load(ctx, path, after) {
  const page = await ctx.newPage();
  const reqs = []; page.on('request', r => reqs.push(r.url()));
  await page.goto(BASE + path, { waitUntil: 'load' });
  if (after) await after(page);
  await page.mouse.wheel(0, 1200);
  await page.waitForTimeout(4500);
  const dl = await page.evaluate(() => (window.dataLayer || []).map(x => Array.from(x)));
  const rec = await page.evaluate(() => { try { return JSON.parse(localStorage.getItem('kk_consent')); } catch (e) { return localStorage.getItem('kk_consent'); } });
  const banner = await page.evaluate(() => { const b = document.getElementById('consent-banner'); if (!b || b.hidden) return false; const cs = getComputedStyle(b); return cs.display !== 'none' && cs.visibility !== 'hidden' && b.getClientRects().length > 0; });
  return { page, reqs, dl, rec, banner };
}
async function choosePanel(page, analytics, advertising) {
  await page.click('#consent-choose');
  await page.waitForTimeout(300);
  const setBox = async (id, want) => { const cur = await page.isChecked(id); if (cur !== want && !(await page.isDisabled(id))) await page.click(id); };
  await setBox('#consent-analytics', analytics);
  await setBox('#consent-advertising', advertising);
  await page.click('#consent-save');
}

(async () => {
  const browser = await chromium.launch();
  const rows = []; let failures = 0;
  const check = (name, ok, detail) => { rows.push({ name, ok, detail }); if (!ok) failures++; };
  const record = (scenario, r) => rows.push({ scenario, stored: r.rec, banner_visible: r.banner, final_consent: finalState(r.dl), consent_updates: consentTrail(r.dl), configured_tags: configured(r.dl), google_gcs: gcsOf(r.reqs), google_requests: r.reqs.filter(u => GOOGLE.test(u)).length });

  // ---- The four combinations, Consent-Controlled Location (DE) ----
  const combos = [
    { name: 'DE Reject all', act: p => p.click('#consent-reject'), a: false, d: false },
    { name: 'DE Analytics only', act: p => choosePanel(p, true, false), a: true, d: false },
    { name: 'DE Advertising only', act: p => choosePanel(p, false, true), a: false, d: true },
    { name: 'DE Accept all', act: p => p.click('#consent-accept'), a: true, d: true },
  ];
  for (const c of combos) {
    const ctx = await browser.newContext({ extraHTTPHeaders: { 'CF-IPCountry': 'DE' } });
    const r = await load(ctx, '/tools/word-to-pdf', async p => { await p.waitForTimeout(500); await c.act(p); await p.waitForTimeout(800); });
    record(c.name, r);
    const st = finalState(r.dl), ids = configured(r.dl);
    check(`${c.name}: stored choice`, r.rec && r.rec.v === NEW_VERSION && r.rec.analytics === c.a && r.rec.advertising === c.d, r.rec);
    check(`${c.name}: analytics_storage`, (st.analytics_storage === 'granted') === c.a, st);
    check(`${c.name}: ad_storage / ad_user_data / ad_personalization`, ['ad_storage', 'ad_user_data', 'ad_personalization'].every(k => (st[k] === 'granted') === c.d), st);
    check(`${c.name}: Analytics tag configured only with Analytics consent`, ids.includes(GA) === c.a, ids);
    check(`${c.name}: Ads tag configured only with Advertising consent`, ids.includes(AW) === c.d, ids);
    check(`${c.name}: Google signals can accumulate only with BOTH (Analytics running + ad_storage granted)`, (ids.includes(GA) && st.ad_storage === 'granted') === (c.a && c.d), { ids, ad_storage: st.ad_storage });
    if (!c.a && !c.d) check(`${c.name}: nothing requested from Google`, r.reqs.filter(u => GOOGLE.test(u)).length === 0, r.reqs.filter(u => GOOGLE.test(u)));
    // Reload: the saved choice is applied the same way and nothing re-grants advertising.
    const r2 = await load(ctx, '/tools/merge-pdf');
    const st2 = finalState(r2.dl);
    check(`${c.name}: same state after navigating`, (st2.analytics_storage === 'granted') === c.a && (st2.ad_storage === 'granted') === c.d && !r2.banner, { st2, banner: r2.banner });
    await ctx.close();
  }

  // ---- GPC in a Consent-Controlled Location: Accept all must still deny advertising ----
  {
    const ctx = await browser.newContext({ extraHTTPHeaders: { 'CF-IPCountry': 'DE' } });
    await ctx.addInitScript(GPC_INIT);
    const r = await load(ctx, '/tools/jpg-to-pdf', async p => { await p.waitForTimeout(500); await p.click('#consent-accept'); await p.waitForTimeout(800); });
    record('DE GPC + Accept all', r);
    const st = finalState(r.dl), trail = consentTrail(r.dl);
    check('DE GPC + Accept all: ad_storage denied', st.ad_storage === 'denied' && st.ad_user_data === 'denied' && st.ad_personalization === 'denied', st);
    check('DE GPC + Accept all: no consent update grants advertising', !trail.some(u => u.ad_storage === 'granted' || u.ad_personalization === 'granted' || u.ad_user_data === 'granted'), trail);
    check('DE GPC + Accept all: Ads tag not configured', !configured(r.dl).includes(AW), configured(r.dl));
    await ctx.close();
  }

  // ---- Outside the consent regions (US): default and GPC ----
  {
    const ctx = await browser.newContext({ extraHTTPHeaders: { 'CF-IPCountry': 'US' } });
    const r = await load(ctx, '/tools/word-to-pdf');
    record('US default (no banner)', r);
    const st = finalState(r.dl);
    check('US default: analytics + advertising granted (as section 9 describes)', st.analytics_storage === 'granted' && st.ad_storage === 'granted', st);
    await ctx.close();
  }
  {
    const ctx = await browser.newContext({ extraHTTPHeaders: { 'CF-IPCountry': 'US' } });
    await ctx.addInitScript(GPC_INIT);
    const pages = [];
    for (const path of ['/', '/tools/word-to-pdf', '/privacy']) pages.push(await load(ctx, path));
    pages.forEach((r, i) => {
      record(`US GPC page ${i + 1}`, r);
      const st = finalState(r.dl), trail = consentTrail(r.dl);
      const idx = trail.findIndex(u => u.ad_storage === 'denied' && u.type === 'update');
      check(`US GPC page ${i + 1}: GPC detected and advertising denied`, idx >= 0 && st.ad_storage === 'denied' && st.ad_user_data === 'denied' && st.ad_personalization === 'denied', st);
      check(`US GPC page ${i + 1}: no later update re-grants advertising`, !trail.slice(idx + 1).some(u => u.ad_storage === 'granted' || u.ad_user_data === 'granted' || u.ad_personalization === 'granted'), trail);
      check(`US GPC page ${i + 1}: Ads tag not configured`, !configured(r.dl).includes(AW), configured(r.dl));
    });
    await ctx.close();
  }

  // ---- Version increment: an old saved choice must bring the banner back ----
  {
    const ctx = await browser.newContext({ extraHTTPHeaders: { 'CF-IPCountry': 'DE' } });
    await ctx.addInitScript(([v]) => {
      if (!sessionStorage.getItem('seeded')) {
        localStorage.setItem('kk_consent', JSON.stringify({ v, ts: new Date().toISOString().replace(/\.\d{3}Z$/, 'Z'), analytics: true, advertising: true }));
        sessionStorage.setItem('seeded', '1');
      }
    }, [OLD_VERSION]);
    const r = await load(ctx, '/tools/word-to-pdf');
    record(`DE saved choice with OLD version ${OLD_VERSION}`, r);
    check('Old-version choice: banner shown again', r.banner, r.banner);
    check('Old-version choice: no Google tag configured before a new choice', configured(r.dl).length === 0, configured(r.dl));
    check('Old-version choice: nothing requested from Google', r.reqs.filter(u => GOOGLE.test(u)).length === 0, r.reqs.filter(u => GOOGLE.test(u)));
    await ctx.close();
  }
  {
    const ctx = await browser.newContext({ extraHTTPHeaders: { 'CF-IPCountry': 'DE' } });
    await ctx.addInitScript(([v]) => {
      localStorage.setItem('kk_consent', JSON.stringify({ v, ts: new Date().toISOString().replace(/\.\d{3}Z$/, 'Z'), analytics: true, advertising: true }));
    }, [NEW_VERSION]);
    const r = await load(ctx, '/tools/word-to-pdf');
    record(`DE saved choice with NEW version ${NEW_VERSION}`, r);
    check('New-version choice: banner not shown, choice applied', !r.banner && finalState(r.dl).ad_storage === 'granted', { banner: r.banner, st: finalState(r.dl) });
    await ctx.close();
  }

  console.log(JSON.stringify(rows, null, 1));
  const checks = rows.filter(x => 'ok' in x);
  console.log(failures ? `FAILURES: ${failures} of ${checks.length}` : `ALL PASSED (${checks.length})`);
  await browser.close();
  process.exit(failures ? 1 : 0);
})();
