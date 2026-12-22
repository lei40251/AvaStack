// 浏览器交互入口：维护一条当前 WebRTC 连接，并展示服务端轮次诊断与浏览器 RTP 统计
// 根据状态文案更新颜色，独立于通话控制。
(function () {
  const status = document.getElementById("status");
  const pill = status && status.closest(".status-pill");
  function statusState(text) {
    if (/失败|中断|断开|错误|超时|请重新连接/.test(text)) return "error";
    if (/正在|直驱中|播放|处理|建立|权限|Renderer/.test(text)) return "active";
    return "idle";
  }
  if (status && pill) {
    const sync = () => { pill.dataset.state = statusState(status.textContent || ""); };
    sync();
    new MutationObserver(sync).observe(status, {childList: true, characterData: true, subtree: true});
  }
  for (const row of document.querySelectorAll("[data-stage]")) {
    const cell = row.cells[1];
    if (!cell) continue;
    const sync = () => {
      const text = cell.textContent || "";
      row.dataset.state = /失败/.test(text) ? "failed"
        : /完成/.test(text) ? "complete"
        : /运行中/.test(text) ? "running"
        : /已停止/.test(text) ? "stopped" : "idle";
    };
    sync();
    new MutationObserver(sync).observe(cell, {childList: true, characterData: true, subtree: true});
  }
})();

const el = id => document.getElementById(id);
const themeMode = el("theme-mode");
const themeButtons = document.querySelectorAll("[data-theme-btn]");
function applyTheme(value) {
    const selected = value === "light" || value === "dark" ? value : "auto";
    if (selected === "auto") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = selected;
    if (themeMode) themeMode.value = selected;
    for (const button of themeButtons) {
        button.setAttribute("aria-pressed", String(button.dataset.themeBtn === selected));
    }
}
try {
    applyTheme(localStorage.getItem("studio.theme") || "auto");
} catch {
    applyTheme("auto");
}
function saveTheme(value) {
    applyTheme(value);
    try {
        localStorage.setItem("studio.theme", value);
    } catch {
        // Ignore storage errors when browser storage is disabled.
    }
}
themeMode?.addEventListener("change", () => saveTheme(themeMode.value));
for (const button of themeButtons) {
    button.addEventListener("click", () => saveTheme(button.dataset.themeBtn));
}

const demo = await request("/api/demo").catch(() => ({}));
const mode = el("demo-mode");
const modeIntro = el("mode-intro");
const conversationIntro = modeIntro.textContent;
const modeButtons = document.querySelectorAll("[data-mode-btn]");
const ttsOptions = el("tts-options");
const avatarPanel = el("avatar-panel");
const avatarSelect = el("avatar-select");
const avatarForm = el("avatar-form");
const avatars = { ready: false, uploading: false };
const availableTts = new Set(demo.tts_engines ?? ["melo"]);
for (const input of ttsOptions.querySelectorAll("input")) {
    input.closest("label").hidden = !availableTts.has(input.value);
}
let isDirectMode = new URLSearchParams(location.search).get("mode") === "direct";
mode.value = isDirectMode ? "direct" : "conversation";
if (demo.mode_picker) el("demo-modes").hidden = false;
function syncModeButtons() {
    for (const button of modeButtons) {
        button.setAttribute("aria-pressed", String(button.dataset.modeBtn === mode.value));
        button.disabled = mode.disabled;
    }
}
for (const button of modeButtons) {
    button.addEventListener("click", () => {
        if (mode.disabled || mode.value === button.dataset.modeBtn) return;
        mode.value = button.dataset.modeBtn;
        mode.dispatchEvent(new Event("change"));
    });
}

function showMode() {
    const avatar = isDirectMode || demo.mode_picker;
    modeIntro.textContent = isDirectMode ? "戴耳机后开麦，听原声回传。" : conversationIntro;
    el("video").muted = !avatar;
    el("audio").hidden = avatar;
    ttsOptions.hidden = isDirectMode || availableTts.size < 2;
    syncAvatarControls();
    for (const section of document.querySelectorAll("[data-conversation]")) section.hidden = isDirectMode;
    syncModeButtons();
}

function syncAvatarControls() {
    avatarPanel.hidden = !avatars.ready || !(isDirectMode || demo.avatar_reply);
    avatarSelect.disabled = mode.disabled || avatars.uploading;
    el("avatar-fields").disabled = mode.disabled || avatars.uploading;
}

async function loadAvatars() {
    if (!demo.avatar_renderer) return;
    try {
        const catalog = await request("/api/avatars");
        for (const {id, name} of catalog.avatars) avatarSelect.add(new Option(name, id));
        el("avatar-upload").hidden = !catalog.upload;
        avatars.ready = true;
        syncAvatarControls();
    } catch {
        // 模拟或旧版 Renderer 可以继续使用默认头像。
    }
}

avatarForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (mode.disabled || avatars.uploading) return;
    const data = new FormData(avatarForm);
    const message = el("avatar-status");
    avatars.uploading = true;
    el("connect").disabled = el("sample-input").disabled = true;
    syncAvatarControls();
    message.textContent = "正在制作头像…";
    try {
        const response = await fetch(avatarForm.action, {method: "POST", body: data});
        if (!response.ok) throw new Error(await response.text());
        const {id, name} = await response.json();
        avatarSelect.add(new Option(name, id, false, true));
        avatarForm.reset();
        message.textContent = `已制作并选中「${name}」。`;
    } catch (error) {
        message.textContent = `制作失败。${error.message}`;
    } finally {
        avatars.uploading = false;
        el("connect").disabled = el("sample-input").disabled = false;
        syncAvatarControls();
    }
});

showMode();
void loadAvatars();
mode.addEventListener("change", () => {
    isDirectMode = mode.value === "direct";
    showMode();
});
const states = {waiting: "等待", running: "运行中", complete: "完成", failed: "失败", stopped: "已停止"};
const stages = document.querySelectorAll("[data-stage]");
const rtpRows = document.querySelectorAll("[data-rtp]");
// 按报告 ID 保存前次计数，用相邻快照差值计算近期丢包率
const previousReports = new Map();

// 单次连接持有的媒体资源和轮询状态。
const call = {
    peer: undefined,
    inputStream: undefined,
    sessionId: undefined,
    refreshTimer: undefined,
    refreshing: false,
};
const sample = {
    context: undefined,
    nextRound: undefined,
    ended: false,
};
const sampleRoundSeconds = 5;
const sampleRoundCount = 3;
// 保留最近八个格式合法的会话 ID，供抓包与日志下载使用
const diagnostics = { sessionIds: [], downloading: false };
try {
    const stored = JSON.parse(localStorage.getItem("studio.diagnostic.sessions") || "[]");
    if (Array.isArray(stored)) diagnostics.sessionIds = stored.filter(id => /^[0-9a-f]{32}$/.test(id)).slice(0, 8);
} catch {
    // 本地存储不可用时，仍可下载本次打开页面后建立的会话。
}

// 只有文本变化才更新 DOM，减少周期刷新时的重复写入
function write(element, text) {
    if (element.textContent !== text) element.textContent = text;
}

// 通过统一文本更新函数显示连接或处理状态
function status(text) {
    write(el("status"), text);
}

// 将有限毫秒值转为展示文字，缺失或无效值显示占位符
function millis(value) {
    return Number.isFinite(value) ? Math.round(value) + " ms" : "—";
}

// 统一 JSON 请求和错误转换，非成功响应保留服务端错误正文
async function request(path, method = "GET", data) {
    const response = await fetch(path, {
        method,
        headers: data ? {"Content-Type": "application/json"} : undefined,
        body: data ? JSON.stringify(data) : undefined
    });
    if (!response.ok) throw new Error(await response.text());
    return response.json();
}

// 麦克风上行优先使用远端报告的 fractionLost，接收流用累计计数差计算近期比例
function packetView(report, reports, direction) {
    const previous = previousReports.get(report.id);
    previousReports.set(report.id, report);
    let loss;
    if (direction === "mic" && Number.isFinite(report.fractionLost)) {
        loss = report.fractionLost;
    } else if (previous && Number.isFinite(previous.packetsReceived) && Number.isFinite(report.packetsReceived)
               && Number.isFinite(previous.packetsLost) && Number.isFinite(report.packetsLost)) {
        const received = report.packetsReceived - previous.packetsReceived;
        const lost = Math.max(0, report.packetsLost - previous.packetsLost);
        if (received >= 0 && received + lost > 0) loss = lost / (received + lost);
    }
    return {direction, kind: report.kind, codec: reports.get(report.codecId)?.mimeType,
        received: report.packetsReceived, lost: report.packetsLost, loss, jitterSeconds: report.jitter};
}

// 从 getStats 关联已选候选对、传输和编码，过滤 RTX 辅助流并汇总媒体统计
function browserStats(current, reports) {
    const transport = [...reports.values()].find(row => row.selectedCandidatePairId);
    const pair = reports.get(transport?.selectedCandidatePairId);
    const local = reports.get(pair?.localCandidateId);
    const remote = reports.get(pair?.remoteCandidateId);
    const streams = [...reports.values()]
        .filter(row => (row.type === "inbound-rtp" || (row.type === "remote-inbound-rtp" && row.kind === "audio"))
                       && Number.isFinite(row.packetsLost))
        .filter(row => !reports.get(row.codecId)?.mimeType.endsWith("/rtx"))
        .map(row => packetView(row, reports, row.type === "inbound-rtp" ? row.kind : "mic"));
    return {ice: current.iceConnectionState, dtls: transport?.dtlsState, localType: local?.candidateType,
        relayProtocol: local?.relayProtocol, remoteType: remote?.candidateType,
        rttSeconds: pair?.currentRoundTripTime, streams};
}

// 把服务端模块进度和浏览器传输统计渲染到页面，秒数在展示时转换为毫秒
function show(view, browser) {
    for (const row of stages) {
        const module = view.modules?.[row.dataset.stage];
        write(row.cells[1], states[module?.state] ?? states.waiting);
        write(row.cells[2], millis(module?.elapsed_ms));
    }
    write(el("asr-preview"), view.asr_preview || "—");
    write(el("reply-preview"), view.reply_preview || "—");
    const firstAudioAfterVoice = view.duration_ms?.after_voice_to_audio;
    const firstAudioAfterSubmit = view.duration_ms?.after_input_to_audio;
    write(el("first-audio"), Number.isFinite(firstAudioAfterVoice)
        ? "说完到服务端首帧音频 " + millis(firstAudioAfterVoice)
        : Number.isFinite(firstAudioAfterSubmit) ? "提交到服务端首帧音频 " + millis(firstAudioAfterSubmit) : "");
    const rtt = Number.isFinite(browser.rttSeconds) ? millis(browser.rttSeconds * 1000) : "—";
    const relay = browser.relayProtocol ? " · TURN/" + browser.relayProtocol.toUpperCase() : "";
    write(el("transport"), "ICE " + browser.ice + " · DTLS " + (browser.dtls ?? "—") + relay + " · RTT " + rtt);
    for (const row of rtpRows) {
        const stream = browser.streams.find(item => item.direction === row.dataset.rtp);
        write(row.cells[1], Number.isFinite(stream?.lost) ? String(stream.lost) : "—");
        write(row.cells[2], Number.isFinite(stream?.loss) ? (stream.loss * 100).toFixed(2) + "%" : "—");
        write(row.cells[3], Number.isFinite(stream?.jitterSeconds) ? millis(stream.jitterSeconds * 1000) : "—");
    }
}

// 去重并限制历史会话数量；localStorage 不可用时继续保留内存中的历史
function remember(identifier) {
    diagnostics.sessionIds = [identifier, ...diagnostics.sessionIds.filter(id => id !== identifier)].slice(0, 8);
    try {
        localStorage.setItem("studio.diagnostic.sessions", JSON.stringify(diagnostics.sessionIds));
    } catch {
        // 页面仍保留内存中的会话列表。
    }
}

// 生成会话抓包选择列表，标记当前连接并刷新下载状态
function showCaptureSessions() {
    const select = el("capture-sessions")
    const selected = select.value
    const options = diagnostics.sessionIds.map(id =>
        new Option((id === call.sessionId ? "当前连接 · " : "历史会话 · ") + id.slice(0, 8),
            id, false, id === selected))
    select.replaceChildren(...(options.length ? options : [new Option("暂无会话", "")]))
    select.disabled = !options.length
    updateCapture()
}

// 查询后台写入和可下载状态，忽略选择已变化时返回的旧请求结果
async function updateCapture() {
    const identifier = el("capture-sessions").value
    const button = el("capture-download")
    button.disabled = true
    button.textContent = identifier && identifier === call.sessionId
        ? "断开并下载" : "下载抓包和日志"
    if (!identifier) {
        write(el("capture-status"), "")
        return
    }
    try {
        const info = await request("/api/sessions/" + identifier + "/capture")
        if (identifier !== el("capture-sessions").value) return
        button.disabled = diagnostics.downloading || !(info.available || info.pending || identifier === call.sessionId)
        write(el("capture-status"), info.pending ? "诊断正在保存，请稍后下载" : "")
    } catch (error) {
        if (identifier === el("capture-sessions").value) write(el("capture-status"), error.message)
    }
}

// 当前连接先断开，再有界轮询后台写入完成，最后通过附件链接下载 ZIP
async function downloadCapture() {
    const identifier = el("capture-sessions").value
    if (!identifier || diagnostics.downloading) return
    diagnostics.downloading = true
    el("capture-download").disabled = true
    try {
        if (identifier === call.sessionId) await disconnect()
        write(el("capture-status"), "正在准备会话诊断")
        let info
        for (let attempt = 0; attempt < 100; attempt++) {
            info = await request("/api/sessions/" + identifier + "/capture")
            if (!info.pending) break
            await new Promise(resolve => setTimeout(resolve, 100))
        }
        if (!info.available) throw new Error(info.pending ? "诊断仍在保存，请稍后重试" : "该会话暂无已保存的诊断文件")
        const anchor = document.createElement("a")
        anchor.href = "/api/sessions/" + identifier + "/capture.zip"
        anchor.download = "studio-" + identifier + ".zip"
        document.body.append(anchor)
        anchor.click()
        anchor.remove()
        write(el("capture-status"), "已请求下载会话诊断 ZIP")
    } catch (error) {
        write(el("capture-status"), "下载失败：" + error.message)
    } finally {
        diagnostics.downloading = false
        el("capture-download").disabled = false
    }
}

// 避免重叠轮询，并发获取轮次和浏览器统计；连接已更换时丢弃旧响应
async function refresh() {
    if (!call.sessionId || call.refreshing) return;
    const current = call.peer;
    const identifier = call.sessionId;
    call.refreshing = true;
    try {
        const [view, reports] = await Promise.all([
            request("/api/sessions/" + identifier + "/trace"), current.getStats()
        ]);
        if (current !== call.peer) return;
        const browser = browserStats(current, reports);
        show(view, browser);
        if (current.connectionState === "connected") sample.nextRound?.(view);
        if (isDirectMode && current.connectionState === "connected") {
            if (view.state === "failed" || view.state === "closed") status("Renderer 已断开，请重新连接");
            else if (view.state === "recovering") status("正在恢复口型渲染");
            else if (sample.ended) status("示例录音输入结束");
            else if (!sample.context && !view.input_ready) status("正在准备麦克风");
            else if (!sample.context && view.pairs) status("原声直驱中，可以说话");
            else status(view.pairs ? "原声直驱中" : "等待 Renderer 首帧");
        } else if (view.capture_ended) status(sample.context ? "示例录音输入已停止" : "麦克风已停止，请重新连接");
        else if (current.connectionState === "connected") {
            if (view.status === "failed") status("本轮失败，等待下一句");
            else if (view.busy && view.status === "recording") status("正在听");
            else if (view.busy && view.status === "processing") status("正在处理");
            else if (view.busy && view.status === "playing") status("正在播放");
            else status(sample.context ? (sample.ended ? "示例录音输入结束" : "正在输入示例录音") : "等待说话");
        }
    } catch (error) {
        if (current === call.peer) status("状态更新失败 " + error.message);
    } finally {
        call.refreshing = false;
    }
}

// 采用完整 SDP 交换，等待 ICE 收集结束；超时或完成都会清理监听器和定时器
async function gatherIce(connection) {
    if (connection.iceGatheringState === "complete") return;
    await new Promise((resolve, reject) => {
        const deadline = setTimeout(() => finish(new Error("ICE 收集超时")), 12000);
        function changed() {
            if (connection.iceGatheringState === "complete") finish();
        }
        function finish(error) {
            clearTimeout(deadline);
            connection.removeEventListener("icegatheringstatechange", changed);
            if (error) reject(error);
            else resolve();
        }
        connection.addEventListener("icegatheringstatechange", changed);
    });
}

// 先释放音频输入，再通知服务端关闭会话和刷新诊断列表。
async function disconnect() {
    const previous = call.sessionId;
    call.sessionId = undefined;
    clearInterval(call.refreshTimer);
    call.refreshTimer = undefined;
    const old = call.peer;
    call.peer = undefined;
    old?.close();
    call.inputStream?.getTracks().forEach(track => track.stop());
    call.inputStream = undefined;
    const context = sample.context;
    sample.context = undefined;
    sample.nextRound = undefined;
    sample.ended = false;
    el("audio").srcObject = el("video").srcObject = null;
    await context?.close();
    el("connect").disabled = false;
    el("sample-input").disabled = false;
    mode.disabled = false;
    syncModeButtons();
    syncAvatarControls();
    el("disconnect").disabled = true;
    el("uplink-loss-controls").disabled = false
    ttsOptions.disabled = false;
    showCaptureSessions()
    if (previous) {
        await request("/api/sessions/" + previous, "DELETE");
        await updateCapture()
    }
}

// 麦克风和示例录音共用同一个 WebRTC 信令和音轨入口。
async function connect(sampleMode) {
    if (avatars.uploading) return;
    el("connect").disabled = true;
    el("sample-input").disabled = true;
    mode.disabled = true;
    syncModeButtons();
    syncAvatarControls();
    el("uplink-loss-controls").disabled = true
    ttsOptions.disabled = true;
    previousReports.clear();
    try {
        // startSample 保留一个延迟启动示例录音的函数，等 WebRTC 建连成功后再调用
        let startSample;
        if (sampleMode) {
            status("正在加载示例录音");
            // AudioContext 负责在浏览器内解码与播放音频，采样率设置为48kHz
            const context = new AudioContext({sampleRate: 48000});
            sample.context = context;
            await context.resume();
            // 直驱录音可以原地替换，每次点击都读取当前文件。
            const response = await fetch(`/samples/${sampleMode}.mp3`,
                sampleMode === "direct" ? {cache: "no-store"} : undefined);
            if (!response.ok) throw new Error("无法加载示例录音");
            // 将 MP3 的二进制数据解码成 PCM，并建立 WebRTC 可以使用的虚拟音频流
            const pcm = await context.decodeAudioData(await response.arrayBuffer());
            const destination = context.createMediaStreamDestination();
            call.inputStream = destination.stream;
            // 录音结束后仍持续送静音，直到断开，给 FunASR 足够时间判定句尾。
            const silence = context.createConstantSource();
            silence.offset.value = 0;
            silence.connect(destination);
            silence.start();
            let offset = 0;
            // 普通对话示例包含三个5秒段，通过服务端轮次状态依次播放
            const multiRound = sampleMode === "conversation"
                && Math.abs(pcm.duration - sampleRoundSeconds * sampleRoundCount) < 0.04;
            const play = (delay) => {
                const source = context.createBufferSource();
                source.buffer = pcm;
                source.connect(destination);
                const remaining = pcm.duration - offset;
                // 对话 MP3 每五秒一段，段内留静音供 FunASR 提交。
                const duration = multiRound && remaining > sampleRoundSeconds + 0.04 ? sampleRoundSeconds : remaining;
                // 指定开始时间、录音内偏移量及播放时长；offset 是已经安排播放的秒数
                source.start(context.currentTime + delay, offset, duration);
                offset += duration;
                if (offset >= pcm.duration) {
                    source.onended = () => {
                        if (sample.context === context) sample.ended = true;
                    };
                }
            };
            startSample = () => {
                play(1.5);
                if (!multiRound) return;
                let previousTurn;
                // 每次页面轮询拿到最新轮次后，仅在上轮完成或失败、当前空闲时播放下一段
                sample.nextRound = (view) => {
                    if (offset >= pcm.duration || view.busy || !view.turn || view.turn === previousTurn
                        || !["complete", "failed"].includes(view.status)) return;
                    previousTurn = view.turn;
                    play(0.6);
                };
            };
        } else {
            // 麦克风权限通常要求安全上下文，例如 HTTPS 或本机 localhost
            if (!navigator.mediaDevices?.getUserMedia) throw new Error("请使用本机地址或 HTTPS 访问麦克风");
            status("等待麦克风权限");
            // 浏览器采集持续音频，同时请求回声消除、降噪与自动增益，由服务端 FunASR 判断句尾
            call.inputStream = await navigator.mediaDevices.getUserMedia({
                audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true}
            });
        }
        // 从后端取得 ICE 配置（例如 STUN/TURN），为 WebRTC 寻找可用网络路径
        const config = await request("/api/ice");
        const current = new RTCPeerConnection(config);
        const avatarMedia = isDirectMode || demo.mode_picker ? new MediaStream() : null;
        call.peer = current;
        // 把麦克风或示例录音的音轨加入连接；视频设为 recvonly，仅接收服务端的数字人画面
        current.addTrack(call.inputStream.getAudioTracks()[0], call.inputStream);
        const videoTransceiver = current.addTransceiver("video", {direction: "recvonly"})
        const audioCodec = el("audio-codec").value
        const videoCodec = el("video-codec").value
        // 用户指定编码时过滤浏览器能力列表，同时保留相匹配的修复能力
        if (audioCodec !== "auto") {
            current.getTransceivers().find(t => t.sender.track?.kind === "audio").setCodecPreferences(
                RTCRtpSender.getCapabilities("audio").codecs.filter(c => c.mimeType.toLowerCase() === ("audio/" + audioCodec).toLowerCase() || (audioCodec === "opus" && c.mimeType.toLowerCase() === "audio/red")))
        }
        if (videoCodec !== "auto") {
            videoTransceiver.setCodecPreferences(RTCRtpReceiver.getCapabilities("video").codecs.filter(
                c => c.mimeType === "video/" + videoCodec || ["video/rtx","video/red","video/ulpfec","video/flexfec-03"].includes(c.mimeType)))
        }
        // 远端 track 事件交付接收到的音轨或视频轨，将它们设置到页面播放器
        current.addEventListener("track", ({track}) => {
            if (avatarMedia) {
                avatarMedia.addTrack(track);
                el("video").srcObject = avatarMedia;
            } else {
                el(track.kind).srcObject = new MediaStream([track]);
            }
        });
        current.addEventListener("connectionstatechange", () => {
            // 忽略过去连接的异步事件，防止旧连接改变当前页面状态
            if (current !== call.peer) return;
            // 示例录音只有在 WebRTC 已连接后才启动，且最多启动一次
            if (current.connectionState === "connected" && startSample) {
                startSample();
                startSample = undefined;
            }
            if (["failed", "disconnected"].includes(current.connectionState)) {
                status("WebRTC 连接中断，可断开后重试");
            }
            refresh();
        });
        status("正在建立 WebRTC 连接");
        // 生成 SDP Offer 并设置本地描述，其中包含本方音视频能力与传输信息
        await current.setLocalDescription(await current.createOffer());
        // 等待 ICE 候选收集结束，采用一次性完整 SDP 交换
        await gatherIce(current);
        const {type, sdp} = current.localDescription;
        // 上行丢包模拟参数只用于测试不同网络条件下的音频恢复效果
        const uplinkLoss = {
            mode: el("uplink-loss-mode").value,
            target: el("loss-target").value,
            percent: Number(el("uplink-loss-percent").value),
            burst_length: Number(el("uplink-loss-burst").value)
        }
        // 按页面所选修复模式构造 RED、FEC 和 TWCC 协商选项
        const repairMode = el("rtp-repair").value
        const rtpRepair = {video_fec: repairMode, audio_red: repairMode !== "off", twcc: repairMode !== "off"}
        // 调用核心信令接口创建 Studio 会话，同时传入原声直驱或对话模式、模型音色及头像选择
        const answer = await request("/api/rtc", "POST", {type, sdp,
            mode: isDirectMode ? "direct" : "conversation", uplink_loss: uplinkLoss, rtp_repair: rtpRepair,
            tts_engine: ttsOptions.querySelector(":checked").value,
            avatar: avatarPanel.hidden ? "" : avatarSelect.value})
        // 由服务器返回会话 ID，之后通过该 ID 查询诊断并在断开时回收会话
        call.sessionId = answer.session;
        remember(call.sessionId);
        showCaptureSessions()
        el("capture-sessions").value = call.sessionId
        updateCapture()
        // 设置远端 SDP Answer 后，浏览器可以继续建立媒体传输
        await current.setRemoteDescription({type: answer.type, sdp: answer.sdp});
        el("disconnect").disabled = false;
        // 每400毫秒轮询一次服务端轮次及浏览器 RTP 统计
        call.refreshTimer = setInterval(refresh, 400);
        await refresh();
    } catch (error) {
        // 任何建连步骤失败都调用统一清理流程，回收已经申请的媒体资源
        await disconnect().catch(() => {});
        status(error.message);
    }
}

el("connect").addEventListener("click", () => connect());
el("sample-input").addEventListener("click", () => connect(isDirectMode ? "direct" : "conversation"));

el("disconnect").addEventListener("click", () => {
    disconnect().then(() => status("已断开")).catch(error => status(error.message));
});
el("capture-sessions").addEventListener("change", updateCapture)
el("capture-download").addEventListener("click", downloadCapture)
showCaptureSessions()
// 离开页面时尝试用 keepalive 请求回收服务端会话，不阻塞页面退出
window.addEventListener("pagehide", () => {
    if (call.sessionId) fetch("/api/sessions/" + call.sessionId, {method: "DELETE", keepalive: true}).catch(() => {});
});
