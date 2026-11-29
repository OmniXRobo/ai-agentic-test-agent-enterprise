// Voice & Command Agent settings: the agent's name, how it listens, the radio voice and effects, and the playback
// cursor. Settings are saved in the runtime's settings file on this PC; the conversation itself is on the
// AI Voice Command Center page.

import { api } from "../api.js";
import { esc, toast } from "../util.js";
import { voice, loadSettings, localVoices, speak, stopSpeaking, applyAmbience, agentName, settingsChanged } from "../voice.js";
import { testRadio } from "../radio.js";
import { startRecording } from "../wav-recorder.js";

const ENGINES = {
  builtin: ["Built-in offline recognizer (recommended)", "Speech is recognized on this PC by the bundled offline model (Vosk). No Internet and no speech server are needed."],
  local: ["Local speech server (Faster-Whisper)", "Faster-Whisper, started with the application on this PC, turns speech into text (most accurate, offline). A whisper.cpp or OpenAI-compatible server on your network also works. Nothing leaves your network."],
  browser: ["Browser speech recognition", "Chrome and Edge send the audio to their online service, so this needs Internet. Do not use it on offline PCs."],
  off: ["Off (typed commands only)", "The microphone is not used. Type commands on the Command Center."],
};

const pct = (v, d) => Math.round((Number.isFinite(Number(v)) ? Number(v) : d) * 100);
const check = (name, on, label) => `<label><span><input type="checkbox" name="${name}" ${on ? "checked" : ""}> ${label}</span></label>`;
const range = (name, value, label) => `<label>${label} <span class="range"><input type="range" name="${name}" min="0" max="100" step="5" value="${value}"><output>${value}%</output></span></label>`;

function fwLine(fw) {
  if (!fw.installed) return "Faster-Whisper is not installed on this PC. Run the 23.3.7 patch.";
  if (!fw.models.length) return "No Faster-Whisper model is installed. Run the 23.3.7 patch with the model zip, or with Internet.";
  const st = { RUNNING: "running", LOADING: "loading the model", STARTING: "starting", STOPPED: "stopped", FAILED: "failed" }[fw.state] || String(fw.state || "").toLowerCase();
  return `${fw.model} at ${fw.url}: ${st}.${fw.error ? ` ${fw.error}` : ""} It starts and stops with the application.`;
}

function formHtml(s, radio, pb, fw = { installed: false, models: [] }) {
  const voices = localVoices();
  return `
    <form class="settings" id="vset" style="max-width:none">
      <div class="grid2">
        <section class="ck-panel">
          <h3>Agent identity</h3>
          <label>Display name <input name="agent_display_name" value="${esc(s.agent_display_name || "HAMI")}" maxlength="40" dir="auto" required></label>
          <p class="muted">Shown on every page and in replies. Any language, for example an Arabic name, works.</p>
          <label>Command name <input name="agent_command_name" value="${esc(s.agent_command_name || "Hami")}" maxlength="30" pattern="[A-Za-z][A-Za-z' \\-]*" required></label>
          <p class="muted">The word you say to address the agent ("${esc(s.agent_command_name || "Hami")}, run test case 310"). Use Latin letters so the offline recognizer can hear it.</p>
          <label>Reply wording <select name="phrase_style">
            <option value="conversational" ${s.phrase_style === "conversational" ? "selected" : ""}>Conversational: "Understood, Boss. I'm opening Test Plans now."</option>
            <option value="standard" ${s.phrase_style === "standard" ? "selected" : ""}>Standard: "OK, I will do your task now."</option>
            <option value="tactical" ${s.phrase_style === "tactical" ? "selected" : ""}>Tactical: "Command received. Executing now."</option></select></label>
          <label>Address me as <input name="address_as" value="${esc(s.address_as ?? "Boss")}" maxlength="20" pattern="[A-Za-z' \-]*" placeholder="leave empty for none"></label>
          <p class="muted">Used in replies such as "Yes, ${esc(s.address_as || "Boss")}. I'm listening."</p>
          <label>Approved test applications <input name="approved_test_apps" value="${esc((s.approved_test_apps || []).join(", "))}" placeholder="none: always ask"></label>
          <p class="muted">In the guided browser, submitting, paying, ordering, deleting and similar actions are confirmed by you first. In the test applications listed here (names as in Application Credentials, comma-separated) the agent does them without asking.</p>
          <label>Voice permissions <select name="voice_role">
            ${[["full", "Full: everything (deletions still ask first)"], ["tester", "Tester: no deletions"], ["viewer", "Viewer: look up and navigate only"]]
              .map(([v, l]) => `<option value="${v}" ${(s.voice_role || "full") === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
          ${check("keep_transcripts", s.keep_transcripts !== false, "Keep what I say in the voice history (passwords and codes are always masked)")}
          <label>Delete voice history after (days, 0 = keep) <input type="number" name="transcript_days" min="0" max="3650" step="1" value="${esc(s.transcript_days ?? 0)}" style="width:90px"></label>
          <p class="row"><a class="btn" href="/api/voice/audit?format=csv" download>Download command audit log</a>
            <button class="btn" type="button" id="deleteHistory">Delete voice history</button></p>
        </section>
        <section class="ck-panel">
          <h3>Listening</h3>
          ${check("voice_enabled", s.voice_enabled !== false, "Voice on (microphone and spoken replies)")}
          ${check("wake_listening", s.wake_listening !== false, `Listen for the command name on every page, starting when the dashboard opens`)}
          <p class="muted">Say "${esc(s.agent_command_name || "Hami")}" and wait for "I'm listening", or say it all at once ("${esc(s.agent_command_name || "Hami")}, open Test Plans"). The browser asks once for the microphone. The assistant at the top right shows when the microphone is on and can mute it. Without this, press the mic to talk.</p>
          <label>Follow-up time (seconds) <input type="number" name="follow_up_seconds" min="3" max="30" step="1" value="${esc(s.follow_up_seconds ?? 8)}" style="width:90px"></label>
          <p class="muted">After "${esc(s.agent_command_name || "Hami")}" alone, or a question from the agent, your next sentence within this time needs no name.</p>
          <label>Speech recognition <select name="stt_engine">${Object.entries(ENGINES).map(([k, [l]]) => `<option value="${k}" ${k === s.stt_engine ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></label>
          <p class="muted" id="engineHelp">${esc(ENGINES[s.stt_engine]?.[1] || "")}</p>
          <div data-builtin ${s.stt_engine === "builtin" ? "" : "hidden"}>
            <label>Speech model folder (optional) <input name="stt_model_dir" value="${esc(s.stt_model_dir || "")}" placeholder="bundled model in runtime\\speech"></label>
          </div>
          <div data-local ${s.stt_engine === "local" ? "" : "hidden"}>
            <label>Server type <select name="stt_api">
              <option value="faster_whisper" ${s.stt_api === "faster_whisper" ? "selected" : ""}>Faster-Whisper on this PC (started with the application)</option>
              <option value="whisper_cpp" ${s.stt_api === "whisper_cpp" ? "selected" : ""}>whisper.cpp server (/inference)</option>
              <option value="openai" ${s.stt_api === "openai" ? "selected" : ""}>OpenAI-compatible (/audio/transcriptions)</option></select></label>
            <div data-fw ${s.stt_api === "faster_whisper" ? "" : "hidden"}>
              <label>Faster-Whisper model <select name="fw_model">${(fw.models.length ? fw.models : [s.fw_model || "small.en"]).map((m) => `<option value="${esc(m)}" ${m === (fw.model || s.fw_model) ? "selected" : ""}>${esc(m)}</option>`).join("")}</select></label>
              <p class="muted" id="fwState">${esc(fwLine(fw))}</p>
            </div>
            <label data-url ${s.stt_api === "faster_whisper" ? "hidden" : ""}>Server URL <input name="stt_url" value="${esc(s.stt_url)}" placeholder="http://127.0.0.1:8081"></label>
            <label data-openai ${s.stt_api === "openai" ? "" : "hidden"}>Model name <input name="stt_model" value="${esc(s.stt_model)}" placeholder="as the server lists it"></label>
          </div>
          <label>Language <select name="language">${[["en", "English"], ["auto", "English and Arabic (detected)"], ["ar", "Arabic (UAE and other)"]].concat((s.language && !["en", "auto", "ar"].includes(s.language)) ? [[s.language, s.language]] : []).map(([v, l]) => `<option value="${esc(v)}" ${v === (s.language || "en") ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></label>
          <details class="adv-speed"><summary>Advanced: speed</summary>
            <label>End of speech after (ms of quiet) <input type="number" name="end_silence_ms" min="300" max="3000" step="50" value="${esc(s.end_silence_ms ?? 700)}" style="width:100px"></label>
            <p class="muted">How long you pause before the command is sent. 600 to 800 ms suits most people; raise it if long sentences are cut off.</p>
            ${check("fast_commands", s.fast_commands !== false, "Open pages and go back instantly, without the local AI (English and Arabic)")}
            <label>Faster-Whisper beam size <input type="number" name="fw_beam_size" min="1" max="10" step="1" value="${esc(s.fw_beam_size ?? 5)}" style="width:80px"></label>
            <label>Faster-Whisper CPU threads (0 = automatic) <input type="number" name="fw_threads" min="0" max="64" step="1" value="${esc(s.fw_threads ?? 0)}" style="width:80px"></label>
            <label>Faster-Whisper device <select name="fw_device"><option value="cpu" ${(s.fw_device || "cpu") === "cpu" ? "selected" : ""}>CPU (int8)</option><option value="auto" ${s.fw_device === "auto" ? "selected" : ""}>GPU when available, otherwise CPU</option></select></label>
            <p class="muted">Beam size, threads and device apply after Faster-Whisper restarts (it restarts with the application). The measured effect of each setting is in VOICE_PERFORMANCE_REPORT.md.</p>
          </details>
          <p class="muted">Arabic needs a multilingual Faster-Whisper model (small, not small.en). Get it once with GET_FASTER_WHISPER_MODEL.ps1 -Model small on a PC with Internet and copy faster-whisper-small.zip to this PC (Downloads) and double-click INSTALL_SPEECH_MODEL.cmd in the SkyGuard QA application folder (both scripts are there). Opening pages and going back is understood on this PC at once in Arabic and English; other Arabic commands are translated by the local AI before they run, and Arabic replies are spoken by an Arabic voice: a Windows Arabic voice, or the offline Arabic voice from INSTALL_ARABIC_VOICE.cmd (see Voice reply).</p>
        </section>
        <section class="ck-panel">
          <h3>Voice reply</h3>
          ${check("speak_replies", s.speak_replies, "Speak replies aloud")}
          <label>Reply style <select name="reply_style">
            <option value="radio" ${s.reply_style === "radio" ? "selected" : ""}>Pilot radio</option>
            <option value="plain" ${s.reply_style === "plain" ? "selected" : ""}>Plain voice</option></select></label>
          <label>Radio voice (Windows) <select name="radio_voice" ${radio.available ? "" : "disabled"}><option value="">Adult male voice (default)</option>
            ${radio.voices.map((v) => `<option value="${esc(v.name)}" ${v.name === s.radio_voice ? "selected" : ""}>${esc(v.name)} (${esc(v.gender)}, ${esc(v.lang)})</option>`).join("")}</select></label>
          <p class="muted">${radio.voices.length ? `Installed Windows voices: ${radio.voices.map((v) => esc(v.name)).join(", ")}. They are rendered on this PC, so replies work offline.` : "No Windows voices were found by the runtime, so the browser's installed voice is used with the radio beeps and static around it."}</p>
          <label>Arabic reply voice <select name="arabic_voice_gender">${[["", "Like the radio voice"], ["male", "Male"], ["female", "Female"]].map(([v, l]) => `<option value="${v}" ${v === (s.arabic_voice_gender || "") ? "selected" : ""}>${l}</option>`).join("")}</select></label>
          <p class="muted" id="arabicVoice">${arabicLine(radio.arabic)}</p>
          <label>Browser voice (fallback) <select name="tts_voice"><option value="">Male voice for the language</option>
            ${voices.map((v) => `<option value="${esc(v.name)}" ${v.name === s.tts_voice ? "selected" : ""}>${esc(v.name)} (${esc(v.lang)})</option>`).join("")}</select></label>
          <p class="muted">Used only when the Windows voice cannot speak. It keeps the gender of the Radio voice above (a male setting is never answered by a female voice).</p>
          <p class="muted">Installed browser voices: ${voices.length ? voices.map((v) => esc(v.name)).join(", ") : "none found"}.</p>
          <label>Speaking speed <input type="number" name="tts_rate" min="0.5" max="2" step="0.1" value="${esc(s.tts_rate)}" style="width:90px"></label>
          ${range("voice_volume", pct(s.voice_volume, 0.9), "Voice volume")}
        </section>
        <section class="ck-panel">
          <h3>Radio effect and background audio</h3>
          ${range("radio_intensity", pct(s.radio_intensity, 0.5), "Radio intensity")}
          ${check("wireless_tone", s.wireless_tone !== false, "Wireless tones (radio-open and radio-close beeps)")}
          ${range("static_volume", pct(s.static_volume, 0.25), "Wireless static volume")}
          ${check("ambience_enabled", s.ambience_enabled, "Tactical background ambience")}
          ${range("ambience_volume", pct(s.ambience_volume, 0.2), "Background volume")}
          <p class="muted">The ambience drops to almost silent while you speak and stays very low while the agent speaks. Effects are generated on this PC and never reach the microphone.</p>
        </section>
        <section class="ck-panel">
          <h3>Playback cursor</h3>
          ${check("visual_cursor", pb.visual_cursor !== false, "Show the playback cursor")}
          ${check("highlight", pb.highlight !== false, "Highlight the element before each action")}
          <label>Cursor movement time (ms) <input type="number" name="cursor_speed_ms" min="0" max="2000" step="50" value="${pb.cursor_speed_ms ?? 450}" style="width:110px"></label>
          ${check("click_sound", pb.click_sound !== false, "Quiet click sound")}
          ${range("click_volume", pct(pb.click_volume, 0.35), "Click volume")}
        </section>
      </div>
      <div class="row" style="margin-top:14px"><button class="btn primary" type="submit">Save</button>
        <button class="btn" type="button" id="testVoice">Test Voice</button>
        <button class="btn" type="button" id="testArabic">Test Arabic Voice</button>
        <button class="btn" type="button" id="testRadio">Test Radio</button>
        <button class="btn" type="button" id="stopSpeak">Stop Speaking</button>
        <button class="btn" type="button" id="diag">Check voice setup</button>
</div>
      <div id="diagOut"></div>
    </form>`;
}

function readForm(form) {
  const f = (n) => form.elements[n];
  const frac = (n) => Number(f(n).value) / 100;
  return {
    voice: {
      agent_display_name: f("agent_display_name").value.trim(), agent_command_name: f("agent_command_name").value.trim(),
      phrase_style: f("phrase_style").value, voice_enabled: f("voice_enabled").checked,
      listen_mode: f("wake_listening").checked ? "wake_name" : "push_to_talk", wake_listening: f("wake_listening").checked,
      follow_up_seconds: Math.max(3, Math.min(30, Math.round(Number(f("follow_up_seconds").value) || 8))),
      address_as: f("address_as").value.trim(),
      approved_test_apps: f("approved_test_apps").value.split(",").map((x) => x.trim()).filter(Boolean),
      voice_role: f("voice_role").value, keep_transcripts: f("keep_transcripts").checked,
      transcript_days: Math.max(0, Math.min(3650, Math.round(Number(f("transcript_days").value) || 0))),
      stt_engine: f("stt_engine").value, stt_api: f("stt_api").value, stt_url: f("stt_url").value, stt_model: f("stt_model").value,
      ...(f("fw_model")?.value ? { fw_model: f("fw_model").value } : {}),
      stt_model_dir: f("stt_model_dir").value.trim(), language: f("language").value.trim() || "en",
      end_silence_ms: Math.max(300, Math.min(3000, Math.round(Number(f("end_silence_ms").value) || 700))),
      fast_commands: f("fast_commands").checked, fw_device: f("fw_device").value,
      fw_beam_size: Math.max(1, Math.min(10, Math.round(Number(f("fw_beam_size").value) || 5))),
      fw_threads: Math.max(0, Math.min(64, Math.round(Number(f("fw_threads").value) || 0))),
      speak_replies: f("speak_replies").checked, reply_style: f("reply_style").value, radio_voice: f("radio_voice").value, arabic_voice_gender: f("arabic_voice_gender").value,
      tts_voice: f("tts_voice").value, tts_rate: Number(f("tts_rate").value) || 1, voice_volume: frac("voice_volume"),
      radio_intensity: frac("radio_intensity"), wireless_tone: f("wireless_tone").checked, static_volume: frac("static_volume"),
      ambience_enabled: f("ambience_enabled").checked, ambience_volume: frac("ambience_volume"),
    },
    playback: {
      visual_cursor: f("visual_cursor").checked, highlight: f("highlight").checked,
      cursor_speed_ms: Math.max(0, Math.min(2000, Number(f("cursor_speed_ms").value) || 0)),
      click_sound: f("click_sound").checked, click_volume: frac("click_volume"),
    },
  };
}

// 23.13.0: which voice speaks Arabic replies, and how to get one on an offline PC.
function arabicLine(ar) {
  const who = (c) => c ? `${esc(c.label || c.voice)} (${c.engine === "windows" ? "Windows" : "offline"})` : "none";
  if (ar?.available) {
    return `Arabic replies are spoken now by <b dir="auto">${esc(ar.voice)}</b> (${esc((ar.gender || "").toLowerCase())}). ` +
      `Male: ${who(ar.male)}. Female: ${who(ar.female)}. ` +
      "A Windows Arabic voice of the chosen gender (Arabic language pack with speech: Naayf, Hoda) is used first when IT has installed one.";
  }
  return "Arabic replies: no Arabic voice is installed, so Arabic replies are shown but not spoken (an English voice never reads them). " +
    "On a PC with Internet run GET_ARABIC_VOICE.ps1, copy skyguard-arabic-voice.zip to this PC (Downloads) and double-click INSTALL_ARABIC_VOICE.cmd in the SkyGuard QA folder. " +
    "A Windows Arabic voice (Arabic language pack with speech, installed by IT) is used instead when there is one.";
}

async function render(view) {
  const s = await loadSettings(true);
  const [radio, all, fw] = await Promise.all([
    api("/api/voice/radio-voices").catch(() => ({ available: false, voices: [] })),
    api("/api/settings").catch(() => ({ settings: { playback: {} } })),
    api("/api/voice/faster-whisper").catch(() => ({ installed: false, models: [] })),
  ]);
  view.innerHTML = `
    <div class="cockpit">
      <header class="ck-head">
        <div class="ck-callsign"><span class="ck-wing" aria-hidden="true">&#9650;</span> SYSTEMS CONFIGURATION</div>
        <div class="ck-meta"><span>AGENT <b dir="auto">${esc(agentName())}</b></span><span>OFFLINE LINK</span><span>LOCAL AUDIO</span></div>
        <a class="btn primary" href="#/command-center" style="margin-left:auto">Tactical Voice Command</a>
      </header>
      <p class="muted" style="margin:0">Voice &amp; Command Agent settings. Everything runs on this PC: offline recognition, installed voices and locally generated radio effects.</p>
      ${formHtml(s, radio, all.settings.playback || {}, fw)}
      ${voiceTestsHtml()}
      ${perfHtml()}
    </div>`;
  wireVoiceTests(view);
  wirePerf(view);

  const form = view.querySelector("#vset");
  form.querySelectorAll(".range input").forEach((r) => r.addEventListener("input", () => { r.nextElementSibling.textContent = `${r.value}%`; }));
  form.stt_engine.addEventListener("change", () => {
    view.querySelector("#engineHelp").textContent = ENGINES[form.stt_engine.value][1];
    view.querySelector("[data-local]").hidden = form.stt_engine.value !== "local";
    view.querySelector("[data-builtin]").hidden = form.stt_engine.value !== "builtin";
  });
  form.stt_api.addEventListener("change", () => {
    view.querySelector("[data-openai]").hidden = form.stt_api.value !== "openai";
    view.querySelector("[data-fw]").hidden = form.stt_api.value !== "faster_whisper";
    view.querySelector("[data-url]").hidden = form.stt_api.value === "faster_whisper";
  });
  // Ambience changes are heard at once, before saving.
  ["ambience_enabled", "ambience_volume"].forEach((n) => form.elements[n].addEventListener("input", () => {
    const v = readForm(form).voice;
    applyAmbience({ ambience_enabled: v.ambience_enabled, ambience_volume: v.ambience_volume });
  }));

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const { voice: vpatch, playback } = readForm(form);
    try {
      const saved = await api("/api/voice/settings", { method: "PUT", body: vpatch });
      await api("/api/settings", { method: "PATCH", body: { playback } });
      settingsChanged((({ ok, ...rest }) => rest)(saved));
      const foot = document.getElementById("agentNameFoot");
      if (foot) foot.textContent = agentName();
      toast("Voice & Command Agent settings saved", "success");
      render(view);
    } catch (err) { toast(err.message, "error"); }
  });
  view.querySelector("#testVoice").addEventListener("click", async () => {
    const trial = { ...voice.settings, ...readForm(form).voice, speak_replies: true, voice_enabled: true };
    if (trial.radio_voice !== voice.settings.radio_voice || trial.tts_rate !== voice.settings.tts_rate) toast("Save first to hear a different Windows voice or speed.", "info");
    await speak(`${trial.agent_display_name} on frequency. Radio check, loud and clear. Ready for your instructions.`, trial);
  });
  view.querySelector("#testArabic").addEventListener("click", async () => {
    const trial = { ...voice.settings, ...readForm(form).voice, speak_replies: true, voice_enabled: true };
    if (!radio.arabic?.available) toast("No Arabic voice is installed yet. Run INSTALL_ARABIC_VOICE.cmd in the SkyGuard QA folder.", "info");
    else if ((trial.arabic_voice_gender || "") !== (voice.settings.arabic_voice_gender || "") || trial.radio_voice !== voice.settings.radio_voice) toast("Save first to hear the other Arabic voice.", "info");
    await speak("حاضر. جاري فتح صفحة الحجز.", trial);
  });
  view.querySelector("#testRadio").addEventListener("click", () => testRadio(readForm(form).voice).catch((err) => toast(err.message, "error")));
  view.querySelector("#stopSpeak").addEventListener("click", stopSpeaking);
  view.querySelector("#deleteHistory").addEventListener("click", async () => {
    if (!confirm("Delete the voice history (what was said and replied)? Commands still running are kept. This cannot be undone.")) return;
    try { const r = await api("/api/voice/history", { method: "DELETE" }); toast(`${r.deleted} voice command(s) deleted`, "success"); }
    catch (err) { toast(err.message, "error"); }
  });
  view.querySelector("#diag").addEventListener("click", async () => {
    const out = view.querySelector("#diagOut");
    out.innerHTML = '<p class="muted">Checking…</p>';
    const checks = [];
    try { checks.push(...(await api("/api/voice/diagnostics", { method: "POST", body: {} })).checks); }
    catch (err) { checks.push({ name: "Voice service", status: "FAIL", detail: err.message }); }
    let mic = "NOT_CONFIGURED", micDetail = "Not needed while voice input is off.";
    if (form.stt_engine.value !== "off") {
      try {
        const p = await navigator.permissions?.query({ name: "microphone" });
        mic = p?.state === "denied" ? "FAIL" : p?.state === "granted" ? "PASS" : "WARN";
        micDetail = p ? `Microphone permission: ${p.state}.${p.state === "prompt" ? " The browser asks the first time you press the microphone." : ""}` : "The browser will ask when you press the microphone.";
      } catch { mic = "WARN"; micDetail = "The browser will ask when you press the microphone."; }
      if (!navigator.mediaDevices?.getUserMedia) { mic = "FAIL"; micDetail = "The microphone is not available on this address. Open the dashboard on http://127.0.0.1."; }
      else {
        try {
          const inputs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audioinput");
          if (!inputs.length) { mic = "FAIL"; micDetail = "No microphone is connected."; }
          else micDetail += ` ${inputs.length} input device${inputs.length > 1 ? "s" : ""} found.`;
        } catch { /* listing devices is optional */ }
      }
    }
    if (voice.micError) { mic = "FAIL"; micDetail = voice.micError; }
    checks.push({ name: "Microphone", status: mic, detail: micDetail });
    const n = localVoices().length;
    checks.push({ name: "Browser voices", status: n ? "PASS" : "WARN", detail: n ? `${n} voices installed on this PC.` : "No installed browser voices." });
    out.innerHTML = `<table class="data"><tbody>${checks.map((c) => `<tr><td>${esc(c.name)}</td><td><span class="pill ${c.status === "NOT_CONFIGURED" ? "WAITING" : esc(c.status)}">${esc(c.status.replace("_", " "))}</span></td><td class="muted">${esc(c.detail)}</td></tr>`).join("")}</tbody></table>`;
  });
}

// 23.14.0: three tests with real results only. The microphone passes only when real sound was recorded; nothing is
// executed by the interpretation test.
const AR_SAMPLE = "افتح الثغرات الأمنية";
function voiceTestsHtml() {
  return `<section class="card" id="voiceTests" style="margin-top:14px"><h3 style="margin:0 0 6px">Voice tests</h3>
    <p class="muted small" style="margin:0 0 8px">Each test reports only what really happened on this PC. Recording stays on this PC and goes only to the local speech recognizer.</p>
    <div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px">
      <div class="card"><b>1. Test microphone</b><p class="muted small">Records 3 seconds. Speak or tap near the microphone. Passes only if real sound is heard.</p>
        <button class="btn" type="button" id="vtMic">Test microphone</button><div class="vt-level" style="height:6px;background:var(--border);border-radius:3px;margin:8px 0"><div id="vtLevel" style="height:6px;width:0;background:var(--ok);border-radius:3px"></div></div><div id="vtMicOut" class="small"></div></div>
      <div class="card"><b>2. Test Arabic transcription</b><p class="muted small">Press, then read aloud: <b dir="rtl" lang="ar">${esc(AR_SAMPLE)}</b> (5 seconds). The local recognizer writes what it heard.</p>
        <button class="btn" type="button" id="vtAr">Test Arabic transcription</button><div id="vtArOut" class="small" style="margin-top:8px"></div></div>
      <div class="card"><b>3. Test command interpretation</b><p class="muted small">Type a command in English or Arabic. Shows how it is understood; nothing is executed.</p>
        <div class="row" style="gap:6px"><input id="vtCmd" dir="auto" value="${esc(AR_SAMPLE)}" style="flex:1"><button class="btn" type="button" id="vtInt">Interpret</button></div><div id="vtIntOut" class="small" style="margin-top:8px"></div></div>
    </div></section>`;
}

// 23.16.0 Advanced diagnostics: where the time of each voice command went (not shown on the normal voice screens).
function perfHtml() {
  return `<details class="card" id="voicePerf" style="margin-top:14px"><summary><b>Advanced diagnostics: voice performance</b></summary>
    <p class="muted small">Timings of the last voice commands on this PC: end of speech, transcription (speech server breakdown), matching, local AI calls, navigation, and CPU / memory use. Level 1 and 2 are matched locally; level 3 uses the local AI.</p>
    <button class="btn" type="button" id="vpRefresh">Refresh</button><div id="vpOut" class="small" style="margin-top:8px;overflow:auto"></div></details>`;
}

const ms = (v) => (v === undefined || v === null || v === "" ? "" : `${Math.round(Number(v))}`);

function wirePerf(view) {
  const out = view.querySelector("#vpOut");
  const load = async () => {
    try {
      const r = await api("/api/voice/performance");
      const last = voice.lastTimings;
      const rows = (r.commands || []).slice(-25).reverse();
      const res = r.resources || {};
      out.innerHTML = `
        ${last ? `<p>Last spoken command in this browser: speech ${ms(last.speech_ms)} ms · end-of-speech wait ${ms(last.end_of_speech_ms)} ms · transcription ${ms(last.transcribe_ms)} ms (server ${ms(last.stt_server_ms)}) · command ${ms(last.command_ms)} ms${last.navigate_ms !== undefined ? ` · navigation ${ms(last.navigate_ms)} ms` : ""}</p>` : ""}
        <p>Speech: ${esc(r.speech?.api || r.speech?.engine || "")} · model ${esc(r.speech?.model || "")} · language ${esc(r.speech?.language || "")} · beam ${esc(r.speech?.beam_size ?? "")} · threads ${esc(r.speech?.threads ?? "")} · device ${esc(r.speech?.device || "cpu")} · end of speech ${esc(r.speech?.end_silence_ms ?? "")} ms</p>
        <p>CPU / memory: application ${esc(res.app?.cpu_percent ?? "?")}% / ${esc(res.app?.memory_mb ?? "?")} MB${res.speech_server ? ` · speech server ${esc(res.speech_server.cpu_percent)}% / ${esc(res.speech_server.memory_mb)} MB` : ""}${res.system ? ` · system ${esc(res.system.cpu_percent)}% of ${esc(res.system.cpus)} CPUs, memory ${esc(res.system.memory_percent)}%` : ""}</p>
        <table class="table"><thead><tr><th>When</th><th>Said</th><th>Lang</th><th>Level</th><th>Command</th><th>Transcription ms</th><th>End of speech ms</th><th>Match ms</th><th>AI calls</th><th>AI ms</th><th>Server ms</th></tr></thead><tbody>
        ${rows.map((x) => `<tr><td>${esc((x.at || "").slice(11, 19))}</td><td dir="auto">${esc(x.text || "")}</td><td>${esc(x.language || "")}</td><td>${esc(x.level)}</td><td>${esc(x.command || x.status || "")}</td><td>${ms(x.client_transcribe_ms)}</td><td>${ms(x.client_end_of_speech_ms)}</td><td>${esc(x.match_ms)}</td><td>${esc(x.llm_calls)}</td><td>${ms(x.llm_ms)}</td><td>${ms(x.server_ms)}</td></tr>`).join("") || `<tr><td colspan="11" class="muted">No voice commands yet in this session.</td></tr>`}
        </tbody></table>`;
    } catch (err) { out.textContent = err.message; }
  };
  view.querySelector("#voicePerf").addEventListener("toggle", (e) => { if (e.target.open) load(); });
  view.querySelector("#vpRefresh").addEventListener("click", load);
}

const vpill = (st, text) => `<span class="pill ${st}">${esc(text)}</span>`;

function interpretationHtml(r) {
  return `<div>${r.arabic ? `<div>Heard: <span dir="auto">${esc(r.heard)}</span></div><div>English: ${esc(r.english)}</div>` : ""}
    <div>${r.understood ? vpill("PASS", "Understood") : vpill("WARN", "Not covered by the rules")} ${esc(r.result || "")}</div>
    ${r.command ? `<div class="muted">Command: <code>${esc(r.command)}</code>${r.needs_confirmation ? " · asks for confirmation first" : ""} · not executed</div>` : ""}</div>`;
}

function wireVoiceTests(view) {
  const level = view.querySelector("#vtLevel");
  view.querySelector("#vtMic").addEventListener("click", async (e) => {
    const out = view.querySelector("#vtMicOut"); e.target.disabled = true; out.textContent = "Recording 3 seconds…";
    let peak = 0;
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error("The microphone is not available on this address. Open the dashboard on http://127.0.0.1 or https.");
      const rec = await startRecording({ maxMs: 3000, onLevel: (v) => { peak = Math.max(peak, v); level.style.width = `${Math.round(v * 100)}%`; } });
      const wav = await rec.done;
      level.style.width = "0";
      const bytes = wav?.size || wav?.byteLength || 0;
      out.innerHTML = peak > 0.04 ? `${vpill("PASS", "PASS")} Sound recorded (peak level ${Math.round(peak * 100)}%, ${Math.round(bytes / 1024)} KB).`
        : bytes ? `${vpill("WARN", "NO SOUND")} The microphone opened but no sound was heard (peak ${Math.round(peak * 100)}%). Check that it is not muted and speak closer.`
          : `${vpill("FAIL", "FAIL")} Nothing was recorded.`;
    } catch (err) { out.innerHTML = `${vpill("FAIL", "FAIL")} ${esc(err.name === "NotAllowedError" ? "The browser blocked the microphone. Allow it for this site." : err.name === "NotFoundError" ? "No microphone is connected." : err.message)}`; }
    finally { e.target.disabled = false; }
  });
  view.querySelector("#vtAr").addEventListener("click", async (e) => {
    const out = view.querySelector("#vtArOut"); e.target.disabled = true; out.textContent = "Recording 5 seconds… read the sentence now.";
    try {
      const rec = await startRecording({ maxMs: 5000 });
      const wav = await rec.done;
      out.textContent = "Recognizing on this PC…";
      const { text } = await api("/api/voice/transcribe", { method: "POST", rawBody: wav, contentType: "audio/wav" });
      const arabic = /[\u0600-\u06FF]/.test(text || "");
      const r = text ? await api("/api/voice/interpret", { method: "POST", body: { text } }).catch(() => null) : null;
      out.innerHTML = `${!text ? `${vpill("WARN", "NOTHING HEARD")} The recognizer returned no text.` : arabic ? `${vpill("PASS", "PASS")} Arabic text recognized:` : `${vpill("WARN", "NOT ARABIC")} The recognizer wrote non-Arabic text. Set the speech language to Arabic or Auto.`}
        ${text ? `<div dir="auto" style="margin:4px 0"><b>${esc(text)}</b></div>` : ""}${r ? interpretationHtml(r) : ""}`;
    } catch (err) { out.innerHTML = `${vpill("FAIL", "FAIL")} ${esc(err.message)}`; }
    finally { e.target.disabled = false; }
  });
  const interpret = async (btn) => {
    const out = view.querySelector("#vtIntOut"); btn.disabled = true;
    try { out.innerHTML = interpretationHtml(await api("/api/voice/interpret", { method: "POST", body: { text: view.querySelector("#vtCmd").value } })); }
    catch (err) { out.innerHTML = `${vpill("FAIL", "FAIL")} ${esc(err.message)}`; }
    finally { btn.disabled = false; }
  };
  view.querySelector("#vtInt").addEventListener("click", (e) => interpret(e.target));
  view.querySelector("#vtCmd").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); interpret(view.querySelector("#vtInt")); } });
}

export async function mount(view) {
  if ("speechSynthesis" in window) speechSynthesis.onvoiceschanged = () => { const sel = view.querySelector("[name=tts_voice]"); if (sel && sel.options.length <= 1) render(view); };
  await render(view);
}

export function unmount() {
  if ("speechSynthesis" in window) speechSynthesis.onvoiceschanged = null;
}
