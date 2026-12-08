// 浏览器交互入口：维护一条当前 WebRTC 连接，并展示服务端轮次诊断与浏览器 RTP 统计
// 所有新注释都独立成行，现有语句与响应字段保持原样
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
const modeButtons = document.querySelectorAll("[data-mode-btn]");
let direct = Boolean(demo.mode_picker) || new URLSearchParams(location.search).get("mode") === "direct";
mode.value = direct ? "direct" : "conversation";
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
    const avatar = direct || demo.mode_picker;
    document.title = avatar ? "xavatar Studio 数字人 Demo" : "xavatar Studio 联调演示";
    el("page-title").textContent = document.title;
    el("mode-intro").textContent = direct ? "戴上耳机后连接麦克风，观察口型并听原声回传。"
        : "连接麦克风后直接说话。停顿时页面自动提交这一句，回复播完后继续听。";
    el("controls-title").textContent = direct ? "原声直驱" : "实时对话";
    el("media-label").textContent = direct ? "Wav2Lip · 麦克风原声"
        : avatar ? "Wav2Lip · 合成回复" : "默认循环视频 · 实时合成音频";
    el("video").setAttribute("aria-label", avatar ? "头像与语音回传" : "默认循环视频");
    el("video").toggleAttribute("data-direct", avatar);
    el("video").controls = avatar;
    el("video").muted = !avatar;
    el("audio").hidden = avatar;
    for (const section of document.querySelectorAll("[data-conversation]")) section.hidden = direct;
    syncModeButtons();
}

syncModeButtons();

if (direct || demo.mode_picker) showMode();
mode.addEventListener("change", () => {
    direct = mode.value === "direct";
    showMode();
});
const states = {waiting: "等待", running: "运行中", complete: "完成", failed: "失败", stopped: "已停止"};
const turns = {recording: "正在听", processing: "正在处理", playing: "正在播放", complete: "完成",
    cancelled: "已取消", failed: "本轮失败"};
const stages = document.querySelectorAll("[data-stage]");
const rtpRows = document.querySelectorAll("[data-rtp]");
// 按报告 ID 保存前次计数，用相邻快照差值计算近期丢包率
const previousReports = new Map();

let peer, microphone, session, timer, latest;
// 历史记录按会话分组；本地存储只保存最近八个格式合法的会话 ID
const histories = new Map();
let rememberedSessions = [];
try {
    const stored = JSON.parse(localStorage.getItem("studio.diagnostic.sessions") || "[]");
    if (Array.isArray(stored)) rememberedSessions = stored.filter(id => /^[0-9a-f]{32}$/.test(id)).slice(0, 8);
} catch {
    // The current session can still be exported when browser storage is unavailable.
}
let lastSavedTurn;
let refreshing = false;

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
    const firstAudio = view.duration_ms?.after_voice_to_audio;
    write(el("first-audio"), Number.isFinite(firstAudio) ? "说完到服务端首帧音频 " + millis(firstAudio) : "");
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

// 按所选会话和轮次构造 JSON 下载链接，无记录时隐藏入口
function updateExport() {
    const id = el("turns").value;
    const anchor = el("export");
    anchor.hidden = !id;
    if (!anchor.hidden) {
        const [sessionId, turnId] = id.split("/");
        anchor.href = "/api/sessions/" + sessionId + "/turns/" + turnId;
    }
}

// 合并已记住会话的轮次，按时间倒序显示最近三十条并保留可用选择
function showHistory() {
    const select = el("turns");
    const selected = select.value;
    const options = [...histories.values()].flat()
        .sort((a, b) => b.started_utc_ms - a.started_utc_ms).slice(0, 30)
        .map(record => {
            const key = record.session + "/" + record.turn;
            return new Option(new Date(record.started_utc_ms).toLocaleString() + " · " +
                (turns[record.status] ?? record.status) + " · " + record.turn.slice(0, 8), key, false, key === selected);
        });
    select.replaceChildren(...(options.length ? options : [new Option("暂无记录", "")]));
    select.disabled = !options.length;
    updateExport();
}

// 异步取回指定会话轮次，仅在该会话仍被记住时更新页面
async function loadHistory(identifier) {
    const records = await request("/api/sessions/" + identifier + "/turns");
    if (rememberedSessions.includes(identifier)) {
        histories.set(identifier, records.map(record => ({...record, session: identifier})));
        showHistory();
    }
}

// 去重并限制历史会话数量；localStorage 不可用时继续保留内存中的历史
function remember(identifier) {
    rememberedSessions = [identifier, ...rememberedSessions.filter(id => id !== identifier)].slice(0, 8);
    for (const id of histories.keys()) {
        if (!rememberedSessions.includes(id)) histories.delete(id);
    }
    try {
        localStorage.setItem("studio.diagnostic.sessions", JSON.stringify(rememberedSessions));
    } catch {
        // Keep the in-memory history available even if storage is disabled.
    }
}

let captureDownloading = false

// 生成会话抓包选择列表，标记当前连接并刷新下载状态
function showCaptureSessions() {
    const select = el("capture-sessions")
    const selected = select.value
    const options = rememberedSessions.map(id =>
        new Option((id === session ? "当前连接 · " : "历史会话 · ") + id.slice(0, 8),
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
    button.textContent = identifier && identifier === session
        ? "断开并下载会话抓包和日志" : "下载会话抓包和日志"
    if (!identifier) return
    try {
        const info = await request("/api/sessions/" + identifier + "/capture")
        if (identifier !== el("capture-sessions").value) return
        button.disabled = captureDownloading || !(info.available || info.pending || identifier === session)
        write(el("capture-status"), info.active ? "下载时会先断开当前连接，等待诊断保存完成"
            : info.pending ? "诊断正在保存，请稍后下载"
            : info.available ? (info.capture ? "抓包已保存，可下载完整会话诊断" : "可下载轮次日志；该会话未生成抓包")
            : "该会话暂无已保存的诊断文件")
    } catch (error) {
        if (identifier === el("capture-sessions").value) write(el("capture-status"), error.message)
    }
}

// 当前连接先断开，再有界轮询后台写入完成，最后通过附件链接下载 ZIP
async function downloadCapture() {
    const identifier = el("capture-sessions").value
    if (!identifier || captureDownloading) return
    captureDownloading = true
    el("capture-download").disabled = true
    try {
        if (identifier === session) await disconnect()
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
        captureDownloading = false
        el("capture-download").disabled = false
    }
}

// 避免重叠轮询，并发获取轮次和浏览器统计；连接已更换时丢弃旧响应
async function refresh() {
    if (!session || refreshing) return;
    const current = peer;
    const identifier = session;
    refreshing = true;
    try {
        const [view, reports] = await Promise.all([
            request("/api/sessions/" + identifier + "/trace"), current.getStats()
        ]);
        if (current !== peer) return;
        const browser = browserStats(current, reports);
        latest = {...view, browser};
        show(view, browser);
        el("trace").textContent = JSON.stringify(latest, null, 2);
        if (direct && current.connectionState === "connected") {
            if (view.state === "failed" || view.state === "closed") status("Renderer 已断开，请重新连接");
            else status(view.pairs ? "原声直驱中" : "等待 Renderer 首帧");
        } else if (view.capture_ended) status("麦克风已停止，请重新连接");
        else if (current.connectionState === "connected") {
            if (view.status === "failed") status("本轮失败，等待下一句。详情见诊断。");
            else if (view.busy && view.status === "recording") status("正在听");
            else if (view.busy && view.status === "processing") status("正在处理");
            else if (view.busy && view.status === "playing") status("正在播放");
            else status("等待说话");
        }
        if (view.saved_turn && lastSavedTurn !== view.saved_turn) {
            await loadHistory(identifier);
            if (current === peer) lastSavedTurn = view.saved_turn;
        }
    } catch (error) {
        if (current === peer) status("诊断更新失败 " + error.message);
    } finally {
        refreshing = false;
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

// 先清空当前连接引用并释放麦克风，再通知服务端关闭会话和刷新诊断列表
async function disconnect() {
    const previous = session;
    session = undefined;
    clearInterval(timer);
    const old = peer;
    peer = undefined;
    old?.close();
    microphone?.getTracks().forEach(track => track.stop());
    microphone = undefined;
    el("audio").srcObject = el("video").srcObject = null;
    el("connect").disabled = false;
    mode.disabled = false;
    syncModeButtons();
    el("disconnect").disabled = true;
    el("uplink-loss-controls").disabled = false
    showCaptureSessions()
    if (previous) {
        await request("/api/sessions/" + previous, "DELETE");
        await loadHistory(previous);
        await updateCapture()
    }
}

// 连接入口：申请麦克风、选择编码、收集 ICE、发送 Offer 并应用 Answer
// 新建连接会锁定弱网控件，本次参数随 Offer 一次提交，成功后每 400 ms 更新状态
el("connect").addEventListener("click", async () => {
    el("connect").disabled = true;
    mode.disabled = true;
    syncModeButtons();
    el("uplink-loss-controls").disabled = true
    el("trace").textContent = "";
    lastSavedTurn = undefined;
    previousReports.clear();
    try {
        if (!navigator.mediaDevices?.getUserMedia) throw new Error("请使用本机地址或 HTTPS 访问麦克风");
        status("等待麦克风权限");
        microphone = await navigator.mediaDevices.getUserMedia({
            audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true}
        });
        const config = await request("/api/ice");
        const current = new RTCPeerConnection(config);
        const avatarMedia = direct || demo.mode_picker ? new MediaStream() : null;
        peer = current;
        current.addTrack(microphone.getAudioTracks()[0], microphone);
        const videoTransceiver = current.addTransceiver("video", {direction: "recvonly"})
        const audioCodec = el("audio-codec").value
        const videoCodec = el("video-codec").value
        if (audioCodec !== "auto") {
            current.getTransceivers().find(t => t.sender.track?.kind === "audio").setCodecPreferences(
                RTCRtpSender.getCapabilities("audio").codecs.filter(c => c.mimeType.toLowerCase() === ("audio/" + audioCodec).toLowerCase() || (audioCodec === "opus" && c.mimeType.toLowerCase() === "audio/red")))
        }
        if (videoCodec !== "auto") {
            videoTransceiver.setCodecPreferences(RTCRtpReceiver.getCapabilities("video").codecs.filter(
                c => c.mimeType === "video/" + videoCodec || ["video/rtx","video/red","video/ulpfec","video/flexfec-03"].includes(c.mimeType)))
        }
        current.addEventListener("track", ({track}) => {
            if (avatarMedia) {
                avatarMedia.addTrack(track);
                el("video").srcObject = avatarMedia;
            } else {
                el(track.kind).srcObject = new MediaStream([track]);
            }
        });
        current.addEventListener("connectionstatechange", () => {
            if (current !== peer) return;
            if (["failed", "disconnected"].includes(current.connectionState)) {
                status("WebRTC 连接中断，可断开后重试");
            }
            refresh();
        });
        status("正在建立 WebRTC 连接");
        await current.setLocalDescription(await current.createOffer());
        await gatherIce(current);
        const {type, sdp} = current.localDescription;
        const uplinkLoss = {
            mode: el("uplink-loss-mode").value,
            target: el("loss-target").value,
            percent: Number(el("uplink-loss-percent").value),
            burst_length: Number(el("uplink-loss-burst").value)
        }
        const repairMode = el("rtp-repair").value
        const rtpRepair = {video_fec: repairMode, audio_red: repairMode !== "off", twcc: repairMode !== "off"}
        const answer = await request("/api/rtc", "POST", {type, sdp,
            mode: direct ? "direct" : "conversation", auto: !direct, uplink_loss: uplinkLoss, rtp_repair: rtpRepair})
        session = answer.session;
        remember(session);
        showCaptureSessions()
        el("capture-sessions").value = session
        updateCapture()
        await current.setRemoteDescription({type: answer.type, sdp: answer.sdp});
        el("disconnect").disabled = false;
        showHistory();
        timer = setInterval(refresh, 400);
        await refresh();
    } catch (error) {
        await disconnect().catch(() => {});
        status(error.message);
    }
});

el("disconnect").addEventListener("click", () => {
    disconnect().then(() => status("已断开")).catch(error => status(error.message));
});
el("turns").addEventListener("change", updateExport);
el("capture-sessions").addEventListener("change", updateCapture)
el("capture-download").addEventListener("click", downloadCapture)
showCaptureSessions()
Promise.allSettled(rememberedSessions.map(loadHistory));
// 离开页面时尝试用 keepalive 请求回收服务端会话，不阻塞页面退出
window.addEventListener("pagehide", () => {
    if (session) fetch("/api/sessions/" + session, {method: "DELETE", keepalive: true}).catch(() => {});
});
