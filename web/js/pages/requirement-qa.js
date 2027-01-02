// 23.18.0 Requirement-Driven QA and Guided Browser Testing & Playwright Recorder.
//
// Requirement-Driven QA: user stories, change requests and defects from TFS -> analysis -> test strategy -> test plan
// and suites -> traceable test cases and data -> saved in TFS -> coverage by acceptance criterion. Every step is done
// by the existing agents; their status below comes from the runtime's own events (nothing is simulated here).
//
// Guided Browser Testing: the tester performs a test in a real browser; each step is recorded with screenshots,
// console and network evidence (passwords and tokens are masked), reviewed here, turned into a Playwright script,
// validated by playing it back, and approved into TFS linked to the work item.

import { api } from "../api.js";
import { state, subscribe } from "../store.js";
import { agentState } from "../agent-state.js";
import { esc, toast, openModal, dateTimeOf } from "../util.js";

const KINDS = [["story", "User stories"], ["cr", "Change requests"], ["defect", "Defects"]];
const KIND_PILL = { story: "RUNNING", cr: "WARN", defect: "FAIL" };
const AUTO_LABEL = { not_automated: "Not automated yet", automated: "Automated (Playwright)", manual: "Manual / guided",
  generation_failed: "Script not generated", guided_validated: "Guided script validated", guided_manual: "Guided (manual)" };
const EXEC_PILL = { passed: "PASS", failed: "FAIL", blocked: "WARN", not_run: "WAITING" };
const AGENTS = ["requirements", "test_planning", "test_suite_design", "test_case_design", "test_data",
  "automation_engineering", "guided_browser", "test_execution", "defect_intelligence"];
const TABS = [["analysis", "Analysis"], ["strategy", "Test Strategy"], ["cases", "Test Cases"], ["coverage", "Coverage"]];

const params = () => new URLSearchParams(location.hash.split("?")[1] || "");
const idList = (s) => String(s || "").split(/[,;\s]+/).map((x) => x.replace(/^#/, "")).filter((x) => /^\d+$/.test(x)).map(Number);
const pill = (cls, text) => `<span class="pill ${cls}">${esc(text)}</span>`;

// ---- live agent status (from the runtime's events) -----------------------------------------------------------------

function agentStrip(box) {
  const render = () => {
    const rows = AGENTS.map((id) => state.agents.get(id)).filter(Boolean).map((a) => {
      const s = agentState(a, state.agents).state;
      const cls = { RUNNING: "RUNNING", COMPLETED: "PASS", FAILED: "FAIL", WAITING: "WAITING", PAUSED: "WARN", UNAVAILABLE: "WARN" }[s] || "WAITING";
      return `<div class="row" style="gap:6px;min-width:260px">${pill(cls, s)}<strong>${esc(a.name)}</strong>
        <span class="muted" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:340px">${esc(s === "READY" ? "" : a.activity || "")}</span></div>`;
    });
    box.innerHTML = rows.length ? `<div class="row" style="flex-wrap:wrap;gap:8px 18px">${rows.join("")}</div>` : '<p class="muted">Agent status is loading…</p>';
  };
  render();
  return subscribe((c) => { if (c?.type === "event" || c?.type === "snapshot") render(); });
}

// ---- Requirement-Driven QA ------------------------------------------------------------------------------------------

const rq = { items: [], selected: new Set(), analyses: [], strategy: null, plan: null, tab: "analysis", coverage: null, off: null };

function selectedIds() { return [...rq.selected].map(Number); }

async function findItems(view) {
  const f = new FormData(view.querySelector("#rqFind"));
  const ids = idList(f.get("ids"));
  const kinds = f.getAll("kind");
  const box = view.querySelector("#rqItems");
  box.innerHTML = '<p class="muted">Reading work items from TFS…</p>';
  try {
    const q = new URLSearchParams();
    if (ids.length) q.set("ids", ids.join(","));
    else {
      if (f.get("sprint")) q.set("sprint", f.get("sprint"));
      q.set("kinds", (kinds.length ? kinds : ["story", "cr", "defect"]).join(","));
      if (f.get("all")) q.set("all", "true");
    }
    const r = await api(`/api/reqqa/work-items?${q}`);
    rq.items = f.get("all") ? r.items : r.ready;
    rq.selected = new Set(rq.items.filter((i) => i.ready !== false).map((i) => i.id));
    renderItems(view, r);
  } catch (err) { box.innerHTML = `<p class="pill FAIL">${esc(err.message)}</p>`; }
}

function renderItems(view, r) {
  const box = view.querySelector("#rqItems");
  if (!rq.items.length) {
    box.innerHTML = `<p class="muted">No work item is ready for testing${r?.sprint ? ` in ${esc(r.sprint.name)}` : ""}${r?.rule ? ` (${esc(r.rule.explain || "")})` : ""}.</p>`;
    return;
  }
  box.innerHTML = `${r?.sprint ? `<p class="muted" style="margin-top:0">${esc(r.sprint.name)} · ready by ${esc(r.rule?.explain || "the process")}</p>` : ""}
    <table class="data"><thead><tr><th><input type="checkbox" data-all checked></th><th>ID</th><th>Type</th><th>Title</th><th>State</th><th>Why</th></tr></thead><tbody>
    ${rq.items.map((i) => `<tr><td><input type="checkbox" data-id="${i.id}" ${rq.selected.has(i.id) ? "checked" : ""}></td>
      <td>${i.url ? `<a href="${esc(i.url)}" target="_blank" rel="noopener">#${i.id}</a>` : `#${i.id}`}</td>
      <td>${pill(KIND_PILL[i.kind] || "WAITING", ({ story: "User Story", cr: "Change Request", defect: "Defect" })[i.kind] || i.type)}</td>
      <td>${esc(i.title)}</td><td>${esc(i.state || "")}</td><td class="muted">${esc(i.readiness || "")}</td></tr>`).join("")}
    </tbody></table>
    <div class="row" style="margin-top:10px"><button class="btn primary" data-analyze>Analyse selected</button>
      <span class="muted">Reads each work item, its acceptance criteria, related items, attachments and comments.</span></div>`;
  box.querySelector("[data-all]").addEventListener("change", (e) => {
    box.querySelectorAll("[data-id]").forEach((c) => { c.checked = e.target.checked; c.dispatchEvent(new Event("change")); });
  });
  box.querySelectorAll("[data-id]").forEach((c) => c.addEventListener("change", () => {
    if (c.checked) rq.selected.add(Number(c.dataset.id)); else rq.selected.delete(Number(c.dataset.id));
  }));
  box.querySelector("[data-analyze]").addEventListener("click", () => analyze(view));
}

async function analyze(view, ids = selectedIds()) {
  if (!ids.length) { toast("Select at least one work item.", "warning"); return; }
  const body = view.querySelector("#rqBody");
  body.innerHTML = '<p class="muted">The Requirements Intelligence Agent is analysing the work items…</p>';
  try {
    const r = await api("/api/reqqa/analyze", { method: "POST", body: { ids, scope: ids.length > 1 ? "sprint" : "item" } });
    rq.analyses = r.analyses;
    rq.coverage = null;
    history.replaceState(null, "", `#/requirement-qa?ids=${ids.join(",")}`);
    renderBody(view);
  } catch (err) { body.innerHTML = `<p class="pill FAIL">${esc(err.message)}</p>`; }
}

function renderBody(view) {
  const body = view.querySelector("#rqBody");
  if (!rq.analyses.length) { body.innerHTML = ""; return; }
  body.innerHTML = `<nav class="tabs">${TABS.map(([k, t]) => `<a href="#" class="tab ${rq.tab === k ? "active" : ""}" data-tab="${k}">${esc(t)}</a>`).join("")}
    <a class="tab" href="#/guided-testing?ids=${rq.analyses.map((a) => a.requirement.id).join(",")}">Guided Browser Testing</a></nav><div id="rqTab"></div>`;
  body.querySelectorAll("[data-tab]").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); rq.tab = a.dataset.tab; renderBody(view); }));
  const tab = body.querySelector("#rqTab");
  ({ analysis: tabAnalysis, strategy: tabStrategy, cases: tabCases, coverage: tabCoverage })[rq.tab](view, tab);
}

function tabAnalysis(view, tab) {
  tab.innerHTML = rq.analyses.map((a) => {
    const r = a.requirement;
    const d = r.defect || {};
    const imp = a.impact || {};
    return `<section class="card" style="margin-bottom:12px">
      <h3>${pill(KIND_PILL[r.kind] || "WAITING", r.kind_label)} ${r.url ? `<a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.ref)}</a>` : esc(r.ref)} ${esc(r.title)}</h3>
      <p class="muted" style="margin-top:0">${[r.state, r.sprint, r.priority ? `priority ${r.priority}` : "", r.severity ? `severity ${r.severity}` : "",
        r.assigned_developer ? `developer ${r.assigned_developer}` : "", r.assigned_tester ? `tester ${r.assigned_tester}` : ""].filter(Boolean).map(esc).join(" · ")}</p>
      ${(r.missing || []).length ? `<p>${pill("WARN", "Missing information")} ${r.missing.map(esc).join("; ")}</p>` : ""}
      <h4>${r.kind === "defect" ? "What the fix must achieve" : "Acceptance criteria"} (${r.criteria.length})</h4>
      ${r.criteria.length ? `<ol>${r.criteria.map((c) => `<li><strong>${esc(c.id)}</strong> ${esc(c.text)}</li>`).join("")}</ol>` : '<p class="muted">None: coverage cannot be measured until criteria are added in TFS.</p>'}
      ${r.kind === "defect" ? `<h4>Defect</h4><ul>${(d.steps_to_reproduce || []).length ? `<li>Steps to reproduce: ${d.steps_to_reproduce.map(esc).join(" → ")}</li>` : ""}
        ${d.expected ? `<li>Expected: ${esc(d.expected)}</li>` : ""}${d.actual ? `<li>Actual: ${esc(d.actual)}</li>` : ""}
        ${d.environment ? `<li>Environment: ${esc(d.environment)}</li>` : ""}${(d.developer_comments || []).length ? `<li>Developer comments: ${d.developer_comments.slice(0, 3).map((c) => esc(c.text || c)).join(" | ")}</li>` : ""}
        ${(d.related_requirements || []).length ? `<li>Related requirements: ${d.related_requirements.map((x) => `#${x.id} ${esc(x.title || "")}`).join(", ")}</li>` : ""}</ul>` : ""}
      ${r.kind === "cr" && Object.keys(imp).length ? `<h4>Impact</h4><ul>${Object.entries(imp).filter(([, v]) => v && (!Array.isArray(v) || v.length))
        .map(([k, v]) => `<li><strong>${esc(k.replace(/_/g, " "))}:</strong> ${esc(Array.isArray(v) ? v.join("; ") : typeof v === "object" ? JSON.stringify(v) : v)}</li>`).join("")}</ul>` : ""}
      ${(a.dependencies || []).length ? `<h4>Dependencies</h4><ul>${a.dependencies.map((x) => `<li>${esc(x.text || x.title || JSON.stringify(x))}</li>`).join("")}</ul>` : ""}
      <h4>Testing types needed</h4><ul>${a.testing_types.map((t) => `<li><strong>${esc(t.name)}</strong> <span class="muted">${esc(t.reason)}</span></li>`).join("")}</ul>
      <p class="muted">${a.cases.length} test scenarios · ${a.cases.filter((c) => c.automation_status === "manual").length} need a person (guided browser testing)</p>
    </section>`;
  }).join("");
}

function tabStrategy(view, tab) {
  const ids = rq.analyses.map((a) => a.requirement.id);
  tab.innerHTML = `<div class="card row" style="margin-bottom:12px">
      <button class="btn primary" data-make>${rq.strategy ? "Create the strategy again" : "Create the test strategy"}</button>
      ${rq.strategy ? `<a class="btn" target="_blank" href="/api/reqqa/strategy/${rq.strategy.id}?format=html">Open as a document</a>` : ""}
      <span class="spacer"></span>
      <label class="row" style="gap:6px">Test plan name <input name="plan" maxlength="256" placeholder="default: project - refs - Test Plan" style="min-width:260px"></label>
      <button class="btn" data-plan>Create test plan &amp; suites in TFS</button></div>
    <div id="rqPlan">${rq.plan ? planHtml(rq.plan) : ""}</div>
    <div class="card strategy-doc">${rq.strategy ? rq.strategy.html : '<p class="muted">No strategy yet. It is built from the analysed work items: objectives, scope, approach, levels, the testing types with the reason for each, environments, browsers, data, automation, regression, risks, entry and exit criteria, defect management, roles and execution.</p>'}</div>`;
  tab.querySelector("[data-make]").addEventListener("click", async (e) => {
    e.target.disabled = true;
    try {
      rq.strategy = (await api("/api/reqqa/strategy", { method: "POST", body: { ids, scope: ids.length > 1 ? "sprint" : "item" } })).strategy;
      tabStrategy(view, tab);
    } catch (err) { toast(err.message, "error"); e.target.disabled = false; }
  });
  tab.querySelector("[data-plan]").addEventListener("click", async (e) => {
    e.target.disabled = true;
    try {
      rq.plan = await api("/api/reqqa/plan", { method: "POST", body: { ids, plan_name: tab.querySelector('[name="plan"]').value || null, strategy_id: rq.strategy?.id || null } });
      toast(`Test plan ${rq.plan.plan} (${rq.plan.plan_id}) ${rq.plan.created ? "created" : "reused"} in TFS`, "success");
      tabStrategy(view, tab);
    } catch (err) { toast(err.message, "error"); e.target.disabled = false; }
  });
}

function planHtml(p) {
  return `<div class="card" style="margin-bottom:12px"><h3>Test plan <a href="#/test-plans?id=${p.plan_id}">${esc(p.plan)} (${p.plan_id})</a> ${p.created ? pill("PASS", "created") : pill("WAITING", "reused")}</h3>
    <table class="data"><thead><tr><th>Suite</th><th>Testing type</th><th>Cases</th><th>Why</th></tr></thead><tbody>
    ${p.suites.map((s) => `<tr><td>${esc(s.name)} ${s.created ? "" : '<span class="muted">(reused)</span>'}</td><td>${esc(s.testing_type)}</td><td>${s.cases ?? ""}</td><td class="muted">${esc(s.why || "")}</td></tr>`).join("")}
    </tbody></table></div>`;
}

function tabCases(view, tab) {
  const ids = rq.analyses.map((a) => a.requirement.id);
  const all = rq.analyses.flatMap((a) => a.cases.map((c) => ({ ...c, req: a.requirement })));
  tab.innerHTML = `<div class="card row" style="margin-bottom:12px">
      <button class="btn primary" data-save>Save the test cases in TFS</button>
      <span class="muted">Each is created as a Test Case linked (Tested By) to its work item and added to its suite${rq.plan ? ` in ${esc(rq.plan.plan)}` : " (create the test plan first on Test Strategy)"}. Existing ones are reused, never duplicated.</span></div>
    <table class="data"><thead><tr><th>Ref</th><th>Title</th><th>Category</th><th>Criteria</th><th>Priority</th><th>Automation</th><th>Execution</th><th>TFS</th><th></th></tr></thead><tbody>
    ${all.map((c) => `<tr><td>${esc(c.ref)}</td><td>${esc(c.title)}</td><td>${esc(c.category.replace(/_/g, " "))}</td><td>${esc(c.ac_ids.join(", "))}</td>
      <td>${esc(c.body.priority || "")}</td><td>${esc(AUTO_LABEL[c.automation_status] || c.automation_status)}${c.not_automatable_reason ? `<div class="muted">${esc(c.not_automatable_reason)}</div>` : ""}</td>
      <td>${pill(EXEC_PILL[c.execution_status] || "WAITING", c.execution_status.replace("_", " "))}</td>
      <td>${c.tfs_test_case_id ? `#${c.tfs_test_case_id}` : '<span class="muted">not saved</span>'}</td>
      <td style="white-space:nowrap"><button class="link-btn" data-open="${c.id}">Details</button>${c.automation_status === "manual" || c.automation_status === "generation_failed"
        ? ` · <a href="#/guided-testing?ids=${c.req.id}&case=${c.id}">Guided test</a>` : ""} · <button class="link-btn" data-bug="${c.id}">Report failure</button></td></tr>`).join("")}
    </tbody></table>`;
  tab.querySelector("[data-save]").addEventListener("click", async (e) => {
    e.target.disabled = true;
    try {
      const r = await api("/api/reqqa/save-cases", { method: "POST", body: { ids, plan_id: rq.plan?.plan_id || null } });
      toast(`${r.created.length} test case(s) created in TFS, ${r.reused.length} reused${r.failed.length ? `, ${r.failed.length} failed` : ""}`, r.failed.length ? "warning" : "success");
      await refresh(view);
    } catch (err) { toast(err.message, "error"); e.target.disabled = false; }
  });
  tab.querySelectorAll("[data-open]").forEach((b) => b.addEventListener("click", () => caseModal(view, all.find((c) => String(c.id) === b.dataset.open))));
  tab.querySelectorAll("[data-bug]").forEach((b) => b.addEventListener("click", () => bugModal(all.find((c) => String(c.id) === b.dataset.bug))));
}

function caseModal(view, c) {
  const rows = (c.data?.rows || []);
  const m = openModal(`${c.ref} · ${c.title}`, `<form class="settings">
      <label>Title<input name="title" maxlength="240" value="${esc(c.title)}"></label>
      <label>Objective<textarea name="objective" rows="2">${esc(c.body.objective || "")}</textarea></label>
      <label>Preconditions<textarea name="preconditions" rows="2">${esc(c.body.preconditions || "")}</textarea></label>
      <label>Priority<select name="priority">${[1, 2, 3, 4].map((p) => `<option ${Number(c.body.priority) === p ? "selected" : ""}>${p}</option>`).join("")}</select></label>
      <table class="data"><thead><tr><th>#</th><th>Action</th><th>Expected result</th></tr></thead><tbody>
      ${c.body.steps.map((s, i) => `<tr><td>${i + 1}</td><td><textarea data-act="${i}" rows="2">${esc(s.action)}</textarea></td><td><textarea data-exp="${i}" rows="2">${esc(s.expected || "")}</textarea></td></tr>`).join("")}
      </tbody></table>
      <p class="muted">Requirement: ${esc(c.req.ref)} · criteria ${esc(c.ac_ids.join(", ") || "none")} · testing type ${esc(c.testing_type)} · expected results from ${esc(c.body.expected_source || "the acceptance criteria")}</p>
      ${rows.length ? `<h4>Test data (synthetic)</h4><table class="data"><thead><tr><th>Scenario</th><th>Values</th><th>Expected</th></tr></thead><tbody>
        ${rows.map((r) => `<tr><td>${esc(r.scenario)}</td><td>${esc(Object.entries(r.values).map(([k, v]) => `${k} = ${v}`).join(", "))}</td><td>${esc(r.expected)}</td></tr>`).join("")}</tbody></table>
        ${c.data.api_payload ? `<p><strong>API payload</strong> <code>${esc(JSON.stringify(c.data.api_payload))}</code></p>` : ""}
        ${(c.data.database_check || []).length ? `<p><strong>Database</strong> ${c.data.database_check.map(esc).join("; ")}</p>` : ""}
        <p class="muted">Credentials are referenced by role ({{CRED:role.field}}) and resolved from Application Credentials at run time; no production customer data is used.</p>` : ""}
      <div class="row"><button class="btn primary" type="submit" ${c.tfs_test_case_id ? "title=\"Saved in TFS: edit it there, or here before saving\"" : ""}>Save changes</button><button class="btn" type="button" data-close>Close</button></div></form>`, { wide: true });
  m.el.querySelector("form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    const steps = c.body.steps.map((s, i) => ({ action: m.el.querySelector(`[data-act="${i}"]`).value, expected: m.el.querySelector(`[data-exp="${i}"]`).value }));
    try {
      await api(`/api/reqqa/cases/${c.id}`, { method: "PUT", body: { title: f.get("title"), objective: f.get("objective"), preconditions: f.get("preconditions"), priority: Number(f.get("priority")), steps } });
      toast("Test case updated", "success");
      m.close();
      await refresh(view);
    } catch (err) { toast(err.message, "error"); }
  });
}

function bugModal(c) {
  const m = openModal(`Report a failure of ${c.title}`, `<form class="settings">
      <label>What happened (actual result)<textarea name="actual" rows="4" required minlength="3"></textarea></label>
      <p class="muted">A draft bug is prepared with the steps, expected result and the latest run's evidence, linked to ${esc(c.req.ref)}. It waits for your approval on Defect Review; nothing is created in TFS before that, and a likely duplicate is shown first.</p>
      <div class="row"><button class="btn primary" type="submit">Prepare draft bug</button><button class="btn" type="button" data-close>Cancel</button></div></form>`);
  m.el.querySelector("form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const { draft } = await api(`/api/reqqa/cases/${c.id}/draft-bug`, { method: "POST", body: { actual: new FormData(e.target).get("actual") } });
      toast(`Draft bug ${draft.id} ready for review`, "success");
      m.close();
      location.hash = `#/defect-review?id=${draft.id}`;
    } catch (err) { toast(err.message, "error"); }
  });
}

async function tabCoverage(view, tab) {
  const ids = rq.analyses.map((a) => a.requirement.id);
  tab.innerHTML = '<p class="muted">Measuring coverage…</p>';
  let cov, verdicts = [];
  try {
    cov = await api(`/api/reqqa/coverage?ids=${ids.join(",")}`);
    if (rq.analyses.some((a) => a.requirement.kind === "defect")) {
      verdicts = (await api("/api/reqqa/verify-defects", { method: "POST", body: { ids } })).results;
    }
  } catch (err) { tab.innerHTML = `<p class="pill FAIL">${esc(err.message)}</p>`; return; }
  const t = cov.totals;
  const kpi = (label, value, note = "") => `<div class="card"><div class="kpi-label">${esc(label)}</div><div class="kpi-value">${esc(value)}</div><div class="kpi-note">${esc(note)}</div></div>`;
  tab.innerHTML = `<div class="grid kpis" style="margin-bottom:12px">
      ${kpi("Requirement coverage", `${t.coverage}%`, `${t.covered_criteria} of ${t.criteria} acceptance criteria`)}
      ${kpi("Work items fully covered", `${t.covered_requirements} / ${t.requirements}`, `${t.not_covered_requirements} with gaps`)}
      ${kpi("Test cases", t.test_cases, "traced to criteria")}
      ${kpi("Automation coverage", `${t.automation_coverage}%`, `${t.automated} automated, ${t.manual} manual`)}
      ${kpi("Passed", t.passed)}${kpi("Failed", t.failed)}${kpi("Blocked", t.blocked)}${kpi("Not run", t.not_run)}</div>
    <p class="muted">${esc(cov.note)}</p>
    <table class="data"><thead><tr><th>Work item</th><th>Type</th><th>Criteria covered</th><th>Coverage</th><th>Test cases</th><th>Automated</th><th>Passed</th><th>Failed</th><th>Not run</th></tr></thead><tbody>
    ${cov.rows.map((r) => `<tr><td>${r.url ? `<a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.ref)}</a>` : esc(r.ref)} ${esc(r.title)}</td><td>${esc(r.kind)}</td>
      <td>${r.covered_criteria} / ${r.criteria}</td><td>${pill(r.coverage >= 100 ? "PASS" : r.coverage > 0 ? "WARN" : "FAIL", `${r.coverage}%`)}</td><td>${r.test_cases}</td>
      <td>${r.automated}</td><td>${r.passed}</td><td>${r.failed}</td><td>${r.not_run}</td></tr>
      <tr><td colspan="9" class="muted">${r.by_criterion.map((b) => `${esc(b.ac_id)}: ${b.test_cases.length ? b.test_cases.map((x) => `#${x}`).join(", ") : "<strong>not covered</strong>"}`).join(" · ")}${r.note ? ` · ${esc(r.note)}` : ""}</td></tr>`).join("")}
    </tbody></table>
    ${cov.gaps.length ? `<h3>Coverage gaps</h3><ul>${cov.gaps.map((g) => `<li><strong>${esc(g.requirement)} ${esc(g.ac_id)}</strong> ${esc(g.text)}</li>`).join("")}</ul>` : ""}
    ${verdicts.length ? `<h3>Defect verification</h3><ul>${verdicts.map((v) => `<li>${pill(v.verdict === "fixed" ? "PASS" : v.verdict === "not_fixed" ? "FAIL" : "WAITING", v.verdict.replace("_", " "))} <strong>${esc(v.ref)}</strong> ${esc(v.say)}. <span class="muted">${esc(v.note)}</span></li>`).join("")}</ul>` : ""}`;
}

async function refresh(view) {
  const ids = rq.analyses.map((a) => a.requirement.id);
  const fresh = await Promise.all(ids.map((i) => api(`/api/reqqa/requirements/${i}`)));
  rq.analyses = fresh;
  renderBody(view);
}

export const requirementQa = {
  async mount(view) {
    view.innerHTML = `
      <form class="card row" id="rqFind" style="margin-bottom:12px;flex-wrap:wrap;gap:10px">
        <label class="row" style="gap:6px">Sprint <input name="sprint" placeholder="current sprint" style="width:140px"></label>
        ${KINDS.map(([k, l]) => `<label class="row" style="gap:4px"><input type="checkbox" name="kind" value="${k}" checked>${esc(l)}</label>`).join("")}
        <label class="row" style="gap:6px">or IDs <input name="ids" placeholder="e.g. 201, 501, 601" style="width:160px"></label>
        <label class="row" style="gap:4px"><input type="checkbox" name="all" value="1">include not ready</label>
        <button class="btn primary" type="submit">Find work items</button>
      </form>
      <div class="card" style="margin-bottom:12px"><h3>Agents</h3><div id="rqAgents"></div></div>
      <div class="card" id="rqItems" style="margin-bottom:12px"><p class="muted" style="margin:0">Find the sprint's user stories, change requests and defects ready for testing, or give their IDs.</p></div>
      <div id="rqBody"></div>`;
    rq.off = agentStrip(view.querySelector("#rqAgents"));
    view.querySelector("#rqFind").addEventListener("submit", (e) => { e.preventDefault(); findItems(view); });
    const p = params();
    if (p.get("tab")) rq.tab = TABS.some(([k]) => k === p.get("tab")) ? p.get("tab") : "analysis";
    if (p.get("strategy")) {
      try { rq.strategy = (await api(`/api/reqqa/strategy/${Number(p.get("strategy"))}`)).strategy; rq.tab = "strategy"; } catch { /* shown as not found below */ }
    }
    const ids = idList(p.get("ids"));
    if (ids.length) {
      view.querySelector('[name="ids"]').value = ids.join(", ");
      try {
        rq.analyses = await Promise.all(ids.map((i) => api(`/api/reqqa/requirements/${i}`)));
        rq.items = rq.analyses.map((a) => ({ id: a.requirement.id, kind: a.requirement.kind, title: a.requirement.title, state: a.requirement.state, url: a.requirement.url, readiness: "named" }));
        rq.selected = new Set(ids);
        renderItems(view, null);
        renderBody(view);
      } catch (err) { view.querySelector("#rqBody").innerHTML = `<p class="pill FAIL">${esc(err.message)}</p>`; }
    }
  },
  unmount() { rq.off?.(); rq.off = null; },
};

// ---- Guided Browser Testing & Playwright Recorder -------------------------------------------------------------------

const gt = { off: null, timer: null, session: null, reqs: [] };
const STEP_STATUS = [["not_set", "Not set"], ["passed", "Passed"], ["failed", "Failed"], ["blocked", "Blocked"]];

async function loadSession(view, sid) {
  const g = (await api(`/api/reqqa/guided/${sid}`)).guided;
  gt.session = g;
  renderSession(view);
  clearTimeout(gt.timer);
  if (g.status === "recording") gt.timer = setTimeout(() => loadSession(view, sid).catch(() => {}), 1500);
}

function shot(g, name) {
  return name ? `<a href="/api/reqqa/guided/${g.id}/screenshots/${encodeURIComponent(name)}" target="_blank"><img src="/api/reqqa/guided/${g.id}/screenshots/${encodeURIComponent(name)}" alt="${esc(name)}" style="max-width:220px;border:1px solid var(--border);border-radius:6px"></a>` : "";
}

function renderSession(view) {
  const g = gt.session;
  const box = view.querySelector("#gtSession");
  if (!g) { box.innerHTML = ""; return; }
  const v = g.validation || {};
  const live = g.live || {};
  box.innerHTML = `<div class="card" style="margin-bottom:12px">
      <h3>${esc(g.id)} ${pill(g.status === "approved" ? "PASS" : g.status === "recording" ? "RUNNING" : g.status === "failed" ? "FAIL" : "WAITING", g.status)}</h3>
      <p class="muted" style="margin-top:0">Work item #${g.requirement_id}${g.case_id ? ` · case ${g.case_id}` : ""}${g.test_case_id ? ` · TFS test case #${g.test_case_id}` : ""} · ${esc(g.start_url)} · ${esc(g.browser)} · started ${esc(dateTimeOf(g.created_at))}</p>
      ${g.status === "recording" ? `<p>${pill("RUNNING", "Recording")} ${live.steps ?? 0} steps · ${live.screenshots ?? 0} screenshots${live.error ? ` · ${esc(live.error)}` : ""}.
        Perform the test in the browser window that opened. Passwords, tokens and one-time codes are masked in screenshots and never stored.</p>
        <div class="row"><button class="btn primary" data-stop>Stop recording and build the script</button></div>` : ""}
      ${g.status !== "recording" ? `<p>Playwright script: ${g.script_id ? `<a href="/api/reqqa/guided/${g.id}/script" target="_blank">view</a> · <a href="#/ai-automation?script=${esc(g.script_id)}">open in Script Studio</a>` : "not generated (your recorded steps and screenshots are kept)"}
        · validation ${pill(v.status === "PASSED" ? "PASS" : v.status === "NOT_VALIDATED" ? "WAITING" : "FAIL", v.status || "not run")} ${esc(v.say || v.error || "")}</p>
        <div class="row"><button class="btn" data-validate ${g.script_id ? "" : "disabled"}>Validate the script (play it back)</button>
          <button class="btn" data-savesteps>Save step edits</button>
          <button class="btn primary" data-approve ${g.status === "approved" ? "disabled" : ""}>Approve and link to TFS</button></div>` : ""}
    </div>
    ${(g.steps || []).length ? `<table class="data"><thead><tr><th>#</th><th>Action</th><th>Expected result (confirm)</th><th>Observed</th><th>Status</th><th>Screenshots</th><th></th></tr></thead><tbody>
      ${g.steps.map((s, i) => s.wait ? "" : `<tr><td>${s.number}</td><td>${esc(s.action)}${s.value ? `<div class="muted">${esc(s.value)}</div>` : ""}${s.url ? `<div class="muted">${esc(s.url)}</div>` : ""}</td>
        <td><textarea data-exp="${i}" rows="2" placeholder="What should happen (not assumed from what the application did)">${esc(s.expected || "")}</textarea><div class="muted">${esc(s.expected_source || "")}</div></td>
        <td>${(s.observed || []).map((o) => `<div>${esc(o)}</div>`).join("")}${(s.console || []).map((o) => `<div class="muted">console: ${esc(o)}</div>`).join("")}${(s.network || []).map((o) => `<div class="muted">network: ${esc(o)}</div>`).join("")}</td>
        <td><select data-st="${i}">${STEP_STATUS.map(([k, l]) => `<option value="${k}" ${s.status === k ? "selected" : ""}>${l}</option>`).join("")}</select>${s.actual ? `<div class="muted">${esc(s.actual)}</div>` : ""}</td>
        <td>${shot(g, s.before)} ${shot(g, s.after)}</td>
        <td><button class="link-btn" data-fail="${i}">Mark failed → draft bug</button></td></tr>`).join("")}
      </tbody></table>` : ""}`;
  const on = (sel, fn) => box.querySelector(sel)?.addEventListener("click", fn);
  on("[data-stop]", async (e) => {
    e.target.disabled = true;
    try { await api(`/api/reqqa/guided/${g.id}/stop`, { method: "POST", body: { validate: true } }); await loadSession(view, g.id); toast("Recording stopped; review the steps", "success"); }
    catch (err) { toast(err.message, "error"); e.target.disabled = false; }
  });
  on("[data-validate]", async (e) => {
    e.target.disabled = true;
    try { await api(`/api/reqqa/guided/${g.id}/validate`, { method: "POST" }); await loadSession(view, g.id); }
    catch (err) { toast(err.message, "error"); e.target.disabled = false; }
  });
  const edited = () => g.steps.map((s, i) => {
    const exp = box.querySelector(`[data-exp="${i}"]`)?.value;
    return { index: s.index, status: box.querySelector(`[data-st="${i}"]`)?.value ?? s.status,
      ...(exp !== undefined && exp !== (s.expected || "") ? { expected: exp } : {}) };
  });
  on("[data-savesteps]", async () => {
    try { await api(`/api/reqqa/guided/${g.id}/steps`, { method: "PUT", body: { steps: edited() } }); await loadSession(view, g.id); toast("Steps saved", "success"); }
    catch (err) { toast(err.message, "error"); }
  });
  on("[data-approve]", async (e) => {
    e.target.disabled = true;
    try {
      await api(`/api/reqqa/guided/${g.id}/steps`, { method: "PUT", body: { steps: edited() } });
      const r = await api(`/api/reqqa/guided/${g.id}/approve`, { method: "POST", body: {} });
      toast(`Approved: TFS test case #${r.guided?.test_case_id ?? r.test_case_id ?? ""} linked to #${g.requirement_id}`, "success");
      await loadSession(view, g.id);
    } catch (err) { toast(err.message, "error"); e.target.disabled = false; }
  });
  box.querySelectorAll("[data-fail]").forEach((b) => b.addEventListener("click", () => {
    const s = g.steps[Number(b.dataset.fail)];
    const m = openModal(`Step ${s.number} failed`, `<form class="settings"><p>${esc(s.action)}</p>
        <label>Actual result<textarea name="actual" rows="3" required minlength="3"></textarea></label>
        <p class="muted">A draft bug with the steps so far, this step's screenshots, console and network evidence is prepared for your approval on Defect Review. Nothing is created in TFS before you approve it.</p>
        <div class="row"><button class="btn primary" type="submit">Prepare draft bug</button><button class="btn" type="button" data-close>Cancel</button></div></form>`);
    m.el.querySelector("form").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const r = await api(`/api/reqqa/guided/${g.id}/steps/${s.index}/fail`, { method: "POST", body: { actual: new FormData(e.target).get("actual") } });
        toast(`Draft bug ${r.draft?.id ?? ""} ready for review`, "success");
        m.close();
        await loadSession(view, g.id);
      } catch (err) { toast(err.message, "error"); }
    });
  }));
}

async function listSessions(view) {
  const box = view.querySelector("#gtList");
  try {
    const { sessions } = await api("/api/reqqa/guided");
    box.innerHTML = sessions.length ? `<table class="data"><thead><tr><th>Session</th><th>Work item</th><th>Status</th><th>Start page</th><th>When</th></tr></thead><tbody>
      ${sessions.map((s) => `<tr><td><button class="link-btn" data-sid="${esc(s.id)}">${esc(s.id)}</button></td><td>#${s.requirement_id}${s.test_case_id ? ` → TC #${s.test_case_id}` : ""}</td>
        <td>${esc(s.status)}</td><td class="muted">${esc(s.start_url)}</td><td>${esc(dateTimeOf(s.created_at))}</td></tr>`).join("")}</tbody></table>` : '<p class="muted">No guided test yet.</p>';
    box.querySelectorAll("[data-sid]").forEach((b) => b.addEventListener("click", () => loadSession(view, b.dataset.sid).catch((err) => toast(err.message, "error"))));
  } catch (err) { box.innerHTML = `<p class="pill FAIL">${esc(err.message)}</p>`; }
}

export const guidedTesting = {
  async mount(view) {
    const p = params();
    const ids = idList(p.get("ids"));
    gt.reqs = await Promise.all(ids.map((i) => api(`/api/reqqa/requirements/${i}`).catch(() => null))).then((x) => x.filter(Boolean));
    const cases = gt.reqs.flatMap((a) => a.cases.map((c) => ({ ...c, req: a.requirement })));
    const wantCase = Number(p.get("case")) || null;
    view.innerHTML = `
      <form class="card" id="gtStart" style="margin-bottom:12px">
        <h3 style="margin-top:0">Record a guided test</h3>
        <p class="muted" style="margin-top:0">Perform the test yourself in a real browser. Each action is recorded with screenshots before and after it, validation messages, console errors and failed requests; passwords and tokens are masked. When you stop, the steps become a reusable Playwright script that is played back to validate it. Approved tests are linked to the work item in TFS.</p>
        <div class="row" style="flex-wrap:wrap;gap:10px">
          <label class="row" style="gap:6px">Work item <input name="req" required placeholder="ID" style="width:100px" value="${esc(gt.reqs[0]?.requirement.id || "")}"></label>
          <label class="row" style="gap:6px">Test case <select name="case"><option value="">(new: from the recording)</option>
            ${cases.map((c) => `<option value="${c.id}" data-req="${c.req.id}" ${c.id === wantCase ? "selected" : ""}>${esc(c.ref)} · ${esc(c.title)}${c.automation_status === "manual" ? " (needs a person)" : ""}</option>`).join("")}</select></label>
          <label class="row" style="gap:6px">Start page <input name="url" required type="url" placeholder="https://app.example.test/login" style="min-width:280px"></label>
          <label class="row" style="gap:6px">Browser <select name="browser"><option>chromium</option><option>msedge</option><option>chrome</option><option>firefox</option><option>webkit</option></select></label>
          <label class="row" style="gap:6px">Sign in as <input name="role" placeholder="credential role (optional)" style="width:150px"></label>
          <button class="btn primary" type="submit">Start recording</button>
        </div>
      </form>
      <div class="card" style="margin-bottom:12px"><h3>Agents</h3><div id="gtAgents"></div></div>
      <div id="gtSession"></div>
      <div class="card"><h3>Guided tests</h3><div id="gtList"></div></div>`;
    gt.off = agentStrip(view.querySelector("#gtAgents"));
    const form = view.querySelector("#gtStart");
    form.querySelector('[name="case"]').addEventListener("change", (e) => {
      const opt = e.target.selectedOptions[0];
      if (opt?.dataset.req) form.querySelector('[name="req"]').value = opt.dataset.req;
    });
    if (wantCase) form.querySelector('[name="case"]').dispatchEvent(new Event("change"));
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const f = new FormData(form);
      const btn = form.querySelector("button[type=submit]");
      btn.disabled = true;
      try {
        const { guided } = await api("/api/reqqa/guided", { method: "POST", body: { requirement_id: Number(String(f.get("req")).replace(/^#/, "")),
          case_id: Number(f.get("case")) || null, start_url: f.get("url"), browser: f.get("browser"), credential_role: f.get("role") || null } });
        toast(`Recording ${guided.id}: use the browser window that opened`, "success");
        await loadSession(view, guided.id);
        listSessions(view);
      } catch (err) { toast(err.message, "error"); }
      btn.disabled = false;
    });
    if (p.get("session")) await loadSession(view, p.get("session")).catch((err) => toast(err.message, "error"));
    await listSessions(view);
  },
  unmount() { gt.off?.(); gt.off = null; clearTimeout(gt.timer); },
};
