(() => {
  const $ = (id) => document.getElementById(id);
  const form = $("form"), input = $("url"), err = $("err"), loading = $("loading"),
        result = $("result"), wait = $("wait"), count = $("count"), go = $("go"),
        ready = $("ready"), saveBtn = $("save"), pasteBtn = $("paste");
  const T = Object.assign({ paste: "Paste", clear: "Clear", eLink: "Please paste a valid TikTok link.",
    ePaste: "Tap and hold the box above, then choose Paste.", eNot: "The copied text is not a TikTok link." }, window.T || {});

  // ---- AD SETTINGS ----
  // Seconds of countdown (with banner ad) before the Save button appears
  const WAIT = { mp4: 3, mp3: 3, hd: 8 };
  // HD only: Adsterra "Smartlink" opened in a new tab when HD is clicked
  const HD_DIRECT_LINK = "https://ardance.org/4/12eb6712be289badb5561e345197f9ff";
  const IOS = /iPhone|iPad|iPod/i.test(navigator.userAgent);

  // Social Bar: loads only after a file is ready, once per visit
  const SOCIAL_BAR = "https://bellnewyork.org/14/124d8d6ae618081b30f2a6fc9927201f";
  let sbDone = false;
  function socialBar() {
    try { if (sessionStorage.getItem("sb")) sbDone = true; else sessionStorage.setItem("sb", "1"); } catch (_) {}
    if (sbDone) return;
    sbDone = true;
    const s = document.createElement("script");
    s.setAttribute("data-cfasync", "false");
    s.src = SOCIAL_BAR;
    document.body.appendChild(s);
  }

  let current = null, busy = false;
  const show = (el, on) => (el.hidden = !on);
  const fail = (msg) => { err.textContent = msg; show(err, true); };
  const isTT = (t) => /(tiktok\.com|instagram\.com|instagr\.am)\//i.test(t);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  async function post(path, body) {
    const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    let data = {};
    try { data = await r.json(); } catch (_) {}
    if (!r.ok) throw new Error(data.detail || "Something went wrong. Please try again.");
    return data;
  }

  // ---- language switcher ----
  const langSel = $("lang");
  if (langSel) langSel.addEventListener("change", () => { location.href = langSel.value; });

  // ---- Paste / Clear + auto-start on every paste ----
  const submit = () => (form.requestSubmit ? form.requestSubmit() : go.click());
  const setBtn = () => { pasteBtn.textContent = input.value.trim() ? T.clear : T.paste; };
  input.addEventListener("input", setBtn);
  input.addEventListener("paste", () => setTimeout(() => { setBtn(); if (isTT(input.value)) submit(); }, 60));
  pasteBtn.addEventListener("click", async () => {
    show(err, false);
    if (input.value.trim()) { reset(); input.focus(); return; }
    try {
      const t = ((await navigator.clipboard.readText()) || "").trim();
      if (!t) throw new Error("empty");
      input.value = t; setBtn();
      if (isTT(t)) submit(); else fail(T.eNot);
    } catch (_) { input.focus(); fail(T.ePaste); }
  });

  function reset() {
    current = null; input.value = ""; setBtn();
    show(result, false); show(ready, false); show(wait, false);
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (busy) return;
    show(err, false); show(result, false); show(wait, false); show(ready, false);
    const url = input.value.trim();
    if (!isTT(url)) return fail(T.eLink);
    busy = true; go.disabled = true; show(loading, true);
    try {
      current = await post("/api/info", { url });
      $("thumb").src = current.thumbnail || "";
      show($("thumb"), !!current.thumbnail);
      $("author").textContent = current.author ? "@" + current.author : "";
      $("title").textContent = current.title;
      show(result, true);
    } catch (ex) { fail(ex.message); }
    finally { busy = false; go.disabled = false; show(loading, false); }
  });

  // Countdown on the real clock. If the visitor leaves for the ad tab,
  // the wait is over as soon as they come back.
  function adWait(seconds) {
    const end = Date.now() + seconds * 1000;
    let left = false;
    const onVis = () => { if (document.hidden) left = true; };
    document.addEventListener("visibilitychange", onVis);
    return new Promise((res) => {
      const tick = () => {
        const s = Math.max(0, Math.ceil((end - Date.now()) / 1000));
        count.textContent = s;
        if (!document.hidden && (s === 0 || left)) {
          document.removeEventListener("visibilitychange", onVis);
          return res();
        }
        setTimeout(tick, 250);
      };
      tick();
    });
  }

  document.querySelectorAll(".dl").forEach((btn) => btn.addEventListener("click", async () => {
    // the click itself also triggers the popunder script
    if (busy || !current) return;
    const type = btn.dataset.type;
    if (type === "hd" && HD_DIRECT_LINK) window.open(HD_DIRECT_LINK, "_blank", "noopener");
    busy = true; show(err, false); show(ready, false); show(result, false); show(wait, true);
    const job = post("/api/prepare", { id: current.id, type }); // starts right away
    job.catch(() => {});
    try {
      await adWait(WAIT[type] || 3);
      const file = await job;
      saveBtn.href = "/api/file/" + file.token;
      saveBtn.setAttribute("download", file.name);
      show(wait, false); show(ready, true); show(result, true);
      if (!IOS) { await sleep(150); saveBtn.click(); }  // desktop/Android: save starts by itself
      ready.scrollIntoView({ behavior: "smooth", block: "center" });
      setTimeout(socialBar, 2500);
    } catch (ex) {
      show(wait, false); fail(ex.message); show(result, true);
    } finally { busy = false; }
  }));

  $("again").addEventListener("click", () => {
    reset(); show(err, false); input.focus();
    window.scrollTo({ top: 0, behavior: "smooth" });
  });
})();
