// Voice client: listen (built-in offline recognizer, local speech server or browser recognition), send the command,
// speak the agent's replies with the PC's own (offline) voices, as radio transmissions by default, and follow up on
// background results.
//
// Listening is half-duplex: the microphone never records while the agent is speaking (plus a short tail), so the
// agent cannot hear and transcribe itself. Radio effects and ambience only go to the speakers.

import { api } from "./api.js";
import { subscribe } from "./store.js";
import { playRadio, playPlain, radioAround, ackTone, micTone, stopRadio, setAmbience, duck } from "./radio.js";

const listeners = new Set();
export const voice = {
  // idle | listening | transcribing | thinking | executing | speaking | completed | failed
  status: "idle",
  speaking: false,
  level: 0, // microphone level 0..1 while listening
  settings: null,
  log: [], // {who: "you"|"agent", text, kind}
  pending: null,
  error: null,
  micError: null, // why the microphone cannot be used (permission, no device, disconnected)
  wake: false, // wake-name listening is on
  executing: null, // {command_id, command, owner} while a background task runs
  task: null, // {since, command}: the last background task, for the agent handoff chain
  lastHeard: "",
  // Global voice agent (23.3)
  wakeState: "off", // off | starting | on | other-tab | blocked | error
  wakeEnd: null, // {reason: "stopped"|"error", blocked: bool, at} when wake-name listening last ended
  needsGesture: false, // the browser holds audio until the user clicks or presses a key once on this page
  following: false, // the next sentence is taken without the wake name (after "<name>." alone or a question)
  handsFree: false, // 23.15.0: "Listen always": every sentence is a command, no name and no button
  muted: false, // microphone muted for this browser session (wake listening stays enabled)
  // 23.17.0 AI QA Orchestrator: the plan of this conversation (waiting for approval, running or finished)
  mission: null,
  dictating: false, // the microphone is writing into the instruction box (nothing is sent until Send)
};

function emit() {
  for (const fn of listeners) { try { fn(voice); } catch (err) { console.error(err); } }
}
export function onVoice(fn) { listeners.add(fn); return () => listeners.delete(fn); }

let settle = null;
function setStatus(status) {
  clearTimeout(settle);
  voice.status = status;
  duck(status === "listening" ? "user" : voice.speaking ? "agent" : "none");
  // Completed and Failed are shown for a moment, then the agent is idle again.
  if (status === "completed" || status === "failed") settle = setTimeout(() => { if (voice.status === status) setStatus(voice.executing ? "executing" : "idle"); }, 4000);
  emit();
}

const makeConversation = () => `conv-${(crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2) + Date.now()).replace(/[^\w-]/g, "").slice(0, 40)}`;
export let conversationId = (() => {
  try {
    let id = sessionStorage.getItem("qa.voice.conversation");
    if (!id) { id = makeConversation(); sessionStorage.setItem("qa.voice.conversation", id); }
    return id;
  } catch { return makeConversation(); }
})();

/** 23.17.0: start a new QA session (a new conversation: no sprint, stories, plan or scripts carried over). */
export function newSession() {
  conversationId = makeConversation();
  try { sessionStorage.setItem("qa.voice.conversation", conversationId); } catch { /* private window */ }
  voice.log = [];
  voice.pending = null;
  voice.mission = null;
  voice.executing = null;
  voice.task = null;
  emit();
  return conversationId;
}

export async function loadSettings(force = false) {
  if (!voice.settings || force) {
    const { ok, ...s } = await api("/api/voice/settings");
    voice.settings = s;
    applyAmbience();
  }
  return voice.settings;
}

export function applyAmbience(s = voice.settings) {
  try { setAmbience(Boolean(s?.ambience_enabled), s?.ambience_volume); } catch { /* audio is a convenience */ }
}

/** The agent's display name (any language, set under Voice & Command Agent). */
export function agentName() { return voice.settings?.agent_display_name || "HAMI"; }

/** The configured command (wake) name: a setting, never hard-coded. */
export function wakeName() { return voice.settings?.agent_command_name || "Hami"; }

/** How the agent addresses the user ("Boss"), or "" for none. */
export function address() { return (voice.settings?.address_as ?? "Boss").trim(); }

/** "Yes, Boss." / "Yes." */
export function withAddress(word) { const a = address(); return a ? `${word}, ${a}.` : `${word}.`; }

/** Wake-name listening works with the built-in offline recognizer or a local speech server. */
export function wakeCapable(s = voice.settings) {
  return Boolean(s) && s.voice_enabled !== false && ["builtin", "local"].includes(s.stt_engine) && (s.stt_engine !== "local" || Boolean(s.stt_url));
}

/** Tell every part of the dashboard that voice settings changed (the global assistant re-checks listening). */
export function settingsChanged(next) {
  if (next) voice.settings = next;
  applyAmbience();
  emit();
}

// ---- speaking ----

// Only voices installed on this PC (localService) are used, so replies are spoken without Internet.
export function localVoices() {
  if (!("speechSynthesis" in window)) return [];
  return speechSynthesis.getVoices().filter((v) => v.localService);
}

const MALE = /david|mark|guy|george|james|richard|ryan|daniel|fred|alex|tom|male|man\b/i;
const FEMALE = /zira|hazel|susan|aria|jenny|eva|female|woman|samantha|victoria|karen/i;

// 23.13.0: the reply voice keeps the gender chosen under "Radio voice (Windows)" (male by default). Before, the browser
// fallback used the voice picked in its own list (often Microsoft Zira, female) whenever the Windows voice could not
// be used, so a male setting answered with a female voice. An Arabic reply uses an installed Arabic voice.
const ARABIC = /[\u0600-\u06FF]/;
function genderOf(name) { return MALE.test(name || "") ? "male" : FEMALE.test(name || "") ? "female" : null; }
export function wantedGender(s) {
  const radio = s.radio_voice || "";
  return radio ? (genderOf(radio) || (/female/i.test(s.radio_voice_gender || "") ? "female" : "male")) : "male";
}

export function pickVoice(s, male, text = "") {
  const voices = localVoices();
  const arabic = ARABIC.test(text || "");
  const lang = arabic ? "ar" : (s.language || "en").toLowerCase().slice(0, 2);
  const inLang = voices.filter((v) => v.lang.toLowerCase().startsWith(lang));
  const gender = male ? (arabic && ["male", "female"].includes(s.arabic_voice_gender) ? s.arabic_voice_gender : wantedGender(s)) : null;
  const fits = (v) => !gender || genderOf(v.name) === gender || genderOf(v.name) === null;
  const named = voices.find((v) => v.name === s.tts_voice);
  if (named && !arabic && fits(named)) return named;
  const same = gender === "female" ? inLang.find((v) => FEMALE.test(v.name)) : gender === "male"
    ? (inLang.find((v) => MALE.test(v.name)) || inLang.find((v) => !FEMALE.test(v.name))) : null;
  if (arabic) return same || inLang[0] || null; // an English voice never reads Arabic text
  return same || named || inLang[0] || voices[0];
}

function browserSpeak(text, s, radio) {
  if (!("speechSynthesis" in window)) return Promise.resolve();
  const chosen = pickVoice(s, true, text);
  if (!chosen) return Promise.resolve(); // no installed voice: the reply is still shown on screen
  return new Promise((resolve) => {
    const u = new SpeechSynthesisUtterance(text);
    u.voice = chosen;
    u.lang = chosen.lang;
    u.rate = (Number(s.tts_rate) || 1) * (radio ? 0.98 : 1); // calm, measured delivery
    u.pitch = radio ? 0.8 : 0.9;
    u.volume = Math.max(0, Math.min(1, Number(s.voice_volume ?? 0.9)));
    const done = () => { clearTimeout(guard); resolve(); };
    const guard = setTimeout(done, 4000 + text.length * 120); // some browsers never fire onend
    u.onend = done;
    u.onerror = done;
    speechSynthesis.speak(u);
  });
}

// Radio replies use the PC's Windows voice rendered by the runtime, so the audio can go through the radio filter.
let windowsVoice = null; // null = unknown, false = not available
// 23.13.0: Arabic replies are rendered by the runtime (Windows Arabic voice or the offline Piper voice) in every reply
// style, tracked apart from the English voice: a PC can have one without the other.
let arabicVoice = null;
const wavCache = new Map();

async function radioWav(text) {
  const arabic = ARABIC.test(text);
  if ((arabic ? arabicVoice : windowsVoice) === false) return null;
  if (wavCache.has(text)) return wavCache.get(text).slice(0);
  try {
    const resp = await fetch("/api/voice/speak", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) });
    if (!resp.ok) {
      if (resp.status === 409) {
        let code = "";
        try { code = (await resp.json())?.error_code || ""; } catch { /* not JSON */ }
        if (arabic) arabicVoice = false;
        if (!arabic || code === "VOICE_TTS_UNAVAILABLE") windowsVoice = false;
      }
      return null;
    }
    if (arabic) arabicVoice = true; else windowsVoice = true;
    const wav = await resp.arrayBuffer();
    if (wavCache.size > 40) wavCache.delete(wavCache.keys().next().value);
    wavCache.set(text, wav);
    return wav.slice(0);
  } catch { return null; }
}

/** Fetch a phrase ahead of time so it plays the moment it is needed. */
export function prepare(text) {
  if (voice.settings?.speak_replies && voice.settings.reply_style === "radio") radioWav(text);
}

let speakEndedAt = 0;
const recentSpoken = []; // {text (normalized), at}: the agent's own lines, for the echo guard
let speechGen = 0; // bumped by Stop Speaking so queued replies are dropped

async function speakNow(text, s, gen) {
  if (gen !== speechGen) return;
  voice.speaking = true; duck("agent"); emit();
  try {
    const arabic = ARABIC.test(text);
    if (s.reply_style !== "radio" && !arabic) return await browserSpeak(text, s, false);
    const wav = await radioWav(text);
    if (gen !== speechGen) return;
    if (wav) {
      try { return await (s.reply_style === "radio" ? playRadio(wav, s) : playPlain(wav, s)); } catch { /* fall back to the browser voice */ }
    }
    if (s.reply_style !== "radio") return await browserSpeak(text, s, false);
    await radioAround(() => browserSpeak(text, s, true), s);
  } finally {
    voice.speaking = false; speakEndedAt = performance.now();
    duck(voice.status === "listening" ? "user" : "none"); emit();
  }
}

let speechQueue = Promise.resolve();

/** Speak a reply after the ones already queued. Resolves when it has been spoken. */
export function speak(text, s = voice.settings) {
  if (!text || !s?.speak_replies || s.voice_enabled === false) return Promise.resolve();
  recentSpoken.push({ text: normalizeWords(text), at: performance.now() });
  if (recentSpoken.length > 6) recentSpoken.shift();
  const gen = speechGen;
  speechQueue = speechQueue.then(() => speakNow(text, s, gen)).catch((err) => console.error(err));
  return speechQueue;
}

/** Stop Speaking: cut the current transmission and drop queued replies. */
export function stopSpeaking() {
  speechGen += 1;
  stopRadio();
  if ("speechSynthesis" in window) speechSynthesis.cancel();
}

/** Resolves once the agent has finished speaking and the echo tail has passed. */
async function quietMic(tail = 300) {
  await speechQueue;
  const wait = tail - (performance.now() - speakEndedAt);
  if (wait > 0) await new Promise((r) => setTimeout(r, wait));
}

// The runtime composes each spoken line ("OK, I will do your task now. …"); older runtimes send only `say`.
export function replyLine(r) { return r.speak || r.say; }

// ---- commands ----

function pageContext() {
  const [route, query] = location.hash.replace(/^#\/?/, "").split("?");
  return { route: route || "dashboard", params: Object.fromEntries(new URLSearchParams(query || "")) };
}

const expectedHash = new Map(); // command id -> page shown when it was accepted
const navStack = [];

const routeOf = (hash) => (hash || "").replace(/^#\/?/, "").split("?")[0] || "dashboard";

/**
 * Wait for the dashboard router to report that a page finished loading (app.js sends "qa:route" after the page
 * mounted, with ok=false if it failed). Resolves {ok, route, error}.
 */
export function waitForRoute(route, timeoutMs = 10000) {
  return new Promise((resolve) => {
    const done = (r) => { clearTimeout(timer); window.removeEventListener("qa:route", on); resolve(r); };
    const on = (e) => { if (!route || e.detail?.route === route) done(e.detail); };
    const timer = setTimeout(() => done({ ok: false, route, error: "The page did not finish loading in time." }), timeoutMs);
    window.addEventListener("qa:route", on);
  });
}

/** Open a page with the dashboard's own router (no reload). Resolves {ok, route, error} once it has really loaded. */
export function go(hash) {
  if (hash === "back") {
    const wait = waitForRoute(null);
    if (navStack.length) location.hash = navStack.pop(); else history.back();
    return wait;
  }
  if (location.hash === hash) return Promise.resolve({ ok: true, route: routeOf(hash), already: true });
  const wait = waitForRoute(routeOf(hash));
  navStack.push(location.hash || "#/dashboard"); if (navStack.length > 20) navStack.shift();
  location.hash = hash;
  return wait;
}

export async function sendCommand(text, source = "typed") {
  text = (text || "").trim();
  if (!text) return null;
  voice.log.push({ who: "you", text });
  voice.error = null;
  setStatus("thinking");
  let final = "idle";
  try {
    await loadSettings().catch(() => null);
    let r;
    inFlight += 1;
    try {
      const timings = source === "speech" && lastCapture && Date.now() - lastCapture.at < 15000 ? { ...lastCapture } : null;
      if (timings) delete timings.at;
      lastCapture = null;
      const sentAt = performance.now();
      r = await api("/api/voice/commands", { method: "POST", body: { text, source, conversation_id: conversationId, page: pageContext(), ...(timings ? { timings } : {}) } });
      voice.lastTimings = { ...(timings || {}), command_ms: performance.now() - sentAt, server: r.timings || null };
    } finally { inFlight -= 1; }
    if (r.command_id) { answered.add(r.command_id); if (answered.size > 200) answered.delete(answered.values().next().value); }
    voice.pending = r.context?.pending || null;
    const line = replyLine(r);
    if (r.mission) voice.mission = r.mission;
    voice.log.push({ who: "agent", text: line, kind: r.status, choices: Array.isArray(r.choices) ? r.choices : null,
      mission: r.mission && r.mission.status === "awaiting_approval" ? r.mission.id : null });
    if (r.navigate && r.verify && r.status === "completed") {
      // Acknowledge, open the page, and only then treat it as done: a page that fails to load is reported.
      speak(line);
      setStatus("executing");
      const navAt = performance.now();
      const res = await go(r.navigate);
      if (voice.lastTimings) voice.lastTimings.navigate_ms = performance.now() - navAt;
      if (res?.ok) final = "completed";
      else {
        const what = r.verify.label || "The page";
        const fail = `${voice.settings?.phrase_style === "conversational" ? withAddress("Sorry") + " " : ""}${what} did not open. ${res?.error || ""}`.trim();
        voice.log.push({ who: "agent", text: fail, kind: "failed" });
        speak(fail);
        final = "failed";
      }
      return r;
    }
    if (r.navigate) go(r.navigate);
    if (r.status === "accepted") {
      expectedHash.set(r.command_id, r.navigate || location.hash);
      voice.executing = { command_id: r.command_id, command: r.command, owner: r.owner || null };
      voice.task = { since: Date.now() - 1500, command: r.command }; // agents started from now on worked on this task
      final = "executing";
    } else if (r.status === "completed") final = "completed";
    else if (r.status === "failed" || r.status === "unsupported") final = "failed";
    speak(line);
    return r;
  } catch (err) {
    const line = `${voice.settings?.phrase_style === "tactical" ? "Command unsuccessful." : "Unable to complete the command."} ${err.message}`;
    voice.log.push({ who: "agent", text: line, kind: "failed" });
    speak(line);
    final = "failed";
    throw err;
  } finally {
    setStatus(final);
    if (inFlight === 0) [...earlyEvents.keys()].forEach(flushEarly); // events of commands answered by now
  }
}

// Background progress and results for this conversation arrive as runtime events. A fast task can finish before
// the reply to its command has arrived; its events wait until the acknowledgement has been handled and spoken, so
// "Done" is never said before "On it".
let inFlight = 0;
const earlyEvents = new Map(); // command id -> [event]
const answered = new Set(); // command ids whose reply has been handled

function flushEarly(commandId) {
  const list = earlyEvents.get(commandId);
  if (!list) return;
  earlyEvents.delete(commandId);
  setTimeout(() => list.forEach(onTaskEvent), 0);
}

subscribe((change) => {
  if (change.type !== "event") return;
  const d = change.event.details || {};
  if (d.conversation_id !== conversationId || !d.speak) return;
  if (inFlight > 0 && d.command_id && !answered.has(d.command_id)) {
    if (!earlyEvents.has(d.command_id)) earlyEvents.set(d.command_id, []);
    earlyEvents.get(d.command_id).push(change.event);
    return;
  }
  onTaskEvent(change.event);
});

// 23.17.0: every change of this conversation's plan refreshes it (one request, at most every 300 ms)
let missionTimer = null;
export function refreshMission(id = voice.mission?.id) {
  if (!id) return Promise.resolve(null);
  clearTimeout(missionTimer);
  return new Promise((resolve) => {
    missionTimer = setTimeout(async () => {
      try { voice.mission = (await api(`/api/voice/missions/${encodeURIComponent(id)}`)).mission; emit(); resolve(voice.mission); }
      catch { resolve(null); }
    }, 300);
  });
}
subscribe((change) => {
  if (change.type !== "event" || !String(change.event.name || "").startsWith("mission.")) return;
  const d = change.event.details || {};
  if (d.conversation_id !== conversationId || !d.mission_id) return;
  if (!voice.mission || voice.mission.id !== d.mission_id) voice.mission = { id: d.mission_id, status: d.mission_status, steps: [] };
  voice.mission.status = d.mission_status || voice.mission.status;
  refreshMission(d.mission_id);
});

function onTaskEvent(event) {
  const d = event.details || {};
  const name = event.name;
  if (name.startsWith("mission.")) {
    const final = name === "mission.completed" || name === "mission.failed";
    voice.log.push({ who: "agent", text: d.speak, kind: name === "mission.failed" ? "failed" : final ? "completed" : "progress" });
    speak(d.speak);
    if (final && ["executing", "idle", "completed", "failed"].includes(voice.status)) setStatus(name === "mission.failed" ? "failed" : "completed");
    emit();
    return;
  }
  const done = name === "voice.command.completed" || name === "voice.command.failed";
  voice.log.push({ who: "agent", text: d.speak, kind: name === "voice.command.failed" ? "failed" : done ? "completed" : "progress" });
  speak(d.speak);
  // Open the result only if the person is still looking at the page the command opened.
  if (done && d.navigate && expectedHash.get(d.command_id) === location.hash) go(d.navigate);
  if (done) {
    expectedHash.delete(d.command_id);
    if (voice.executing?.command_id === d.command_id) voice.executing = null;
    if (["executing", "idle", "completed", "failed"].includes(voice.status)) setStatus(name === "voice.command.failed" ? "failed" : "completed");
  }
  emit();
}

// ---- listening ----

let active = null; // {stop: () => void, cancel?: () => void}

export function isListening() { return voice.status === "listening"; }

/** Stop listening now and use what was heard so far. */
export function stopListening() { active?.stop(); }

/** Cancel listening and throw away what was heard. */
export function cancelListening() { (active?.cancel || active?.stop)?.(); }

function micMessage(err) {
  const n = err?.name || "";
  if (n === "NotAllowedError" || n === "SecurityError") return "Microphone access is blocked. Allow the microphone for this page in the browser's site settings, then try again.";
  if (n === "NotFoundError" || n === "OverconstrainedError") return "No microphone was found. Connect a headset or microphone and try again.";
  if (n === "NotReadableError" || n === "AbortError") return "The microphone is in use by another application or was disconnected.";
  return err?.message || "The microphone could not be opened.";
}

async function openMic() {
  if (!navigator.mediaDevices?.getUserMedia) throw new Error("This browser cannot use the microphone on this address. Open the dashboard on http://127.0.0.1.");
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    voice.micError = null;
    return stream;
  } catch (err) {
    voice.micError = micMessage(err);
    emit();
    throw new Error(voice.micError);
  }
}

if (navigator.mediaDevices?.addEventListener) {
  navigator.mediaDevices.addEventListener("devicechange", () => { voice.micError = null; emit(); });
}

/** Listen once (push-to-talk) and send what was heard. Resolves with the command reply, or null if nothing was heard. */
export async function listen() {
  if (active) { active.stop(); return null; }
  const s = await loadSettings();
  voice.error = null;
  if (voice.speaking) stopSpeaking(); // pressing the mic while the agent talks interrupts it
  let text;
  try {
    if (s.voice_enabled === false || s.stt_engine === "off") throw new Error("Voice input is off. Turn it on under Voice & Command Agent, or type the command.");
    await quietMic(300);
    if (s.stt_engine === "browser") text = await listenBrowser(s);
    else if (s.stt_engine === "local" || s.stt_engine === "builtin") {
      const stream = await openMic();
      try { text = await captureAndTranscribe(stream, s, { maxMs: 15000, noSpeechMs: 8000 }); }
      finally { stream.getTracks().forEach((t) => t.stop()); }
    } else throw new Error("Choose a speech recognition engine under Voice & Command Agent.");
  } catch (err) {
    voice.error = err.message;
    voice.level = 0;
    setStatus("failed");
    throw err;
  }
  if (!text) { setStatus("idle"); return null; }
  ackTone(s);
  return sendCommand(text, "speech");
}

const SEND_WORDS = /^(send|send it|send now|submit|أرسل|ارسل|إرسال|ارسال)[.!]?$/i;

/**
 * 23.17.0 Dictation for the Command Center: the microphone writes into the instruction box, sentence after sentence,
 * until the mic is pressed again, the "send" word is said alone, or nothing is said for a while. Nothing is sent or
 * executed here: the person reads and edits the text, then presses Send. onText(text, final) receives each sentence;
 * resolves with {sent: true} when the person said "send".
 */
let dictation = null; // {stop: () => void} while dictate() runs

/** 23.17.0: end dictation; the sentence being spoken is still written into the box. */
export function stopDictation() { if (dictation) dictation.stop(); }

export async function dictate(onText, { quietMs = 15000 } = {}) {
  if (dictation) { dictation.stop(); return { stopped: true }; }
  if (active) active.cancel?.();
  const s = await loadSettings();
  voice.error = null;
  if (voice.speaking) stopSpeaking();
  if (s.voice_enabled === false || s.stt_engine === "off") throw new Error("Voice input is off. Turn it on under Voice & Command Agent, or type the instruction.");
  let stopAll = false, said = false;
  dictation = { stop: () => { stopAll = true; active?.stop(); } };
  voice.dictating = true;
  emit();
  try {
    await quietMic(300);
    if (s.stt_engine === "browser") return await dictateBrowser(s, onText, () => stopAll, (fn) => { dictation.stop = () => { stopAll = true; fn(); }; });
    if (s.stt_engine !== "local" && s.stt_engine !== "builtin") throw new Error("Choose a speech recognition engine under Voice & Command Agent.");
    const stream = await openMic();
    // a long instruction has natural pauses: a sentence ends after a longer silence than a short command
    const ds = { ...s, end_silence_ms: Math.max(1200, Number(s.end_silence_ms) || 700) };
    try {
      while (!stopAll) {
        const text = (await captureAndTranscribe(stream, ds, { maxMs: 45000, noSpeechMs: quietMs, isCancelled: () => stopAll })).trim();
        if (!text) break; // nothing said for a while: dictation ends
        if (SEND_WORDS.test(text)) { said = true; break; }
        onText(text, true);
      }
    } finally { stream.getTracks().forEach((t) => t.stop()); }
  } catch (err) {
    voice.error = err.message;
    setStatus("failed");
    throw err;
  } finally {
    dictation = null;
    voice.dictating = false;
    voice.level = 0;
    active = null;
    if (voice.status === "listening" || voice.status === "transcribing") setStatus("idle");
    emit();
  }
  return { sent: said };
}

function dictateBrowser(s, onText, stopped, setStop) {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) return Promise.reject(new Error("This browser has no speech recognition. Use the built-in offline recognizer instead."));
  return new Promise((resolve, reject) => {
    const rec = new SR();
    rec.lang = s.language && s.language !== "auto" ? s.language : "en";
    rec.continuous = true;
    rec.interimResults = true;
    let said = false;
    rec.onresult = (e) => {
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const t = e.results[i][0].transcript.trim();
        if (e.results[i].isFinal) {
          if (SEND_WORDS.test(t)) { said = true; rec.stop(); return; }
          onText(t, true);
        } else onText(t, false);
      }
    };
    rec.onerror = (e) => { active = null; if (e.error === "not-allowed") voice.micError = "Microphone access is blocked for this page."; reject(new Error(`Speech recognition error: ${e.error}`)); };
    rec.onend = () => { active = null; micTone(false, s); resolve({ sent: said }); };
    active = { stop: () => rec.stop(), cancel: () => rec.abort() };
    setStop(() => rec.stop());
    if (stopped()) return resolve({ sent: false });
    setStatus("listening");
    micTone(true, s);
    rec.start();
  });
}

function listenBrowser(s) {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) return Promise.reject(new Error("This browser has no speech recognition. Use the built-in offline recognizer instead."));
  return new Promise((resolve, reject) => {
    const rec = new SR();
    rec.lang = s.language || "en";
    rec.interimResults = false;
    rec.maxAlternatives = 1;
    let heard = "";
    rec.onresult = (e) => { heard = e.results[0][0].transcript; };
    rec.onerror = (e) => {
      active = null;
      if (e.error === "not-allowed") voice.micError = "Microphone access is blocked for this page.";
      reject(new Error(e.error === "network" ? "Browser speech recognition needs Internet. Use the built-in offline recognizer on offline PCs." : `Speech recognition error: ${e.error}`));
    };
    rec.onend = () => { active = null; resolve(heard); };
    active = { stop: () => rec.stop(), cancel: () => { heard = ""; rec.abort(); } };
    setStatus("listening");
    micTone(true, s);
    rec.start();
  });
}

const TARGET_RATE = 16000;
const SPEECH_RMS = 0.02;
const SILENCE_MS = 1200; // before 23.16.0; now Voice settings "end_silence_ms" (default 700 ms)
const endSilence = (s) => Math.max(300, Math.min(3000, Number(s?.end_silence_ms) || 700));
// 23.16.0: what the browser measured for the last spoken command (sent with it, for advanced diagnostics only)
let lastCapture = null;

/**
 * Record one utterance from an open microphone stream and turn it into text with the local recognizer.
 * Ends after SILENCE_MS of quiet following speech, after maxMs, or when stopped. Returns "" when nothing was said.
 */
let gestureWaiters = [];
function onGesture() {
  const list = gestureWaiters; gestureWaiters = [];
  list.forEach((fn) => fn());
  if (voice.needsGesture) { voice.needsGesture = false; emit(); }
}
window.addEventListener("pointerdown", onGesture, true);
window.addEventListener("keydown", onGesture, true);

/** Resolves true once the context runs; waits for the user's first click or key press if the browser holds audio. */
async function runningContext(ctx, isCancelled) {
  if (ctx.state === "running") return true;
  await Promise.race([ctx.resume().catch(() => {}), new Promise((r) => setTimeout(r, 400))]);
  while (ctx.state !== "running") {
    if (isCancelled()) return false;
    voice.needsGesture = true; emit();
    await new Promise((r) => { gestureWaiters.push(r); setTimeout(r, 1500); });
    await Promise.race([ctx.resume().catch(() => {}), new Promise((r) => setTimeout(r, 400))]);
  }
  if (voice.needsGesture) { voice.needsGesture = false; emit(); }
  return true;
}

async function captureAndTranscribe(stream, s, { maxMs, noSpeechMs, quietStatus = false, isCancelled = () => false }) {
  const ctx = new AudioContext();
  if (!(await runningContext(ctx, isCancelled))) { ctx.close(); return ""; }
  const source = ctx.createMediaStreamSource(stream);
  const node = ctx.createScriptProcessor(4096, 1, 1);
  const sink = ctx.createGain();
  sink.gain.value = 0; // the processor must be connected to run; nothing is played back
  const chunks = [];
  let spoke = false, quietSince = 0, cancelled = false, unplugged = false, speechAt = 0;
  const started = performance.now();
  const silenceMs = endSilence(s);
  const track = stream.getAudioTracks()[0];
  const audio = await new Promise((resolve) => {
    let finished = false;
    const finish = () => {
      if (finished) return;
      finished = true;
      node.disconnect(); source.disconnect();
      if (track) track.onended = null;
      active = null;
      resolve(chunks);
    };
    if (track) track.onended = () => { unplugged = true; finish(); };
    node.onaudioprocess = (e) => {
      if (voice.speaking) return; // half-duplex: never record the agent's own voice
      const data = e.inputBuffer.getChannelData(0);
      let sum = 0;
      for (let i = 0; i < data.length; i++) sum += data[i] * data[i];
      const rms = Math.sqrt(sum / data.length), t = performance.now();
      voice.level = Math.min(1, rms * 8);
      if (spoke || rms > SPEECH_RMS) chunks.push(new Float32Array(data));
      else { chunks.length = 0; chunks.push(new Float32Array(data)); } // keep a little lead-in before speech starts
      emit();
      if (rms > SPEECH_RMS) { if (!spoke) speechAt = t; spoke = true; quietSince = 0; } else if (spoke && !quietSince) quietSince = t;
      if ((spoke && quietSince && t - quietSince > silenceMs) || t - started > maxMs || (!spoke && noSpeechMs && t - started > noSpeechMs)) finish();
    };
    active = { stop: finish, cancel: () => { cancelled = true; finish(); } };
    source.connect(node);
    node.connect(sink).connect(ctx.destination);
    if (!quietStatus) { setStatus("listening"); micTone(true, s); }
  });
  const rate = ctx.sampleRate;
  ctx.close();
  voice.level = 0;
  if (unplugged) { voice.micError = "The microphone was disconnected. Reconnect it and try again."; throw new Error(voice.micError); }
  if (!quietStatus) micTone(false, s);
  if (cancelled || !spoke) { if (!quietStatus) setStatus("idle"); return ""; }
  setStatus("transcribing");
  const endedAt = performance.now();
  const wav = encodeWav(downsample(audio, rate));
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), 25000);
  try {
    const sentAt = performance.now();
    const r = await api("/api/voice/transcribe", { method: "POST", rawBody: wav, contentType: "audio/wav", signal: abort.signal });
    voice.lastHeard = r.text || "";
    lastCapture = { at: Date.now(), speech_ms: (quietSince || endedAt) - (speechAt || started),
      end_of_speech_ms: quietSince ? endedAt - quietSince : 0, transcribe_ms: performance.now() - sentAt,
      stt_server_ms: Number(r.timings?.stt_ms) || 0, encode_wav_ms: sentAt - endedAt };
    return r.text || "";
  } catch (err) {
    if (err.name === "AbortError") throw new Error("Speech recognition took too long. Try a shorter command.");
    throw err;
  } finally { clearTimeout(timer); }
}

// ---- wake-name mode: the microphone stays open, and only sentences addressed to the agent are sent ----
//
// "Captain, open Test Plans" is sent at once. "Captain." alone is answered ("Yes, Boss. I'm listening.") and the next
// sentence, within follow_up_seconds, is taken without the name; so is the answer to a question the agent asked.
// Only one browser tab listens at a time (Web Locks), the agent's own words are never taken as a command, and the
// same sentence recognized twice in a row is sent once.

const WAKE_LOCK = "qa-enterprise-voice-wake";
const ASKS = new Set(["needs_input", "needs_confirmation", "unclear"]);
const FILLER = new Set(["please", "now", "yes", "there", "you", "are", "listening", "the", "uh", "um"]);
let wakeLoop = null;
let wakeStarting = null;
let followPending = 0; // seconds of follow-up window to open once the agent has finished speaking
let followUntil = 0;

function normalizeWords(t) { return (t || "").toLowerCase().replace(/[^a-z0-9' \u0621-\u064A]+/g, " ").replace(/\s+/g, " ").trim(); }

function nameWords(s) {
  return [s?.agent_command_name || "Hami", s?.agent_display_name].map(normalizeWords).filter((n) => n && /^[a-z]/.test(n));
}

// 23.13.0: the wake name spoken in Arabic, in any spelling the recognizer writes ("كابتن", "كابدان", "كبتن" for
// Captain). Names are compared by their consonants, as in skyguard_agent/translate.py name_sound().
const AR_SOUND = { "ك": "k", "ق": "k", "ج": "j", "ب": "b", "پ": "b", "ت": "t", "د": "t", "ط": "t", "ض": "t", "ث": "s",
  "س": "s", "ص": "s", "ز": "z", "ذ": "z", "ظ": "z", "ر": "r", "ل": "l", "م": "m", "ن": "n", "ه": "h", "ح": "h", "خ": "h",
  "ش": "x", "ف": "f", "ڤ": "f", "غ": "g", "گ": "g" };
const AR_CALLS = new Set(["يا", "هي", "اوكي", "اوك", "هاي", "ي"]);
export function nameSound(word) {
  let w = (word || "").toLowerCase().replace(/[\u064B-\u0652\u0670\u0640]/g, "");
  if (ARABIC.test(w)) return [...w].map((ch) => AR_SOUND[ch] || "").join("");
  w = w.replace(/[^a-z]/g, "").replace(/ph/g, "f").replace(/ck/g, "k").replace(/sh/g, "x").replace(/kh/g, "h")
    .replace(/gh/g, "g").replace(/th/g, "t").replace(/c(?=[eiy])/g, "s");
  w = w.replace(/[cq]/g, "k").replace(/p/g, "b").replace(/d/g, "t").replace(/v/g, "f").replace(/[aeiouyw]/g, "");
  return w.replace(/(.)\1+/g, "$1");
}
function closeSound(a, b) {
  if (!a || !b) return false;
  if (a === b) return true;
  if (Math.min(a.length, b.length) < 3 || Math.abs(a.length - b.length) > 1) return false;
  let prev = [...Array(b.length + 1).keys()];
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    for (let j = 1; j <= b.length; j++) cur.push(Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] !== b[j - 1] ? 1 : 0)));
    prev = cur;
  }
  return prev[b.length] <= 1;
}
function afterArabicName(text, s) {
  let words = (text || "").trim().split(/\s+/).filter(Boolean);
  if (words.length && AR_CALLS.has(words[0].replace(/[،,.!]/g, ""))) words = words.slice(1);
  const sounds = [s?.agent_command_name || "Hami", s?.agent_display_name].filter(Boolean).map(nameSound);
  for (const size of [2, 1]) {
    if (words.length < size) continue;
    const heard = nameSound(words.slice(0, size).join(""));
    if (sounds.some((x) => (x.length >= 2 || heard === x) && closeSound(heard, x))) return words.slice(size).join(" ").replace(/^[\s،,.:!-]+|[\s،,.:!-]+$/g, "");
  }
  return null;
}

/** The sentence without a leading "hey <name>," ("" if it was only the name). null if it was not addressed. */
export function afterName(text, s = voice.settings) {
  if (ARABIC.test(text || "")) return afterArabicName(text, s);
  const t = normalizeWords(text).replace(/^(hey|ok|okay|hi)\s+/, "");
  for (const n of nameWords(s).sort((x, y) => y.length - x.length)) {
    if (t === n) return "";
    if (t.startsWith(n + " ")) return t.slice(n.length + 1).trim();
  }
  return null;
}

/** True if the sentence starts with the command name ("Hami, run test case 12", "hey Hami …"). */
export function addressed(text, s = voice.settings) { return afterName(text, s) !== null; }

/** True if the sentence is only the wake name ("Captain.", "Hey Captain, are you there?"). */
export function bareWake(text, s = voice.settings) {
  const rest = afterName(text, s);
  return rest !== null && rest.split(" ").filter((w) => w && !FILLER.has(w)).length === 0;
}

/** True if the recognized text is the agent's own recent reply picked up by the microphone. */
export function isEcho(text, now = performance.now()) {
  const t = normalizeWords(text);
  if (t.split(" ").length < 3) return false;
  return recentSpoken.some((r) => now - r.at < 30000 && (r.text.includes(t) || (t.includes(r.text) && r.text.length > 12)));
}

/** Open the follow-up window: the next sentence is taken without the wake name. */
export function followUp(seconds = Number(voice.settings?.follow_up_seconds) || 8) { followPending = seconds; }

export function wakeActive() { return Boolean(wakeLoop); }

/**
 * 23.15.0 "Listen always": hands-free. While it is on, every sentence heard (that is not the agent's own voice)
 * is sent as a command, so the person can keep talking - "open AI driven automation", "the name is online store",
 * "generate the script", "create the defect in TFS" - without pressing anything or saying the name. It needs
 * wake-name listening, and turning it off returns to the usual "say the name first".
 */
export async function setHandsFree(on) {
  voice.handsFree = Boolean(on);
  try { localStorage.setItem("qa-voice-hands-free", on ? "1" : "0"); } catch { /* private window */ }
  if (on && !wakeActive()) await setWake(true);
  followUntil = on ? Number.MAX_SAFE_INTEGER : 0;
  voice.following = false;
  emit();
}

export function handsFreeActive() { return Boolean(voice.handsFree); }

try { voice.handsFree = localStorage.getItem("qa-voice-hands-free") === "1"; } catch { /* private window */ }

function setWakeState(st) { voice.wakeState = st; emit(); }

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Start or stop wake-name listening (built-in or local recognizer only). Resolves once listening has started. */
export async function setWake(on) {
  if (!on) { wakeLoop?.stop(); return; }
  if (wakeLoop) return wakeStarting || undefined;
  const s = await loadSettings();
  if (!wakeCapable(s)) throw new Error("Wake-name listening needs voice on and the built-in offline recognizer or a local speech server.");
  if (wakeLoop) return wakeStarting || undefined; // started while the settings loaded
  const ctl = { running: true, abort: new AbortController() };
  let started, failed;
  wakeStarting = new Promise((res, rej) => { started = res; failed = rej; });
  wakeStarting.catch(() => {});
  wakeLoop = { stop: () => { ctl.running = false; ctl.abort.abort(); active?.cancel?.(); } };
  voice.wake = true; voice.wakeEnd = null; setWakeState("starting");
  let reason = "stopped", blocked = false;

  const body = async () => {
    if (!ctl.running) return;
    let stream;
    try { stream = await openMic(); }
    catch (err) {
      reason = "error"; blocked = /blocked|allow/i.test(voice.micError || "");
      failed(err); return;
    }
    setWakeState("on"); started();
    try { await wakeLoopBody(stream, s, ctl); if (ctl.running) reason = "error"; }
    finally { stream.getTracks().forEach((t) => t.stop()); }
  };

  (async () => {
    try {
      if (navigator.locks?.request) {
        const held = await navigator.locks.query().then((q) => (q.held || []).some((l) => l.name === WAKE_LOCK)).catch(() => false);
        if (held) { setWakeState("other-tab"); started(); }
        await navigator.locks.request(WAKE_LOCK, { signal: ctl.abort.signal }, body);
      } else await body();
    } catch (err) {
      if (err?.name !== "AbortError") { reason = "error"; failed(err); }
    } finally {
      wakeLoop = null; wakeStarting = null; voice.wake = false; voice.level = 0; voice.following = false; followUntil = 0;
      voice.wakeEnd = { reason: ctl.running ? reason : "stopped", blocked, at: Date.now() };
      voice.wakeState = blocked ? "blocked" : ctl.running && reason === "error" ? "error" : "off";
      if (voice.status === "listening" || voice.status === "transcribing") setStatus("idle");
      emit();
    }
  })();
  return wakeStarting;
}

async function wakeLoopBody(stream, s, ctl) {
  let lastText = "", lastAt = 0;
  while (ctl.running && stream.getAudioTracks()[0]?.readyState === "live") {
    await quietMic(300);
    if (!ctl.running) break;
    if (voice.status === "thinking" || voice.status === "transcribing") { await sleep(300); continue; }
    if (followPending) { followUntil = performance.now() + followPending * 1000; followPending = 0; }
    const following = performance.now() < followUntil;
    if (voice.following !== following) { voice.following = following; emit(); }
    let text = "";
    try {
      text = await captureAndTranscribe(stream, s, {
        maxMs: 12000, noSpeechMs: following ? Math.max(1000, followUntil - performance.now()) : 0, quietStatus: !following,
        isCancelled: () => !ctl.running,
      });
    } catch (err) {
      if (voice.micError) break;
      if (err?.code !== "VOICE_NOTHING_HEARD") voice.error = err.message;
      if (voice.status === "transcribing") setStatus(voice.executing ? "executing" : "idle");
      await sleep(400);
      continue;
    }
    if (!ctl.running) break;
    if (!text) { if (following && performance.now() >= followUntil) { followUntil = 0; voice.following = false; emit(); } continue; }
    const norm = normalizeWords(text), now = performance.now();
    const settle = () => { if (voice.status === "transcribing") setStatus(voice.executing ? "executing" : "idle"); };
    if (isEcho(text, now)) { settle(); continue; } // the agent heard itself
    if (norm === lastText && now - lastAt < 4000) { settle(); continue; } // the same result twice
    lastText = norm; lastAt = now;
    if (voice.handsFree && !bareWake(text, s)) {
      // hands-free: the name is optional; everything said is the instruction
      const said = afterName(text, s);
      ackTone(s);
      const r = await sendCommand(said || text, "speech").catch(() => null);
      if (r && ASKS.has(r.status)) followUp(60);
      continue;
    }
    if (bareWake(text, s)) {
      settle();
      ackTone(s);
      const line = `${withAddress("Yes")} I'm listening.`;
      voice.log.push({ who: "agent", text: line, kind: "listening" });
      emit();
      speak(line);
      followUp();
      continue;
    }
    if (addressed(text, s) || following) {
      followUntil = 0; voice.following = false;
      ackTone(s);
      const r = await sendCommand(text, "speech").catch(() => null);
      if (r && ASKS.has(r.status)) followUp(); // the answer needs no name
    } else settle();
  }
}

window.addEventListener("pagehide", () => { wakeLoop?.stop(); active?.cancel?.(); });

function downsample(chunks, rate) {
  const length = chunks.reduce((n, c) => n + c.length, 0);
  const input = new Float32Array(length);
  let o = 0;
  for (const c of chunks) { input.set(c, o); o += c.length; }
  if (rate === TARGET_RATE) return input;
  const ratio = rate / TARGET_RATE, out = new Float32Array(Math.floor(length / ratio));
  for (let i = 0; i < out.length; i++) {
    const start = Math.floor(i * ratio), end = Math.min(length, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = start; j < end; j++) sum += input[j];
    out[i] = sum / Math.max(1, end - start);
  }
  return out;
}

function encodeWav(samples) {
  const buf = new ArrayBuffer(44 + samples.length * 2), v = new DataView(buf);
  const str = (off, s) => { for (let i = 0; i < s.length; i++) v.setUint8(off + i, s.charCodeAt(i)); };
  str(0, "RIFF"); v.setUint32(4, 36 + samples.length * 2, true); str(8, "WAVE");
  str(12, "fmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, TARGET_RATE, true); v.setUint32(28, TARGET_RATE * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  str(36, "data"); v.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    const x = Math.max(-1, Math.min(1, samples[i]));
    v.setInt16(44 + i * 2, x < 0 ? x * 0x8000 : x * 0x7fff, true);
  }
  return new Blob([buf], { type: "audio/wav" });
}
