(() => {
  const $ = (id) => document.getElementById(id);
  const form = $("form"), input = $("url"), err = $("err"), loading = $("loading"),
        result = $("result"), wait = $("wait"), count = $("count"), go = $("go");
  // ---- AD SETTINGS ----
  // Seconds of countdown (with banner ad) before each download starts
  const WAIT = { mp4: 3, mp3: 3, hd: 8 };
  // HD only: Adsterra/Monetag "Direct Link" URL, opened in a new tab when HD is clicked
  const HD_DIRECT_LINK = "https://araplhn.org/4/ed94fe94df37be90bcee4f3466d32a24";
  let current = null, busy = false;

  const show = (el, on) => (el.hidden = !on);
  const fail = (msg) => { err.textContent = msg; show(err, true); };

  async function post(path, body) {
    const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    let data = {};
    try { data = await r.json(); } catch (_) {}
    if (!r.ok) throw new Error(data.detail || "Something went wrong. Please try again.");
    return data;
  }

  // Paste / Clear button + auto-start on every paste of a TikTok link
  const pasteBtn = $("paste");
  const isTT = (t) => /tiktok\.com\//i.test(t);
  const go2 = () => (form.requestSubmit ? form.requestSubmit() : go.click());
  const setBtn = () => { pasteBtn.textContent = input.value.trim() ? "Clear" : "Paste"; };
  input.addEventListener("input", setBtn);
  input.addEventListener("paste", () => setTimeout(() => { setBtn(); if (isTT(input.value)) go2(); }, 60));
  pasteBtn.addEventListener("click", async () => {
    show(err, false);
    if (input.value.trim()) {
      input.value = ""; current = null; setBtn(); show(result, false); input.focus();
      return;
    }
    try {
      const t = ((await navigator.clipboard.readText()) || "").trim();
      if (!t) throw new Error("empty");
      input.value = t; setBtn();
      if (isTT(t)) go2(); else fail("The copied text is not a TikTok link.");
    } catch (_) {
      input.focus();
      fail("Tap and hold the box above, then choose Paste.");
    }
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (busy) return;
    show(err, false); show(result, false); show(wait, false);
    const url = input.value.trim();
    if (!/tiktok\.com\//i.test(url)) return fail("Please paste a valid TikTok link.");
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

  document.querySelectorAll(".dl").forEach((btn) => btn.addEventListener("click", async () => {
    // the click itself also triggers the popunder script (if installed)
    if (busy || !current) return;
    busy = true; show(err, false); show(result, false); show(wait, true);
    const type = btn.dataset.type;
    if (type === "hd" && HD_DIRECT_LINK) window.open(HD_DIRECT_LINK, "_blank", "noopener");
    let n = WAIT[type] || 5; count.textContent = n;
    const timer = new Promise((res) => {
      const t = setInterval(() => { n--; count.textContent = Math.max(n, 0); if (n <= 0) { clearInterval(t); res(); } }, 1000);
    });
    try {
      const [file] = await Promise.all([post("/api/prepare", { id: current.id, type }), timer]);
      const a = document.createElement("a");
      a.href = "/api/file/" + file.token; a.download = file.name;
      document.body.appendChild(a); a.click(); a.remove();
      show(result, true);
    } catch (ex) {
      await timer; fail(ex.message); show(result, true);
    } finally { busy = false; show(wait, false); }
  }));

  $("again").addEventListener("click", () => {
    current = null; input.value = ""; setBtn(); show(result, false); show(err, false); input.focus();
    window.scrollTo({ top: 0, behavior: "smooth" });
  });
})();
