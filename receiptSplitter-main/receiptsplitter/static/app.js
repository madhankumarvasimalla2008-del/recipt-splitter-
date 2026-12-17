(() => {
  "use strict";

  const PALETTE = [
    "#38bdf8", "#a78bfa", "#34d399", "#fb7185",
    "#fbbf24", "#22d3ee", "#f472b6", "#818cf8",
  ];

  const PRESETS = {
    bistro: {
      currency: "$",
      text: [
        "Margherita Pizza 14.00",
        "2x Garlic Knots 8.00",
        "Caesar Salad 11.50",
        "Sparkling Water 4.50",
        "Subtotal 38.00",
        "Tax 3.04",
        "Total 41.04",
      ].join("\n"),
    },
    brunch: {
      currency: "₹",
      text: [
        "Masala Dosa ₹180.00",
        "2x Filter Coffee ₹160.00",
        "Avocado Toast ₹320.00",
        "Subtotal ₹660.00",
        "Tax ₹33.00",
        "Total ₹693.00",
      ].join("\n"),
    },
    movie: {
      currency: "€",
      text: [
        "2x Cinema Ticket €24.00",
        "Large Popcorn €8.50",
        "Nachos & Dip €6.50",
        "Subtotal €39.00",
        "Tax €3.50",
        "Total €42.50",
      ].join("\n"),
    },
  };

  let sessionId = localStorage.getItem("receipt_splitter_session") || "";
  let people = ["Alex", "Sam"];
  let activePerson = "Alex";
  let currentState = null;
  let activeFilter = "all";
  let searchQuery = "";
  let undoStack = [];
  let redoStack = [];
  let wasReady = false;

  // Image preview state (client-side only)
  let selectedDataUrl = "";
  let selectedFilename = "";
  let previewObjectUrl = "";
  let previewZoom = 1;
  let previewRotation = 0;

  // Payer state
  let payerMode = "single";
  let singlePayer = "Alex";
  let multiPayers = {};

  const $ = (id) => document.getElementById(id);

  function colorFor(name) {
    const idx = people.indexOf(name);
    if (idx >= 0) return PALETTE[idx % PALETTE.length];
    let hash = 0;
    for (let i = 0; i < name.length; i++) hash = (hash * 31 + name.charCodeAt(i)) | 0;
    return PALETTE[Math.abs(hash) % PALETTE.length];
  }

  function currencySymbol() {
    return currentState?.extras?.currency || $("currencySelect").value || "$";
  }

  function fmt(amount) {
    const sym = currencySymbol();
    const num = Number(amount || 0);
    return sym === "¥" ? `${sym}${Math.round(num)}` : `${sym}${num.toFixed(2)}`;
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function showStatus(msg, kind = "ok") {
    const box = $("statusBox");
    box.textContent = msg;
    box.className = `status show ${kind}`;
  }

  function clearStatus() {
    $("statusBox").className = "status";
  }

  function pushUndoSnapshot() {
    if (!currentState) return;
    undoStack.push(JSON.stringify({ state: currentState, people: [...people] }));
    if (undoStack.length > 40) undoStack.shift();
    redoStack = [];
    updateHistoryButtons();
  }

  function updateHistoryButtons() {
    $("undoBtn").disabled = undoStack.length === 0;
    $("redoBtn").disabled = redoStack.length === 0;
  }

  async function api(path, payload, { recordUndo = false } = {}) {
    if (recordUndo && currentState) pushUndoSnapshot();
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...payload, session_id: sessionId || null }),
    });
    const data = await res.json();
    if (data.session_id) {
      sessionId = data.session_id;
      localStorage.setItem("receipt_splitter_session", sessionId);
    }
    if (!res.ok || data.error) {
      if (recordUndo && undoStack.length > 0) undoStack.pop();
      updateHistoryButtons();
      throw new Error(data.error || "Request failed");
    }
    return data;
  }

  function syncPeopleFromState(data) {
    const discovered = new Set(people);
    (data.rows || []).forEach((row) => {
      Object.keys(row.shares || {}).forEach((p) => {
        if (p && p !== "(unassigned)") discovered.add(p);
      });
    });
    people = Array.from(discovered);
    if (!people.includes(activePerson)) {
      activePerson = people[0] || "";
    }
    if (!people.includes(singlePayer)) {
      singlePayer = people[0] || "";
    }
  }

  function renderChips() {
    const container = $("peopleChips");
    container.innerHTML = "";
    people.forEach((person) => {
      const chip = document.createElement("div");
      chip.className = "chip" + (person === activePerson ? " selected" : "");
      chip.title = "Click to select brush • Double-click to rename";

      const dot = document.createElement("span");
      dot.className = "chip-dot";
      dot.style.background = colorFor(person);

      const label = document.createElement("span");
      label.textContent = person;

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "chip-del";
      delBtn.textContent = "×";
      delBtn.title = `Remove ${person}`;
      delBtn.onclick = async (e) => {
        e.stopPropagation();
        await removePerson(person);
      };

      chip.onclick = () => {
        activePerson = person;
        renderChips();
      };

      chip.ondblclick = (e) => {
        e.stopPropagation();
        const input = document.createElement("input");
        input.type = "text";
        input.className = "chip-rename-input";
        input.value = person;
        label.replaceWith(input);
        input.focus();
        input.select();

        let committed = false;
        const commit = async () => {
          if (committed) return;
          committed = true;
          const nextName = input.value.trim();
          if (!nextName || nextName === person) {
            renderChips();
            return;
          }
          const dup = people.some(
            (p) => p !== person && p.toLowerCase() === nextName.toLowerCase()
          );
          if (dup) {
            showStatus(`"${nextName}" already exists.`, "warn");
            renderChips();
            return;
          }
          await renamePerson(person, nextName);
        };
        input.onblur = commit;
        input.onkeydown = (ev) => {
          if (ev.key === "Enter") commit();
          if (ev.key === "Escape") {
            committed = true;
            renderChips();
          }
        };
      };

      chip.append(dot, label, delBtn);
      container.appendChild(chip);
    });
  }

  async function removePerson(person) {
    if (people.length <= 1) {
      showStatus("Keep at least one person in the list.", "warn");
      return;
    }
    people = people.filter((p) => p !== person);
    if (activePerson === person) activePerson = people[0] || "";
    if (singlePayer === person) singlePayer = people[0] || "";
    delete multiPayers[person];

    if (currentState && currentState.rows.length > 0) {
      try {
        const updated = await api("/api/remove-person", { name: person }, { recordUndo: true });
        renderState(updated);
      } catch (e) {
        showStatus(e.message, "err");
      }
    } else {
      renderChips();
      renderPayers();
    }
  }

  async function renamePerson(oldName, newName) {
    people = people.map((p) => (p === oldName ? newName : p));
    if (activePerson === oldName) activePerson = newName;
    if (singlePayer === oldName) singlePayer = newName;
    if (oldName in multiPayers) {
      multiPayers[newName] = multiPayers[oldName];
      delete multiPayers[oldName];
    }
    if (currentState && currentState.rows.length > 0) {
      try {
        const updated = await api(
          "/api/rename-person",
          { old_name: oldName, new_name: newName },
          { recordUndo: true }
        );
        renderState(updated);
      } catch (e) {
        showStatus(e.message, "err");
      }
    } else {
      renderChips();
      renderPayers();
    }
  }

  function renderExtrasAndTotals(data) {
    const extras = data.extras || {};
    const sum = data.summary || {};
    const val = data.validation || {};
    const exp = data.expected || {};

    $("currencySelect").value = extras.currency || "$";
    $("taxIncluded").checked = Boolean(data.tax_included);
    $("tipMode").value = extras.tip_mode || "percent";
    $("tipValue").value = extras.tip_value ?? 0;
    $("discountMode").value = extras.discount_mode || "percent";
    $("discountValue").value = extras.discount_value ?? 0;

    const isUnit = extras.qty_mode === "unit";
    $("modePrintedBtn").classList.toggle("active", !isUnit);
    $("modeUnitBtn").classList.toggle("active", isUnit);
    $("unitPriceColHeader").classList.toggle("hidden", !isUnit);
    $("qtyModeHint").innerHTML = isUnit
      ? "Mode: <strong>Qty × Unit Price</strong> — Editing Qty or Unit Price recalculates Line Total."
      : "Mode: <strong>Printed Line Total</strong> — Line Total is the exact receipt value.";

    $("calcSubtotal").textContent = fmt(sum.subtotal);
    $("calcTax").textContent = fmt(sum.tax);
    $("calcTip").textContent = fmt(sum.tip);
    $("calcDiscount").textContent = `-${fmt(sum.discount)}`;
    $("calcGrand").textContent = fmt(sum.grand_total);
    $("expTotal").textContent = exp.total != null ? fmt(exp.total) : "—";

    const vList = $("validationList");
    if (!data.rows || data.rows.length === 0) {
      vList.innerHTML = "Load a receipt to see validation checks.";
    } else if (data.ready) {
      vList.innerHTML = '<span class="badge ok">Ready to settle — totals reconciled</span>';
    } else if (val.ok) {
      const left = (data.unassigned_row_ids || []).length;
      vList.innerHTML = `<span class="badge ok">Receipt totals match</span> <span class="small">(${left} item(s) left to assign)</span>`;
    } else {
      vList.innerHTML = '<span class="badge warn">Needs review</span> ' +
        (val.issues || []).map((i) => `<div>• ${escapeHtml(i)}</div>`).join("");
    }
  }

  function rowMatchesFilter(row) {
    const shares = row.shares || {};
    const shareCount = Object.keys(shares).length;
    if (activeFilter === "unassigned" && shareCount > 0) return false;
    if (activeFilter === "shared" && shareCount < 2) return false;
    if (activeFilter === "taxfree" && row.tax_applies) return false;
    if (searchQuery) {
      return row.item.toLowerCase().includes(searchQuery.toLowerCase());
    }
    return true;
  }

  function renderItemsTable(data) {
    const rows = data.rows || [];
    const totalCount = rows.length;
    const assignedCount = rows.filter((r) => Object.keys(r.shares || {}).length > 0).length;
    const pct = totalCount ? Math.round((assignedCount / totalCount) * 100) : 0;
    $("progressText").textContent = `${assignedCount} of ${totalCount} assigned`;
    $("progressPct").textContent = `${pct}%`;
    $("progressFill").style.width = `${pct}%`;

    const isUnit = data.extras?.qty_mode === "unit";
    const tbody = $("itemsBody");
    const filtered = rows.filter(rowMatchesFilter);

    if (filtered.length === 0) {
      tbody.innerHTML = `<tr><td colspan="8" class="small">${
        rows.length === 0 ? "No items loaded yet." : "No items match the current filter."
      }</td></tr>`;
      return;
    }

    tbody.innerHTML = "";
    filtered.forEach((row) => {
      const tr = document.createElement("tr");
      const shares = row.shares || {};

      const unitCell = isUnit
        ? `<td><input type="number" step="0.01" min="0" value="${Number(row.unit_price).toFixed(2)}" data-field="unit_price" /></td>`
        : "";
      const totalReadonly = isUnit ? "readonly" : "";

      tr.innerHTML = `
        <td>${row.item_id}</td>
        <td><input type="text" value="${escapeHtml(row.item)}" data-field="item" /></td>
        <td><input type="number" min="1" max="999" value="${row.qty}" data-field="quantity" /></td>
        ${unitCell}
        <td><input type="text" value="${Number(row.line_total).toFixed(2)}" data-field="line_total" ${totalReadonly} /></td>
        <td style="text-align:center;"><input type="checkbox" ${row.tax_applies ? "checked" : ""} data-field="tax_applies" /></td>
        <td><div class="assign-pills"></div></td>
        <td class="no-print"><button class="btn danger small-btn" type="button" title="Delete row">×</button></td>
      `;

      const itemIn = tr.querySelector('[data-field="item"]');
      const qtyIn = tr.querySelector('[data-field="quantity"]');
      const unitIn = tr.querySelector('[data-field="unit_price"]');
      const totalIn = tr.querySelector('[data-field="line_total"]');
      const taxIn = tr.querySelector('[data-field="tax_applies"]');
      const delBtn = tr.querySelector("td:last-child button");

      const sendCorrection = async () => {
        try {
          const payload = {
            item_id: row.item_id,
            item: itemIn.value,
            quantity: parseInt(qtyIn.value, 10) || 1,
            tax_applies: taxIn.checked,
          };
          if (isUnit && unitIn) {
            payload.unit_price = unitIn.value;
          } else {
            payload.line_total = totalIn.value;
          }
          const updated = await api("/api/correct", payload, { recordUndo: true });
          clearStatus();
          renderState(updated);
        } catch (e) {
          showStatus(e.message, "err");
        }
      };

      itemIn.onchange = sendCorrection;
      qtyIn.onchange = sendCorrection;
      if (unitIn) unitIn.onchange = sendCorrection;
      totalIn.onchange = sendCorrection;
      taxIn.onchange = sendCorrection;

      delBtn.onclick = async () => {
        try {
          const updated = await api(
            "/api/delete-row",
            { item_id: row.item_id },
            { recordUndo: true }
          );
          renderState(updated);
        } catch (e) {
          showStatus(e.message, "err");
        }
      };

      const pillsWrap = tr.querySelector(".assign-pills");
      people.forEach((person) => {
        const weight = shares[person] || 0;
        const pill = document.createElement("span");
        pill.className = "assign-pill" + (weight > 0 ? " assigned" : "");
        if (weight > 0) pill.style.background = colorFor(person);

        const nameSpan = document.createElement("span");
        nameSpan.textContent = weight > 1 ? `${person} (${weight}x)` : person;
        nameSpan.onclick = async () => {
          const nextShares = { ...shares };
          if (weight > 0) {
            delete nextShares[person];
          } else {
            nextShares[person] = 1;
          }
          await updateShares(row.item_id, nextShares);
        };
        pill.appendChild(nameSpan);

        if (weight > 0) {
          const minus = document.createElement("button");
          minus.type = "button";
          minus.className = "weight-btn";
          minus.textContent = "−";
          minus.title = "Decrease share weight";
          minus.onclick = async (e) => {
            e.stopPropagation();
            const nextShares = { ...shares };
            if (weight <= 1) delete nextShares[person];
            else nextShares[person] = weight - 1;
            await updateShares(row.item_id, nextShares);
          };

          const plus = document.createElement("button");
          plus.type = "button";
          plus.className = "weight-btn";
          plus.textContent = "+";
          plus.title = "Increase share weight";
          plus.onclick = async (e) => {
            e.stopPropagation();
            const nextShares = { ...shares, [person]: weight + 1 };
            await updateShares(row.item_id, nextShares);
          };
          pill.append(minus, plus);
        }
        pillsWrap.appendChild(pill);
      });

      tbody.appendChild(tr);
    });
  }

  async function updateShares(itemId, shares) {
    try {
      const updated = await api(
        "/api/set-shares",
        { item_id: itemId, shares },
        { recordUndo: true }
      );
      clearStatus();
      renderState(updated);
    } catch (e) {
      showStatus(e.message, "err");
    }
  }

  function renderDonutAndCards(data) {
    const pp = data.per_person || {};
    const entries = Object.entries(pp);
    const svg = $("donutSvg");
    const cardsDiv = $("personCards");
    const tooltip = $("donutTooltip");
    const grand = data.summary?.grand_total || 0;
    $("donutCenterTotal").textContent = fmt(grand);

    svg.innerHTML = "";
    cardsDiv.innerHTML = "";

    if (entries.length === 0) {
      cardsDiv.innerHTML = '<div class="small">Assign items to see per-person cards.</div>';
      return;
    }

    const radius = 84;
    const circumference = 2 * Math.PI * radius;
    let offset = 0;

    entries.forEach(([person, amounts]) => {
      const total = amounts.total || 0;
      const frac = grand > 0 ? total / grand : 0;
      const dash = frac * circumference;
      const color = person === "(unassigned)" ? "#64748b" : colorFor(person);

      if (dash > 0) {
        const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
        circle.setAttribute("cx", "110");
        circle.setAttribute("cy", "110");
        circle.setAttribute("r", String(radius));
        circle.setAttribute("fill", "none");
        circle.setAttribute("stroke", color);
        circle.setAttribute("stroke-width", "28");
        circle.setAttribute("stroke-dasharray", `${dash} ${circumference - dash}`);
        circle.setAttribute("stroke-dashoffset", String(-offset));
        circle.style.transition = "stroke-dasharray 0.35s ease, stroke-dashoffset 0.35s ease";
        circle.style.cursor = "pointer";
        circle.onmouseenter = () => {
          tooltip.textContent = `${person}: ${fmt(total)} (${Math.round(frac * 100)}%)`;
          tooltip.classList.remove("hidden");
        };
        circle.onmouseleave = () => tooltip.classList.add("hidden");
        svg.appendChild(circle);
        offset += dash;
      }

      const card = document.createElement("div");
      card.className = "person-card";
      card.innerHTML = `
        <div class="person-card-top">
          <div class="person-name">
            <span class="chip-dot" style="background:${color}"></span>
            <span>${escapeHtml(person)}</span>
          </div>
          <div class="person-total">${fmt(total)}</div>
        </div>
        <div class="person-meta">
          Sub: ${fmt(amounts.subtotal)} · Tax: ${fmt(amounts.tax)} · Tip: ${fmt(amounts.tip)} · Disc: -${fmt(amounts.discount)}
        </div>
      `;
      cardsDiv.appendChild(card);
    });
  }

  function computeSettlements(data) {
    const pp = data?.per_person || {};
    const grand = Number(data?.summary?.grand_total || 0);
    const participants = new Set([
      ...people,
      ...Object.keys(pp).filter((k) => k !== "(unassigned)"),
    ]);

    const paidMap = {};
    if (payerMode === "single") {
      participants.forEach((p) => { paidMap[p] = p === singlePayer ? grand : 0; });
    } else {
      participants.forEach((p) => { paidMap[p] = Number(multiPayers[p] || 0); });
    }

    const balances = [];
    participants.forEach((p) => {
      const owed = Number(pp[p]?.total || 0);
      const paid = Number(paidMap[p] || 0);
      const netCents = Math.round((paid - owed) * 100);
      if (Math.abs(netCents) > 0) balances.push({ person: p, cents: netCents });
    });

    const debtors = balances.filter((b) => b.cents < 0).map((b) => ({ person: b.person, cents: -b.cents }));
    const creditors = balances.filter((b) => b.cents > 0).map((b) => ({ person: b.person, cents: b.cents }));
    debtors.sort((a, b) => b.cents - a.cents);
    creditors.sort((a, b) => b.cents - a.cents);

    const transfers = [];
    let i = 0;
    let j = 0;
    while (i < debtors.length && j < creditors.length) {
      const amount = Math.min(debtors[i].cents, creditors[j].cents);
      if (amount > 0) {
        transfers.push({
          from: debtors[i].person,
          to: creditors[j].person,
          amount: amount / 100,
        });
      }
      debtors[i].cents -= amount;
      creditors[j].cents -= amount;
      if (debtors[i].cents === 0) i++;
      if (creditors[j].cents === 0) j++;
    }
    return transfers;
  }

  function renderPayers() {
    const select = $("singlePayerSelect");
    select.innerHTML = "";
    people.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p;
      opt.textContent = p;
      if (p === singlePayer) opt.selected = true;
      select.appendChild(opt);
    });

    const multiBox = $("multiPayerBox");
    multiBox.innerHTML = "";
    people.forEach((p) => {
      const row = document.createElement("div");
      row.className = "multi-payer-row";
      row.innerHTML = `
        <span class="small">${escapeHtml(p)} paid:</span>
        <input type="number" min="0" step="0.01" value="${Number(multiPayers[p] || 0).toFixed(2)}" />
      `;
      row.querySelector("input").onchange = (e) => {
        multiPayers[p] = parseFloat(e.target.value) || 0;
        renderSettlements();
      };
      multiBox.appendChild(row);
    });
  }

  function renderSettlements() {
    const isInr = currencySymbol() === "₹";
    $("upiBox").classList.toggle("hidden", !isInr);
    const list = $("settlementList");
    if (!currentState || !currentState.rows.length) {
      list.innerHTML = '<div class="small">Assign items and select who paid to calculate transfers.</div>';
      return;
    }

    const assignedCount = (currentState.rows || []).filter(
      (r) => Object.keys(r.shares || {}).length > 0
    ).length;
    if (assignedCount === 0) {
      list.innerHTML = '<div class="small">Assign items to calculate transfers.</div>';
      return;
    }

    const transfers = computeSettlements(currentState);
    if (transfers.length === 0) {
      const hasUnassigned = (currentState.unassigned_row_ids || []).length > 0;
      list.innerHTML = hasUnassigned
        ? '<div class="small">Assign items to calculate transfers.</div>'
        : '<div class="small">All settled — no transfers needed.</div>';
      return;
    }

    const upiId = $("upiIdInput").value.trim();
    list.innerHTML = "";
    transfers.forEach((t) => {
      const item = document.createElement("div");
      item.className = "settlement-item";
      const text = `<strong>${escapeHtml(t.from)}</strong> owes <strong>${escapeHtml(t.to)}</strong> ${fmt(t.amount)}`;
      let upiLink = "";
      if (isInr && upiId) {
        const href = `upi://pay?pa=${encodeURIComponent(upiId)}&pn=${encodeURIComponent(t.to)}&am=${t.amount.toFixed(2)}&cu=INR&tn=${encodeURIComponent("Receipt Split")}`;
        upiLink = `<a class="btn primary small-btn" href="${href}">Pay via UPI</a>`;
      }
      item.innerHTML = `<span>${text}</span>${upiLink}`;
      list.appendChild(item);
    });
  }

  function triggerConfetti() {
    const container = $("confettiContainer");
    container.innerHTML = "";
    for (let i = 0; i < 42; i++) {
      const piece = document.createElement("div");
      piece.className = "confetti-piece";
      piece.style.left = `${Math.random() * 100}vw`;
      piece.style.background = PALETTE[i % PALETTE.length];
      piece.style.animationDelay = `${Math.random() * 0.4}s`;
      container.appendChild(piece);
    }
    setTimeout(() => { container.innerHTML = ""; }, 2600);
  }

  function renderState(data) {
    currentState = data;
    syncPeopleFromState(data);
    renderChips();
    renderExtrasAndTotals(data);
    renderItemsTable(data);
    renderDonutAndCards(data);
    renderPayers();
    renderSettlements();
    renderAiFollowups();

    if (data.ready && !wasReady) triggerConfetti();
    wasReady = Boolean(data.ready);
  }

  // Theme
  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("receipt_splitter_theme", theme);
    $("themeBtn").textContent = theme === "dark" ? "☀ Light" : "🌙 Dark";
  }
  applyTheme(localStorage.getItem("receipt_splitter_theme") || "dark");
  $("themeBtn").onclick = () => {
    const cur = document.documentElement.getAttribute("data-theme") || "dark";
    applyTheme(cur === "dark" ? "light" : "dark");
  };

  // Tabs & Presets
  $("tabText").onclick = () => {
    $("tabText").classList.add("active");
    $("tabImage").classList.remove("active");
    $("panelText").classList.remove("hidden");
    $("panelImage").classList.add("hidden");
  };
  $("tabImage").onclick = () => {
    $("tabImage").classList.add("active");
    $("tabText").classList.remove("active");
    $("panelImage").classList.remove("hidden");
    $("panelText").classList.add("hidden");
  };

  $("loadPresetBtn").onclick = () => {
    const key = $("presetSelect").value;
    if (!key || !PRESETS[key]) return;
    $("tabText").click();
    $("receiptText").value = PRESETS[key].text;
    $("parseTextBtn").click();
  };

  // Parse text
  $("parseTextBtn").onclick = async () => {
    try {
      clearStatus();
      const data = await api("/api/parse-text", {
        text: $("receiptText").value,
        tax_included: $("taxIncluded").checked,
      }, { recordUndo: true });
      renderState(data);
      showStatus(`Parsed ${data.rows.length} item(s).`, data.validation.ok ? "ok" : "warn");
    } catch (e) {
      showStatus(e.message, "err");
    }
  };

  // Image upload & client-side preview
  const dropzone = $("dropzone");
  const fileInput = $("imageInput");
  dropzone.onclick = () => fileInput.click();
  dropzone.ondragover = (e) => { e.preventDefault(); dropzone.classList.add("drag"); };
  dropzone.ondragleave = () => dropzone.classList.remove("drag");
  dropzone.ondrop = (e) => {
    e.preventDefault();
    dropzone.classList.remove("drag");
    if (e.dataTransfer.files[0]) handleFile(e.dataTransfer.files[0]);
  };
  fileInput.onchange = () => { if (fileInput.files[0]) handleFile(fileInput.files[0]); };

  function updatePreviewTransform() {
    $("previewImg").style.transform = `scale(${previewZoom}) rotate(${previewRotation}deg)`;
  }

  function handleFile(file) {
    selectedFilename = file.name;
    $("fileNameLabel").textContent = `${file.name} (${Math.round(file.size / 1024)} KB)`;
    if (previewObjectUrl) URL.revokeObjectURL(previewObjectUrl);
    previewObjectUrl = URL.createObjectURL(file);
    previewZoom = 1;
    previewRotation = 0;
    $("previewImg").src = previewObjectUrl;
    $("previewBox").classList.remove("hidden");
    updatePreviewTransform();

    const reader = new FileReader();
    reader.onload = () => {
      selectedDataUrl = String(reader.result || "");
      $("parseImageBtn").disabled = !selectedDataUrl;
    };
    reader.readAsDataURL(file);
  }

  $("zoomInBtn").onclick = () => { previewZoom = Math.min(3, previewZoom + 0.25); updatePreviewTransform(); };
  $("zoomOutBtn").onclick = () => { previewZoom = Math.max(0.5, previewZoom - 0.25); updatePreviewTransform(); };
  $("zoomResetBtn").onclick = () => { previewZoom = 1; previewRotation = 0; updatePreviewTransform(); };
  $("rotateBtn").onclick = () => { previewRotation = (previewRotation + 90) % 360; updatePreviewTransform(); };

  $("parseImageBtn").onclick = async () => {
    if (!selectedDataUrl) return;
    $("parseImageBtn").disabled = true;
    showStatus("Running local OCR...", "warn");
    try {
      const data = await api("/api/parse-image", {
        filename: selectedFilename,
        data_url: selectedDataUrl,
        tax_included: $("taxIncluded").checked,
      }, { recordUndo: true });
      renderState(data);
      showStatus(`OCR extracted ${data.rows.length} item(s).`, data.validation.ok ? "ok" : "warn");
    } catch (e) {
      showStatus(e.message, "err");
    } finally {
      $("parseImageBtn").disabled = false;
    }
  };

  // Extras & Qty Mode
  async function updateExtras(patch) {
    try {
      const data = await api("/api/extras", patch, { recordUndo: true });
      renderState(data);
    } catch (e) {
      showStatus(e.message, "err");
    }
  }
  $("currencySelect").onchange = () => updateExtras({ currency: $("currencySelect").value });
  $("modePrintedBtn").onclick = () => updateExtras({ qty_mode: "printed" });
  $("modeUnitBtn").onclick = () => updateExtras({ qty_mode: "unit" });
  $("tipMode").onchange = () => updateExtras({ tip_mode: $("tipMode").value, tip_value: $("tipValue").value });
  $("tipValue").onchange = () => updateExtras({ tip_mode: $("tipMode").value, tip_value: $("tipValue").value });
  $("discountMode").onchange = () => updateExtras({ discount_mode: $("discountMode").value, discount_value: $("discountValue").value });
  $("discountValue").onchange = () => updateExtras({ discount_mode: $("discountMode").value, discount_value: $("discountValue").value });

  $("taxIncluded").onchange = async () => {
    try {
      const data = await api("/api/tax-included", { tax_included: $("taxIncluded").checked }, { recordUndo: true });
      renderState(data);
    } catch (e) {
      showStatus(e.message, "err");
    }
  };

  // People & Bulk actions
  function addPerson() {
    const name = $("newPersonInput").value.trim();
    if (!name) return;
    if (people.some((p) => p.toLowerCase() === name.toLowerCase())) {
      showStatus(`"${name}" is already in the list.`, "warn");
      return;
    }
    people.push(name);
    activePerson = name;
    $("newPersonInput").value = "";
    renderChips();
    renderPayers();
    if (currentState) renderItemsTable(currentState);
  }
  $("addPersonBtn").onclick = addPerson;
  $("newPersonInput").onkeydown = (e) => { if (e.key === "Enter") addPerson(); };

  $("splitEvenBtn").onclick = async () => {
    try {
      const data = await api("/api/bulk-assign", { mode: "even", people }, { recordUndo: true });
      renderState(data);
    } catch (e) {
      showStatus(e.message, "err");
    }
  };

  $("assignUnassignedBtn").onclick = async () => {
    try {
      const data = await api("/api/bulk-assign", { mode: "unassigned_to_active", person: activePerson }, { recordUndo: true });
      renderState(data);
    } catch (e) {
      showStatus(e.message, "err");
    }
  };

  $("addRowBtn").onclick = async () => {
    try {
      const data = await api("/api/add-row", { item: "New Item", quantity: 1, line_total: "0.00", tax_applies: true }, { recordUndo: true });
      renderState(data);
    } catch (e) {
      showStatus(e.message, "err");
    }
  };

  // Filters & Search
  $("filterPills").querySelectorAll("button").forEach((btn) => {
    btn.onclick = () => {
      $("filterPills").querySelectorAll("button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      activeFilter = btn.dataset.filter || "all";
      if (currentState) renderItemsTable(currentState);
    };
  });
  $("searchInput").oninput = () => {
    searchQuery = $("searchInput").value.trim();
    if (currentState) renderItemsTable(currentState);
  };

  // Payers & UPI
  $("singlePayerBtn").onclick = () => {
    payerMode = "single";
    $("singlePayerBtn").classList.add("active");
    $("multiPayerBtn").classList.remove("active");
    $("singlePayerBox").classList.remove("hidden");
    $("multiPayerBox").classList.add("hidden");
    renderSettlements();
  };
  $("multiPayerBtn").onclick = () => {
    payerMode = "multi";
    $("multiPayerBtn").classList.add("active");
    $("singlePayerBtn").classList.remove("active");
    $("multiPayerBox").classList.remove("hidden");
    $("singlePayerBox").classList.add("hidden");
    renderSettlements();
  };
  $("singlePayerSelect").onchange = () => {
    singlePayer = $("singlePayerSelect").value;
    renderSettlements();
  };
  $("upiIdInput").oninput = renderSettlements;

  // Exports
  $("copySummaryBtn").onclick = async () => {
    if (!currentState) return;
    const lines = [`*Receipt Split Summary (${fmt(currentState.summary?.grand_total)})*`];
    Object.entries(currentState.per_person || {}).forEach(([p, a]) => {
      lines.push(`• ${p}: ${fmt(a.total)} (Sub ${fmt(a.subtotal)}, Tax ${fmt(a.tax)})`);
    });
    const transfers = computeSettlements(currentState);
    if (transfers.length) {
      lines.push("", "*Settlements:*");
      transfers.forEach((t) => lines.push(`• ${t.from} → ${t.to}: ${fmt(t.amount)}`));
    }
    await navigator.clipboard.writeText(lines.join("\n"));
    showStatus("Summary copied to clipboard!", "ok");
  };

  $("copyUpiBtn").onclick = async () => {
    if (!currentState) return;
    const upiId = $("upiIdInput").value.trim() || "<UPI_ID>";
    const transfers = computeSettlements(currentState);
    const lines = transfers.map(
      (t) => `${t.from}: please pay ${fmt(t.amount)} to ${t.to} via UPI (${upiId})`
    );
    await navigator.clipboard.writeText(lines.join("\n") || "No transfers needed.");
    showStatus("UPI request message copied!", "ok");
  };

  $("exportCsvBtn").onclick = () => {
    if (!currentState) return;
    const rows = [["ID", "Item", "Qty", "Line Total", "Tax Applies", "Assigned To"]];
    currentState.rows.forEach((r) => {
      rows.push([r.item_id, r.item, r.qty, Number(r.line_total).toFixed(2), r.tax_applies, r.who]);
    });
    const csv = rows.map((r) => r.map((v) => `"${String(v).replace(/"/g, '""')}"`).join(",")).join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "receipt-split.csv";
    a.click();
    URL.revokeObjectURL(url);
  };

  $("printBtn").onclick = () => window.print();

  // Undo / Redo
  async function restoreSnapshot(raw, targetStack, pushToOther) {
    const parsed = JSON.parse(raw);
    if (currentState) {
      pushToOther.push(JSON.stringify({ state: currentState, people: [...people] }));
    }
    people = parsed.people || people;
    const data = await api("/api/restore", { snapshot: parsed.state });
    renderState(data);
    updateHistoryButtons();
  }

  $("undoBtn").onclick = async () => {
    if (!undoStack.length) return;
    await restoreSnapshot(undoStack.pop(), undoStack, redoStack);
  };
  $("redoBtn").onclick = async () => {
    if (!redoStack.length) return;
    await restoreSnapshot(redoStack.pop(), redoStack, undoStack);
  };
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && !e.shiftKey) {
      if (document.activeElement?.tagName !== "INPUT" && document.activeElement?.tagName !== "TEXTAREA") {
        e.preventDefault();
        $("undoBtn").click();
      }
    } else if ((e.ctrlKey || e.metaKey) && (e.key.toLowerCase() === "y" || (e.shiftKey && e.key.toLowerCase() === "z"))) {
      if (document.activeElement?.tagName !== "INPUT" && document.activeElement?.tagName !== "TEXTAREA") {
        e.preventDefault();
        $("redoBtn").click();
      }
    }
  });

  // Saved Splits History Drawer
  function getHistory() {
    try { return JSON.parse(localStorage.getItem("receipt_splitter_history") || "[]"); }
    catch { return []; }
  }
  function setHistory(items) {
    localStorage.setItem("receipt_splitter_history", JSON.stringify(items));
  }
  function renderHistoryDrawer() {
    const list = $("historyList");
    const items = getHistory();
    if (!items.length) {
      list.innerHTML = '<div class="small">No saved splits yet.</div>';
      return;
    }
    list.innerHTML = "";
    items.forEach((entry, idx) => {
      const card = document.createElement("div");
      card.className = "history-card";
      card.innerHTML = `
        <div class="history-card-top">
          <span>${escapeHtml(entry.name)}</span>
          <span>${escapeHtml(entry.totalLabel)}</span>
        </div>
        <div class="small">${escapeHtml(entry.savedAt)}</div>
        <div class="history-card-actions">
          <button class="btn primary small-btn" type="button">Load</button>
          <button class="btn danger small-btn" type="button">Delete</button>
        </div>
      `;
      const [loadBtn, delBtn] = card.querySelectorAll("button");
      loadBtn.onclick = async () => {
        pushUndoSnapshot();
        people = entry.people || people;
        const data = await api("/api/restore", { snapshot: entry.state });
        renderState(data);
        closeDrawer();
      };
      delBtn.onclick = () => {
        const next = getHistory().filter((_, i) => i !== idx);
        setHistory(next);
        renderHistoryDrawer();
      };
      list.appendChild(card);
    });
  }
  function openDrawer() {
    renderHistoryDrawer();
    $("drawerBackdrop").classList.remove("hidden");
    $("historyDrawer").classList.remove("hidden");
  }
  function closeDrawer() {
    $("drawerBackdrop").classList.add("hidden");
    $("historyDrawer").classList.add("hidden");
  }
  $("historyBtn").onclick = openDrawer;
  $("closeDrawerBtn").onclick = closeDrawer;
  $("drawerBackdrop").onclick = closeDrawer;
  $("saveSplitBtn").onclick = () => {
    if (!currentState || !currentState.rows.length) {
      showStatus("Load a receipt before saving.", "warn");
      return;
    }
    const name = $("saveSplitName").value.trim() || `Split (${currentState.rows.length} items)`;
    const items = getHistory();
    items.unshift({
      name,
      totalLabel: fmt(currentState.summary?.grand_total),
      savedAt: new Date().toLocaleString(),
      people: [...people],
      state: currentState,
    });
    setHistory(items.slice(0, 25));
    $("saveSplitName").value = "";
    renderHistoryDrawer();
  };

  // Reset
  $("resetBtn").onclick = async () => {
    try {
      const data = await api("/api/reset", {}, { recordUndo: true });
      $("receiptText").value = "";
      $("previewBox").classList.add("hidden");
      $("aiPreviewDrawer").classList.add("hidden");
      pendingAiPlan = null;
      clearStatus();
      renderState(data);
    } catch (e) {
      showStatus(e.message, "err");
    }
  };

  // --- AI Auto-Split Assistant ---
  let pendingAiPlan = null;
  let aiConversation = [];

  $("aiJumpBtn").onclick = () => {
    $("aiAssistantCard").scrollIntoView({ behavior: "smooth", block: "start" });
    $("aiPromptInput").focus();
  };

  // Optional Web Speech API voice input
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (SpeechRec) {
    const micBtn = $("aiMicBtn");
    micBtn.classList.remove("hidden");
    const recognition = new SpeechRec();
    recognition.lang = "en-US";
    recognition.interimResults = false;
    micBtn.onclick = () => {
      micBtn.textContent = "🎙…";
      recognition.start();
    };
    recognition.onresult = (event) => {
      const transcript = event.results?.[0]?.[0]?.transcript || "";
      if (transcript) $("aiPromptInput").value = transcript;
      micBtn.textContent = "🎤";
    };
    recognition.onerror = () => { micBtn.textContent = "🎤"; };
    recognition.onend = () => { micBtn.textContent = "🎤"; };
  }

  function renderAiFollowups() {
    const wrap = $("aiFollowups");
    if (!wrap) return;
    wrap.innerHTML = "";
    const suggestions = [];
    const unassigned = currentState?.unassigned_row_ids?.length || 0;
    if (unassigned > 0) suggestions.push("Split remaining items evenly");
    if ((currentState?.summary?.tip || 0) === 0) suggestions.push("Add 10% tip");
    suggestions.push("Split starters evenly");
    if (people.length >= 2) suggestions.push(`${people[0]} paid the bill`);

    suggestions.slice(0, 4).forEach((text) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ai-followup-chip";
      btn.textContent = text;
      btn.onclick = () => {
        $("aiPromptInput").value = text;
        runAiAssist({ prompt: text });
      };
      wrap.appendChild(btn);
    });
  }

  function appendAiLog(text) {
    aiConversation.push(text);
    if (aiConversation.length > 8) aiConversation.shift();
    const log = $("aiLog");
    log.classList.remove("hidden");
    log.innerHTML = aiConversation.map((line) => `<div>• ${escapeHtml(line)}</div>`).join("");
    log.scrollTop = log.scrollHeight;
  }

  function allocateCents(totalCents, weights) {
    const entries = Object.entries(weights);
    const weightTotal = entries.reduce((sum, [, w]) => sum + w, 0);
    const out = {};
    if (totalCents <= 0 || weightTotal <= 0) {
      entries.forEach(([k]) => { out[k] = 0; });
      return out;
    }
    const raw = entries.map(([name, w]) => {
      const exact = (totalCents * w) / weightTotal;
      const floored = Math.floor(exact);
      return { name, floored, rem: exact - floored };
    });
    raw.forEach((r) => { out[r.name] = r.floored; });
    const remaining = totalCents - raw.reduce((s, r) => s + r.floored, 0);
    raw.sort((a, b) => (b.rem - a.rem) || b.name.localeCompare(a.name));
    for (let i = 0; i < remaining; i++) {
      out[raw[i].name] += 1;
    }
    return out;
  }

  function estimatePersonTotalsAfterPlan(plan, highOnly = false) {
    const rows = currentState?.rows || [];
    const allowedIds = new Set(
      (plan.explanations || [])
        .filter((e) => !highOnly || e.confidence === "high")
        .map((e) => String(e.item_id))
    );

    const baseCents = {};
    const taxableCents = {};
    let subtotalCents = 0;
    let unassignedCount = 0;

    (plan.proposed_people || people).forEach((p) => {
      baseCents[p] = 0;
      taxableCents[p] = 0;
    });

    rows.forEach((row) => {
      const sid = String(row.item_id);
      const lineCents = Math.round(Number(row.line_total) * 100);
      subtotalCents += lineCents;

      const useProposed = plan.proposed_assignments?.[sid] && (!highOnly || allowedIds.has(sid));
      const rawShares = useProposed ? plan.proposed_assignments[sid] : (row.shares || {});
      const hasAssigned = Object.keys(rawShares).length > 0;
      if (!hasAssigned) unassignedCount += 1;

      const shares = hasAssigned ? rawShares : { "(unassigned)": 1 };
      const splitBase = allocateCents(lineCents, shares);
      const taxApplies = (sid in (plan.proposed_tax_applies || {}) && (!highOnly || allowedIds.has(sid)))
        ? Boolean(plan.proposed_tax_applies[sid])
        : Boolean(row.tax_applies);

      Object.entries(splitBase).forEach(([p, c]) => {
        baseCents[p] = (baseCents[p] || 0) + c;
        if (taxApplies) taxableCents[p] = (taxableCents[p] || 0) + c;
      });
    });

    const ex = plan.proposed_extras || {};
    const taxIncluded = "tax_included" in ex ? Boolean(ex.tax_included) : Boolean(currentState?.tax_included);
    const taxTotalCents = taxIncluded ? 0 : Math.round(Number(currentState?.expected?.tax || 0) * 100);

    const tipMode = ex.tip_mode || currentState?.extras?.tip_mode || "percent";
    const tipVal = Number("tip_value" in ex ? ex.tip_value : (currentState?.extras?.tip_value || 0));
    const discMode = ex.discount_mode || currentState?.extras?.discount_mode || "percent";
    const discVal = Number("discount_value" in ex ? ex.discount_value : (currentState?.extras?.discount_value || 0));

    const tipCents = subtotalCents > 0
      ? (tipMode === "percent" ? Math.round((subtotalCents * tipVal) / 100) : Math.max(0, Math.round(tipVal * 100)))
      : 0;
    let discCents = subtotalCents > 0
      ? (discMode === "percent" ? Math.round((subtotalCents * discVal) / 100) : Math.max(0, Math.round(discVal * 100)))
      : 0;
    discCents = Math.min(discCents, subtotalCents);

    const taxByPerson = allocateCents(taxTotalCents, taxableCents);
    const tipByPerson = allocateCents(tipCents, baseCents);
    const discByPerson = allocateCents(discCents, baseCents);

    const totals = {};
    Object.entries(baseCents).forEach(([p, subC]) => {
      const totalC = subC + (taxByPerson[p] || 0) + (tipByPerson[p] || 0) - (discByPerson[p] || 0);
      totals[p] = totalC / 100;
    });
    return { totals, unassignedCount };
  }

  function renderAiPreview(plan) {
    pendingAiPlan = plan;
    const drawer = $("aiPreviewDrawer");
    drawer.classList.remove("hidden");

    // Warnings (clickable to dismiss)
    const warnDiv = $("aiWarnings");
    warnDiv.innerHTML = "";
    (plan.warnings || []).forEach((w) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "ai-warning-chip";
      chip.title = "Click to dismiss";
      chip.textContent = `⚠ ${w} ×`;
      chip.onclick = () => chip.remove();
      warnDiv.appendChild(chip);
    });

    // Before -> After per-person delta
    const deltaGrid = $("aiDeltaGrid");
    deltaGrid.innerHTML = "";
    const before = currentState?.per_person || {};
    const { totals: after, unassignedCount } = estimatePersonTotalsAfterPlan(plan, false);
    const allNames = Array.from(new Set([
      ...Object.keys(before).filter((k) => k !== "(unassigned)"),
      ...Object.keys(after).filter((k) => k !== "(unassigned)"),
    ]));
    allNames.forEach((name) => {
      const oldVal = before[name]?.total || 0;
      const newVal = after[name] || 0;
      const card = document.createElement("div");
      card.className = "ai-delta-card";
      card.innerHTML = `<strong>${escapeHtml(name)}</strong><div>${fmt(oldVal)} → <strong>${fmt(newVal)}</strong></div>`;
      deltaGrid.appendChild(card);
    });
    if (unassignedCount > 0) {
      const badgeCard = document.createElement("div");
      badgeCard.className = "ai-delta-card";
      badgeCard.innerHTML = `<span class="badge warn">Unassigned remaining: ${unassignedCount}</span>`;
      deltaGrid.appendChild(badgeCard);
    }

    // Item-by-item reasoning rows
    const expDiv = $("aiExplanations");
    expDiv.innerHTML = "";
    if (!(plan.explanations || []).length) {
      expDiv.innerHTML = '<div class="small">No item changes proposed.</div>';
    } else {
      plan.explanations.forEach((exp) => {
        const row = document.createElement("div");
        row.className = "ai-reason-row";
        const label = exp.confidence === "low" ? "Guess" : exp.confidence;
        row.innerHTML = `
          <span>${escapeHtml(exp.reason)}</span>
          <span class="conf-pill conf-${escapeHtml(exp.confidence)}">${escapeHtml(label)}</span>
        `;
        expDiv.appendChild(row);
      });
    }
  }

  async function runAiAssist({ prompt = "", strategy = "" }) {
    if (!currentState || !currentState.rows.length) {
      showStatus("Load a receipt first so the AI assistant has items to split.", "warn");
      return;
    }
    $("aiPreviewDrawer").classList.add("hidden");
    $("aiShimmer").classList.remove("hidden");

    try {
      const [plan] = await Promise.all([
        api("/api/ai-split", {
          prompt,
          strategy,
          people,
          items: currentState.rows,
          tip: { mode: currentState.extras?.tip_mode || "percent", value: currentState.extras?.tip_value || 0 },
          discount: { mode: currentState.extras?.discount_mode || "percent", value: currentState.extras?.discount_value || 0 },
          tax_included: currentState.tax_included,
          paid_by: payerMode === "single" ? singlePayer : "",
          currency: currencySymbol(),
        }),
        new Promise((resolve) => setTimeout(resolve, 300)),
      ]);
      appendAiLog(prompt ? `Prompt: "${prompt}"` : `Strategy: ${strategy}`);
      renderAiPreview(plan);
    } catch (e) {
      showStatus(e.message, "err");
    } finally {
      $("aiShimmer").classList.add("hidden");
    }
  }

  async function applyAiPlan({ highOnly = false } = {}) {
    if (!pendingAiPlan || !currentState) return;
    pushUndoSnapshot();

    const allowedIds = new Set(
      (pendingAiPlan.explanations || [])
        .filter((e) => !highOnly || e.confidence === "high")
        .map((e) => String(e.item_id))
    );

    const nextSnapshot = JSON.parse(JSON.stringify(currentState));
    if (Array.isArray(pendingAiPlan.proposed_people)) {
      pendingAiPlan.proposed_people.forEach((p) => {
        if (p && !people.some((x) => x.toLowerCase() === p.toLowerCase())) {
          people.push(p);
        }
      });
    }

    nextSnapshot.rows = nextSnapshot.rows.map((row) => {
      const sid = String(row.item_id);
      const copy = { ...row };
      if (pendingAiPlan.proposed_assignments?.[sid] && (!highOnly || allowedIds.has(sid))) {
        copy.shares = pendingAiPlan.proposed_assignments[sid];
        copy.who = Object.keys(copy.shares).join(", ");
      }
      if (sid in (pendingAiPlan.proposed_tax_applies || {}) && (!highOnly || allowedIds.has(sid))) {
        copy.tax_applies = Boolean(pendingAiPlan.proposed_tax_applies[sid]);
      }
      return copy;
    });

    const ex = pendingAiPlan.proposed_extras || {};
    if ("tip_mode" in ex) nextSnapshot.extras.tip_mode = ex.tip_mode;
    if ("tip_value" in ex) nextSnapshot.extras.tip_value = ex.tip_value;
    if ("discount_mode" in ex) nextSnapshot.extras.discount_mode = ex.discount_mode;
    if ("discount_value" in ex) nextSnapshot.extras.discount_value = ex.discount_value;
    if (ex.paid_by) {
      payerMode = "single";
      singlePayer = ex.paid_by;
    }

    try {
      const updated = await api("/api/restore", { snapshot: nextSnapshot });
      $("aiPreviewDrawer").classList.add("hidden");
      pendingAiPlan = null;
      renderState(updated);
      showStatus("AI split plan applied (press Undo / Ctrl+Z to revert).", "ok");
    } catch (e) {
      showStatus(e.message, "err");
    }
  }

  $("aiRunBtn").onclick = () => runAiAssist({ prompt: $("aiPromptInput").value });
  $("aiPromptInput").onkeydown = (e) => {
    if (e.key === "Enter") runAiAssist({ prompt: $("aiPromptInput").value });
  };
  document.querySelectorAll(".ai-strategy-btn").forEach((btn) => {
    btn.onclick = () => runAiAssist({ strategy: btn.dataset.strategy || "" });
  });
  $("aiApplyAllBtn").onclick = () => applyAiPlan({ highOnly: false });
  $("aiApplyHighBtn").onclick = () => applyAiPlan({ highOnly: true });
  $("aiDiscardBtn").onclick = () => {
    pendingAiPlan = null;
    $("aiPreviewDrawer").classList.add("hidden");
  };

  renderChips();
  renderPayers();
  renderAiFollowups();
})();
