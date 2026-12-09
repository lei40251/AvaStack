// Optional preload for the isolated Demo's FunASR 1.4.29 CPU runtime.
// Audio::Split passes a copy to Infer. The ASR PCM stays in Audio::all_samples.
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <mutex>
#include <unordered_map>
#include <vector>

#include <dlfcn.h>

namespace {
using Samples = std::vector<float>;
using Segments = std::vector<std::vector<int>>;
constexpr std::size_t kFrameSamples = 160; // 10 ms at 16 kHz
constexpr int kQuietFrames = 6;
constexpr double kRms = 180.0 / 32768.0;
std::mutex state_mutex;
std::unordered_map<void*, int> quiet_frames;

template <typename Fn>
Fn next_symbol(const char* name) {
    auto fn = reinterpret_cast<Fn>(dlsym(RTLD_NEXT, name));
    if (!fn) {
        std::fprintf(stderr, "FunASR VAD gate: missing runtime symbol %s\n", name);
        std::abort();
    }
    return fn;
}

void clear_state(void* vad) {
    std::lock_guard<std::mutex> lock(state_mutex);
    quiet_frames.erase(vad);
}
} // namespace

#define VAD_INFER "_ZN6funasr13FsmnVadOnline5InferERSt6vectorIfSaIfEEb"
#define VAD_DESTROY "_ZN6funasr13FsmnVadOnlineD0Ev"

extern "C" Segments infer(void*, Samples&, bool) __asm__(VAD_INFER);
extern "C" Segments infer(void* vad, Samples& samples, bool finished) {
    static const auto original = next_symbol<Segments (*)(void*, Samples&, bool)>(VAD_INFER);
    {
        std::lock_guard<std::mutex> lock(state_mutex);
        auto& count = quiet_frames[vad];
        for (std::size_t pos = 0; pos + kFrameSamples <= samples.size(); pos += kFrameSamples) {
            double energy = 0;
            for (std::size_t i = pos; i < pos + kFrameSamples; ++i) {
                energy += samples[i] * samples[i];
            }
            count = energy < kFrameSamples * kRms * kRms ? std::min(count + 1, kQuietFrames) : 0;
            if (count == kQuietFrames) {
                std::fill_n(samples.begin() + pos, kFrameSamples, 0.0f);
            }
        }
        if (finished) {
            quiet_frames.erase(vad);
        }
    }
    return original(vad, samples, finished);
}

extern "C" void destroy(void*) __asm__(VAD_DESTROY);
extern "C" void destroy(void* vad) {
    static const auto original = next_symbol<void (*)(void*)>(VAD_DESTROY);
    clear_state(vad);
    original(vad);
}
