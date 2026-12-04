const el = id => document.getElementById(id);
const states = {waiting: "等待", running: "运行中", complete: "完成", failed: "失败", stopped: "已停止"};
const turns = {recording: "正在听", processing: "正在处理", playing: "正在播放", complete: "完成",
    cancelled: "已取消", failed: "本轮失败"};
const stages = document.querySelectorAll("[data-stage]");
const rtpRows = document.querySelectorAll("[data-rtp]");
const previousReports = new Map();

let peer, microphone, session, timer, latest;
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

function write(element, text) {
    if (element.textContent !== text) element.textContent = text;
}

function status(text) {
    write(el("status"), text);
}

function millis(value) {
    return Number.isFinite(value) ? Math.round(value) + " ms" : "—";
}

async function request(path, method = "GET", data) {
    const response = await fetch(path, {
        method,
        headers: data ? {"Content-Type": "application/json"} : undefined,
        body: data ? JSON.stringify(data) : undefined
    });
    if (!response.ok) throw new Error(await response.text());
    return response.json();
}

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

function updateExport() {
    const id = el("turns").value;
    const anchor = el("export");
    anchor.hidden = !id;
    if (!anchor.hidden) {
        const [sessionId, turnId] = id.split("/");
        anchor.href = "/api/sessions/" + sessionId + "/turns/" + turnId;
    }
}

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

async function loadHistory(identifier) {
    const records = await request("/api/sessions/" + identifier + "/turns");
    if (rememberedSessions.includes(identifier)) {
        histories.set(identifier, records.map(record => ({...record, session: identifier})));
        showHistory();
    }
}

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
        if (view.capture_ended) status("麦克风已停止，请重新连接");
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
    el("disconnect").disabled = true;
    if (previous) {
        await request("/api/sessions/" + previous, "DELETE");
        await loadHistory(previous);
    }
}

el("connect").addEventListener("click", async () => {
    el("connect").disabled = true;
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
        peer = current;
        current.addTrack(microphone.getAudioTracks()[0], microphone);
        current.addTransceiver("video", {direction: "recvonly"});
        current.addEventListener("track", ({track}) => {
            el(track.kind).srcObject = new MediaStream([track]);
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
        const answer = await request("/api/rtc", "POST", {type, sdp, auto: true});
        session = answer.session;
        remember(session);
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
Promise.allSettled(rememberedSessions.map(loadHistory));
window.addEventListener("pagehide", () => {
    if (session) fetch("/api/sessions/" + session, {method: "DELETE", keepalive: true}).catch(() => {});
});
