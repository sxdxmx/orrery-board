/* A report's page (bin/boardreport.py puts this into every page it draws): the small word beside what is pointed at, a
   picture seen large, two pictures wiped over one another, a value read off a line, the way to a figure or a chapter,
   an answer to copy, and a post's number that opens it in the viewer around it. */
"use strict";
(() => {
  const tip = document.getElementById("tip"), large = document.getElementById("large");
  let held = null;
  const hide = () => { tip.hidden = true; held = null; };
  const show = (target, x, y) => {
    held = target; tip.textContent = target.dataset.tip; tip.hidden = false;
    const box = tip.getBoundingClientRect(), gap = 14;
    tip.style.left = Math.max(12, Math.min(x - box.width / 2, innerWidth - box.width - 12)) + "px";
    tip.style.top = (y - box.height - gap > 8 ? y - box.height - gap : y + gap + 8) + "px";
  };
  document.addEventListener("pointermove", (event) => {
    if (event.pointerType === "touch") return;
    const target = event.target.closest("[data-tip]");
    if (target) show(target, event.clientX, event.clientY); else if (held) hide();
  });
  document.addEventListener("focusin", (event) => {
    if (event.target.dataset.tip && event.target.matches(":focus-visible")) { const box = event.target.getBoundingClientRect(); show(event.target, box.left + box.width / 2, box.top); }
  });
  document.addEventListener("focusout", hide);
  addEventListener("scroll", hide, { passive: true });
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const goTo = (id) => {
    const place = document.getElementById(id);
    if (!place) return;
    for (let fold = place.closest("details"); fold; fold = fold.parentElement.closest("details")) fold.open = true;
    place.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: place.offsetHeight > innerHeight * .7 ? "start" : "center" });
    place.classList.remove("flash"); void place.offsetWidth; place.classList.add("flash");
  };
  const taken = (text) => {  // the old way works inside a shut frame too, as long as it is still the finger's own moment
    const area = document.createElement("textarea");
    area.value = text; area.setAttribute("readonly", ""); area.style.cssText = "position:fixed;top:0;left:0;opacity:0;font-size:16px";
    document.body.append(area); area.select(); area.setSelectionRange(0, text.length);
    let done = false;
    try { done = document.execCommand("copy"); } catch { /* not here */ }
    area.remove();
    return done;
  };
  const copy = async (button) => {
    let done = taken(button.dataset.copy);
    if (!done) try { await navigator.clipboard.writeText(button.dataset.copy); done = true; } catch { /* a frame may not */ }
    if (!done && window.parent !== window) { window.parent.postMessage({ orreryBoardCopy: button.dataset.copy }, "*"); return; }  // the viewer does it, and says so
    if (!done) return;
    const word = button.textContent;
    button.textContent = button.dataset.done; button.classList.add("done"); button.focus({ preventScroll: true });
    setTimeout(() => { button.textContent = word; button.classList.remove("done"); }, 1600);
  };
  document.addEventListener("click", (event) => {
    const post = event.target.closest("[data-post]");
    if (post && window.parent !== window) { window.parent.postMessage({ orreryBoardPost: Number(post.dataset.post) }, "*"); return; }
    const way = event.target.closest("[data-to]");
    if (way) { hide(); goTo(way.dataset.to); return; }
    const words = event.target.closest(".copy");
    if (words) { if (!words.classList.contains("done")) copy(words); return; }
    const said = event.target.closest("[data-tip]");
    if (said) { if (held === said && event.pointerType === "touch") hide(); else { const box = said.getBoundingClientRect(); show(said, Math.min(event.clientX || box.left, innerWidth), box.top); } return; }
    hide();
    const shot = event.target.closest(".shot");
    if (shot) { const img = shot.querySelector("img"), big = large.querySelector("img"); big.src = img.src; big.alt = img.alt; large.showModal(); return; }
    if (event.target.closest("#large")) large.close();
  });
  document.addEventListener("keydown", (event) => {  // Esc inside the frame does not reach the viewer around it
    if (event.key === "Escape" && !large.open && window.parent !== window) window.parent.postMessage({ orreryBoardClose: true }, "*");
  });
  addEventListener("beforeprint", () => { for (const fold of document.querySelectorAll("details:not(.toc *)")) fold.open = true; });  // paper unfolds nothing
  for (const wipe of document.querySelectorAll(".wipe")) {
    const range = wipe.querySelector("input");
    range.addEventListener("input", () => wipe.style.setProperty("--at", range.value + "%"));
  }
  for (const plot of document.querySelectorAll(".plot[data-lines]")) {  // the value nearest to where one points
    const field = plot.querySelector(".field"), spot = plot.querySelector(".spot"), lines = JSON.parse(plot.dataset.lines), names = JSON.parse(plot.dataset.names);
    const axis = [plot.querySelector(".xname").textContent, plot.querySelector(".yname").textContent];
    const read = (event) => {
      const box = field.getBoundingClientRect(), x = event.clientX - box.left, y = event.clientY - box.top;
      let best = null, far = 60 * 60;
      lines.forEach((line, index) => line.forEach((point) => {
        const away = (point[2] / 100 * box.width - x) ** 2 + (point[3] / 100 * box.height - y) ** 2;
        if (away < far) { far = away; best = [index, point]; }
      }));
      spot.hidden = !best;
      if (!best) { hide(); return; }
      const [index, point] = best;
      spot.style.left = point[2] + "%"; spot.style.top = point[3] + "%";
      spot.dataset.tip = `${lines.length > 1 ? names[index] + "　" : ""}${point[1]}　（${axis[0]} ${point[0]}）`;
      show(spot, box.left + point[2] / 100 * box.width, box.top + point[3] / 100 * box.height);
    };
    field.addEventListener("pointermove", (event) => { read(event); event.stopPropagation(); });
    field.addEventListener("pointerdown", read);
    field.addEventListener("pointerleave", () => { spot.hidden = true; hide(); });
  }
  const toc = document.querySelector(".toc");
  if (toc) {  // beside the text on a wide page, once the opening is past; the chapter one is in is marked
    const chapters = [...document.querySelectorAll("h2.chapter")], ways = [...toc.querySelectorAll("[data-to]")];
    if (innerWidth < 760) toc.querySelector("details").open = false;
    const mark = () => {
      const past = chapters.filter((chapter) => chapter.getBoundingClientRect().top < innerHeight * .4), here = past.length ? past[past.length - 1].id : null;
      toc.classList.toggle("on", !!here);
      for (const way of ways) way.classList.toggle("here", way.dataset.to === here);
    };
    addEventListener("scroll", mark, { passive: true });
    addEventListener("resize", mark);
    mark();
  }
})();
