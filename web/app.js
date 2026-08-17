const gateway = "http://127.0.0.1:8080";
const authHeaders = { Authorization: "Bearer dev-token" };
const savedTheme = localStorage.getItem("xavatar-theme");
document.documentElement.dataset.theme = savedTheme || (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");

const elements = Object.fromEntries(
  [
    "avatarVideo", "avatarAudio", "connectionBadge", "sessionLabel", "generationLabel",
    "pipelinePreset", "createButton", "connectButton", "closeButton", "micStatus",
    "textInput", "sendTextButton", "waveButton", "interruptButton", "clearEventsButton",
    "eventList", "emptyStage", "systemBadge", "healthSummary", "healthGrid", "healthAuto",
    "refreshHealthButton", "profileValue", "transportValue", "sessionStatusValue",
    "participantValue", "copySessionButton", "querySessionButton", "viewerTokenButton",
    "eventFilter", "exportEventsButton", "themeToggle",
  ].map((id) => [id, document.getElementById(id)]),
);

let session = null;
let peer = null;
let livekitRoom = null;
let localStream = null;
let eventAbort = null;
let healthTimer = null;
const eventRecords = [];

const presets = {
  "text-ai": { input_mode: "text", conversation_mode: "llm_chat", speech_output_mode: "tts", motion_mode: "manual", voice_id: "test-voice" },
  "text-bypass": { input_mode: "text", conversation_mode: "bypass", speech_output_mode: "tts", motion_mode: "manual", voice_id: "test-voice" },
  "live-ai": { input_mode: "live_audio", conversation_mode: "llm_chat", speech_output_mode: "tts", motion_mode: "audio_reactive", voice_id: "test-voice" },
  "live-direct": { input_mode: "live_audio", conversation_mode: "bypass", speech_output_mode: "passthrough", motion_mode: "audio_reactive" },
  "live-vc": { input_mode: "live_audio", conversation_mode: "bypass", speech_output_mode: "voice_conversion", motion_mode: "audio_reactive", voice_conversion_profile_id: "test" },
};

function id(prefix) { return `${prefix}-${crypto.randomUUID()}`; }

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  localStorage.setItem("xavatar-theme", theme);
  const isLight = theme === "light";
  elements.themeToggle.textContent = isLight ? "深色模式" : "浅色模式";
  elements.themeToggle.setAttribute("aria-label", isLight ? "切换深色模式" : "切换浅色模式");
  elements.themeToggle.setAttribute("aria-pressed", String(isLight));
}

function setBadge(text, state = "idle") {
  elements.connectionBadge.textContent = text;
  elements.connectionBadge.dataset.state = state;
}

function log(type, payload = {}) {
  const item = document.createElement("li");
  const time = document.createElement("time");
  const code = document.createElement("code");
  time.textContent = new Date().toLocaleTimeString();
  code.textContent = `${type}\n${JSON.stringify(payload, null, 2)}`;
  item.dataset.eventType = type.toLowerCase();
  item.append(time, code);
  elements.eventList.prepend(item);
  eventRecords.push({ at: new Date().toISOString(), type, payload });
  applyEventFilter();
}

function applyEventFilter() {
  const query = elements.eventFilter.value.trim().toLowerCase();
  for (const item of elements.eventList.children) {
    item.hidden = Boolean(query) && !item.textContent.toLowerCase().includes(query);
  }
}

function updateSessionDiagnostics() {
  elements.transportValue.textContent = session?.media?.transport || "—";
  elements.sessionStatusValue.textContent = session?.status || "—";
  elements.participantValue.textContent = session?.media?.participant_identity || "direct peer";
}

async function refreshHealth() {
  elements.refreshHealthButton.disabled = true;
  try {
    const snapshot = await api("/api/v1/dev/health");
    const { healthy, total } = snapshot.summary;
    elements.profileValue.textContent = snapshot.profile;
    elements.healthSummary.textContent = `${healthy}/${total} healthy · ${new Date(snapshot.checked_at).toLocaleTimeString()}`;
    elements.systemBadge.textContent = snapshot.status === "healthy" ? "系统健康" : "系统降级";
    elements.systemBadge.dataset.state = snapshot.status === "healthy" ? "ready" : "error";
    elements.healthGrid.replaceChildren(...snapshot.services.map(renderHealthCard));
  } catch (error) {
    elements.systemBadge.textContent = "健康检测失败";
    elements.systemBadge.dataset.state = "error";
    elements.healthSummary.textContent = error.message;
  } finally {
    elements.refreshHealthButton.disabled = false;
  }
}

function renderHealthCard(service) {
  const card = document.createElement("article");
  card.className = "health-card";
  card.dataset.status = service.status;
  const top = document.createElement("div");
  const name = document.createElement("strong");
  const status = document.createElement("span");
  const meta = document.createElement("small");
  name.textContent = service.name;
  status.textContent = service.status;
  meta.textContent = `${service.kind.toUpperCase()} · ${service.latency_ms} ms · ${service.detail}`;
  top.append(name, status);
  card.append(top, meta);
  card.title = service.endpoint;
  return card;
}

async function api(path, options = {}) {
  const response = await fetch(`${gateway}${path}`, {
    ...options,
    headers: { ...authHeaders, "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const body = response.status === 204 ? null : await response.json();
  if (!response.ok) throw new Error(body?.error?.message || JSON.stringify(body));
  return body;
}

function refreshControls() {
  const active = Boolean(session);
  elements.createButton.disabled = active;
  elements.connectButton.disabled = !active || Boolean(peer || livekitRoom);
  elements.closeButton.disabled = !active;
  elements.sendTextButton.disabled = !active || session?.pipeline?.input_mode !== "text";
  elements.waveButton.disabled = !active;
  elements.interruptButton.disabled = !active;
  elements.copySessionButton.disabled = !active;
  elements.querySessionButton.disabled = !active;
  elements.viewerTokenButton.disabled = !active || session?.media?.transport !== "livekit-room";
}

async function createSession() {
  setBadge("创建中");
  const pipeline = presets[elements.pipelinePreset.value];
  session = await api("/api/v1/sessions", {
    method: "POST",
    headers: { "Idempotency-Key": id("create") },
    body: JSON.stringify({
      character_id: "test-character",
      language: "zh-CN",
      source_type: "browser",
      pipeline,
      client_capabilities: { webrtc: true, video_codecs: ["VP8", "H264"], audio_codecs: ["opus"] },
    }),
  });
  elements.sessionLabel.textContent = `Session ${session.session_id}`;
  elements.generationLabel.textContent = `Generation ${session.generation}`;
  setBadge("Session Active", "ready");
  log("session.created", session);
  updateSessionDiagnostics();
  refreshControls();
  void consumeEvents(session.session_id);
}

async function connectWebRtc() {
  if (session.media.transport === "livekit-room") {
    await connectLiveKit();
    return;
  }
  peer = new RTCPeerConnection({ iceServers: session.media.ice_servers || [] });
  const remote = new MediaStream();
  peer.ontrack = ({ track }) => {
    remote.addTrack(track);
    if (track.kind === "video") {
      elements.avatarVideo.srcObject = remote;
      elements.avatarVideo.closest(".stage").classList.add("has-video");
    } else {
      elements.avatarAudio.srcObject = remote;
    }
    log("media.track", { kind: track.kind, id: track.id });
  };
  peer.onconnectionstatechange = () => {
    setBadge(`WebRTC ${peer.connectionState}`, peer.connectionState === "connected" ? "ready" : "idle");
    log("webrtc.state", { state: peer.connectionState });
  };

  if (session.pipeline.input_mode === "live_audio") {
    localStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      video: false,
    });
    for (const track of localStream.getAudioTracks()) peer.addTrack(track, localStream);
    const settings = localStream.getAudioTracks()[0]?.getSettings() || {};
    elements.micStatus.textContent = `麦克风已启用 · AEC ${settings.echoCancellation ?? "requested"} · NS ${settings.noiseSuppression ?? "requested"} · AGC ${settings.autoGainControl ?? "requested"}`;
  } else {
    peer.addTransceiver("audio", { direction: "recvonly" });
  }
  peer.addTransceiver("video", { direction: "recvonly" });
  const offer = await peer.createOffer();
  await peer.setLocalDescription(offer);
  const answer = await api(`/api/v1/sessions/${session.session_id}/webrtc/offer`, {
    method: "POST",
    body: JSON.stringify({ type: "offer", sdp: peer.localDescription.sdp, ice_restart: false }),
  });
  await peer.setRemoteDescription(answer);
  refreshControls();
}

async function connectLiveKit() {
  const { Room, RoomEvent, Track } = await import(
    "/node_modules/livekit-client/dist/livekit-client.esm.mjs"
  );
  livekitRoom = new Room({ adaptiveStream: true, dynacast: true });
  livekitRoom.on(RoomEvent.TrackSubscribed, (track) => {
    if (track.kind === Track.Kind.Video) {
      track.attach(elements.avatarVideo);
      elements.avatarVideo.closest(".stage").classList.add("has-video");
    } else if (track.kind === Track.Kind.Audio) {
      track.attach(elements.avatarAudio);
    }
    log("media.track", { kind: track.kind, sid: track.sid, transport: "livekit" });
  });
  livekitRoom.on(RoomEvent.ConnectionStateChanged, (state) => {
    setBadge(`LiveKit ${state}`, state === "connected" ? "ready" : "idle");
    log("livekit.state", { state });
  });
  await livekitRoom.connect(session.media.ws_url, session.media.participant_token);
  if (session.pipeline.input_mode === "live_audio") {
    await livekitRoom.localParticipant.setMicrophoneEnabled(true, {
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
      channelCount: 1,
    });
    elements.micStatus.textContent = "LiveKit 麦克风已启用 · AEC/NS/AGC 已请求";
  }
  refreshControls();
}

async function sendEvent(event) {
  const result = await api(`/api/v1/sessions/${session.session_id}/events`, {
    method: "POST",
    body: JSON.stringify(event),
  });
  log("event.accepted", result);
}

async function consumeEvents(sessionId) {
  eventAbort?.abort();
  eventAbort = new AbortController();
  try {
    const response = await fetch(`${gateway}/api/v1/sessions/${sessionId}/events`, {
      headers: authHeaders,
      signal: eventAbort.signal,
    });
    if (!response.ok || !response.body) throw new Error(`SSE HTTP ${response.status}`);
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += value;
      let boundary;
      while ((boundary = buffer.indexOf("\n\n")) >= 0) {
        const block = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const event = block.match(/^event: (.+)$/m)?.[1] || "message";
        const data = block.match(/^data: (.+)$/m)?.[1];
        if (data) {
          const payload = JSON.parse(data);
          if (payload.generation) elements.generationLabel.textContent = `Generation ${payload.generation}`;
          log(event, payload);
        }
      }
    }
  } catch (error) {
    if (error.name !== "AbortError") log("sse.error", { message: error.message });
  }
}

async function closeSession() {
  eventAbort?.abort();
  localStream?.getTracks().forEach((track) => track.stop());
  await peer?.close();
  await livekitRoom?.disconnect();
  peer = null;
  livekitRoom = null;
  localStream = null;
  if (session) {
    const closed = await api(`/api/v1/sessions/${session.session_id}`, { method: "DELETE" });
    log("session.closed", closed || {});
  }
  session = null;
  elements.avatarVideo.srcObject = null;
  elements.avatarAudio.srcObject = null;
  elements.avatarVideo.closest(".stage").classList.remove("has-video");
  elements.sessionLabel.textContent = "Session —";
  elements.generationLabel.textContent = "Generation —";
  setBadge("媒体未连接");
  updateSessionDiagnostics();
  refreshControls();
}

async function querySession() {
  if (!session) return;
  const fresh = await api(`/api/v1/sessions/${session.session_id}`);
  session = { ...session, ...fresh, media: session.media };
  elements.generationLabel.textContent = `Generation ${session.generation}`;
  updateSessionDiagnostics();
  log("session.snapshot", fresh);
}

async function copySessionId() {
  if (!session) return;
  await navigator.clipboard.writeText(session.session_id);
  log("console.copied", { field: "session_id" });
}

async function createViewerToken() {
  if (!session || session.media.transport !== "livekit-room") return;
  const join = await api(`/api/v1/sessions/${session.session_id}/participants/token`, {
    method: "POST",
    body: JSON.stringify({ role: "viewer" }),
  });
  await navigator.clipboard.writeText(join.participant_token);
  log("participant.viewer_token", {
    identity: join.participant_identity,
    room_name: join.room_name,
    expires_in_seconds: join.expires_in_seconds,
    copied_to_clipboard: true,
  });
}

function exportEvents() {
  const blob = new Blob([JSON.stringify(eventRecords, null, 2)], { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = `xavatar-events-${session?.session_id || "console"}.json`;
  link.click();
  URL.revokeObjectURL(link.href);
}

elements.createButton.addEventListener("click", () => createSession().catch(handleError));
elements.connectButton.addEventListener("click", () => connectWebRtc().catch(handleError));
elements.closeButton.addEventListener("click", () => closeSession().catch(handleError));
elements.sendTextButton.addEventListener("click", () => sendEvent({ event: "TEXT_INPUT", client_event_id: id("text"), text: elements.textInput.value }).catch(handleError));
elements.interruptButton.addEventListener("click", () => sendEvent({ event: "INTERRUPT", client_event_id: id("interrupt") }).catch(handleError));
elements.waveButton.addEventListener("click", () => sendEvent({ event: "AVATAR_ACTION", client_event_id: id("action"), action: { action_id: id("wave"), channel: "gesture", name: "wave", intensity: 0.8, duration_ms: 900, interrupt_policy: "replace" } }).catch(handleError));
elements.clearEventsButton.addEventListener("click", () => {
  elements.eventList.replaceChildren();
  eventRecords.length = 0;
});
elements.refreshHealthButton.addEventListener("click", () => refreshHealth());
elements.eventFilter.addEventListener("input", applyEventFilter);
elements.exportEventsButton.addEventListener("click", exportEvents);
elements.copySessionButton.addEventListener("click", () => copySessionId().catch(handleError));
elements.querySessionButton.addEventListener("click", () => querySession().catch(handleError));
elements.viewerTokenButton.addEventListener("click", () => createViewerToken().catch(handleError));
elements.textInput.addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && !elements.sendTextButton.disabled) {
    event.preventDefault();
    elements.sendTextButton.click();
  }
});
elements.pipelinePreset.addEventListener("change", () => { elements.micStatus.textContent = presets[elements.pipelinePreset.value].input_mode === "live_audio" ? "连接时将请求麦克风，并启用 AEC、降噪和自动增益。" : "文本 Pipeline 不请求麦克风。"; });

function handleError(error) {
  setBadge("错误", "error");
  log("error", { message: error.message });
}

function scheduleHealth() {
  clearInterval(healthTimer);
  if (elements.healthAuto.checked) healthTimer = setInterval(refreshHealth, 5000);
}

elements.healthAuto.addEventListener("change", scheduleHealth);
elements.themeToggle.addEventListener("click", () => {
  applyTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) void refreshHealth();
});

refreshControls();
applyTheme(document.documentElement.dataset.theme);
updateSessionDiagnostics();
void refreshHealth();
scheduleHealth();
