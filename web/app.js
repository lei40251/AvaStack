/*
 * AvaStack · M1 开发控制台 —— 前端主逻辑（app.js）
 * ------------------------------------------------------------------
 * 本模块是本地开发控制台（默认 http://127.0.0.1:5173）的全部浏览器端业务逻辑，
 * 直接与 FastAPI Gateway（默认 http://127.0.0.1:8080）通信。主要职责：
 *
 *   1. 服务健康检查：聚合健康概览、按服务展示延迟/状态，支持手动刷新与每 5 秒自动刷新；
 *   2. Session 管理：创建 / 关闭 / 刷新会话、复制 Session ID、为 LiveKit 生成 Viewer Token；
 *   3. 媒体显示：通过 aiortc（标准 WebRTC）或 LiveKit 接收数字人音视频并上屏；
 *   4. Pipeline 控制：预设选择（文本 AI / 文本播报 / 实时语音 / 原声直驱 / 实时变声）、
 *      文本输入、挥手动作与打断（INTERRUPT）；
 *   5. SSE 事件：订阅会话事件流，实时展示、过滤、清空与 JSON 导出；
 *   6. 主题切换：暗色 / 浅色主题，偏好持久化到 localStorage。
 *
 * 注意：本控制台仅用于本机无 GPU Mock 环境下的开发调试，不是生产管理界面。
 */
// Gateway 基地址：控制台所有 HTTP 请求（REST 与 SSE）都发往本机 8080 端口的 FastAPI Gateway。
const gateway = "http://127.0.0.1:8080";
// 开发环境认证头：使用固定 Bearer 令牌通过 Gateway 的鉴权边界（仅限本机 Mock 开发环境）。
const authHeaders = { Authorization: "Bearer dev-token" };
// 读取用户上次保存的主题偏好（localStorage 键名 avastack-theme），用于跨刷新保持主题一致。
const savedTheme = localStorage.getItem("avastack-theme");
// 初始化主题：优先采用已保存的偏好；否则跟随系统配色（浅色优先），结果写入 <html data-theme>。
document.documentElement.dataset.theme = savedTheme || (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");

// 收集页面中所有需要操作的 DOM 元素，按 id 统一建立索引（通过 elements.<id> 访问），
// 避免在业务代码中反复 document.getElementById 查找；键与 index.html 中的 id 一一对应。
const elements = Object.fromEntries(
  [
    // —— 媒体区：数字人视频、音频输出、连接状态徽章、Session/Generation 标签 ——
    "avatarVideo", "avatarAudio", "connectionBadge", "sessionLabel", "generationLabel",
    // —— 会话与媒体控制：Pipeline 预设、创建/连接/关闭按钮、麦克风状态提示 ——
    "pipelinePreset", "createButton", "connectButton", "closeButton", "micStatus",
    // —— 文本与动作：文本输入框、发送/挥手/打断按钮 ——
    "textInput", "sendTextButton", "waveButton", "interruptButton", "clearEventsButton",
    // —— 事件列表与空态占位；健康检查（徽章/概览/网格/自动刷新/立即刷新） ——
    "eventList", "emptyStage", "systemBadge", "healthSummary", "healthGrid", "healthAuto",
    // —— Session 诊断值（Profile/传输/状态）与参与者身份 ——
    "refreshHealthButton", "profileValue", "transportValue", "sessionStatusValue",
    // —— 会话辅助操作：复制 ID / 刷新 Session / 创建 Viewer Token ——
    "participantValue", "copySessionButton", "querySessionButton", "viewerTokenButton",
    // —— 事件过滤与导出、主题切换 ——
    "eventFilter", "exportEventsButton", "themeToggle",
  ].map((id) => [id, document.getElementById(id)]),
);

// —— 运行时状态（单页面会话期间可变）——
let session = null;        // 当前 Session 对象（含 pipeline / media / status 等字段）；null 表示尚未创建
let peer = null;           // aiortc 路径的 RTCPeerConnection 实例；null 表示未建立标准 WebRTC 连接
let livekitRoom = null;    // LiveKit 路径的 Room 实例；null 表示未加入 LiveKit 房间
let localStream = null;    // 浏览器麦克风本地流（仅 live_audio 类型 Pipeline 会请求）
let eventAbort = null;     // 当前 SSE 事件流的 AbortController，用于切换/关闭时中止旧订阅
let healthTimer = null;    // 健康检查自动刷新定时器句柄（setInterval 的返回值）
const eventRecords = [];   // 事件记录存档：{ at, type, payload }，供过滤展示与 JSON 导出使用

// Pipeline 预设：把常用的 PipelineSpec 组合固化为下拉可选项，便于一键创建会话。
// 每个预设即一份 PipelineSpec（会话创建后不可变），分别对应：
//   text-ai     —— 文本输入 + LLM 对话 + TTS 语音输出（手动动作模式）；
//   text-bypass —— 文本播报：文本直接走 TTS，不经过 LLM；
//   live-ai     —— 实时语音 + ASR/LLM/TTS 全链路 + 音频驱动动作；
//   live-direct —— 原声直驱：麦克风声音直接旁路回放（passthrough）；
//   live-vc     —— 实时变声：麦克风声音经 Voice Conversion 处理后回放。
const presets = {
  "text-ai": { input_mode: "text", conversation_mode: "llm_chat", speech_output_mode: "tts", motion_mode: "manual", voice_id: "test-voice" },
  "text-bypass": { input_mode: "text", conversation_mode: "bypass", speech_output_mode: "tts", motion_mode: "manual", voice_id: "test-voice" },
  "live-ai": { input_mode: "live_audio", conversation_mode: "llm_chat", speech_output_mode: "tts", motion_mode: "audio_reactive", voice_id: "test-voice" },
  "live-direct": { input_mode: "live_audio", conversation_mode: "bypass", speech_output_mode: "passthrough", motion_mode: "audio_reactive" },
  "live-vc": { input_mode: "live_audio", conversation_mode: "bypass", speech_output_mode: "voice_conversion", motion_mode: "audio_reactive", voice_conversion_profile_id: "test" },
};

// 生成带前缀的唯一 ID（UUID）。用于 Idempotency-Key、client_event_id 与动作 ID，
// 保证客户端重试时服务端不会产生重复的副作用（幂等）。
function id(prefix) { return `${prefix}-${crypto.randomUUID()}`; }

// 应用主题：把主题写回 <html data-theme> 并持久化到 localStorage，
// 同时同步主题切换按钮的文案与无障碍属性（aria-label / aria-pressed）。
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  localStorage.setItem("avastack-theme", theme);
  const isLight = theme === "light";
  elements.themeToggle.textContent = isLight ? "深色模式" : "浅色模式";
  elements.themeToggle.setAttribute("aria-label", isLight ? "切换深色模式" : "切换浅色模式");
  elements.themeToggle.setAttribute("aria-pressed", String(isLight));
}

// 更新顶部连接状态徽章：设置显示文本与 data-state（idle / ready / error），由 CSS 控制配色。
function setBadge(text, state = "idle") {
  elements.connectionBadge.textContent = text;
  elements.connectionBadge.dataset.state = state;
}

// 记录一条事件到“实时事件”列表（新条目插入列表顶部）并存入 eventRecords 存档。
// type 为事件名（如 session.created、media.track、sse.error），payload 为任意 JSON 数据。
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

// 按过滤框关键字隐藏不匹配的事件条目（基于条目全文做不区分大小写的包含匹配）。
function applyEventFilter() {
  const query = elements.eventFilter.value.trim().toLowerCase();
  for (const item of elements.eventList.children) {
    item.hidden = Boolean(query) && !item.textContent.toLowerCase().includes(query);
  }
}

// 刷新右侧 Session 诊断面板：传输方式、Session 状态与参与者身份
// （LiveKit 使用 participant_identity，否则显示 direct peer）。
function updateSessionDiagnostics() {
  elements.transportValue.textContent = session?.media?.transport || "—";
  elements.sessionStatusValue.textContent = session?.status || "—";
  elements.participantValue.textContent = session?.media?.participant_identity || "direct peer";
}

// 拉取聚合健康快照（GET /api/v1/dev/health）并渲染：
//   概览（healthy/total、检测时间）、Profile、系统徽章（健康/降级/失败）、服务卡片网格。
// 请求期间禁用“立即刷新”按钮防止重复提交；出错时在徽章与概览中显示失败信息。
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

// 渲染单个服务的健康卡片：服务名、状态（healthy/degraded/down）、
// 类型 + 延迟 + 详情说明，并把服务端点写入 title 作为悬停提示。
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

// 统一的 Gateway 请求封装：自动附加认证头与 JSON 内容类型，
// 204 视为无响应体，非 2xx 时抛出携带服务端错误信息的异常。
async function api(path, options = {}) {
  const response = await fetch(`${gateway}${path}`, {
    ...options,
    headers: { ...authHeaders, "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const body = response.status === 204 ? null : await response.json();
  if (!response.ok) throw new Error(body?.error?.message || JSON.stringify(body));
  return body;
}

// 根据当前状态统一刷新各按钮的可用性：
//   - 已有 Session 时禁止再次创建；
//   - 未连接媒体时才允许“连接 WebRTC”；
//   - 文本发送仅在 input_mode 为 text 的 Pipeline 下可用；
//   - Viewer Token 仅在 LiveKit 房间传输方式下可用。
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

// 创建新 Session：按选中的 Pipeline 预设构造 PipelineSpec 并 POST 到 Gateway，
// 携带幂等键（Idempotency-Key）与客户端能力声明（WebRTC + 编解码器）。
// 成功后更新标签、日志、诊断信息并开始订阅 SSE 事件流。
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

// 建立媒体连接：LiveKit 传输方式转交 connectLiveKit，否则走标准 WebRTC（aiortc）：
//   1. 创建 RTCPeerConnection（使用 Gateway 返回的 ICE 服务器）；
//   2. 把远端音视频轨接入 <video>/<audio> 上屏，并在舞台标记 has-video；
//   3. live_audio 模式请求麦克风并回填处理设置（AEC/NS/AGC）到提示文案；
//   4. 发起 Offer（SDP）交给 Gateway 换回 Answer 并设置远端描述。
async function connectWebRtc() {
  if (session.media.transport === "livekit-room") {
    await connectLiveKit();
    return;
  }
  // 创建标准 WebRTC 连接（对端为 Test Avatar 的 aiortc 端点）。
  peer = new RTCPeerConnection({ iceServers: session.media.ice_servers || [] });
  const remote = new MediaStream();
  // 远端音视频轨到达时：接入本地媒体元素上屏，并按类型记录日志。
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
  // 连接状态变化：更新徽章与事件日志。
  peer.onconnectionstatechange = () => {
    setBadge(`WebRTC ${peer.connectionState}`, peer.connectionState === "connected" ? "ready" : "idle");
    log("webrtc.state", { state: peer.connectionState });
  };

  // live_audio 模式：请求浏览器麦克风并发送到对端（AEC/NS/AGC 处理）。
  if (session.pipeline.input_mode === "live_audio") {
    localStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      video: false,
    });
    for (const track of localStream.getAudioTracks()) peer.addTrack(track, localStream);
    const settings = localStream.getAudioTracks()[0]?.getSettings() || {};
    elements.micStatus.textContent = `麦克风已启用 · AEC ${settings.echoCancellation ?? "requested"} · NS ${settings.noiseSuppression ?? "requested"} · AGC ${settings.autoGainControl ?? "requested"}`;
  } else {
    // 文本类 Pipeline：仅接收音频轨，不发送麦克风。
    peer.addTransceiver("audio", { direction: "recvonly" });
  }
  // 视频轨仅接收：Avatar 单向推送数字人画面。
  peer.addTransceiver("video", { direction: "recvonly" });
  // 创建 Offer 并通过 Gateway 信令换取 Answer（SDP 协商）。
  const offer = await peer.createOffer();
  await peer.setLocalDescription(offer);
  const answer = await api(`/api/v1/sessions/${session.session_id}/webrtc/offer`, {
    method: "POST",
    body: JSON.stringify({ type: "offer", sdp: peer.localDescription.sdp, ice_restart: false }),
  });
  await peer.setRemoteDescription(answer);
  refreshControls();
}

// LiveKit 传输方式：动态导入 livekit-client，创建 Room（开启自适应码流与 dynacast），
// 订阅远端音视频轨并上屏，连接 Gateway 提供的房间地址与参与者令牌；
// live_audio 模式同时开启本地麦克风（请求 AEC/NS/AGC 处理）。
async function connectLiveKit() {
  const { Room, RoomEvent, Track } = await import(
    "/node_modules/livekit-client/dist/livekit-client.esm.mjs"
  );
  // 创建 LiveKit 房间对象：adaptiveStream 按需拉流，dynacast 动态切换编码。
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
  // 使用 Gateway 下发的 WebSocket 地址与参与者令牌加入房间。
  await livekitRoom.connect(session.media.ws_url, session.media.participant_token);
  // live_audio 模式：开启本地麦克风发布（请求 AEC/NS/AGC 处理）。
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

// 向当前 Session 发送一个命令事件（TEXT_INPUT / INTERRUPT / AVATAR_ACTION 等），
// 服务端依据 client_event_id 保证幂等；结果写入事件日志。
async function sendEvent(event) {
  const result = await api(`/api/v1/sessions/${session.session_id}/events`, {
    method: "POST",
    body: JSON.stringify(event),
  });
  log("event.accepted", result);
}

// 通过 SSE（text/event-stream）订阅会话事件：
//   - 每次调用先中止旧订阅（AbortController），避免多个事件流并存；
//   - 用 TextDecoderStream + 逐块缓冲，按空行边界解析事件块，
//     提取 event 名与 data JSON；data 携带 generation 时同步更新 Generation 标签；
//   - 正常结束或 AbortError 静默退出，其他错误记录为 sse.error。
async function consumeEvents(sessionId) {
  eventAbort?.abort();
  eventAbort = new AbortController();
  try {
    const response = await fetch(`${gateway}/api/v1/sessions/${sessionId}/events`, {
      headers: authHeaders,
      signal: eventAbort.signal,
    });
    if (!response.ok || !response.body) throw new Error(`SSE HTTP ${response.status}`);
    // 逐块读取响应流（TextDecoderStream 负责把字节解码为文本）。
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    // buffer 累积未完成的事件块；以连续两个换行（空行）作为事件边界。
    let buffer = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += value;
      let boundary;
      while ((boundary = buffer.indexOf("\n\n")) >= 0) {
        const block = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        // 解析事件名与 data 行：无 event 行时默认 message。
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

// 关闭会话并清理资源：中止 SSE、停掉本地麦克风轨道、关闭 WebRTC/LiveKit 连接，
// 调用 Gateway 删除会话，随后清空媒体画面与标签、复位徽章与诊断信息。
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

// 从 Gateway 拉取 Session 最新快照并合并回本地 session 对象
// （保留 media 字段，避免覆盖传输信息），同时刷新 Generation 标签与诊断面板。
async function querySession() {
  if (!session) return;
  const fresh = await api(`/api/v1/sessions/${session.session_id}`);
  session = { ...session, ...fresh, media: session.media };
  elements.generationLabel.textContent = `Generation ${session.generation}`;
  updateSessionDiagnostics();
  log("session.snapshot", fresh);
}

// 把当前 Session ID 复制到剪贴板，并记录一条 console.copied 日志。
async function copySessionId() {
  if (!session) return;
  await navigator.clipboard.writeText(session.session_id);
  log("console.copied", { field: "session_id" });
}

// 为当前 LiveKit 房间创建 Viewer 角色的参与者令牌并复制到剪贴板，
// 同时记录参与者身份、房间名与令牌有效期等元信息。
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

// 把 eventRecords 存档导出为 JSON 文件下载（文件名含 Session ID 或 console）。
function exportEvents() {
  const blob = new Blob([JSON.stringify(eventRecords, null, 2)], { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = `avastack-events-${session?.session_id || "console"}.json`;
  link.click();
  URL.revokeObjectURL(link.href);
}

// —— 事件监听注册 ——
// 按钮/输入框的监听器集中注册；异步操作统一用 handleError 兜底，避免未处理的 Promise 拒绝。
// 会话生命周期：创建 / 连接媒体 / 关闭。
elements.createButton.addEventListener("click", () => createSession().catch(handleError));
elements.connectButton.addEventListener("click", () => connectWebRtc().catch(handleError));
elements.closeButton.addEventListener("click", () => closeSession().catch(handleError));
// 文本与动作：发送文本、打断当前 Turn、触发挥手动作（AVATAR_ACTION，含动作参数与打断策略）。
elements.sendTextButton.addEventListener("click", () => sendEvent({ event: "TEXT_INPUT", client_event_id: id("text"), text: elements.textInput.value }).catch(handleError));
elements.interruptButton.addEventListener("click", () => sendEvent({ event: "INTERRUPT", client_event_id: id("interrupt") }).catch(handleError));
elements.waveButton.addEventListener("click", () => sendEvent({ event: "AVATAR_ACTION", client_event_id: id("action"), action: { action_id: id("wave"), channel: "gesture", name: "wave", intensity: 0.8, duration_ms: 900, interrupt_policy: "replace" } }).catch(handleError));
// 清空事件列表：同时清空 DOM 与存档数组。
elements.clearEventsButton.addEventListener("click", () => {
  elements.eventList.replaceChildren();
  eventRecords.length = 0;
});
// 健康检查与事件面板：手动刷新、关键字过滤、JSON 导出。
elements.refreshHealthButton.addEventListener("click", () => refreshHealth());
elements.eventFilter.addEventListener("input", applyEventFilter);
elements.exportEventsButton.addEventListener("click", exportEvents);
// 会话辅助操作：复制 ID / 刷新快照 / 创建 Viewer Token。
elements.copySessionButton.addEventListener("click", () => copySessionId().catch(handleError));
elements.querySessionButton.addEventListener("click", () => querySession().catch(handleError));
elements.viewerTokenButton.addEventListener("click", () => createViewerToken().catch(handleError));
// 文本输入框快捷键：Ctrl/Cmd + Enter 直接发送（按钮可用时）。
elements.textInput.addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && !elements.sendTextButton.disabled) {
    event.preventDefault();
    elements.sendTextButton.click();
  }
});
// Pipeline 预设切换：更新麦克风提示文案（实时语音需要麦克风，文本 Pipeline 不需要）。
elements.pipelinePreset.addEventListener("change", () => { elements.micStatus.textContent = presets[elements.pipelinePreset.value].input_mode === "live_audio" ? "连接时将请求麦克风，并启用 AEC、降噪和自动增益。" : "文本 Pipeline 不请求麦克风。"; });

// 统一错误处理：徽章置为“错误”状态并记录一条 error 事件（含异常信息）。
function handleError(error) {
  setBadge("错误", "error");
  log("error", { message: error.message });
}

// 依据“自动刷新”开关启动/停止健康检查定时器（每 5 秒一次）；先清除旧定时器避免叠加。
function scheduleHealth() {
  clearInterval(healthTimer);
  if (elements.healthAuto.checked) healthTimer = setInterval(refreshHealth, 5000);
}

// 自动刷新开关变化时重新调度定时器。
elements.healthAuto.addEventListener("change", scheduleHealth);
// 主题切换按钮：在浅色/深色之间切换并持久化。
elements.themeToggle.addEventListener("click", () => {
  applyTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
});
// 页面重新可见时立即刷新一次健康状态，保证回到标签页时数据新鲜。
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) void refreshHealth();
});

// —— 启动初始化 ——
// 进入页面即执行：初始化按钮状态、应用主题、填充诊断面板、首轮健康检查并启动自动刷新。
refreshControls();
applyTheme(document.documentElement.dataset.theme);
updateSessionDiagnostics();
void refreshHealth();
scheduleHealth();
