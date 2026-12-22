// The walkthroughs' player (walkthrough.html): pictures of the pages, the next click ringed.
// A click on the ring goes on; Play moves a pointer and clicks by itself, one chapter or all.
{
const $ = id => document.getElementById("wk-" + id), W = JSON.parse(document.getElementById("walk").textContent), S = W.steps, last = S.length - 1;
const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
const chapters = [...new Set(S.map(s => s.chapter))];
let i = 0, size = "", playing = "", run = 0, at = null;      // playing: "" / "one" chapter / "all"; at: the pointer, in the stage
const pickSize = () => $("stage").clientWidth < 560 ? "phone" : "laptop";
const src = k => `${W.base}${size}/${k + 1}.jpg?v=${encodeURIComponent(W.recorded)}`;
const wait = ms => new Promise(r => setTimeout(r, ms));

$("chapters").append(...chapters.map(c => { const b = document.createElement("button"); b.type = "button"; b.dataset.c = b.textContent = c; return b; }));
$("chapters").onclick = e => { const c = e.target.dataset.c; if (c) user(S.findIndex(s => s.chapter === c)); };

function place(el, b, f, pad) {
  el.hidden = !b;
  if (!b) return;
  const x = Math.max(0, b[0] - pad), y = Math.max(0, b[1] - pad);
  el.style.cssText = `left:${x / f.w * 100}%;top:${y / f.h * 100}%;width:${(Math.min(f.w, b[0] + b[2] + pad) - x) / f.w * 100}%;height:${(b[1] + b[3] + pad - y) / f.h * 100}%`;
}
const scale = () => $("sheet").clientWidth / W[size][i].w;
const seen = b => { const k = scale(), w = $("win"); return b[1] * k >= w.scrollTop && (b[1] + b[3]) * k <= w.scrollTop + w.clientHeight; };
function reveal(b, smooth) {
  const k = scale(), w = $("win");
  w.scrollTo({ top: Math.max(0, (b[1] + b[3] / 2) * k - w.clientHeight / 2), behavior: smooth && !calm ? "smooth" : "instant" });
}
const chip = () => { const h = W[size][i].hot; $("more").hidden = playing || !h || seen(h); };

function show() {
  const me = ++run;                                       // a newer show ends the older one's animation
  size = pickSize();
  const s = S[i], f = W[size][i], pic = $("pic");
  $("title").textContent = s.title;
  $("text").textContent = s.say;
  $("n").textContent = `Step ${i + 1} of ${S.length}`;
  $("back").disabled = !i;
  $("next").textContent = i === last ? "Start again" : "Next";
  const part = document.createElement("b");                // the part as a tag, its tab's look: "Play Prepare" read as a phrase
  part.textContent = s.chapter;
  $("play").replaceChildren(...playing ? ["Pause"] : ["▶ Play", part]);
  $("play").setAttribute("aria-label", playing ? "Pause" : `Play the part “${s.chapter}”`);
  $("all").disabled = !!playing;
  $("stage").classList.toggle("play", !!playing);
  for (const b of $("chapters").children) b.dataset.c === s.chapter ? b.setAttribute("aria-current", "step") : b.removeAttribute("aria-current");
  $("sheet").style.maxWidth = (size === "phone" ? 480 : 1250) + "px";
  pic.width = f.w; pic.height = f.h;
  pic.alt = `Explorer page: ${s.title}`;
  pic.src = src(i);
  place($("mark"), f.mark, f, 6);
  place($("hot"), f.hot, f, 5);
  $("hot").setAttribute("aria-label", `Click here: ${s.title}`);
  $("win").scrollTo({ top: 0, behavior: "instant" });
  if (f.mark && !seen(f.mark)) reveal(f.mark);          // as if the reader had scrolled to what the step is about
  $("cur").toggleAttribute("hidden", !playing);          // an svg has no .hidden property
  chip();
  history.replaceState(null, "", `#step-${i + 1}`);
  for (const k of [i + 1, i + 2]) if (k <= last) new Image().src = src(k);
  if (playing) watch(f, me);
}
// Play: the page, the pointer over the fields and on to the button, a click, the next page
async function watch(f, me) {
  const off = () => me !== run, w = $("win"), cur = $("cur");
  const spot = (b, fx, fy) => { const k = scale(), o = $("sheet").offsetLeft; return [o + (b[0] + b[2] * fx) * k, (b[1] + b[3] * fy) * k - w.scrollTop]; };
  const put = p => { at = p; cur.style.transform = `translate(${p[0]}px,${p[1]}px)`; };
  const tween = (ms, f) => new Promise(done => {
    if (calm) { f(1); return done(); }
    const t0 = performance.now();
    requestAnimationFrame(function step(t) {
      if (off()) return done();
      const x = Math.min(1, Math.max(0, (t - t0) / ms));
      f(x < .5 ? 2 * x * x : 1 - 2 * (1 - x) * (1 - x));
      x < 1 ? requestAnimationFrame(step) : done();
    });
  });
  const move = (p, ms) => { const a = at; return tween(ms, x => put([a[0] + (p[0] - a[0]) * x, a[1] + (p[1] - a[1]) * x])); };
  put(at || [w.clientWidth * .6, w.clientHeight * .7]);
  await $("pic").decode().catch(() => {});
  await wait(calm ? 900 : 250);
  if (off()) return;
  if (!f.hot) { await wait(900); if (!off()) { playing = ""; show(); } return; }
  if (f.mark) { await move(spot(f.mark, .55, Math.min(.5, 60 / f.mark[3])), 400); await wait(200); }
  if (off()) return;
  if (!seen(f.hot)) {
    const y = w.scrollTop, k = scale(), to = Math.max(0, Math.min(w.scrollHeight - w.clientHeight, (f.hot[1] + f.hot[3] / 2) * k - w.clientHeight / 2));
    await tween(400, x => { w.scrollTop = y + (to - y) * x; });
  }
  if (off()) return;
  const p = spot(f.hot, .5, .5);
  await move(p, 500);
  if (off()) return;
  if (!calm) $("ring").animate([{ opacity: 1, transform: `translate(${p[0]}px,${p[1]}px) scale(.3)` }, { opacity: 0, transform: `translate(${p[0]}px,${p[1]}px) scale(1.3)` }], 380);
  await wait(260);
  if (off()) return;
  if (playing === "one" && S[i + 1].chapter !== S[i].chapter) playing = "";     // this chapter is over; the next one waits
  go(i + 1);
}
function go(k) { i = Math.min(last, Math.max(0, k)); show(); }
function user(k) { playing = ""; go(k); }

$("hot").onclick = e => { e.stopPropagation(); go(i + 1); };
$("sheet").onclick = () => {                              // a click elsewhere points to the right place
  const h = W[size][i].hot;
  if (!h || playing) return;
  if (!seen(h)) reveal(h, true);
  $("hot").classList.remove("miss"); void $("hot").offsetWidth; $("hot").classList.add("miss");
};
$("hot").addEventListener("animationend", () => $("hot").classList.remove("miss"));
$("more").onclick = () => reveal(W[size][i].hot, true);
$("win").addEventListener("scroll", chip, { passive: true });
$("back").onclick = () => user(i - 1);
$("next").onclick = () => user(i === last ? 0 : i + 1);
$("play").onclick = () => {                               // the chapter shown, from this step on
  playing = playing ? "" : "one"; at = null;
  if (playing && i === last) i = S.findIndex(s => s.chapter === S[last].chapter);
  show();
};
$("all").onclick = () => { playing = "all"; at = null; i = 0; show(); };
addEventListener("keydown", e => {
  if (e.target.matches("input, textarea, select") || e.altKey || e.ctrlKey || e.metaKey) return;
  if (e.key === "ArrowRight" && i < last) user(i + 1);
  if (e.key === "ArrowLeft" && i) user(i - 1);
});
const fromHash = () => { const m = /^#step-(\d+)$/.exec(location.hash); return m ? m[1] - 1 : 0; };
addEventListener("hashchange", () => user(fromHash()));
const ro = new ResizeObserver(() => { if (pickSize() !== size) show(); else chip(); });
// the player fills what the header leaves of the window
const fit = () => $("page").style.setProperty("--top", $("page").getBoundingClientRect().top + scrollY + "px");
addEventListener("resize", fit);
fit();
go(fromHash());
ro.observe($("stage"));
}
