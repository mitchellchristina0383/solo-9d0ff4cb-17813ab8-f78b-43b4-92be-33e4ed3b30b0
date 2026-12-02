/* 磁带库盘点台前端：所有写操作走 JSON API，成功后刷新页面以映射磁盘上的真实状态。 */
(function () {
  const toast = document.getElementById("toast");

  function notify(message, bad) {
    if (!toast) return;
    toast.textContent = message;
    toast.className = "toast" + (bad ? " bad" : "");
    toast.hidden = false;
    clearTimeout(notify._timer);
    notify._timer = setTimeout(() => { toast.hidden = true; }, 5200);
  }

  async function api(path, options) {
    const opts = Object.assign({ headers: { "Content-Type": "application/json" } }, options || {});
    const response = await fetch(path, opts);
    let data;
    try { data = await response.json(); } catch (e) { data = { ok: false, error: "服务返回了无法解析的内容。" }; }
    if (!response.ok || !data.ok) {
      throw new Error(data.error || "操作失败。");
    }
    return data;
  }

  async function withBusy(button, fn) {
    const old = button ? button.textContent : null;
    if (button) { button.disabled = true; button.textContent = "处理中…"; }
    try { return await fn(); }
    finally {
      if (button) { button.disabled = false; button.textContent = old; }
    }
  }

  function formJSON(form) {
    const data = {};
    new FormData(form).forEach((value, key) => {
      if (key === "found") return; // 按钮值不参与提交，found 由按钮单独决定
      data[key] = value;
    });
    return data;
  }

  // ---- 首页：移架 / 退役
  const placeForm = document.getElementById("place-form");
  if (placeForm) {
    placeForm.addEventListener("submit", (event) => {
      event.preventDefault();
      withBusy(placeForm.querySelector("button"), async () => {
        try {
          await api("/api/tapes/place", { method: "POST", body: JSON.stringify(formJSON(placeForm)) });
          notify("已追加登记，刷新目录。");
          setTimeout(() => location.reload(), 350);
        } catch (error) { notify(error.message, true); }
      });
    });
  }

  const retireForm = document.getElementById("retire-form");
  if (retireForm) {
    retireForm.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!confirm("退役是终态，确认登记退役？")) return;
      withBusy(retireForm.querySelector("button"), async () => {
        try {
          await api("/api/tapes/retire", { method: "POST", body: JSON.stringify(formJSON(retireForm)) });
          notify("已登记退役。");
          setTimeout(() => location.reload(), 350);
        } catch (error) { notify(error.message, true); }
      });
    });
  }

  // ---- 首页：封存写入段
  const sealForm = document.getElementById("seal-form");
  if (sealForm) {
    sealForm.addEventListener("submit", (event) => {
      event.preventDefault();
      withBusy(sealForm.querySelector("button"), async () => {
        try {
          await api("/api/segments/seal", { method: "POST", body: "{}" });
          notify("当前写入段已封存，并新建了写入段。");
          setTimeout(() => location.reload(), 350);
        } catch (error) { notify(error.message, true); }
      });
    });
  }

  // ---- 首页：重建条码索引
  const rebuildForm = document.getElementById("index-rebuild-form");
  if (rebuildForm) {
    rebuildForm.addEventListener("submit", (event) => {
      event.preventDefault();
      withBusy(rebuildForm.querySelector("button"), async () => {
        try {
          const data = await api("/api/index/rebuild", { method: "POST", body: "{}" });
          const r = data.result;
          notify("索引已重建：扫描正文 " + r.lines_read + " 行，定位 " + r.barcode_count + " 个条码；之后查带只读该条码的记录。");
          setTimeout(() => location.reload(), 500);
        } catch (error) { notify(error.message, true); }
      });
    });
  }

  // ---- 首页：归并相邻两段
  document.querySelectorAll(".merge-btn").forEach((button) => {
    button.addEventListener("click", () => {
      const left = button.dataset.left;
      const right = button.dataset.right;
      const simulate = button.dataset.simulate === "1";
      const prompt = simulate
        ? "演示写盘失败：将尝试归并，并在提交前模拟失败。原段与期间登记应保持不变。继续？"
        : "归并 " + left + " + " + right + "？段内被较新记录覆盖的条目会被删除；归并写盘失败会沿用原段。";
      if (!confirm(prompt)) return;
      withBusy(button, async () => {
        try {
          const result = await api("/api/segments/merge", {
            method: "POST",
            body: JSON.stringify({ left, right, simulate_failure: simulate }),
          });
          const r = result.result;
          notify("归并完成：保留 " + r.kept_count + " 条，删除 " + r.dropped_count + " 条；回收旧段 " + (r.reclaimed.length || 0) + " 个。");
          setTimeout(() => location.reload(), 500);
        } catch (error) {
          notify(error.message, true);
          if (!simulate) {
            // 真实失败时也刷新，便于核对原段仍在
            setTimeout(() => location.reload(), 1200);
          }
        }
      });
    });
  });

  // ---- 首页：开始盘点
  const invStart = document.getElementById("inventory-start-form");
  if (invStart) {
    invStart.addEventListener("submit", (event) => {
      event.preventDefault();
      withBusy(invStart.querySelector("button"), async () => {
        try {
          const data = await api("/api/inventories", { method: "POST", body: JSON.stringify(formJSON(invStart)) });
          location.href = data.url;
        } catch (error) { notify(error.message, true); }
      });
    });
  }

  // ---- 盘点页
  const inv = window.INV;
  if (!inv) return;

  const checkForm = document.getElementById("check-form");
  if (checkForm) {
    let found = true;
    checkForm.querySelectorAll("button[type=submit]").forEach((button) => {
      button.addEventListener("click", () => { found = button.dataset.found === "1"; });
    });
    checkForm.addEventListener("submit", (event) => {
      event.preventDefault();
      const payload = formJSON(checkForm);
      payload.found = found;
      withBusy(checkForm.querySelector("button[data-found='1']"), async () => {
        try {
          const data = await api("/api/inventories/" + inv.id + "/check", {
            method: "POST", body: JSON.stringify(payload),
          });
          const box = document.getElementById("check-result");
          box.hidden = false;
          box.className = "result-box ok";
          box.textContent = "已登记：" + data.record.barcode + " → " + data.record.result +
            "（开始库位 " + (data.record.expected_shelf || "无") +
            "，当前 " + (data.record.current_shelf || data.record.current_status || "无") + "）";
          notify("扫描已登记。");
          setTimeout(() => location.reload(), 650);
        } catch (error) {
          const box = document.getElementById("check-result");
          box.hidden = false;
          box.className = "result-box bad";
          box.textContent = error.message;
          notify(error.message, true);
        }
      });
    });
  }

  const lookupForm = document.getElementById("lookup-form");
  if (lookupForm) {
    lookupForm.addEventListener("submit", (event) => {
      event.preventDefault();
      const barcode = lookupForm.querySelector("input[name=barcode]").value.trim();
      if (!barcode) return;
      withBusy(lookupForm.querySelector("button"), async () => {
        try {
          const data = await api(inv.lookupBase.replace("__BARCODE__", encodeURIComponent(barcode)));
          const box = document.getElementById("lookup-result");
          box.hidden = false;
          box.className = "result-box ok";
          const lines = [];
          lines.push("条码 " + data.barcode);
          lines.push("开始盘点时：" + (data.snapshot_shelf ? "在架 " + data.snapshot_shelf : (data.retired_at_start ? "已退役" : "不在目录")));
          if (data.current) {
            lines.push("当前：" + (data.current.status === "retired" ? "已退役" : "在架 " + data.current.shelf) + "（seq " + data.current.seq + "）");
          } else {
            lines.push("当前：目录中无登记");
          }
          lines.push("清单来自开始时的段引用与 seq 栅栏，不复制目录。");
          box.textContent = lines.join("；");
        } catch (error) {
          const box = document.getElementById("lookup-result");
          box.hidden = false;
          box.className = "result-box bad";
          box.textContent = error.message;
        }
      });
    });
  }

  const closeButton = document.getElementById("inventory-close");
  if (closeButton) {
    closeButton.addEventListener("click", () => {
      if (!confirm("结束盘点？结束后快照不再保护旧段，下次归并会回收。")) return;
      withBusy(closeButton, async () => {
        try {
          const data = await api("/api/inventories/" + inv.id + "/close", { method: "POST", body: "{}" });
          notify("盘点已结束；回收旧段 " + (data.reclaimed.length || 0) + " 个。");
          setTimeout(() => location.reload(), 500);
        } catch (error) { notify(error.message, true); }
      });
    });
  }

  const gcButton = document.getElementById("inventory-gc");
  if (gcButton) {
    gcButton.addEventListener("click", () => {
      withBusy(gcButton, async () => {
        try {
          const data = await api("/api/inventories/" + inv.id + "/gc", { method: "POST", body: "{}" });
          notify("回收旧段 " + (data.reclaimed.length || 0) + " 个。");
        } catch (error) { notify(error.message, true); }
      });
    });
  }
})();
