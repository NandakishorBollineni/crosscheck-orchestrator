const $ = (sel) => document.querySelector(sel);
let lastRun = null;

async function boot() {
  try {
    const res = await fetch("/api/meta");
    const meta = await res.json();
    const badge = $("#model-badge");
    const health = await (await fetch("/api/health")).json();
    badge.textContent = `model: ${health.model}${health.fallback ? " · fallback: " + health.fallback : ""}`;
    $("#footer-model").textContent = `model: ${health.model}`;
    renderExamples(meta.examples || []);
    renderEval(meta.eval);
  } catch (err) {
    $("#model-badge").textContent = "model: unavailable";
  }
}

function renderExamples(examples) {
  const box = $("#examples");
  box.innerHTML = "";
  examples.forEach((ex) => {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "chip";
    chip.textContent = ex.label;
    chip.title = ex.question;
    chip.addEventListener("click", () => {
      $("#question").value = ex.question;
      $("#question").focus();
    });
    box.appendChild(chip);
  });
}

$("#min-coverage").addEventListener("input", (e) => {
  $("#min-coverage-out").textContent = `${Math.round(e.target.value * 100)}%`;
});

$("#run-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const question = $("#question").value.trim();
  if (!question) return;
  const chaos = [...document.querySelectorAll(".chaos input:checked")].map((i) => i.value);
  const button = $("#run-btn");
  const started = performance.now();
  button.disabled = true;
  const tick = setInterval(() => {
    button.textContent = `Running… ${((performance.now() - started) / 1000).toFixed(1)}s`;
  }, 100);
  $("#result").classList.add("hidden");

  try {
    const res = await fetch("/api/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question,
        options: {
          chaos,
          min_coverage: Number($("#min-coverage").value),
        },
      }),
    });
    const run = await res.json();
    if (!res.ok) throw new Error(run.error || "run failed");
    lastRun = run;
    render(run);
    $("#result").classList.remove("hidden");
    $("#result").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    alert(`Run failed: ${err.message}`);
  } finally {
    clearInterval(tick);
    button.disabled = false;
    button.textContent = "Run pipeline";
  }
});

function render(run) {
  const verdict = $("#verdict");
  verdict.className = `verdict ${run.status}`;
  $("#verdict-pill").textContent = run.status;
  $("#verdict-title").textContent = {
    answered: "Answer released after audit",
    abstained: "Answer withheld",
    degraded: "Degraded run — no answer released",
    error: "Run failed",
  }[run.status] || run.status;
  $("#verdict-sub").textContent = run.caveat || (
    run.status === "answered"
      ? "Every claim in this answer was checked against the passages it cites."
      : "The system refused to release an answer it could not verify."
  );

  const stats = [
    ["coverage", `${Math.round((run.coverage || 0) * 100)}%`],
    ["claims", `${(run.claims || []).length}`],
    ["rounds", `${run.rounds}`],
    ["evidence", `${(run.evidence || []).length}`],
    ["llm calls", `${run.stats?.llm_calls ?? 0}`],
    ["time", `${((run.stats?.elapsed_ms || 0) / 1000).toFixed(1)}s`],
  ];
  $("#verdict-stats").innerHTML = stats
    .map(([label, value]) => `<div class="stat"><b>${value}</b><span>${label}</span></div>`)
    .join("");

  $("#answer-text").textContent = run.answer || "—";
  $("#answer-caveat").textContent = run.status === "answered" ? "" : (run.caveat || "");

  const claims = run.claims || [];
  $("#claim-count").textContent = `${claims.filter((c) => c.verdict === "supported").length} of ${claims.length} verified`;
  $("#claims").innerHTML = claims.length
    ? claims.map(claimCard).join("")
    : `<p class="muted">No claims were produced for this run.</p>`;

  const evidence = run.evidence || [];
  $("#evidence-count").textContent = `${evidence.length} passages`;
  $("#evidence").innerHTML = evidence.length
    ? evidence.map(evidenceCard).join("")
    : `<p class="muted">Nothing was retrieved.</p>`;

  renderTrace(run.trace || []);
}

function claimCard(claim) {
  const sources = (claim.evidence_ids || [])
    .map((id) => `<span class="src-tag">${escapeHtml(id)}</span>`)
    .join("");
  const checks = (claim.checks || [])
    .map((c) => `<div class="check ${c.pass ? "pass" : "fail"}">${escapeHtml(c.name)} — ${escapeHtml(c.detail)}</div>`)
    .join("");
  const reason = claim.model_reason
    ? `<div class="check">auditor: ${escapeHtml(claim.model_reason)}</div>` : "";
  return `<div class="claim">
    <div class="claim-head">
      <span class="vchip v-${claim.verdict}">${claim.verdict}</span>
      <span class="claim-text">${escapeHtml(claim.text)}</span>
    </div>
    <div class="claim-meta">${sources}</div>
    <div class="checks">${checks}${reason}</div>
  </div>`;
}

function evidenceCard(p) {
  return `<div class="ev">
    <div class="ev-title">${escapeHtml(p.title)}</div>
    <div class="ev-src">${escapeHtml(p.id)} · ${escapeHtml(p.source)} · <a href="${p.url}" target="_blank" rel="noopener">source</a></div>
    <div class="ev-text">${escapeHtml((p.text || "").slice(0, 320))}…</div>
  </div>`;
}

function renderTrace(events) {
  $("#trace").innerHTML = events
    .map((e) => `<div class="trow ${e.status}">
      <span class="at">${e.at_ms}ms</span>
      <span class="phase">${escapeHtml(e.step)}</span>
      <span class="agent">${escapeHtml(e.agent)}</span>
      <span class="detail">${escapeHtml(e.detail || e.kind)}</span>
      <span class="ms">${e.ms ? e.ms + "ms" : ""}</span>
    </div>`)
    .join("");
}

$("#copy-json").addEventListener("click", async () => {
  if (!lastRun) return;
  await navigator.clipboard.writeText(JSON.stringify(lastRun, null, 2));
  const button = $("#copy-json");
  button.textContent = "Copied";
  setTimeout(() => (button.textContent = "Copy run JSON"), 1500);
});

function renderEval(evalData) {
  if (!evalData || !evalData.rows) {
    $("#eval-intro").textContent = "No committed evaluation run yet.";
    return;
  }
  const s = evalData.summary || {};
  $("#eval-meta").textContent = `${evalData.rows.length} questions · ${evalData.ran_at || ""}`;
  $("#eval-intro").textContent =
    `${s.answered_correct}/${s.answerable} answerable questions answered with the expected fact, ` +
    `${s.abstained_unanswerable}/${s.unanswerable} unanswerable questions correctly withheld, ` +
    `${s.unsupported_released} unsupported claims released.`;

  const rows = evalData.rows.map((r) => `<tr>
      <td>${escapeHtml(r.question)}</td>
      <td>${r.expect === "abstain" ? "abstain" : "answer"}</td>
      <td>${escapeHtml(r.status)}</td>
      <td class="num ${r.correct ? "pass" : "failt"}">${r.correct ? "pass" : "fail"}</td>
      <td class="num">${Math.round((r.coverage || 0) * 100)}%</td>
      <td class="num">${(r.elapsed_ms / 1000).toFixed(1)}s</td>
      <td>${escapeHtml(r.note || "")}</td>
    </tr>`).join("");
  $("#eval-body").innerHTML = `<table class="eval">
    <thead><tr><th>Question</th><th>Expected</th><th>System</th><th>Result</th><th>Coverage</th><th>Time</th><th>Note</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
}

function escapeHtml(text) {
  return String(text == null ? "" : text)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

boot();
