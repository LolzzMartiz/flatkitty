/* a "Mark as paid" button on each row of the owner's Settle up card (drawn by drawSettleUp in app.js).
   A tap records that row as a payment from its payer to its receiver (POST /api/settle-up/record), so the plan
   clears and every balance moves. Each row carries one idempotency key, so a double tap or a retry records once. */
(function () {
  "use strict";
  let busyNow = false;
  const newKey = () => (window.crypto && crypto.randomUUID) ? crypto.randomUUID()
    : "k" + Date.now().toString(36) + Math.random().toString(36).slice(2);

  async function decorate(body) {
    if (busyNow || !body.children.length || body.querySelector("[data-settle-paid]")) return;
    let plan;
    try { plan = (await api("/api/settle-up")).plan || []; } catch { return; }
    const rows = Array.from(body.children);
    if (rows.length !== plan.length || body.querySelector("[data-settle-paid]")) return;
    rows.forEach((row, i) => {
      const t = plan[i], key = newKey();
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn sm";
      btn.dataset.settlePaid = "1";
      btn.textContent = "Mark as paid";
      btn.setAttribute("aria-label", `Mark as paid: ${t.from_name} pays ${t.to_name}`);
      btn.style.marginLeft = "8px";
      btn.addEventListener("click", () => busy(btn, async () => {
        busyNow = true;
        try {
          const d = await api("/api/settle-up/record", { method: "POST",
            body: { from_id: t.from, to_id: t.to, amount: t.amount / 100, client_key: key } });
          toast(`Recorded: ${t.from_name} paid ${t.to_name} ${money(t.amount)}`);
          if (!(d.plan || []).length) { const card = document.getElementById("ov-settle"); if (card) card.hidden = true; body.replaceChildren(); }
          else if (typeof drawSettleUp === "function") await drawSettleUp();
        } catch (e) { toast(e.message, true); } finally { busyNow = false; decorate(body); }
      }));
      row.appendChild(btn);
    });
  }

  function watch() {
    const body = document.getElementById("ov-settle-body");
    if (!body || body.dataset.settleWatch) return;
    body.dataset.settleWatch = "1";
    new MutationObserver(() => decorate(body)).observe(body, { childList: true });
    decorate(body);
  }
  new MutationObserver(watch).observe(document.documentElement, { childList: true, subtree: true });
  watch();
})();
