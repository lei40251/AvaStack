"""用实际发出的播报 PCM 抑制浏览器回声消除后残留的可匹配回声。"""

from audioop import add, findfactor, findfit, mul, ratecv, rms

RATE = 16000
SEARCH_RATE = 8000
SAMPLE_BYTES = 2
SEARCH_SAMPLES = RATE * 1200 // 1000
MATCH_BYTES = RATE * 60 // 1000 * SAMPLE_BYTES
MIN_RMS = 60
MAX_RESIDUAL_RATIO = 0.67


class PlaybackEcho:
    def __init__(self):
        self.reference = bytearray()
        self.microphone = b""
        self.rate_state = None
        self.sent_samples = 0
        self.received_samples = 0
        self.alignment = None
        self.gain = 0.0
        self.candidate = None
        self.candidate_frames = 0
        self.reflection = None
        self.silent_samples = SEARCH_SAMPLES
        self.suppressed_frames = 0

    def remember(self, pcm, sample_rate):
        if sample_rate != RATE:
            pcm, self.rate_state = ratecv(pcm, SAMPLE_BYTES, 1, sample_rate, RATE, self.rate_state)
        if rms(pcm, SAMPLE_BYTES) >= MIN_RMS:
            self.silent_samples = 0
        else:
            self.silent_samples += len(pcm) // SAMPLE_BYTES
        self.sent_samples += len(pcm) // SAMPLE_BYTES
        self.reference.extend(pcm)
        del self.reference[:-SEARCH_SAMPLES * SAMPLE_BYTES]

    def filter(self, pcm):
        self.microphone = (self.microphone + pcm)[-MATCH_BYTES:]
        self.received_samples += len(pcm) // SAMPLE_BYTES
        level = rms(pcm, SAMPLE_BYTES)
        if len(self.microphone) < MATCH_BYTES or level < MIN_RMS:
            self.candidate_frames = 0
            return pcm
        older = max(0, len(pcm) - MATCH_BYTES)
        cleaned = self.match_echo(self.microphone)[-len(pcm):]
        if rms(cleaned, SAMPLE_BYTES) >= rms(pcm[older:], SAMPLE_BYTES) * 0.98:
            return pcm
        self.suppressed_frames += 1
        return pcm[:older] + cleaned

    def match_echo(self, pcm):
        start = self.received_samples - len(pcm) // SAMPLE_BYTES
        level = rms(pcm, SAMPLE_BYTES)
        if level < MIN_RMS or self.silent_samples >= SEARCH_SAMPLES or len(self.reference) < len(pcm):
            self.candidate_frames = 0
            return pcm

        origin = self.sent_samples - len(self.reference) // SAMPLE_BYTES - start
        last = (len(self.reference) - len(pcm)) // SAMPLE_BYTES
        if self.alignment is not None:
            center = self.alignment - origin
            residual, residual_level, offset, gain = self.fit(pcm, center - 16, center + 16)
            if residual_level <= level * 0.94 and 0.5 <= gain / self.gain <= 2:
                self.candidate_frames = 0
                if residual_level <= level * MAX_RESIDUAL_RATIO:
                    self.alignment = offset + origin
                    self.gain = self.gain * 0.8 + gain * 0.2
                return self.suppress(residual, residual_level, offset, level)

        # 短音节可能偶然匹配旧播报。只有相邻输入帧指向同一回声路径才启用滤波。
        residual, residual_level, offset, gain = self.search(pcm, level, last)
        if residual_level > level * MAX_RESIDUAL_RATIO:
            self.candidate_frames = 0
            return pcm
        alignment = offset + origin
        if self.candidate_frames and abs(alignment - self.candidate) <= 48:
            self.candidate_frames += 1
        else:
            self.candidate = alignment
            self.candidate_frames = 1
        if self.candidate_frames < 3:
            # 未锁定时只减去几乎完全吻合的回声，不用这次匹配更新路径。
            if residual_level <= level * 0.35:
                return residual
            return pcm
        self.alignment = alignment
        self.gain = gain
        self.reflection = None
        self.candidate_frames = 0
        return self.suppress(residual, residual_level, offset, level)

    def suppress(self, residual, residual_level, offset, level):
        if residual_level >= MIN_RMS:
            residual = self.remove_reflection(residual, residual_level, offset,
                                              learn=residual_level <= level * MAX_RESIDUAL_RATIO)
        return residual

    def remove_reflection(self, pcm, level, offset, *, learn):
        if self.reflection is not None:
            center = offset + self.reflection
            cleaned, cleaned_level, _, _ = self.fit(pcm, center - 4, center + 4)
            # 双讲时允许减掉已确认延时处的反射，仍需降低残余能量。
            if cleaned_level <= level * 0.94:
                return cleaned
        if learn:
            room_tail = RATE * 20 // 1000
            cleaned, cleaned_level, reflected_at, _ = self.fit(pcm, offset - room_tail, offset + room_tail)
            if cleaned_level <= level * MAX_RESIDUAL_RATIO:
                self.reflection = reflected_at - offset
                return cleaned
        return pcm

    def search(self, pcm, level, last):
        # 低采样率分段搜索，避免拿另一个音节的相似波形当成回声延时。
        reference = ratecv(self.reference, SAMPLE_BYTES, 1, RATE, SEARCH_RATE, None, 1, 1)[0]
        sample = ratecv(pcm, SAMPLE_BYTES, 1, RATE, SEARCH_RATE, None, 1, 1)[0]
        best = pcm, level, last, 0.0
        for start in range(0, last // 2 + 1, SEARCH_RATE // 5):
            end = (start + SEARCH_RATE // 5) * SAMPLE_BYTES + len(sample)
            position, _ = findfit(reference[start * SAMPLE_BYTES:end], sample)
            center = (start + position) * 2
            match = self.fit(pcm, center - 4, center + 4)
            if match[1] < best[1]:
                best = match
        return best

    def fit(self, pcm, left, right):
        left = max(0, left)
        right = min((len(self.reference) - len(pcm)) // SAMPLE_BYTES, right)
        if left <= right:
            search = self.reference[left * SAMPLE_BYTES:right * SAMPLE_BYTES + len(pcm)]
            position, _ = findfit(search, pcm)
            offset = left + position
            start = offset * SAMPLE_BYTES
            reference = self.reference[start:start + len(pcm)]
            if rms(reference, SAMPLE_BYTES) >= MIN_RMS:
                gain = findfactor(pcm, reference)
                if 0.01 <= abs(gain) <= 3:
                    residual = add(pcm, mul(reference, SAMPLE_BYTES, -gain), SAMPLE_BYTES)
                    return residual, rms(residual, SAMPLE_BYTES), offset, gain
        return pcm, rms(pcm, SAMPLE_BYTES), left, 0.0
