"""用实际发出的播报 PCM 抑制浏览器回声消除后残留的可匹配回声。

功能：PlaybackEcho：用已播出的回复 PCM 抑制麦克风里残留的回声。
上游：session/session.py。
下游：Python 标准库 audioop。
"""

from audioop import add, findfactor, findfit, mul, ratecv, rms  # 标准库 audioop：PCM 音频算术

# 回声参考与麦克风统一16kHz，搜索阶段降到8kHz以降低波形匹配计算量
RATE = 16000
SEARCH_RATE = 8000
SAMPLE_BYTES = 2
# 保留最近1.2秒播报样本；每次使用60ms麦克风窗口匹配可能延迟的回声
SEARCH_SAMPLES = RATE * 1200 // 1000
MATCH_BYTES = RATE * 60 // 1000 * SAMPLE_BYTES
# RMS 是波形均方根振幅，MIN_RMS 以下视为非常弱的声音；残余比例越小表示匹配越可靠
MIN_RMS = 60
MAX_RESIDUAL_RATIO = 0.67


class PlaybackEcho:
    # 每条对话有独立的匹配状态，防止某个用户的声音削弱另一会话的输入
    def __init__(self):
        # reference 是已经播出的 PCM 历史，microphone 保存最近的采集窗口；rate_state 保存连续重采样状态
        self.reference = bytearray()
        self.microphone = b""
        self.rate_state = None
        # 累计送出和收到的样本数用于把不同长度的局部缓冲位置映射到统一的相对索引
        self.sent_samples = 0
        self.received_samples = 0
        # alignment 为已经学习的回声时延位置，gain 为匹配的增益；连续候选用于防止偶然波形相似
        self.alignment = None
        self.gain = 0.0
        self.candidate = None
        self.candidate_frames = 0
        # reflection 表示次级房间反射相对直接回声的偏移，suppressed_frames 供诊断统计
        self.reflection = None
        self.silent_samples = SEARCH_SAMPLES
        self.suppressed_frames = 0

    # 每个下行音频帧发送前调用 remember，记录带实际播报增益的声音
    def remember(self, pcm, sample_rate):
        if sample_rate != RATE:
            # ratecv 返回新的 PCM 和重采样状态，用连续状态保持多帧之间采样相位
            pcm, self.rate_state = ratecv(pcm, SAMPLE_BYTES, 1, sample_rate, RATE, self.rate_state)
        # 连续静音长度决定最近是否还存在可能返回麦克风的播报回声
        if rms(pcm, SAMPLE_BYTES) >= MIN_RMS:
            self.silent_samples = 0
        else:
            self.silent_samples += len(pcm) // SAMPLE_BYTES
        self.sent_samples += len(pcm) // SAMPLE_BYTES
        self.reference.extend(pcm)
        # 仅保留固定长度的最近历史，较早播报不再参与搜索，避免缓存无限增长
        del self.reference[:-SEARCH_SAMPLES * SAMPLE_BYTES]

    # 处理麦克风采到的 PCM，尝试减去能匹配到自己的播放波形
    def filter(self, pcm):
        self.microphone = (self.microphone + pcm)[-MATCH_BYTES:]
        self.received_samples += len(pcm) // SAMPLE_BYTES
        level = rms(pcm, SAMPLE_BYTES)
        # 匹配窗口不足或当前输入很弱时直接保留原声，并重置候选连续计数
        if len(self.microphone) < MATCH_BYTES or level < MIN_RMS:
            self.candidate_frames = 0
            return pcm
        # 如果本次输入超过匹配窗口，窗口之前的旧样本直接保留
        older = max(0, len(pcm) - MATCH_BYTES)
        cleaned = self.match_echo(self.microphone)[-len(pcm):]
        # 若减去匹配音频没有有效降低当前帧 RMS，就不采用该结果，降低误伤讲话风险
        if rms(cleaned, SAMPLE_BYTES) >= rms(pcm[older:], SAMPLE_BYTES) * 0.98:
            return pcm
        self.suppressed_frames += 1
        return pcm[:older] + cleaned

    # 在播放历史中找到最像当前麦克风的时间段，计算回声增益并减去对应信号
    def match_echo(self, pcm):
        start = self.received_samples - len(pcm) // SAMPLE_BYTES
        level = rms(pcm, SAMPLE_BYTES)
        # 没有有效声音、播报参考已长时间静音或参考长度不足时，无法匹配
        if level < MIN_RMS or self.silent_samples >= SEARCH_SAMPLES or len(self.reference) < len(pcm):
            self.candidate_frames = 0
            return pcm

        # origin 将局部参考位置换算到发送与接收累计样本数的相对时间轴
        origin = self.sent_samples - len(self.reference) // SAMPLE_BYTES - start
        last = (len(self.reference) - len(pcm)) // SAMPLE_BYTES
        # 已找到回声路径时，首先在已锁定位置附近±16样本进行快速精确匹配
        if self.alignment is not None:
            center = self.alignment - origin
            residual, residual_level, offset, gain = self.fit(pcm, center - 16, center + 16)
            # 要求残余能量有所降低且估计增益与已有路径接近，以避免错误套用旧时延
            if residual_level <= level * 0.94 and 0.5 <= gain / self.gain <= 2:
                self.candidate_frames = 0
                # 只有匹配可靠时才更新时延与增益；平滑更新避免增益突变
                if residual_level <= level * MAX_RESIDUAL_RATIO:
                    self.alignment = offset + origin
                    self.gain = self.gain * 0.8 + gain * 0.2
                return self.suppress(residual, residual_level, offset, level)

        # 短音节可能偶然匹配旧播报。只有相邻输入帧指向同一回声路径才启用滤波。
        residual, residual_level, offset, gain = self.search(pcm, level, last)
        # 全窗口重新搜索后残余仍然太高，表示模型没有可靠匹配，麦克风音频原样通过
        if residual_level > level * MAX_RESIDUAL_RATIO:
            self.candidate_frames = 0
            return pcm
        alignment = offset + origin
        # 候选时延相差最多48样本才累积匹配次数；变化过大则重新计数
        if self.candidate_frames and abs(alignment - self.candidate) <= 48:
            self.candidate_frames += 1
        else:
            self.candidate = alignment
            self.candidate_frames = 1
        # 未达到连续3次稳定匹配前不锁定时延；仅高度相似的回声可提前减去
        if self.candidate_frames < 3:
            # 未锁定时只减去几乎完全吻合的回声，不用这次匹配更新路径。
            if residual_level <= level * 0.35:
                return residual
            return pcm
        # 候选已稳定，记录新的直接回声时延与增益，再重新学习次级反射
        self.alignment = alignment
        self.gain = gain
        self.reflection = None
        self.candidate_frames = 0
        return self.suppress(residual, residual_level, offset, level)

    # 直接回声消除后，如果仍有较强残余，尝试寻找房间反射波形
    def suppress(self, residual, residual_level, offset, level):
        if residual_level >= MIN_RMS:
            residual = self.remove_reflection(residual, residual_level, offset,
                                              learn=residual_level <= level * MAX_RESIDUAL_RATIO)
        return residual

    # 优先在已经学习的反射偏移附近搜索，双讲时保持真实用户语音并尝试减去已确认反射
    def remove_reflection(self, pcm, level, offset, *, learn):
        if self.reflection is not None:
            center = offset + self.reflection
            cleaned, cleaned_level, _, _ = self.fit(pcm, center - 4, center + 4)
            # 双讲时允许减掉已确认延时处的反射，仍需降低残余能量。
            if cleaned_level <= level * 0.94:
                return cleaned
        # 只有可靠的直达回声匹配才重新学习反射偏移，搜索范围为±20毫秒
        if learn:
            room_tail = RATE * 20 // 1000
            cleaned, cleaned_level, reflected_at, _ = self.fit(pcm, offset - room_tail, offset + room_tail)
            if cleaned_level <= level * MAX_RESIDUAL_RATIO:
                self.reflection = reflected_at - offset
                return cleaned
        return pcm

    # 先在8kHz参考分段做粗略匹配，再在16kHz精确搜索附近偏移，降低计算成本
    def search(self, pcm, level, last):
        # 低采样率分段搜索，避免拿另一个音节的相似波形当成回声延时。
        reference = ratecv(self.reference, SAMPLE_BYTES, 1, RATE, SEARCH_RATE, None, 1, 1)[0]
        sample = ratecv(pcm, SAMPLE_BYTES, 1, RATE, SEARCH_RATE, None, 1, 1)[0]
        # best 保存候选结果四元组：残余音频、残余 RMS、参考偏移和估计增益
        best = pcm, level, last, 0.0
        # 按约200ms一段扫描参考时间范围；findfit 返回最佳匹配的样本偏移
        for start in range(0, last // 2 + 1, SEARCH_RATE // 5):
            end = (start + SEARCH_RATE // 5) * SAMPLE_BYTES + len(sample)
            position, _ = findfit(reference[start * SAMPLE_BYTES:end], sample)
            # 8kHz 偏移乘2转换回16kHz，再在附近±4样本精确拟合
            center = (start + position) * 2
            match = self.fit(pcm, center - 4, center + 4)
            # 残余能量越小表示减去匹配回声的效果越好，因此保留最佳结果
            if match[1] < best[1]:
                best = match
        return best

    # fit 在指定样本范围内搜索匹配参考，限制左右边界防止切片越界
    def fit(self, pcm, left, right):
        left = max(0, left)
        right = min((len(self.reference) - len(pcm)) // SAMPLE_BYTES, right)
        if left <= right:
            search = self.reference[left * SAMPLE_BYTES:right * SAMPLE_BYTES + len(pcm)]
            # findfit 查找局部最优偏移；随后切出与麦克风窗口长度一致的参考 PCM
            position, _ = findfit(search, pcm)
            offset = left + position
            start = offset * SAMPLE_BYTES
            reference = self.reference[start:start + len(pcm)]
            if rms(reference, SAMPLE_BYTES) >= MIN_RMS:
                # findfactor 估计麦克风波形相对参考的线性增益；用负增益相加，相当于从输入中减去回声
                gain = findfactor(pcm, reference)
                if 0.01 <= abs(gain) <= 3:
                    residual = add(pcm, mul(reference, SAMPLE_BYTES, -gain), SAMPLE_BYTES)
                    return residual, rms(residual, SAMPLE_BYTES), offset, gain
        # 不存在可信的参考时返回原音频与原 RMS，增益为0
        return pcm, rms(pcm, SAMPLE_BYTES), left, 0.0
