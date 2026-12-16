// 浏览器弱网集成测试：启动独立 Chrome 配置，使用录音夹具模拟麦克风
// 通过 CDP 驱动真实页面和 getStats，需已有演示服务、音频夹具及可运行的 Chrome
const fs = require("node:fs")
const path = require("node:path")
const os = require("node:os")
const {spawn} = require("node:child_process")

const root = path.resolve(__dirname, "../..")
const baseUrl = process.env.STUDIO_TEST_URL || "http://127.0.0.1:29400/"
const baseline = process.env.RTP_BASELINE === "1"
// 环境开关选择编码对比、纠错组合或 PCMA 专项；未设置时运行默认音频丢包场景
const comparison = process.env.CODEC_COMPARISON === "1"
const repairTests = process.env.REPAIR_TESTS === "1"
const pcmaTest = process.env.PCMA_REPAIR_TEST === "1"
const profile = fs.mkdtempSync(path.join(os.tmpdir(), "avastack-opus-"))
const input = path.join(profile, "speech.wav")
fs.copyFileSync(path.join(root, baseline ? "tests/fixtures/smoke-input.wav" : ".local/weaknet/browser-input.wav"), input)
const chrome = process.env.CHROME_EXE || "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"
// 为测试启用无头 Chrome 和假设备输入，使用临时用户目录隔离日常浏览器状态
const child = spawn(chrome, [
    "--headless=new", "--no-first-run", "--disable-extensions", "--disable-background-networking", "--mute-audio",
    "--remote-debugging-port=0", "--user-data-dir=" + profile,
    "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
    "--use-file-for-fake-audio-capture=" + input,
    "--autoplay-policy=no-user-gesture-required", baseUrl
], {windowsHide: true, stdio: "ignore"})
const delay = ms => new Promise(resolve => setTimeout(resolve, ms))
const results = []
let ws
let sequence = 0
// 用请求 ID 关联 CDP 响应，各命令带超时避免测试永久等待
const pending = new Map()
// 发送一条 CDP 请求，响应到达后由 onmessage 解除对应等待
function call(method, params = {}) {
    return new Promise((resolve, reject) => {
        const id = ++sequence
        const timer = setTimeout(() => {pending.delete(id); reject(new Error(method + " timed out"))}, 15000)
        pending.set(id, {resolve, reject, timer})
        ws.send(JSON.stringify({id, method, params}))
    })
}
// 在页面上下文执行表达式，只取可序列化返回值并传播页面异常
async function evaluate(expression, awaitPromise = false) {
    const result = await call("Runtime.evaluate", {expression, returnByValue: true, awaitPromise})
    if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails))
    return result.result.value
}
// 按间隔重试页面条件，超过截止时间后明确失败
async function until(expression, timeout = 15000) {
    const deadline = Date.now() + timeout
    while (Date.now() < deadline) {
        const result = await evaluate(expression, true)
        if (result) return result
        await delay(150)
    }
    const status = await evaluate('document.querySelector("#status")?.textContent')
    throw new Error("Browser condition timed out (" + status + "): " + expression)
}
// 等待调试端口、连接页面并安装观测脚本，逐场景收集浏览器与服务端结果
async function main() {
    const portFile = path.join(profile, "DevToolsActivePort")
    // Windows 上 Chrome 创建端口文件后可能仍持有写锁，等两行都写好再连接。
    let port
    for (let attempt = 0; attempt < 150; attempt++) {
        try {
            const [number, endpoint] = fs.readFileSync(portFile, "utf8").split(/\r?\n/)
            if (/^\d+$/.test(number) && endpoint) {
                port = number
                break
            }
        } catch (error) {
            if (!["ENOENT", "EBUSY"].includes(error.code)) throw error
        }
        await delay(100)
    }
    if (!port) throw new Error("Chrome debugging port not ready")
    const targets = await (await fetch("http://127.0.0.1:" + port + "/json/list")).json()
    ws = new WebSocket(targets.find(target => target.type === "page").webSocketDebuggerUrl)
    await new Promise((resolve, reject) => {ws.onopen = resolve; ws.onerror = reject})
    ws.onmessage = message => {
        const data = JSON.parse(message.data)
        const item = pending.get(data.id)
        if (!item) return
        pending.delete(data.id)
        clearTimeout(item.timer)
        if (data.error) item.reject(new Error(JSON.stringify(data.error)))
        else item.resolve(data.result)
    }
    await call("Page.enable")
    await call("Page.addScriptToEvaluateOnNewDocument", {source: `
        window.addEventListener("DOMContentLoaded", () => {
            window.__rtpTestReady = true
            const video = document.querySelector("#video")
            const record = (time, metadata) => {
                if (metadata.rtpTimestamp !== undefined) (window.__renderedRtp ||= []).push(metadata.rtpTimestamp)
                if (window.__frameTimes) window.__frameTimes.push(time)
                video.requestVideoFrameCallback(record)
            }
            video.requestVideoFrameCallback(record)
        })
        const NativePeer = window.RTCPeerConnection
        window.RTCPeerConnection = class extends NativePeer {
            constructor(config) {super(config); window.__testPeer = this}
            addTrack(...args) {
                const sender = super.addTrack(...args)
                if (window.__pcmaH264) this.getTransceivers().find(t => t.sender === sender)
                    .setCodecPreferences(RTCRtpSender.getCapabilities("audio").codecs.filter(c => c.mimeType === "audio/PCMA"))
                return sender
            }
            addTransceiver(kind, options) {
                const transceiver = super.addTransceiver(kind, options)
                if (window.__pcmaH264 && kind === "video") transceiver.setCodecPreferences(
                    RTCRtpSender.getCapabilities("video").codecs.filter(c => ["video/H264", "video/rtx"].includes(c.mimeType)))
                return transceiver
            }
        }
    `})
    await call("Page.reload")
    await until('window.__rtpTestReady && document.readyState === "complete" && !!document.querySelector("#uplink-loss-mode")')
    // 按开关构造固定场景矩阵，使编解码和修复能力对比可复现
    const scenarios = baseline
        ? [
            ...[0, 5, 10, 20, 30].map(percent => ({mode: percent ? "random" : "off", percent})),
            ...[2, 3, 4, 5].map(burst => ({mode: "burst", percent: 20, burst})),
            {mode: "off", percent: 0, repair: "auto"},
            {mode: "random", percent: 20, repair: "auto"},
            {mode: "burst", percent: 20, burst: 5, repair: "auto"},
            {mode: "off", percent: 0, target: "video", bandwidth: true, seconds: 12}
        ].map(s => ({audio: "opus", video: "H264", target: "all", repair: "off", seconds: 8, ...s}))
        : pcmaTest
        ? [{mode:"burst",seconds:8,audio:"PCMA",video:"H264",target:"all",repair:"flexfec"}]
        : repairTests
        ? [{mode:"random",seconds:12,audio:"opus",video:"VP8",target:"all",repair:"off"},
           {mode:"random",seconds:12,audio:"opus",video:"VP8",target:"all",repair:"ulpfec"},
           {mode:"burst",seconds:12,audio:"opus",video:"VP8",target:"all",repair:"flexfec"},
           {mode:"random",seconds:12,audio:"opus",video:"H264",target:"all",repair:"flexfec"}]
        : comparison
        ? ["random", "burst"].flatMap(mode => [
            {mode, seconds: 12, audio: "opus", video: "VP8", target: "all"},
            {mode, seconds: 12, audio: "PCMA", video: "H264", target: "all"}])
        : [{mode: "random", seconds: 22, pcmaH264: false},
           {mode: "burst", seconds: 22, pcmaH264: false},
           {mode: "random", seconds: 5, pcmaH264: true}]
    let selected = scenarios
    if (baseline && process.env.RTP_ADAPTATION_TEST === "1") {
        selected = ["H264", "VP8"].map(video => ({video, audio: "opus", mode: "off", percent: 0,
            target: "video", seconds: 18, repair: "auto"}))
    } else if (baseline && process.env.RTP_RECOVERY_TEST === "1") {
        const recovery = scenarios.filter(s => s.bandwidth || s.percent === 30 || (s.repair === "auto" && s.burst === 5))
        selected = [...recovery, ...recovery]
    } else if (!baseline && process.env.REPAIR_CASES) {
        selected = scenarios.filter(s => process.env.REPAIR_CASES.split(",").includes(s.repair))
    }
    // 每个场景通过界面选项创建新会话，等待指定时长后读取真实媒体统计
    for (const scenario of selected) {
        const previous = await evaluate('JSON.parse(localStorage.getItem("studio.diagnostic.sessions") || "[]")[0]')
        await evaluate(`window.__pcmaH264 = ${Boolean(scenario.pcmaH264)};
            window.__renderedRtp = [];
            document.querySelector("#rtp-repair").value = "${scenario.repair || "off"}";
            document.querySelector("#audio-codec").value = "${scenario.audio || "auto"}";
            document.querySelector("#video-codec").value = "${scenario.video || "auto"}";
            document.querySelector("#loss-target").value = "${scenario.target || "audio"}";
            document.querySelector("#uplink-loss-mode").value = "${scenario.mode}";
            document.querySelector("#uplink-loss-percent").value = "${scenario.percent || 20}";
            document.querySelector("#uplink-loss-burst").value = "${scenario.burst || 2}";
            document.querySelector("#connect").click()`)
        const identifier = await until(`(() => {
            const id = JSON.parse(localStorage.getItem("studio.diagnostic.sessions") || "[]")[0]
            return id && id !== ${JSON.stringify(previous || "")} && !document.querySelector("#disconnect").disabled ? id : false
        })()`)
        if (baseline) {
            await until('window.__testPeer.connectionState === "connected"')
            await evaluate('window.__frameTimes = []; window.__renderedRtp = []')
        }
        await delay(scenario.seconds * 1000)
        const stats = await evaluate(`(async () => {
            const reports = await window.__testPeer.getStats()
            return [...reports.values()].filter(r => ["outbound-rtp","inbound-rtp"].includes(r.type))
                .map(r => ({type:r.type,kind:r.kind,mimeType:reports.get(r.codecId)?.mimeType,
                    packetsSent:r.packetsSent,bytesSent:r.bytesSent,packetsReceived:r.packetsReceived,bytesReceived:r.bytesReceived,
                    packetsLost:r.packetsLost,framesDecoded:r.framesDecoded,framesDropped:r.framesDropped,
                    retransmittedPacketsReceived:r.retransmittedPacketsReceived,jitter:r.jitter,
                    framesPerSecond:r.framesPerSecond,freezeCount:r.freezeCount,totalFreezesDuration:r.totalFreezesDuration,
                    nackCount:r.nackCount,pliCount:r.pliCount,firCount:r.firCount,decoderImplementation:r.decoderImplementation,
                    totalDecodeTime:r.totalDecodeTime,concealedSamples:r.concealedSamples,totalSamplesReceived:r.totalSamplesReceived,
                    fecPacketsReceived:r.fecPacketsReceived,jitterBufferDelay:r.jitterBufferDelay,
                    jitterBufferEmittedCount:r.jitterBufferEmittedCount,targetBitrate:r.targetBitrate}))
        })()`, true)
        const state = await evaluate('window.__testPeer.connectionState')
        if (state !== "connected") throw new Error("Browser connection state: " + state)
        const [times, sampledAt] = baseline ? await evaluate('[window.__frameTimes, performance.now()]') : [[], 0]
        await evaluate('document.querySelector("#disconnect").click()')
        await until(`fetch("/api/sessions/${identifier}/capture").then(r=>r.json()).then(r=>r.available && !r.pending)`.replace(/^/, ""), 15000)
        const renderedRtp = await evaluate("window.__renderedRtp || []")
        if (baseline) {
            if (times.length < 2 || !stats.some(r => r.kind === "audio" && r.packetsReceived > 0)
                || !stats.some(r => r.kind === "audio" && r.packetsSent > 0)
                || !stats.some(r => r.kind === "video" && r.framesDecoded > 0))
                throw new Error("Incomplete browser media: " + JSON.stringify(stats))
            const gaps = times.slice(1).map((t, i) => t - times[i])
            const frameCounts = Array(scenario.seconds).fill(0)
            for (const t of times) {
                const index = Math.floor(scenario.seconds - (sampledAt - t) / 1000)
                if (index >= 0 && index < frameCounts.length) frameCounts[index]++
            }
            results.push({...scenario, session: identifier, stats, rendered: times.length, frameCounts,
                maxFrameGapMs: Math.round(Math.max(...gaps)), lastFrameAgeMs: Math.round(sampledAt - times.at(-1)),
                browser: await evaluate("navigator.userAgent")})
            fs.writeFileSync(process.env.RTP_BROWSER_OUTPUT, JSON.stringify(results))
            console.log(scenario.bandwidth ? "bandwidth" : scenario.mode, scenario.percent, scenario.burst || 0, times.length)
            continue
        }
        results.push({...scenario, session: identifier, state, stats, renderedRtp})
        fs.writeFileSync(path.join(root, pcmaTest ? ".local/weaknet/repair-pcma-sessions.json" : repairTests ? ".local/weaknet/repair-browser-sessions.json" : comparison ? ".local/weaknet/codec-comparison-sessions.json" : ".local/weaknet/browser-loss-sessions.json"), JSON.stringify(results, null, 2))
        console.log(JSON.stringify({...scenario, session:identifier, state, stats, renderedFrames:renderedRtp.length}))
    }
}
main().catch(error => {console.error(error.message); process.exitCode = 1}).finally(async () => {
    if (ws && ws.readyState === WebSocket.OPEN) {
        // Close the isolated test browser, never the user's browser profile
        ws.send(JSON.stringify({id: ++sequence, method: "Browser.close"}))
        ws.close()
    }
    await delay(1000)
    if (child.exitCode === null) child.kill()
    const resolved = path.resolve(profile)
    if (path.dirname(resolved) === path.resolve(os.tmpdir()) && path.basename(resolved).startsWith("avastack-opus-")) {
        try {fs.rmSync(resolved, {recursive: true, force: true})} catch {}
    }
})
