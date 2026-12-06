(() => {
  const $ = (id) => document.getElementById(id);
  const form = $("form"), input = $("url"), err = $("err"), loading = $("loading"),
        result = $("result"), wait = $("wait"), count = $("count"), go = $("go"),
        ready = $("ready"), saveBtn = $("save"), pasteBtn = $("paste");
  const T = Object.assign({ paste: "Paste", clear: "Clear", eLink: "Please paste a valid TikTok link.",
    ePaste: "Tap and hold the box above, then choose Paste.", eNot: "The copied text is not a TikTok link." }, window.T || {});

  // ---- AD SETTINGS ----
  // Seconds of countdown (with banner ad) before the Save button appears
  const WAIT = { mp4: 0, mp3: 5, hd: 5, photo: 5 };
  // HD only: Adsterra "Smartlink" opened in a new tab when HD is clicked
  const HD_DIRECT_LINK = "";  // no new tabs
  const IOS = /iPhone|iPad|iPod/i.test(navigator.userAgent);

  // Social Bar: loads only after a file is ready, once per visit
  const SOCIAL_BAR = "https://bellnewyork.org/14/124d8d6ae618081b30f2a6fc9927201f";  // in-page, once per visit
  let sbDone = false;
  function socialBar() {
    try { if (sessionStorage.getItem("sb")) sbDone = true; else sessionStorage.setItem("sb", "1"); } catch (_) {}
    if (sbDone || !SOCIAL_BAR) return;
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

  // ---- Paste (always replaces the old link) + auto-start on every paste ----
  const submit = () => (form.requestSubmit ? form.requestSubmit() : go.click());
  const setBtn = () => { pasteBtn.textContent = T.paste; };
  setBtn();
  input.addEventListener("input", setBtn);
  // tapping the box selects the old link, so a manual paste replaces it
  input.addEventListener("focus", () => setTimeout(() => { try { input.select(); } catch (_) {} }, 0));
  input.addEventListener("paste", () => setTimeout(() => { if (isTT(input.value)) { busy = false; submit(); } }, 60));
  async function readClip() {
    if (!navigator.clipboard || !navigator.clipboard.readText) throw new Error("no clipboard");
    const once = () => Promise.race([navigator.clipboard.readText(),
      sleep(8000).then(() => { throw new Error("timeout"); })]);
    try { return await once(); }
    catch (e) { window.focus(); return await once(); }  // iPhone: page may lose focus after a download
  }
  pasteBtn.addEventListener("click", async () => {
    show(err, false);
    try {
      const t = ((await readClip()) || "").trim();
      if (!t) throw new Error("empty");
      if (!isTT(t)) { fail(T.eNot); return; }
      reset(); input.value = t; busy = false; submit();
    } catch (e) {
      input.focus(); input.select(); fail(T.ePaste);
      try { navigator.sendBeacon("/api/log", JSON.stringify({ e: String((e && e.name) || "") + ": " + String((e && e.message) || e), ua: navigator.userAgent })); } catch (_) {}
    }
  });

  const gallery = $("gallery");
  function home() { result.after(wait); wait.after(ready); }  // put wait/save back under the result
  function reset() {
    home(); gallery.innerHTML = ""; show(gallery, false);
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
      const isPh = current.type === "photos";
      document.querySelectorAll('.dl[data-type="mp4"],.dl[data-type="hd"]').forEach((b) => show(b, !isPh));
      show(document.querySelector('.dl[data-type="mp3"]'), !isPh || current.music);
      home(); gallery.innerHTML = "";
      if (isPh) {
        $("title").textContent = (current.count + " " + (T.photos || "Photos")) + (current.title ? " · " + current.title : "");
        for (let i = 0; i < current.count; i++) {
          const d = document.createElement("div"); d.className = "ph";
          const im = document.createElement("img"); im.loading = "lazy"; im.alt = "";
          im.src = "/api/photo/" + current.id + "/" + i + "?inline=1";
          const n = document.createElement("span"); n.className = "num"; n.textContent = i + 1;
          const b = document.createElement("button"); b.className = "primary";
          b.textContent = "⬇ " + (T.photo || "Download") + " " + (i + 1);
          b.addEventListener("click", () => savePhoto(i));
          d.append(im, n, b); gallery.append(d);
        }
      }
      show(gallery, isPh);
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
    home();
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

  // Photo posts: every photo is its own download, each with an ad + short wait
  async function savePhoto(i) {
    if (busy || !current) return;
    if (HD_DIRECT_LINK) window.open(HD_DIRECT_LINK, "_blank", "noopener");
    busy = true; show(err, false); show(ready, false);
    const card = gallery.querySelectorAll(".ph")[i]; card.after(wait); wait.after(ready); show(wait, true);
    wait.scrollIntoView({ behavior: "smooth", block: "center" });
    try {
      await adWait(WAIT.photo);
      saveBtn.href = "/api/photo/" + current.id + "/" + i;
      saveBtn.setAttribute("download", "");
      show(wait, false); show(ready, true);
      if (!IOS) { await sleep(150); saveBtn.click(); }
      ready.scrollIntoView({ behavior: "smooth", block: "center" });
      setTimeout(socialBar, 2500);
    } catch (ex) { show(wait, false); fail(ex.message); }
    finally { busy = false; }
  }

  $("again").addEventListener("click", () => {
    reset(); show(err, false); input.focus();
    window.scrollTo({ top: 0, behavior: "smooth" });
  });
})();
