// 23.17.0 AI QA Orchestrator in the Voice Radar: the plan card (what will be done, by which agent, which approvals it
// needs) and the live step panel (each step's real status and result, with Pause / Resume / Cancel / Retry).
// Everything shown comes from GET /api/voice/missions/{id} and the mission.* events; nothing here runs a step.

import { state } from "./store.js";
import { esc } from "./util.js";
import { api } from "./api.js";
import { voice, refreshMission } from "./voice.js";

const STEP_CLASS = { completed: "done", running: "on", failed: "bad", blocked: "bad", needs_you: "warn", skipped: "", pending: "" };
const STEP_PILL = { completed: "PASS", running: "RUNNING", failed: "FAIL", blocked: "FAIL", needs_you: "WARN", skipped: "NOT_CONFIGURED", pending: "NOT_CONFIGURED" };
const MISSION_TEXT = {
  awaiting_approval: "Waiting for your approval", awaiting_review: "Waiting for you to choose the stories", running: "Running",
  paused: "Paused", completed: "Completed", completed_with_issues: "Completed with issues", failed: "Failed",
  cancelled: "Cancelled", rejected: "Cancelled before it started", interrupted: "Interrupted (the platform restarted)",
  needs_you: "Waiting for you",
};

const agentLabel = (id) => (state.agents.get(id)?.name || id || "").replace(/ Agent$/, "");
const statusText = (s) => String(s || "").replace(/_/g, " ");

/** The plan card shown in the comms log while a plan waits for approval (or for the story choice). */
export function planCardHtml(m) {
  if (!m || !["awaiting_approval", "awaiting_review"].includes(m.status)) return "";
  const keys = new Map((m.steps || []).map((s, i) => [s.key, i + 1]));
  const steps = (m.steps || []).map((s, i) => `<li class="mp-step">
      <b>${i + 1}. ${esc(s.title)}</b> <span class="muted">· ${esc(agentLabel(s.agent))}</span>
      ${(s.depends || []).length ? `<small class="muted">after step ${(s.depends || []).map((d) => keys.get(d)).filter(Boolean).join(", ")}</small>` : ""}
      ${(s.gate_labels || []).map((g) => `<span class="pill WARN">${esc(g)}</span>`).join(" ")}
      ${(s.notes || []).map((n) => `<small class="muted" dir="auto">${esc(n)}</small>`).join("")}
    </li>`).join("");
  let review = "";
  if (m.status === "awaiting_review") {
    const found = (m.steps || []).find((s) => s.kind === "tfs_ready_stories");
    const stories = found?.result?.stories || [];
    review = `<div class="mp-review"><b>Choose the user stories to use</b>${stories.map((st) => `<label class="mp-story">
        <input type="checkbox" name="story" value="${esc(st.id)}" ${st.ready ? "checked" : ""}>
        <span dir="auto">${esc(st.id)} · ${esc(st.title || "")}</span> <span class="pill ${st.ready ? "PASS" : "NOT_CONFIGURED"}">${esc(st.state || "")}</span>
        ${st.reason ? `<small class="muted" dir="auto">${esc(st.reason)}</small>` : ""}</label>`).join("") || `<p class="muted">No stories were found.</p>`}</div>`;
  }
  const emailQ = (m.questions || []).find((q) => /email/i.test(String(q)));
  const questions = (m.questions || []).map((q) => `<p class="mp-q" dir="auto">${esc(q)}</p>`).join("");
  return `<div class="mp-card" data-mission="${esc(m.id)}">
    <div class="mp-head"><b>QA PLAN</b><span class="pill WARN">${esc(MISSION_TEXT[m.status] || statusText(m.status))}</span></div>
    ${m.instruction ? `<p class="mp-said" dir="auto">“${esc(m.instruction)}”</p>` : ""}
    <ol class="mp-steps">${steps}</ol>
    ${(m.gate_labels || []).length ? `<p class="mp-gates"><b>Needs your approval:</b> ${(m.gate_labels || []).map(esc).join(" · ")}</p>` : ""}
    ${questions}
    ${emailQ && m.status === "awaiting_approval" ? `<label class="mp-email">Send the report to <input name="email_to" type="text" placeholder="name@company.com" autocomplete="off"></label>` : ""}
    ${review}
    ${m.structured_prompt ? `<details class="mp-prompt"><summary>Structured prompt</summary><pre dir="auto">${esc(m.structured_prompt)}</pre></details>` : ""}
    <div class="row"><button class="btn primary" type="button" data-mp="approve">${m.status === "awaiting_review" ? "Use these stories" : "Approve &amp; start"}</button>
      <button class="btn" type="button" data-mp="reject">Cancel</button>
      <span class="muted">or say "yes" / "no"</span></div>
  </div>`;
}

/** The live panel under COMMAND HANDOFF once a plan is running or finished. */
export function missionPanelHtml(m) {
  if (!m || !m.steps?.length || ["awaiting_approval", "awaiting_review", "rejected"].includes(m.status)) return "";
  const hop = (s, i) => `<span class="hop ${STEP_CLASS[s.status] || ""}" title="${esc(s.title)}"><small>${i + 1}. ${esc(agentLabel(s.agent))}</small>${esc(statusText(s.status).toUpperCase())}</span>`;
  const active = ["running", "paused"].includes(m.status);
  const rows = m.steps.map((s, i) => `<tr class="mp-row ${STEP_CLASS[s.status] || ""}">
      <td>${i + 1}</td><td dir="auto">${esc(s.title)}<br><small class="muted">${esc(agentLabel(s.agent))}${s.attempts > 1 ? ` · attempt ${s.attempts}` : ""}</small></td>
      <td><span class="pill ${STEP_PILL[s.status] || "NOT_CONFIGURED"}">${esc(statusText(s.status))}</span></td>
      <td dir="auto">${esc(s.error || s.output || "")}${s.link ? ` <a href="${esc(s.link)}">Open</a>` : ""}
        ${(s.log || []).length && s.status === "running" ? `<br><small class="muted">${esc(s.log[s.log.length - 1]?.text || "")}</small>` : ""}</td>
      <td>${["failed", "blocked", "needs_you"].includes(s.status) && !active ? `<button class="btn small" type="button" data-mp="retry" data-step="${esc(s.key)}">Retry</button>` : ""}</td>
    </tr>`).join("");
  const finished = ["completed", "completed_with_issues", "failed", "cancelled", "interrupted"].includes(m.status);
  const report = m.steps.find((s) => s.kind === "report" && s.status === "completed");
  return `<div class="mp-live" data-mission="${esc(m.id)}">
    <div class="mp-head"><b>QA PLAN</b><span class="pill ${m.status === "completed" ? "PASS" : m.status === "failed" ? "FAIL" : active ? "RUNNING" : "WARN"}">${esc(MISSION_TEXT[m.status] || statusText(m.status))}</span>
      ${m.approved_by ? `<small class="muted">approved by ${esc(m.approved_by)}</small>` : ""}</div>
    <div class="handoff mp-chain">${m.steps.map(hop).join('<span class="arrow" aria-hidden="true">&#10148;</span>')}</div>
    <table class="mp-table"><thead><tr><th>#</th><th>Step</th><th>Status</th><th>Result</th><th></th></tr></thead><tbody>${rows}</tbody></table>
    ${m.summary && finished ? `<p class="mp-summary" dir="auto">${esc(m.summary)}</p>` : ""}
    <div class="row">
      ${m.status === "running" ? `<button class="btn" type="button" data-mp="pause">Pause</button>` : ""}
      ${m.status === "paused" || m.status === "interrupted" ? `<button class="btn primary" type="button" data-mp="resume">Resume</button>` : ""}
      ${active ? `<button class="btn" type="button" data-mp="cancel">Cancel</button>` : ""}
      ${report ? `<a class="btn" href="/api/voice/missions/${esc(m.id)}/report" target="_blank" rel="noopener">QA report</a>
        <a class="btn" href="/api/voice/missions/${esc(m.id)}/report?format=pdf" target="_blank" rel="noopener">PDF</a>` : ""}
    </div>
  </div>`;
}

/** Handle a click on a plan card or live panel button (approve, reject, pause, resume, cancel, retry). */
export async function missionAction(button) {
  const box = button.closest("[data-mission]");
  const id = box?.dataset.mission;
  if (!id) return;
  const action = button.dataset.mp;
  const url = `/api/voice/missions/${encodeURIComponent(id)}`;
  let r;
  button.disabled = true;
  try {
    if (action === "approve") {
      const body = {};
      const email = box.querySelector("[name=email_to]")?.value.trim();
      if (email) body.email_to = email;
      const picked = [...box.querySelectorAll("[name=story]")];
      if (picked.length) body.story_ids = picked.filter((c) => c.checked).map((c) => Number(c.value));
      r = await api(`${url}/approve`, { method: "POST", body });
    } else if (action === "retry") {
      r = await api(`${url}/steps/${encodeURIComponent(button.dataset.step)}/retry`, { method: "POST", body: {} });
    } else {
      r = await api(`${url}/${action}`, { method: "POST", body: {} });
    }
  } finally { button.disabled = false; }
  if (r?.mission) voice.mission = r.mission;
  refreshMission(id);
  return r;
}
