(() => {
  let latestState = null;
  let selectedRoomId = null;
  let activeNoticeId = null;

  const $ = (id) => document.getElementById(id);

  function roomStateMeta(room) {
    if (room.blocked) return { cls: "blocked", icon: "⛔", label: "Blocked" };
    if (room.cleaner_inside) return { cls: "cleaning", icon: "🧹", label: "Cleaning" };
    if (room.repair_inside) return { cls: "repair", icon: "🔧", label: "Repairing" };
    if (room.occupied_by) return { cls: "occupied", icon: "👤", label: `Occ: ${room.occupied_by}` };
    if (!room.clean) return { cls: "dirty", icon: "⚠", label: "Dirty" };
    if (room.reserved_for) return { cls: "clean-free", icon: "📌", label: `Res: ${room.reserved_for}` };
    return { cls: "clean-free", icon: "✔", label: "Clean-Free" };
  }

  function renderTopbar(tel, score) {
    $("hotel-time").textContent = `Hotel: ${tel.hotel_time}`;
    $("real-elapsed").textContent = `Elapsed: ${tel.real_elapsed_sec}s`;
    $("speed-ratio").textContent = `Speed: ${tel.speed_ratio}x`;
    $("api-budget").textContent = `API: ${tel.api_req_per_sec} req/s${tel.circuit_open ? " [CIRCUIT OPEN]" : ""}`;
    const llmEl = $("llm-health");
    llmEl.textContent = tel.llm_healthy ? "LLM: OK" : "LLM: FALLBACK (Rules)";
    llmEl.className = `chip ${tel.llm_healthy ? "ok" : "soon"}`;

    const driftEl = $("reconcile-chip");
    if (tel.reconcile_mismatches > 0) {
      driftEl.classList.remove("hidden");
      driftEl.textContent = `Drift: ${tel.reconcile_mismatches}`;
    } else {
      driftEl.classList.add("hidden");
    }

    const banner = $("api-error-banner");
    if (tel.api_error_banner) {
      banner.classList.remove("hidden");
      banner.textContent = `API Alert: ${tel.api_error_banner}`;
    } else {
      banner.classList.add("hidden");
    }

    document.querySelectorAll(".mode-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mode === tel.mode);
    });
    $("shadow-score").textContent = `Est. Score: ${score.total_score}/100`;
  }

  function renderDeadlines(deadlines) {
    const container = $("deadline-list");
    if (!deadlines.length) {
      container.innerHTML = '<p class="muted">No active SLA deadlines.</p>';
      return;
    }
    container.innerHTML = deadlines
      .map(
        (d) => `
      <div class="deadline-row ${d.severity}">
        <div>
          <div><strong>${d.severity}</strong> · ${d.label}</div>
          <div class="muted">Hotel due ${d.hotel_deadline}</div>
        </div>
        <span class="chip ${d.severity.toLowerCase()}">${d.real_seconds_left}s</span>
      </div>`
      )
      .join("");
  }

  function renderFloorPlan(rooms) {
    const container = $("floor-plan");
    const byFloor = new Map();
    for (const r of rooms) {
      if (!byFloor.has(r.floor)) byFloor.set(r.floor, []);
      byFloor.get(r.floor).push(r);
    }
    const floors = Array.from(byFloor.keys()).sort((a, b) => b - a);
    container.innerHTML = floors
      .map((floor) => {
        const tiles = byFloor
          .get(floor)
          .map((r) => {
            const meta = roomStateMeta(r);
            const typeGlyph = r.type[0].toUpperCase();
            return `
            <button class="room-tile ${meta.cls}" data-room="${r.room}">
              <div class="room-top"><span>${r.room}</span><span>[${typeGlyph}]</span></div>
              <div class="room-status">${meta.icon} ${meta.label}</div>
            </button>`;
          })
          .join("");
        return `
        <div class="floor-row">
          <div class="floor-label">
            <span>Floor ${floor}</span>
            ${floor === 1 ? '<span class="tag green">step-free</span>' : ""}
          </div>
          ${tiles}
        </div>`;
      })
      .join("");

    container.querySelectorAll(".room-tile").forEach((btn) => {
      btn.addEventListener("click", () => openRoomDrawer(btn.dataset.room));
    });
  }

  function renderInbox(messages) {
    const container = $("inbox-list");
    if (!messages.length) {
      container.innerHTML = '<p class="muted">No guest messages yet.</p>';
      return;
    }
    container.innerHTML = messages
      .map((m) => {
        const esc = m.reply_escalate || m.fast_path_safety;
        const topics = (m.reply_topics || []).map((t) => `<span class="tag">${t}</span>`).join("");
        const validTag =
          m.validator_passed === true
            ? '<span class="tag green">✔ Validated</span>'
            : m.validator_passed === false
            ? '<span class="tag red">✖ Blocked</span>'
            : "";
        return `
        <div class="msg-card ${esc ? "escalated" : ""}">
          <div>
            <strong>${m.guest || m.message_id}</strong>
            ${m.room ? `<span class="muted">· Rm ${m.room}</span>` : ""}
            ${esc ? '<span class="tag red">ESCALATE</span>' : ""}
            ${validTag}
          </div>
          <p>${m.text}</p>
          <div>${topics}</div>
          ${m.draft_reply ? `<p class="muted"><em>Reply (${m.reply_sent ? "SENT" : "DRAFT"}):</em> ${m.draft_reply}</p>` : ""}
        </div>`;
      })
      .join("");
  }

  function renderNotices(pendingNotices) {
    const modal = $("notice-modal");
    if (!pendingNotices.length) {
      activeNoticeId = null;
      modal.classList.add("hidden");
      return;
    }
    const n = pendingNotices[0];
    activeNoticeId = n.notice_id;
    modal.classList.remove("hidden");
    $("notice-countdown").textContent = `${n.real_seconds_left}s left (due ${n.deadline_hotel})`;
    $("notice-text").textContent = n.text;
    $("notice-diff").innerHTML = (n.diff_lines || []).map((l) => `<li>${l}</li>`).join("") || "<li>No direct constraint changes</li>";
    $("notice-actions").innerHTML =
      (n.proposed_actions || []).map((a) => `<li><strong>${a.action_type}</strong> ${a.target}: ${a.why}</li>`).join("") ||
      "<li>No immediate actions required</li>";

    const unsureBox = $("notice-unsure-box");
    if (n.unsure_about && n.unsure_about.length) {
      unsureBox.classList.remove("hidden");
      $("notice-unsure-list").innerHTML = n.unsure_about.map((u) => `<li>${u}</li>`).join("");
    } else {
      unsureBox.classList.add("hidden");
    }
  }

  function renderWhyFeed(decisions) {
    const filter = $("why-filter").value.trim().toLowerCase();
    const filtered = decisions.filter((d) => {
      if (!filter) return true;
      return `${d.action_type} ${d.target} ${d.reason_code} ${d.why}`.toLowerCase().includes(filter);
    });
    $("why-feed").innerHTML = filtered
      .map(
        (d) => `
      <div class="why-row">
        <div>
          <span class="tag">${d.hotel_time}</span>
          <span class="tag ${d.verification === "CONFIRMED" ? "green" : d.verification === "MISMATCH" ? "red" : ""}">${d.verification}</span>
          <strong>${d.action_type.toUpperCase()}</strong> ${d.target} (${d.reason_code}) — ${d.why}
        </div>
        <details>
          <summary>Inputs &amp; Verification</summary>
          <div>${d.verification_detail}</div>
          <pre>${JSON.stringify({ inputs: d.inputs, rejected: d.rejected }, null, 2)}</pre>
        </details>
      </div>`
      )
      .join("");
  }

  function openRoomDrawer(roomId) {
    if (!latestState) return;
    selectedRoomId = roomId;
    const room = latestState.rooms.find((r) => r.room === roomId);
    if (!room) return;
    $("drawer-room-title").textContent = `Room ${room.room} (${room.type}, Floor ${room.floor})`;
    $("drawer-room-body").innerHTML = `
      <p>Clean: <strong>${room.clean}</strong> · Occupied by: <strong>${room.occupied_by || "None"}</strong></p>
      <p>Cleaner inside: ${room.cleaner_inside} · Repair inside: ${room.repair_inside} · Blocked: ${room.blocked}</p>
    `;
    const sel = $("manual-booking-select");
    const candidates = latestState.bookings.filter((b) => b.status !== "cancelled" && b.status !== "checked_out");
    sel.innerHTML = candidates.map((b) => `<option value="${b.booking_id}">${b.booking_id} (${b.guest || b.room_type})</option>`).join("");
    $("manual-feedback").textContent = "";
    $("room-drawer").classList.remove("hidden");
  }

  async function postJson(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(JSON.stringify(data.detail || data));
    return data;
  }

  function applySnapshot(state) {
    latestState = state;
    renderTopbar(state.telemetry, state.score);
    renderDeadlines(state.deadlines);
    renderFloorPlan(state.rooms);
    renderInbox(state.messages);
    renderNotices(state.pending_notices);
    renderWhyFeed(state.decisions);
  }

  // Event bindings
  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => postJson("/api/mode", { mode: btn.dataset.mode }));
  });
  $("why-filter").addEventListener("input", () => latestState && renderWhyFeed(latestState.decisions));
  $("close-drawer-btn").addEventListener("click", () => $("room-drawer").classList.add("hidden"));

  $("approve-notice-btn").addEventListener("click", () => {
    if (activeNoticeId) postJson(`/api/notices/${activeNoticeId}/approve`, {});
  });
  $("reject-notice-btn").addEventListener("click", () => {
    if (activeNoticeId) postJson(`/api/notices/${activeNoticeId}/reject`, {});
  });

  $("manual-assign-btn").addEventListener("click", async () => {
    try {
      const res = await postJson("/api/manual/assign", {
        booking_id: $("manual-booking-select").value,
        room: selectedRoomId,
        force: $("manual-force-check").checked,
      });
      $("manual-feedback").textContent = `Assigned OK. Warnings: ${(res.warnings || []).join("; ") || "None"}`;
    } catch (err) {
      $("manual-feedback").textContent = `Blocked: ${err.message}`;
    }
  });
  $("manual-clean-btn").addEventListener("click", async () => {
    try {
      await postJson("/api/manual/clean", { room: selectedRoomId, force: $("manual-force-check").checked });
      $("manual-feedback").textContent = "Clean dispatched.";
    } catch (err) {
      $("manual-feedback").textContent = `Blocked: ${err.message}`;
    }
  });
  $("manual-repair-btn").addEventListener("click", async () => {
    try {
      await postJson("/api/manual/repair", { room: selectedRoomId, force: $("manual-force-check").checked });
      $("manual-feedback").textContent = "Repair dispatched.";
    } catch (err) {
      $("manual-feedback").textContent = `Blocked: ${err.message}`;
    }
  });

  $("open-review-btn").addEventListener("click", async () => {
    const res = await fetch("/api/review");
    $("review-markdown").textContent = await res.text();
    $("review-modal").classList.remove("hidden");
  });
  $("close-review-btn").addEventListener("click", () => $("review-modal").classList.add("hidden"));

  document.addEventListener("keydown", (e) => {
    if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
    if (e.key === "/") {
      e.preventDefault();
      $("why-filter").focus();
    } else if (e.key.toLowerCase() === "p" && latestState) {
      const next = latestState.telemetry.mode === "PAUSED" ? "LIVE" : "PAUSED";
      postJson("/api/mode", { mode: next });
    } else if (e.key.toLowerCase() === "d" && latestState) {
      const next = latestState.telemetry.mode === "DRY_RUN" ? "LIVE" : "DRY_RUN";
      postJson("/api/mode", { mode: next });
    } else if (e.key.toLowerCase() === "a" && activeNoticeId) {
      postJson(`/api/notices/${activeNoticeId}/approve`, {});
    }
  });

  const evtSource = new EventSource("/api/stream");
  evtSource.addEventListener("snapshot", (ev) => applySnapshot(JSON.parse(ev.data)));
})();
