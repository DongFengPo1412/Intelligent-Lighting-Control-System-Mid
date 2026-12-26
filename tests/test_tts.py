"""Replay S3 listening, TTS and Opus recovery with a host C++20 compiler."""
import argparse
from pathlib import Path
import subprocess
import tempfile


def block(text, marker):
    """Extract one C++ body, keeping nested callbacks intact."""
    begin = text.index('{', text.index(marker))
    depth = 1
    for end in range(begin + 1, len(text)):
        depth += (text[end] == '{') - (text[end] == '}')
        if not depth:
            return text[begin:end + 1]
    raise ValueError(marker)


def playback_fixture():
    """Probe the real drain predicate inside the final codec write and UART sends."""
    root = Path(__file__).resolve().parents[1] / 'esp32-s3r16n8-idf/main/audio'
    audio = (root / 'audio_service.cc').read_text(encoding='utf-8')
    output = block(audio, 'void AudioService::AudioOutputTask()')
    return r'''
#include <atomic>
#include <cassert>
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <deque>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#define ESP_LOGI(...)
#define CONFIG_USE_SERVER_AEC 1
struct Frame {
    std::vector<int16_t> pcm = std::vector<int16_t>(1440);
    unsigned spectrum_epoch=1, decoder_epoch=0, timestamp=73;
};
struct Probe {
    bool ready=false;
    int notifications=0;
    template<class Predicate>
    void wait(std::unique_lock<std::mutex>&, Predicate predicate) { ready=predicate(); }
    void notify_all() { ++notifications; }
};
struct Playback {
    std::mutex audio_queue_mutex_, decoder_mutex_;
    Probe audio_queue_cv_;
    std::deque<int> audio_encode_queue_, audio_decode_queue_, audio_testing_queue_, timestamp_queue_;
    std::deque<std::unique_ptr<Frame>> audio_playback_queue_;
    bool decoding_=false, playing_=false, service_stopped_=false;
    unsigned decoder_epoch_=0, testing_epoch_=0;
    std::atomic<unsigned> spectrum_epoch_{1};
    static constexpr int AUDIO_POWER_TIMEOUT_MS=15000, AUDIO_POWER_CHECK_INTERVAL_MS=1000;
    std::mutex audio_power_mutex_, input_resampler_mutex_;
    unsigned input_reads_=0, output_writes_=0;
    using Clock = std::chrono::steady_clock;
    Clock::time_point last_output_time_, last_input_time_;
    int audio_power_timer_=1;
    void esp_timer_stop(int) { timer=false; }
    void esp_timer_start_periodic(int,int) { timer=true; }
    bool tx=true, rx=true, timer=true, shared_clock=false, read_ok=true;
    Playback* codec_=this;
    bool output_enabled() const { return tx; }
    bool input_enabled() const { return rx; }
    bool duplex() const { return shared_clock; }
    int input_sample_rate() const { return 16000; }
    int input_channels() const { return 1; }
    void EnableInput(bool enable) { rx=enable; }
    void EnableOutput(bool enable) { tx=enable; }
    void CheckAndUpdateAudioPowerState() ''' + block(audio,'void AudioService::CheckAndUpdateAudioPowerState()') + '''
    void OutputData(std::vector<int16_t>&) {
        check_busy();
        // Let an expired power check preempt the task right before the I2S write.
        CheckAndUpdateAudioPowerState();
        assert(tx && timer);
    }
    bool InputData(std::vector<int16_t>& data) {
        CheckAndUpdateAudioPowerState();
        assert(rx && timer && data.size()==160);
        return read_ok;
    }
    using esp_ae_sample_t = void*;
    void* input_resampler_=nullptr;
    void esp_ae_rate_cvt_get_max_out_sample_num(...) { assert(false); }
    void esp_ae_rate_cvt_process(...) { assert(false); }
    struct { int playback_count=0, input_count=0; } debug_statistics_;
    bool ReadAudioData(std::vector<int16_t>& data, int sample_rate, int samples)
        ''' + block(audio, 'bool AudioService::ReadAudioData(') + '''
    void* opus_decoder_=nullptr;
    void* output_resampler_=nullptr;
    void esp_opus_dec_reset(void*) {}
    void esp_ae_rate_cvt_reset(void*) {}
    void ResetDecoder() ''' + block(audio, 'void AudioService::ResetDecoder()') + '''
    bool IsIdle() ''' + block(audio, 'bool AudioService::IsIdle()') + '''
    void WaitForPlaybackQueueEmpty() ''' + block(audio, 'void AudioService::WaitForPlaybackQueueEmpty()') + '''
    void check_busy() {
        assert(!IsIdle());
        WaitForPlaybackQueueEmpty();
        assert(!audio_queue_cv_.ready);
    }
    int windows=0, init_calls=0, transforms=0, reversals=0;
    std::string last_frame;
    enum { ESP_OK=0, UART_NUM_1=1 };
    // Fail the first call to each DSP stage. Keep the samples as synthetic bins.
    void dsps_wind_hann_f32(float* weights,int n) { std::fill_n(weights,n,1.f); }
    int dsps_fft2r_init_fc32(float*,int) { return ++init_calls==1 ? -1 : ESP_OK; }
    int dsps_fft2r_fc32(float*,int) { return ++transforms==1 ? -1 : ESP_OK; }
    int dsps_bit_rev_fc32(float*,int) { return ++reversals==1 ? -1 : ESP_OK; }
    void uart_write_bytes(int,const char* frame,int size) {
        check_busy();
        last_frame.assign(frame,size);
        ++windows;
    }
    void play_last(bool interrupt, int voiced_samples=0) {
        audio_playback_queue_.push_back(std::make_unique<Frame>());
        if (voiced_samples) audio_playback_queue_.back()->pcm.assign(voiced_samples,2048);
        std::unique_lock<std::mutex> lock(audio_queue_mutex_);
        ''' + output[output.index('auto task ='):output.index('if ((task->spectrum_epoch')] + '''
        if (interrupt) ResetDecoder();
        int before=audio_queue_cv_.notifications;
        ''' + output[output.index('if ((task->spectrum_epoch'):output.rindex('audio_queue_cv_.notify_all();') + len('audio_queue_cv_.notify_all();')] + '''
        assert(audio_queue_cv_.notifications > before);
    }
};
#undef ESP_LOGI
void check_audio_power() {
    using namespace std::chrono_literals;
    Playback p;
    const auto expired=Playback::Clock::now()-16s;
    p.last_input_time_=p.last_output_time_=expired;
    p.play_last(false);
    p.CheckAndUpdateAudioPowerState();
    assert(!p.rx && p.tx && p.timer && p.IsIdle() && !p.output_writes_);
    p.last_output_time_=expired;
    p.CheckAndUpdateAudioPowerState();
    assert(!p.tx && !p.timer);
    p.play_last(false);
    p.play_last(false);
    assert(p.tx && p.timer && p.debug_statistics_.playback_count==3 && p.IsIdle());

    std::vector<int16_t> samples;
    assert(p.ReadAudioData(samples,16000,160));
    p.shared_clock=true;
    p.last_output_time_=expired;
    p.CheckAndUpdateAudioPowerState();
    assert(p.rx && p.tx);
    p.last_input_time_=expired;
    p.read_ok=false;
    assert(!p.ReadAudioData(samples,16000,160) && !p.input_reads_);
    p.CheckAndUpdateAudioPowerState();
    assert(!p.rx && !p.tx && !p.timer);
    p.read_ok=true;
    assert(p.ReadAudioData(samples,16000,160) && p.rx && p.timer);
}
void check_playback() {
    Playback p;
    p.play_last(false,512);    // Initialization fails without calling the FFT.
    assert(p.init_calls==1 && !p.transforms && !p.reversals && !p.windows && p.IsIdle());
    p.play_last(false,512);    // Initialization succeeds, transform fails.
    assert(p.init_calls==2 && p.transforms==1 && !p.reversals && !p.windows && p.IsIdle());
    p.play_last(false,1024);   // Bit reversal fails, next window in this packet succeeds.
    assert(p.init_calls==2 && p.transforms==3 && p.reversals==2 && p.windows==1);
    assert(p.last_frame.starts_with("f,1,") && p.IsIdle());
    for (bool interrupt : {false,true}) {
        Playback player;
        player.testing_epoch_=1;  // An empty recording queue can still be live.
        assert(!player.IsIdle());
        player.testing_epoch_=2;
        player.play_last(interrupt);
        assert(player.windows == (interrupt ? 0 : 2));
        assert(!player.init_calls && !player.transforms && !player.reversals);
        assert(player.timestamp_queue_.size() == (interrupt ? 0 : 1));
        assert(player.IsIdle());
        player.WaitForPlaybackQueueEmpty();
        assert(player.audio_queue_cv_.ready);
        player.decoding_=true;
        player.check_busy();
        player.service_stopped_=true;
        player.WaitForPlaybackQueueEmpty();
        assert(player.audio_queue_cv_.ready);
    }
}
'''


def rate_fixture(audio):
    """Exercise the S3 rate switch and PCM handoff with fallible codec handles."""
    return r'''
#include <vector>
#define ESP_LOGE(...)
#define ESP_LOGI(...)
#define OPUS_DEC_CFG(rate, duration) (rate)
#define RATE_CVT_CFG(src, dst, channels) (src)
using esp_opus_dec_cfg_t = int;
using esp_ae_rate_cvt_cfg_t = int;
enum { ESP_AUDIO_ERR_OK = 0, ESP_AE_ERR_OK = 0 };
struct Rates {
    int output_rate = 16000;
    int output_sample_rate() const { return output_rate; }
    Rates* codec_ = this;
    int decoder_sample_rate_ = 0, decoder_duration_ms_ = 0, decoder_frame_size_ = 0;
    void *opus_decoder_ = nullptr, *output_resampler_ = nullptr;
    int opens = 0, conversions = 0;
    bool fail_decoder = false, fail_resampler = false, fail_size = false, fail_process = false;
    int esp_opus_dec_open(int*, size_t, void** out) {
        ++opens;
        *out = fail_decoder ? nullptr : &opens;
        return fail_decoder;
    }
    int esp_ae_rate_cvt_open(int*, void** out) {
        ++conversions;
        *out = fail_resampler ? nullptr : &conversions;
        return fail_resampler;
    }
    void esp_opus_dec_close(void* p) { assert(p == &opens); }
    void esp_ae_rate_cvt_close(void* p) { assert(p == &conversions); }
    int esp_ae_rate_cvt_get_max_out_sample_num(void*, uint32_t n, uint32_t* out) {
        *out = n * output_rate / decoder_sample_rate_;
        return fail_size;
    }
    int esp_ae_rate_cvt_process(void*, void*, uint32_t n, void* data, uint32_t* out) {
        *out = n * output_rate / decoder_sample_rate_;
        static_cast<int16_t*>(data)[0] = 42;
        return fail_process;
    }
    bool SetDecodeSampleRate(int sample_rate, int frame_duration) ''' + block(audio, 'bool AudioService::SetDecodeSampleRate(') + '''
    bool PreparePlaybackPcm(std::vector<int16_t>& pcm) ''' + block(audio, 'bool AudioService::PreparePlaybackPcm(') + '''
};
#undef ESP_LOGI
#undef ESP_LOGE
#undef OPUS_DEC_CFG
#undef RATE_CVT_CFG

void check_rates() {
    Rates r;
    assert(r.SetDecodeSampleRate(16000, 60));
    r.fail_decoder = true;
    assert(!r.SetDecodeSampleRate(24000, 60) && !r.opus_decoder_);
    r.fail_decoder = false;
    for (int i = 0; i < 100; ++i) assert(r.SetDecodeSampleRate(16000, 60));
    assert(r.opus_decoder_ && r.opens == 3 && r.decoder_frame_size_ == 960);

    r.fail_resampler = true;
    assert(!r.SetDecodeSampleRate(24000, 60) && !r.output_resampler_);
    r.fail_resampler = false;
    for (int i = 0; i < 100; ++i) assert(r.SetDecodeSampleRate(24000, 60));
    assert(r.output_resampler_ && r.conversions == 2 && r.decoder_frame_size_ == 1440);
    std::vector<int16_t> pcm(1440, 1);
    r.fail_size = true;
    assert(!r.PreparePlaybackPcm(pcm));
    r.fail_size = false;
    r.fail_process = true;
    assert(!r.PreparePlaybackPcm(pcm));
    r.fail_process = false;
    assert(r.PreparePlaybackPcm(pcm) && pcm.size() == 960 && pcm[0] == 42);
    assert(r.SetDecodeSampleRate(16000, 20) && !r.output_resampler_);
    assert(r.decoder_frame_size_ == 320);
    pcm.assign(320, 1);
    assert(r.PreparePlaybackPcm(pcm) && pcm.size() == 320 && pcm[0] == 1);

    // Bread Compact Wi-Fi plays 16 kHz speech at 24 kHz.
    Rates board;
    board.output_rate = 24000;
    assert(board.SetDecodeSampleRate(24000, 60));
    board.fail_resampler = true;
    assert(!board.SetDecodeSampleRate(16000, 60));
    board.fail_resampler = false;
    assert(board.SetDecodeSampleRate(16000, 60));
    pcm.assign(960, 1);
    assert(board.PreparePlaybackPcm(pcm) && pcm.size() == 1440 && pcm[0] == 42);
}
'''


def encoder_fixture(audio):
    """Run the microphone encoder branch with a deterministic clock and SDK faults."""
    limit = block(audio, 'if (audio_testing_queue_.size() >= AUDIO_TESTING_MAX_DURATION_MS')
    branch = audio.split('/* Encode the audio to send queue */', 1)[1]
    branch = branch[branch.index('auto packet ='):branch.index('lock.lock();')]
    return r'''
namespace uplink {
#define ESP_LOGE(...)
#define AS_OPUS_ENC_CONFIG() 1
using esp_opus_enc_config_t = int;
enum { OPUS_FRAME_DURATION_MS = 60, kAudioTaskTypeEncodeToSendQueue, kAudioTaskTypeEncodeToTestingQueue,
       AS_EVENT_AUDIO_TESTING_RUNNING = 1, AUDIO_TESTING_MAX_DURATION_MS = 10000 };
struct esp_audio_enc_in_frame_t { uint8_t* buffer; uint32_t len; };
struct esp_audio_enc_out_frame_t { uint8_t* buffer; uint32_t len; int encoded_bytes; };
struct AudioStreamPacket { int frame_duration, sample_rate, timestamp; std::vector<uint8_t> payload; };
struct Task {
    int timestamp = 1, type = kAudioTaskTypeEncodeToSendQueue;
    uint32_t encode_epoch = 0;
    std::vector<int16_t> pcm = std::vector<int16_t>(960);
};
struct Encoder {
    bool service_stopped_ = false;
    std::mutex audio_queue_mutex_;
    std::deque<std::unique_ptr<AudioStreamPacket>> audio_send_queue_, audio_testing_queue_, audio_decode_queue_;
    unsigned voice_epoch_=0, testing_epoch_=0;
    int event_group_=0;
    void xEventGroupSetBits(int& bits, int flag) { bits |= flag; }
    void xEventGroupClearBits(int& bits, int flag) { bits &= ~flag; }
    struct { void notify_all() {} } audio_queue_cv_;
    void EnableAudioTesting(bool enable) ''' + block(audio, 'void AudioService::EnableAudioTesting(') + '''
    void FinishAudioTestingLocked() ''' + block(audio, 'void AudioService::FinishAudioTestingLocked(') + '''
    void check_limit() {
        std::lock_guard<std::mutex> lock(audio_queue_mutex_);
        do {
            if (audio_testing_queue_.size() >= AUDIO_TESTING_MAX_DURATION_MS / OPUS_FRAME_DURATION_MS)
                ''' + limit + '''
        } while (false);
    }
    std::function<void()> during_encode;
    struct { int encode_count = 0; } debug_statistics_;
    struct { void (*on_send_queue_available)() = nullptr; } callbacks_;
    void* opus_encoder_ = nullptr;
    int encoder_frame_size_ = 0, encoder_outbuf_size_ = 0;
    int encoder_sample_rate_ = 16000, encoder_duration_ms_ = 60;
    int64_t encoder_retry_after_us_ = 0, now = 0;
    int opens = 0, closes = 0, fault = 0, bytes = 10;
    int64_t esp_timer_get_time() { return now; }
    int esp_opus_enc_open(int*, uint32_t, void** h) {
        ++opens;
        if (fault == 1) return -1;
        if (fault != 2) *h = this;
        return fault == 3 ? -1 : 0;
    }
    void esp_opus_enc_close(void* h) { assert(h == this); ++closes; }
    int esp_opus_enc_get_frame_size(void*, int* n, int* cap) {
        if (fault == 4) return -1;
        *n = fault == 5 ? 1919 : 1920;
        *cap = fault == 6 ? 0 : fault == 7 ? 65536 : 512;
        return fault == 8 ? -1 : 0;
    }
    int esp_opus_enc_process(void*, esp_audio_enc_in_frame_t* in, esp_audio_enc_out_frame_t* out) {
        assert(in->len == 1920 && out->len == 512);
        if (during_encode) during_encode();
        out->encoded_bytes = bytes;
        return 0;
    }
    bool EnsureEncoder() ''' + block(audio, 'bool AudioService::EnsureEncoder()') + '''
    void encode(Task* task) {
        do { ''' + branch + ''' } while (false);
    }
};
#undef ESP_LOGE
#undef AS_OPUS_ENC_CONFIG
void check_encoder() {
    Task frame;
    for (int failure = 0; failure <= 8; ++failure) {
        Encoder e;
        e.fault = failure;
        assert(e.EnsureEncoder() == (failure == 0));
        if (failure) {
            assert(!e.opus_encoder_ && !e.encoder_frame_size_ && !e.encoder_outbuf_size_);
            assert(e.closes == (failure >= 3));
            e.fault = 0;
            e.now = 499999;
            e.encode(&frame);
            assert(e.opens == 1 && e.audio_send_queue_.empty());
        }
        e.now = 500000;
        for (int i = 0; i < 100; ++i) {
            e.encode(&frame);
            assert(e.audio_send_queue_.size() == 1 && e.audio_send_queue_.front()->payload.size() == 10);
            e.audio_send_queue_.pop_front();
        }
        assert(e.opens == (failure ? 2 : 1) && e.debug_statistics_.encode_count == 100);
        e.bytes = 513;
        e.encode(&frame);
        e.bytes = 0;
        e.encode(&frame);
        assert(e.audio_send_queue_.empty());
    }
    Encoder turns;
    turns.during_encode = [&] { ++turns.voice_epoch_; };
    turns.encode(&frame);
    assert(turns.audio_send_queue_.empty());
    turns.during_encode = nullptr;
    frame.encode_epoch = turns.voice_epoch_;
    turns.encode(&frame);
    assert(turns.audio_send_queue_.size() == 1);

    Task clip;
    clip.type = kAudioTaskTypeEncodeToTestingQueue;
    turns.EnableAudioTesting(true);
    clip.encode_epoch = turns.testing_epoch_;
    turns.encode(&clip);
    turns.during_encode = [&] {
        turns.EnableAudioTesting(false);
        turns.EnableAudioTesting(false);  // Release after auto-stop must preserve playback.
        assert(turns.audio_decode_queue_.size()==1 && turns.audio_decode_queue_.front()->timestamp==1);
        turns.EnableAudioTesting(true);
    };
    clip.timestamp = 2;
    turns.encode(&clip);
    assert(turns.audio_testing_queue_.empty());
    turns.during_encode = nullptr;
    clip.encode_epoch = turns.testing_epoch_;
    clip.timestamp = 3;
    turns.encode(&clip);
    turns.EnableAudioTesting(false);
    assert(turns.audio_decode_queue_.size()==1 && turns.audio_decode_queue_.front()->timestamp==3);
    turns.EnableAudioTesting(true);
    clip.encode_epoch = turns.testing_epoch_;
    for (int i=0; i<180; ++i) turns.encode(&clip);
    turns.check_limit();
    assert(!(turns.testing_epoch_ & 1u) && !turns.event_group_);
    turns.EnableAudioTesting(false);  // A late release must not replace the full clip.
    assert(turns.audio_decode_queue_.size()==AUDIO_TESTING_MAX_DURATION_MS / OPUS_FRAME_DURATION_MS);

    Encoder stopped;
    stopped.service_stopped_ = true;
    stopped.encode(&frame);
    assert(stopped.audio_send_queue_.empty());
    Encoder unavailable;
    unavailable.fault = 4;
    for (int i = 0; i < 100; ++i) {
        unavailable.encode(&frame);
        unavailable.now += 10000;
    }
    assert(unavailable.opens == 2 && unavailable.closes == 2 && unavailable.audio_send_queue_.empty());
}
}
'''


def wake_encoder_fixture(main):
    '''Run both wake detectors with a host thread and a fault-injected Opus SDK.'''
    folder = main / 'audio/wake_words'
    encoder = (folder / 'wake_word_encoder.h').read_text(encoding='utf-8')
    wrappers = ''
    for name, filename in [('AfeWakeWord', 'afe_wake_word'), ('CustomWakeWord', 'custom_wake_word')]:
        source = (folder / (filename + '.cc')).read_text(encoding='utf-8')
        header = (folder / (filename + '.h')).read_text(encoding='utf-8')
        member = next(line for line in header.splitlines() if 'WakeWordEncoder encoder_' in line)
        wrappers += f'''
struct {name} {{
    {member.strip()}
    void EncodeWakeWordData() {block(source, 'void ' + name + '::EncodeWakeWordData()')}
    bool GetWakeWordOpus(std::vector<uint8_t>& opus) {block(source, 'bool ' + name + '::GetWakeWordOpus(')}
}};
'''
    return r'''
#include <condition_variable>
#include <thread>
namespace wake {
#define ESP_LOGE(...)
#define AS_OPUS_ENC_CONFIG() 1
using esp_opus_enc_config_t = int;
enum { OPUS_FRAME_DURATION_MS = 60, pdPASS = 1, pdTRUE = 1, portMAX_DELAY = -1, MALLOC_CAP_SPIRAM = 2 };
struct esp_audio_enc_in_frame_t { uint8_t* buffer; uint32_t len; };
struct esp_audio_enc_out_frame_t { uint8_t* buffer; uint32_t len, encoded_bytes; };
enum Fault { ok, task_error, null_task, no_codec, null_codec, partial_open, query_error,
             zero_frame, odd_frame, wrong_frame, no_capacity, large_capacity, process_error,
             empty_packet, oversized_packet };
Fault fault;
int starts, closes, calls, stacks;
struct Stop {};
struct Worker {
    std::mutex mutex;
    std::condition_variable cv;
    bool ready = false, stop = false;
    std::thread thread;
};
using TaskHandle_t = Worker*;
thread_local Worker* current;
int xTaskCreateWithCaps(void (*run)(void*), const char*, int stack, void* arg, int, Worker** task, int caps) {
    assert(caps == MALLOC_CAP_SPIRAM && stack == stacks);
    if (fault == task_error) { *task = reinterpret_cast<Worker*>(1); return -1; }
    if (fault == null_task) return pdPASS;
    ++starts;
    *task = new Worker;
    (*task)->thread = std::thread([=, worker=*task] {
        current = worker;
        try { run(arg); } catch (const Stop&) {}
    });
    return pdPASS;
}
int ulTaskNotifyTake(int, int) {
    std::unique_lock<std::mutex> lock(current->mutex);
    current->cv.wait(lock, [] { return current->stop || current->ready; });
    if (current->stop) throw Stop{};
    current->ready = false;
    return 1;
}
void xTaskNotifyGive(Worker* task) {
    std::lock_guard<std::mutex> lock(task->mutex);
    task->ready = true;
    task->cv.notify_one();
}
void vTaskDeleteWithCaps(Worker* worker) {
    {
        std::lock_guard<std::mutex> lock(worker->mutex);
        worker->stop = true;
        worker->cv.notify_one();
    }
    worker->thread.join();
    delete worker;
}
int esp_opus_enc_open(int*, size_t, void** handle) {
    if (fault == no_codec) return -1;
    if (fault != null_codec) *handle = current;
    return fault == partial_open ? -1 : 0;
}
void esp_opus_enc_close(void* handle) { assert(handle == current); ++closes; }
int esp_opus_enc_get_frame_size(void*, int* n, int* cap) {
    *n = fault == zero_frame ? 0 : fault == odd_frame ? 1919 : fault == wrong_frame ? 960 : 1920;
    *cap = fault == no_capacity ? 0 : fault == large_capacity ? 65536 : 512;
    return fault == query_error ? -1 : 0;
}
int esp_opus_enc_process(void*, esp_audio_enc_in_frame_t* in, esp_audio_enc_out_frame_t* out) {
    assert(in->len == 1920 && out->len == 512);
    ++calls;
    out->buffer[0] = static_cast<uint8_t>(*reinterpret_cast<int16_t*>(in->buffer));
    out->encoded_bytes = fault == empty_packet ? 0 : fault == oversized_packet ? 513 : 1;
    return fault == process_error ? -1 : 0;
}
class WakeWordEncoder ''' + block(encoder, 'class WakeWordEncoder') + ';' + wrappers + r'''
template<class Detector> void check(int expected_stack) {
    stacks = expected_stack;
    for (int failure = task_error; failure <= oversized_packet; ++failure) {
        Detector detector;
        fault = static_cast<Fault>(failure);
        starts = closes = calls = 0;
        std::vector<int16_t> pcm(960, 9);
        std::vector<uint8_t> packet{42};
        detector.encoder_.Store(pcm.data(), pcm.size());
        detector.EncodeWakeWordData();
        assert(!detector.GetWakeWordOpus(packet) && packet.empty());
        assert(closes == (failure >= partial_open) && calls == (failure >= process_error));
        // A restart drops unsubmitted history, never the clip handed to the worker.
        fault = ok;
        detector.encoder_.Store(pcm.data(), pcm.size());
        detector.encoder_.ClearHistory();
        pcm.assign(960, 5);
        detector.encoder_.Store(pcm.data(), 512);
        detector.encoder_.Store(pcm.data(), 448);
        detector.EncodeWakeWordData();
        detector.encoder_.ClearHistory();
        assert(detector.GetWakeWordOpus(packet) && packet.size() == 1 && packet[0] == 5);
        assert(!detector.GetWakeWordOpus(packet) && packet.empty());
        assert(starts == 1 && closes == 1 + (failure >= partial_open));
        // Cancel the connection before drain, then start a fresh clip.
        detector.encoder_.Store(pcm.data(), pcm.size());
        detector.EncodeWakeWordData();
        pcm.assign(1921, 7);
        detector.encoder_.Store(pcm.data(), pcm.size());
        detector.EncodeWakeWordData();
        for (int i = 0; i < 2; ++i) assert(detector.GetWakeWordOpus(packet) && packet[0] == 7);
        assert(!detector.GetWakeWordOpus(packet));
        detector.EncodeWakeWordData();
        assert(!detector.GetWakeWordOpus(packet) && starts == 1);
        detector.encoder_.Store(pcm.data(), 959);
        detector.EncodeWakeWordData();
        assert(!detector.GetWakeWordOpus(packet));
        // Abandon the last turn. Teardown must join a pending worker safely.
        detector.encoder_.Store(pcm.data(), 960);
        detector.EncodeWakeWordData();
    }
}
#undef ESP_LOGE
#undef AS_OPUS_ENC_CONFIG
}
'''


def listening_fixture():
    """Exercise the firmware event handlers with a delayed audio transport."""
    main = Path(__file__).resolve().parents[1] / 'esp32-s3r16n8-idf/main'
    app = (main / 'application.cc').read_text(encoding='utf-8')
    protocol = (main / 'protocols/protocol.h').read_text(encoding='utf-8')
    machine = (main / 'device_state_machine.cc').read_text(encoding='utf-8')
    idle = block(app, 'void Application::HandleStateChangedEvent()').split('case kDeviceStateIdle:')[1].split('break;')[0]
    idle = idle[idle.index('audio_service_.EnableVoiceProcessing'):].strip()
    listening = block(app, 'void Application::HandleStateChangedEvent()').split('case kDeviceStateListening:')[1]
    listening = listening[listening.index('if (play_popup_on_listening_'):listening.index('break;')]
    return r'''
#include <atomic>
#include <cassert>
#include <deque>
#include <functional>
#include <string>

namespace listening {
#define vTaskDelay(...)
#define ESP_LOGI(...)
#define ESP_LOGE(...)
#define CONFIG_SEND_WAKE_WORD_DATA 1
''' + (main / 'device_state.h').read_text(encoding='utf-8') + '''
enum ListeningMode ''' + block(protocol, 'enum ListeningMode') + r''';
enum { kAbortReasonNone, kAbortReasonWakeWordDetected };
namespace Lang {
namespace Strings {
constexpr auto ERROR="error", OTA_UPGRADE="ota", UPGRADING="upgrading",
               NEW_VERSION="version", UPGRADE_FAILED="failed";
}
namespace Sounds { int OGG_POPUP, OGG_UPGRADE, OGG_EXCLAMATION; }
}
enum class PowerSaveLevel { PERFORMANCE, LOW_POWER };
struct Board {
    static Board& GetInstance() { static Board board; return board; }
    Board* GetDisplay() { return this; }
    void UpdateStatusBar(bool) {}
    std::string message;
    void SetChatMessage(const char*, const char* text) { message=text; }
    void SetPowerSaveLevel(PowerSaveLevel) {}
};
struct Ota {
    static bool Upgrade(const std::string&, std::function<void(int,size_t)> progress) {
        progress(51,2048);
        return false;
    }
};
struct Protocol {
    bool open=false, succeed=true;
    int opens=0, stops=0, detected=0;
    std::function<void()> during_open, before_stop, on_close;
    void CloseAudioChannel() { if (!open) return; open=false; if (on_close) on_close(); }
    bool IsAudioChannelOpened() { return open; }
    bool OpenAudioChannel() {
        ++opens;
        if (during_open) during_open();
        return open=succeed;
    }
    void SendStopListening() { if (before_stop) before_stop(); ++stops; }
    int starts=0, mode=-1;
    void SendStartListening(int value) { ++starts; mode=value; }
    int sent=0;
    bool SendAudio(int) { ++sent; return true; }
    void SendWakeWordDetected(const std::string& word) { assert(word=="test"); ++detected; }
};
struct Audio {
    bool enabled=false, running=true, restart=true;
    void Stop() { enabled=processing=running=false; }
    bool Start() { return running=restart; }
    bool IsRunning() { return running; }
    int encoded=0;
    bool processing=false, testing=false, playing=false;
    bool IsIdle() { return !testing && !playing; }
    int pending=0;
    void EnableAudioTesting(bool enable) { testing=enable; }
    void EnableVoiceProcessing(bool enable) { processing=enable; if (!enable) pending=0; }
    bool IsAudioProcessorRunning() { return processing; }
    void EnableWakeWordDetection(bool enable) { enabled=enable; }
    void WaitForPlaybackQueueEmpty() {}
    bool IsAfeWakeWord() { return true; }
    void PlaySound(int) {}
    void EncodeWakeWord() { ++encoded; }
    std::string wake_word="test";
    std::string TakeWakeWord() { auto word=wake_word; wake_word.clear(); return word; }
    int PopPacketFromSendQueue() { return pending ? pending-- : 0; }
    int PopWakeWordPacket() { return 0; }
};
struct App {
    using Application = App;
    DeviceState state=kDeviceStateIdle;
    Protocol channel;
    Protocol* protocol_=&channel;
    Audio audio_service_;
    bool play_popup_on_listening_=false;
    ListeningMode listening_mode_=kListeningModeAutoStop;
    std::atomic<bool> manual_listening_requested_{false};
    std::atomic<unsigned> channel_request_{0};
    bool EnsureAudioChannel(unsigned request, bool manual) ''' + block(app, 'bool Application::EnsureAudioChannel(') + r'''
    int event_group_=0;
    enum { MAIN_EVENT_START_LISTENING=1, MAIN_EVENT_STOP_LISTENING=2, MAIN_EVENT_TOGGLE_CHAT=4,
           MAIN_EVENT_SEND_AUDIO=8, MAIN_EVENT_CLOCK_TICK=16, MAIN_EVENT_NETWORK_CONNECTED=32,
           MAIN_EVENT_NETWORK_DISCONNECTED=64, pdPASS=1 };
    std::atomic<bool> network_connected_{false}, activation_running_{false};
    unsigned activation_failures_=0;
    int attempts=0, fail_count=0, alerts=0;
    void Alert(const char*, const char* text, const char* = "", int = 0) {
        ++alerts;
        Board::GetInstance().SetChatMessage("system",text);
    }
    void Reboot() { assert(false); }
    bool UpgradeFirmware(const std::string& url, const std::string& version="", bool during_activation=false)
        ''' + block(app,'bool Application::UpgradeFirmware(') + r'''
    void installCloseHandler() {
        auto& board=Board::GetInstance();
        channel.on_close=[this,&board]() ''' + block(app,'protocol_->OnAudioChannelClosed(') + r''';
    }
    void ActivationTask() {}
    static void vTaskDelete(void*) {}
    int xTaskCreate(void(*)(void*),const char*,int,void*,int,void*) {
        return ++attempts>fail_count ? pdPASS : 0;
    }
    void network(bool up) {
        network_connected_=up;
        event_group_|=up ? MAIN_EVENT_NETWORK_CONNECTED : MAIN_EVENT_NETWORK_DISCONNECTED;
    }
    void HandleNetworkDisconnectedEvent() ''' + block(app, 'void Application::HandleNetworkDisconnectedEvent()') + r'''
    void HandleNetworkConnectedEvent() {}
    void HandleActivationDoneEvent() {}
    void HandleStateChangedEvent() {
        if (state!=kDeviceStateListening) return;
        ''' + listening + '''
    }
    enum { MAIN_EVENT_ACTIVATION_DONE=128, MAIN_EVENT_STATE_CHANGED=256, MAIN_EVENT_WAKE_WORD_DETECTED=512 };
    void xEventGroupSetBits(int& bits, int flag) { bits |= flag; }
    std::deque<std::function<void()>> fifo;
    void Schedule(std::function<void()> f) { fifo.push_back(std::move(f)); }
    void drain() { while (!fifo.empty()) { fifo.front()(); fifo.pop_front(); } }
    void batch() {
        int bits=event_group_;
        event_group_=0;
        ''' + app[app.index('if (bits & MAIN_EVENT_NETWORK_CONNECTED)'):app.index('if (bits & MAIN_EVENT_VAD_CHANGE)')].rstrip() + '''
    }
    DeviceState GetDeviceState() { return state; }
    bool valid(DeviceState from, DeviceState to) ''' + block(machine, 'bool DeviceStateMachine::IsValidTransition(') + '''
    bool SetDeviceState(DeviceState next) {
        assert(valid(state, next));
        state=next;
        if (state==kDeviceStateIdle) {
            ''' + idle + '''
        }
        return true;
    }
    ListeningMode GetDefaultListeningMode() { return kListeningModeAutoStop; }
    int aborts=0;
    void AbortSpeaking(int) { ++aborts; }
''' + '\n'.join(
        '    void ' + sig + ' ' + block(app, 'void Application::' + sig)
        for sig in (
            'StartListening()', 'StopListening()', 'HandleStartListeningEvent()',
            'HandleStopListeningEvent()', 'HandleToggleChatEvent()', 'TryStartActivation(bool retry_tick)',
            'HandleWakeWordDetectedEvent(bool manual_event)', 'ContinueWakeWordInvoke(const std::string& wake_word, unsigned request)',
            'WakeWordInvoke(const std::string& wake_word)', 'SetListeningMode(ListeningMode mode)',
        )
    ) + r'''
};
void check() {
    // A Wi-Fi loss before the queued open cannot rely on a socket close callback.
    App pending;
    pending.installCloseHandler();
    pending.event_group_|=App::MAIN_EVENT_TOGGLE_CHAT;
    pending.batch();
    assert(pending.state==kDeviceStateConnecting && !pending.channel.opens);
    pending.network(false);
    pending.batch(); pending.drain();
    assert(pending.state==kDeviceStateIdle && pending.audio_service_.enabled && !pending.channel.opens);
    pending.network(true);
    pending.event_group_|=App::MAIN_EVENT_WAKE_WORD_DETECTED;
    pending.batch(); pending.drain();
    assert(pending.state==kDeviceStateListening && pending.channel.opens==1);

    // MQTT can receive the tool request without an audio channel. With a channel,
    // its queued close can run after the next listening request.
    for (bool opened : {false,true}) {
        for (bool manual : {false,true}) {
            App ota;
            ota.installCloseHandler();
            ota.channel.open=opened;
            ota.state=opened ? kDeviceStateListening : kDeviceStateIdle;
            assert(!ota.UpgradeFirmware("test"));
            assert(ota.state==kDeviceStateIdle && ota.audio_service_.enabled);
            assert(!ota.channel.open && ota.audio_service_.running);
            if (manual) ota.StartListening();
            else ota.event_group_|=App::MAIN_EVENT_TOGGLE_CHAT;
            ota.batch();
            ota.drain();
            assert(ota.state==kDeviceStateListening && ota.channel.opens==1);
        }
        App stopped;
        stopped.installCloseHandler();
        stopped.channel.open=opened;
        stopped.audio_service_.restart=false;
        assert(!stopped.UpgradeFirmware("test"));
        stopped.drain();
        assert(stopped.state!=kDeviceStateIdle && !stopped.audio_service_.running);
        assert(Board::GetInstance().message=="Audio service failed to restart");
    }
    // A startup check still has protocol activation to do before entering Idle.
    App startup;
    startup.protocol_=nullptr;
    startup.state=kDeviceStateActivating;
    assert(!startup.UpgradeFirmware("test","v2",true));
    startup.drain();
    assert(startup.state!=kDeviceStateIdle && startup.audio_service_.running);
    assert(!startup.audio_service_.enabled);
    for (bool opened : {true,false}) {
        App both;
        both.channel.open=opened;
        both.StartListening();
        both.event_group_|=App::MAIN_EVENT_WAKE_WORD_DETECTED;
        both.batch(); both.drain();
        assert(both.state==kDeviceStateListening && both.listening_mode_==kListeningModeManualStop);
        assert(!both.aborts && !both.channel.starts && !both.audio_service_.enabled);
        both.HandleStateChangedEvent();
        assert(both.channel.starts==1 && both.channel.mode==kListeningModeManualStop);
        both.audio_service_.wake_word="test"; // a callback that was already queued
        both.HandleWakeWordDetectedEvent(false);
        assert(!both.aborts && both.channel.starts==1 && !both.audio_service_.enabled);
        both.manual_listening_requested_=false; // release before the main task processes STOP
        both.audio_service_.wake_word="test";
        both.HandleWakeWordDetectedEvent(false);
        assert(!both.aborts && both.channel.starts==1 && !both.audio_service_.enabled);
        both.audio_service_.wake_word="test";
        both.StopListening();
        both.event_group_|=App::MAIN_EVENT_WAKE_WORD_DETECTED;
        both.batch();
        assert(both.state==kDeviceStateIdle && both.audio_service_.enabled);
        assert(!both.channel.detected && both.channel.starts==1 && both.channel.stops==1);
        both.HandleWakeWordDetectedEvent(false);  // consumed event cannot be replayed
        assert(!both.channel.detected);
    }
    App automatic;
    automatic.state=kDeviceStateListening;
    automatic.channel.open=true;
    automatic.event_group_|=App::MAIN_EVENT_WAKE_WORD_DETECTED;
    automatic.batch();
    assert(automatic.channel.starts==1 && automatic.aborts==1 && automatic.audio_service_.enabled);
    automatic.event_group_|=App::MAIN_EVENT_WAKE_WORD_DETECTED;
    automatic.batch();
    assert(automatic.channel.starts==1 && automatic.aborts==1);  // stale event bit
    for (int release : {0,1,2}) {
        App tap;
        tap.StartListening();
        if (release==0) tap.StopListening();  // same batch
        tap.batch();
        if (release==1) { tap.StopListening(); tap.batch(); }
        if (release==2) tap.channel.during_open=[&] { tap.StopListening(); };
        tap.drain();
        assert(tap.state==kDeviceStateIdle && tap.channel.stops==0);
        assert(tap.channel.opens==(release==2));
    }
    App hold;
    hold.StartListening(); hold.batch(); hold.drain();
    assert(hold.state==kDeviceStateListening && hold.listening_mode_==kListeningModeManualStop);
    hold.audio_service_.processing=true;
    hold.audio_service_.pending=2;
    hold.event_group_|=App::MAIN_EVENT_SEND_AUDIO;
    hold.channel.before_stop=[&] {
        assert(!hold.audio_service_.processing && !hold.audio_service_.pending && !hold.channel.sent);
    };
    hold.StopListening(); hold.batch();
    hold.audio_service_.pending=1;
    hold.event_group_|=App::MAIN_EVENT_SEND_AUDIO;
    hold.batch();
    assert(!hold.audio_service_.processing && !hold.channel.sent && !hold.audio_service_.pending);
    assert(hold.channel.open && hold.channel.stops==1 && hold.state==kDeviceStateIdle);
    hold.HandleWakeWordDetectedEvent(false); hold.drain();
    assert(hold.channel.opens==1 && hold.channel.detected==1 && hold.state==kDeviceStateListening);
    for (bool opened : {false,true}) {
        for (bool explicit_call : {false,true}) {
            App wake;
            wake.channel.open=opened;
            if (explicit_call) wake.WakeWordInvoke("test");
            else wake.HandleWakeWordDetectedEvent(false);
            wake.StopListening(); wake.batch(); wake.drain();
            assert(wake.channel.opens==!opened && wake.audio_service_.encoded==1);
            assert(wake.channel.detected==1 && wake.state==kDeviceStateListening);
            wake.StopListening(); wake.batch();
            assert(wake.state==kDeviceStateListening && wake.channel.stops==0);
        }
    }
    App fast;
    fast.StartListening(); fast.StopListening(); fast.StartListening();
    fast.batch(); fast.drain();
    assert(fast.state==kDeviceStateListening && fast.channel.stops==0);
    fast.audio_service_.processing=true;
    fast.audio_service_.pending=2;
    fast.event_group_|=App::MAIN_EVENT_SEND_AUDIO;
    fast.StopListening(); fast.StartListening(); fast.batch();
    assert(fast.state==kDeviceStateListening && fast.channel.stops==1);
    assert(!fast.audio_service_.processing && !fast.audio_service_.pending && !fast.channel.sent);
    fast.audio_service_.processing=true;
    fast.audio_service_.pending=1;
    fast.event_group_|=App::MAIN_EVENT_SEND_AUDIO;
    fast.batch();
    assert(fast.channel.sent==1);

    for (bool toggle : {false,true}) {
        for (int order : {0,1,2,3}) {
            App setup;
            setup.state=kDeviceStateWifiConfiguring;
            if (toggle) setup.event_group_|=App::MAIN_EVENT_TOGGLE_CHAT;
            else setup.StartListening();
            setup.batch();
            assert(setup.state==kDeviceStateAudioTesting && setup.audio_service_.testing);
            if (order!=0) setup.network(true);
            if (order==1) setup.batch();
            if (order==3) setup.network(false);
            if (toggle) setup.event_group_|=App::MAIN_EVENT_TOGGLE_CHAT;
            else setup.StopListening();
            setup.batch();
            assert(!setup.audio_service_.testing);
            if (order==0 || order==3) {
                assert(setup.attempts==0 && setup.state==kDeviceStateWifiConfiguring);
                setup.network(true); setup.batch();
            }
            assert(setup.attempts==1 && setup.state==kDeviceStateActivating);
            setup.network(true); setup.batch();
            assert(setup.attempts==1);
        }
    }
    for (bool online : {true,false}) {
        App limit;
        limit.state=kDeviceStateWifiConfiguring;
        limit.event_group_|=App::MAIN_EVENT_TOGGLE_CHAT;
        limit.batch();
        auto tick=[&](){ limit.event_group_|=App::MAIN_EVENT_CLOCK_TICK; limit.batch(); };
        limit.network(online);
        tick();
        assert(limit.state==kDeviceStateAudioTesting && limit.audio_service_.testing);
        limit.audio_service_.testing=false;
        limit.audio_service_.playing=true;
        tick();
        assert(limit.attempts==0 && limit.state==kDeviceStateAudioTesting);
        limit.audio_service_.playing=false;
        tick();
        if (!online) {
            assert(limit.attempts==0 && limit.state==kDeviceStateWifiConfiguring);
            limit.network(true);
        }
        for (int i=0;i<30;++i) tick();
        assert(limit.attempts==1 && limit.state==kDeviceStateActivating);
    }
    App offline;
    offline.state=kDeviceStateStarting;
    offline.fail_count=1;
    offline.network(true); offline.batch();
    offline.network(false);
    offline.event_group_|=App::MAIN_EVENT_CLOCK_TICK; offline.batch();
    assert(offline.attempts==1 && !offline.activation_running_);
    offline.network(true); offline.batch();
    assert(offline.attempts==2 && offline.activation_running_);

    for (int failures : {1,2,10}) {
        App boot;
        boot.fail_count=failures;
        boot.state=kDeviceStateStarting;
        boot.network(true); boot.batch();
        assert(boot.state==kDeviceStateWifiConfiguring && !boot.activation_running_);
        boot.network(true); boot.batch();
        assert(boot.attempts==1);
        for (int n=0; n<10; ++n) {
            boot.event_group_|=App::MAIN_EVENT_CLOCK_TICK; boot.batch();
        }
        if (failures<3) {
            assert(boot.activation_running_ && boot.attempts==failures+1 && !boot.alerts);
        } else {
            assert(!boot.activation_running_ && boot.attempts==3 && boot.alerts==1);
            boot.fail_count=0; boot.network(false); boot.network(true); boot.batch();
            assert(boot.attempts==4 && boot.activation_running_);
        }
    }
    App failed;
    failed.channel.succeed=false;
    failed.HandleWakeWordDetectedEvent(false); failed.drain();
    assert(failed.state==kDeviceStateIdle && failed.audio_service_.enabled);
    assert(failed.channel.detected==0);
    App stale;
    stale.HandleWakeWordDetectedEvent(false);
    stale.SetDeviceState(kDeviceStateIdle);
    stale.drain();
    assert(stale.channel.opens==0 && stale.audio_service_.enabled);
    App replaced;
    replaced.HandleWakeWordDetectedEvent(false);
    replaced.SetDeviceState(kDeviceStateIdle);
    replaced.StartListening(); replaced.batch(); replaced.drain();
    assert(replaced.channel.detected==0 && replaced.state==kDeviceStateListening);
    assert(replaced.listening_mode_==kListeningModeManualStop);
    App interrupted;
    interrupted.channel.during_open=[&] { interrupted.SetDeviceState(kDeviceStateIdle); };
    interrupted.HandleWakeWordDetectedEvent(false); interrupted.drain();
    assert(interrupted.state==kDeviceStateIdle && interrupted.channel.detected==0);
}
#undef ESP_LOGI
#undef ESP_LOGE
#undef CONFIG_SEND_WAKE_WORD_DATA
#undef vTaskDelay
}
'''


def voice_fixture(main, audio):
    """Run real AFE worker and queue admission across deterministic turn changes."""
    wake = (main / 'audio/wake_words/afe_wake_word.cc').read_text(encoding='utf-8')
    detector = (main / 'audio/wake_word.h').read_text(encoding='utf-8')
    voice = (main / 'audio/processors/afe_audio_processor.cc').read_text(encoding='utf-8')
    direct = (main / 'audio/processors/no_audio_processor.cc').read_text(encoding='utf-8')
    codec = (main / 'audio/codecs/no_audio_codec.cc').read_text(encoding='utf-8')
    capture = block(audio, 'void AudioService::AudioInputTask()')
    capture = capture[capture.index('/* Feed the wake word'):capture.index('// Read timeout/')]
    return r"""
#include <algorithm>
namespace turns {
#define ESP_LOGI(...)
#define ESP_LOGW(...)
#define pdMS_TO_TICKS(n) (n)
enum {VAD_SPEECH, VAD_SILENCE, PROCESSOR_RUNNING=1, portMAX_DELAY=-1, pdFALSE=0, pdTRUE=1,
      ESP_FAIL=-1, kAudioTaskTypeEncodeToSendQueue, MAX_ENCODE_TASKS_IN_QUEUE=2, MAX_TIMESTAMPS_IN_QUEUE=2};
struct Packet { int16_t* data; int data_size, vad_state; int ret_value=0, wakeup_state=1, wakenet_model_index=1; };
struct Reader {
    std::deque<Packet> pending;
    Packet last;
    std::function<void()> during_fetch;
    int get_fetch_chunksize(int*) { return 160; }
    int get_feed_chunksize(int*) { return 256; }
    std::vector<int16_t> fed;
    void feed(int*, int16_t* data) { fed.insert(fed.end(), data, data+256); }
    void reset_buffer(int*) { pending.clear(); }
    Packet* fetch_with_delay(int*, int ticks) {
        assert(ticks > 0);
        if (pending.empty()) throw 1;
        last = pending.front();
        pending.pop_front();
        if (during_fetch) during_fetch();
        return &last;
    }
};
struct Input {
    std::atomic<uint32_t> session_{0};
    uint32_t InputSession() { return session_.load(); }
    struct { int input_channels() { return 1; } } codec, *codec_=&codec;
};
struct Processor : Input {
    Reader reader, *afe_iface_=&reader;
    int event_group_=1, *afe_data_=&event_group_, bits=0, frame_samples_=960;
    bool is_speaking_=false;
    uint32_t output_session_=0;
    void Feed(std::vector<int16_t>&& data, uint32_t session) """ + block(voice,"void AfeAudioProcessor::Feed(") + """
    std::mutex input_buffer_mutex_;
    std::vector<int16_t> input_buffer_, output_buffer_;
    std::function<void(bool)> vad_state_change_callback_;
    std::function<void(std::vector<int16_t>&&)> output_callback_;
    void xEventGroupSetBits(int,int b){bits|=b;}
    void xEventGroupClearBits(int,int b){bits&=~b;}
    int xEventGroupGetBits(int){return bits;}
    void xEventGroupWaitBits(int,int,int,int,int){assert(bits);}
    void Start() """ + block(voice,'void AfeAudioProcessor::Start(') + """
    void Stop() """ + block(voice,'void AfeAudioProcessor::Stop(') + """
    bool IsRunning() """ + block(voice,'bool AfeAudioProcessor::IsRunning(') + """
    bool IsCurrentOutput() """ + block(voice,'bool AfeAudioProcessor::IsCurrentOutput(') + """
    void AudioProcessorTask() """ + block(voice,'void AfeAudioProcessor::AudioProcessorTask(') + """
    void push(std::vector<int16_t>& samples, int state=VAD_SPEECH) {
        reader.pending.push_back({samples.data(), int(samples.size()*2), state});
        try { AudioProcessorTask(); } catch(int) {}
    }
};
struct Direct : Input {
    bool is_running_=false;
    int frame_samples_=256;
    uint32_t output_session_=0;
    std::vector<int16_t> output_buffer_, fed;
    std::function<void(std::vector<int16_t>&&)> output_callback_=[this](auto&& frame){
        assert(IsCurrentOutput());
        fed=std::move(frame);
    };
    void Start() """ + block(direct,'void NoAudioProcessor::Start(') + """
    void Stop() """ + block(direct,'void NoAudioProcessor::Stop(') + """
    bool IsRunning() """ + block(direct,'bool NoAudioProcessor::IsRunning(') + """
    bool IsCurrentOutput() """ + block(direct,'bool NoAudioProcessor::IsCurrentOutput(') + """
    void Feed(std::vector<int16_t>&& data, uint32_t session) """ + block(direct,'void NoAudioProcessor::Feed(') + """
};
enum { AS_EVENT_AUDIO_PROCESSOR_RUNNING=1, AS_EVENT_WAKE_WORD_RUNNING=2,
       DETECTION_RUNNING_EVENT=1, WAKENET_DETECTED=1 };
struct Wake : Input {
    Reader reader, *afe_iface_=&reader;
    int event_group_=1, *afe_data_=&event_group_, bits=0;
    std::mutex input_buffer_mutex_;
    std::vector<int16_t> input_buffer_;
    std::vector<std::string> wake_words_={"test"};
    std::string last_detected_wake_word_;
    int callbacks=0;
    std::function<void(const std::string&)> wake_word_detected_callback_=
        [this](const std::string& word){ assert(word=="test"); ++callbacks; };
    struct {
        size_t count=0;
        void Store(const int16_t*,size_t n){count+=n;}
        void ClearHistory(){count=0;}
    } encoder_;
    void xEventGroupSetBits(int,int b){bits|=b;}
    void xEventGroupClearBits(int,int b){bits&=~b;}
    int xEventGroupGetBits(int){return bits;}
    void xEventGroupWaitBits(int,int,int,int,int){if(!bits) throw 1;}
    std::string TakeDetectedWakeWord() """ + block(detector,'std::string TakeDetectedWakeWord(') + """
    void Start() """ + block(wake,'void AfeWakeWord::Start(') + """
    void Stop() """ + block(wake,'void AfeWakeWord::Stop(') + """
    void StopLocked() """ + block(wake,'void AfeWakeWord::StopLocked(') + """
    void Feed(const std::vector<int16_t>& data, uint32_t session) """ + block(wake,'void AfeWakeWord::Feed(') + """
    void AudioDetectionTask() """ + block(wake,'void AfeWakeWord::AudioDetectionTask(') + """
    void detect() {
        reader.pending.push_back({reader.fed.data(),512,0});
        try { AudioDetectionTask(); } catch (int) {}
    }
};
template<class ProcessorType> struct Capture {
    ProcessorType* audio_processor_;
    Wake wake, *wake_word_=&wake;
    int value=11;
    std::function<void()> during_read;
    bool ReadAudioData(std::vector<int16_t>& data,int rate,int samples) {
        assert(rate==16000 && samples==160);
        data.assign(samples,value);
        if (during_read) during_read();
        return true;
    }
    void read(int bits=AS_EVENT_AUDIO_PROCESSOR_RUNNING) {
        do { """ + capture + """ } while(false);
    }
};
template<class Backend> void check_input(Backend& processor, std::vector<int16_t>& fed) {
    Capture<Backend> mic{&processor};
    processor.Start();
    mic.read();  // partial frame
    mic.during_read = [&](){ processor.Stop(); };
    mic.read();
    processor.Start();
    mic.during_read = [&](){ processor.Stop(); processor.Start(); };
    mic.read();  // read began before Stop, but returned after Start
    mic.during_read = nullptr;
    mic.value=22;
    mic.read();
    assert(fed.empty());
    mic.read();
    assert(fed==std::vector<int16_t>(256,22));
}
struct AudioTask {int type, timestamp; uint32_t encode_epoch=0; std::vector<int16_t> pcm;};
struct Queue {
    Processor* audio_processor_;
    unsigned voice_epoch_=0, testing_epoch_=0;
    bool service_stopped_=false;
    std::mutex audio_queue_mutex_;
    std::deque<int> timestamp_queue_;
    std::deque<std::unique_ptr<AudioTask>> audio_encode_queue_;
    struct Gate {
        std::function<void()> on_full;
        void notify_all() {}
        void wait(std::unique_lock<std::mutex>& lock, std::function<bool()> ready) {
            if (!ready()) { lock.unlock(); on_full(); lock.lock(); }
            assert(ready());
        }
    } audio_queue_cv_;
    void submit(int type, std::vector<int16_t>&& pcm, uint32_t testing_epoch=0) """ + block(audio,'void AudioService::PushTaskToEncodeQueue(') + """
};
void check() {
    Processor afe;
    Direct direct;
    Capture<Direct> mic{&direct};
    auto& wake=mic.wake;
    wake.Start();
    mic.during_read=[&] { wake.Stop(); wake.Start(); };
    mic.read(AS_EVENT_WAKE_WORD_RUNNING);
    mic.during_read=nullptr;
    mic.value=22;
    mic.read(AS_EVENT_WAKE_WORD_RUNNING);
    assert(wake.reader.fed.empty());
    mic.read(AS_EVENT_WAKE_WORD_RUNNING);
    assert(wake.reader.fed==std::vector<int16_t>(256,22));
    for (bool restart : {false,true}) {
        wake.Start();
        wake.reader.during_fetch=[&] { wake.Stop(); if(restart) wake.Start(); };
        wake.detect();
        assert(!wake.encoder_.count && !wake.callbacks && wake.TakeDetectedWakeWord().empty());
        assert(bool(wake.bits)==restart);
    }
    wake.reader.during_fetch=nullptr;
    wake.detect();
    assert(wake.callbacks==1 && wake.encoder_.count==256 && !wake.bits);
    assert(wake.TakeDetectedWakeWord()=="test" && wake.TakeDetectedWakeWord().empty());
    assert(wake.encoder_.count==256);  // pending clip is still available for the normal encoder path
    wake.Start();
    assert(!wake.encoder_.count);
    wake.detect();
    wake.Stop(); wake.Start();
    assert(wake.callbacks==2 && wake.TakeDetectedWakeWord().empty());
    check_input(afe,afe.reader.fed);
    check_input(direct,direct.fed);
    for (int n : {160,256,320,480,512,800,960}) {
        Processor p;
        int starts=0, ends=0, frames=0;
        p.vad_state_change_callback_=[&](bool b){ b ? ++starts : ++ends; };
        p.output_callback_=[&](std::vector<int16_t>&& frame){
            assert(frame.size()==960);
            assert(std::all_of(frame.begin(), frame.end(), [](int x){return x==22;}));
            ++frames;
        };
        std::vector<int16_t> old(n,11), first(160,22), rest(800,22), full(960,22);
        p.Start();
        p.push(n==960 ? full : old);
        p.Stop();
        p.Start();
        frames=0;
        p.push(first);
        assert(frames==0 && starts==2);
        p.push(rest);
        assert(frames==1 && starts==2);
        p.push(full,VAD_SILENCE);
        p.push(full);
        assert(frames==3 && starts==3 && ends==1);
    }
    Processor p;
    Queue q{&p};
    p.Start();
    int events=0;
    p.vad_state_change_callback_=[&](bool){++events;};
    p.output_callback_=[&](std::vector<int16_t>&& frame){q.submit(kAudioTaskTypeEncodeToSendQueue,std::move(frame));};
    std::vector<int16_t> old(960,11), full(960,22);
    p.reader.during_fetch=[&](){p.Stop();p.Start();};
    p.push(old);
    assert(events==0 && q.audio_encode_queue_.empty());
    p.reader.during_fetch=nullptr;
    p.push(full);
    p.push(full);
    q.timestamp_queue_.push_back(77);
    q.audio_queue_cv_.on_full=[&](){p.Stop();p.Start();};
    p.push(old);
    assert(q.audio_encode_queue_.size()==2 && q.timestamp_queue_.size()==1);
    q.audio_encode_queue_.clear();
    p.push(full);
    assert(q.audio_encode_queue_.size()==1 && q.audio_encode_queue_.front()->timestamp==77);
    assert(events==2);
    q.testing_epoch_=3;
    q.submit(1,{1},1); // Capture returned after a new recording began.
    assert(q.audio_encode_queue_.size()==1);
    q.submit(1,{2},3);
    assert(q.audio_encode_queue_.back()->encode_epoch==3);
    q.audio_queue_cv_.on_full=[&](){q.testing_epoch_=5;};
    q.submit(1,{3},3); // Recording restarted while waiting for encoder space.
    assert(q.audio_encode_queue_.size()==2);
}
#undef ESP_LOGI
#undef ESP_LOGW
#undef pdMS_TO_TICKS
#define pdMS_TO_TICKS(ms) ((ms)*hz/1000)
struct Mic {
    int hz, rx_handle_=0;
    enum { ESP_OK=0 };
    int i2s_channel_read(int, void*, size_t, size_t*, uint32_t timeout_ms) {
        assert(timeout_ms==200 && pdMS_TO_TICKS(timeout_ms)==hz/5);
        return -1;
    }
    int Read(int16_t* dest, int samples) """ + block(codec,'int NoAudioCodec::Read(') + """
};
#undef pdMS_TO_TICKS
}
"""


def startup_fixture(main, audio):
    """Replay startup with deferred task entries and failing FreeRTOS/AFE calls."""
    wake = (main / 'audio/wake_words/afe_wake_word.cc').read_text(encoding='utf-8')
    voice = (main / 'audio/processors/afe_audio_processor.cc').read_text(encoding='utf-8')
    return r"""
#include <cstdlib>
#include <cstring>
#include <sstream>
namespace startup {
#define ESP_LOGI(...)
#define ESP_LOGE(...)
#define ESP_LOGD(...)
#define ESP_WN_PREFIX "wn"
#define ESP_NSNET_PREFIX "ns"
#define ESP_VADN_PREFIX "vad"
#define CONFIG_USE_AUDIO_PROCESSOR 1
enum { AFE_MODE_HIGH_PERF, AFE_TYPE_SR, AFE_TYPE_VC, AFE_MEMORY_ALLOC_MORE_PSRAM,
       AEC_MODE_SR_HIGH_PERF, AEC_MODE_VOIP_HIGH_PERF, AFE_NS_MODE_NET, VAD_MODE_0,
       OPUS_FRAME_DURATION_MS=60, PROCESSOR_RUNNING=1, DETECTION_RUNNING_EVENT=2,
       AS_EVENT_AUDIO_TESTING_RUNNING=4, AS_EVENT_WAKE_WORD_RUNNING=8, AS_EVENT_AUDIO_PROCESSOR_RUNNING=16,
       pdPASS=1, pdTRUE=1, ESP_OK=0, eSetValueWithOverwrite=1, tskNO_AFFINITY=-1, portMAX_DELAY=-1 };
struct AudioCodec { int input_reference(){return 0;} int input_channels(){return 1;} };
struct srmodel_list_t { int num=1; char name[3]="wn"; char* model_name[1]={name}; };
srmodel_list_t* esp_srmodel_init(const char*) { return nullptr; }
char* esp_srmodel_filter(srmodel_list_t* p, const char*, void*) { assert(p); return p->name; }
char* esp_srmodel_get_wake_words(srmodel_list_t*, char*) {
    return strcpy(static_cast<char*>(std::malloc(5)), "wake");
}
int bits=0, attempts=0, fail=0, contexts=0, configs=0, entered=0, exits=0;
int xEventGroupCreate(){return 1;}
int xEventGroupGetBits(int){return bits;}
void xEventGroupSetBits(int, int b){bits|=b;}
void xEventGroupClearBits(int, int b){bits&=~b;}
void esp_ae_rate_cvt_reset(void*){}
struct afe_config_t {
    int aec_init, aec_mode, afe_perferred_core, afe_perferred_priority, memory_alloc_mode;
    int vad_mode, vad_min_noise_ms, ns_init, afe_ns_mode, agc_init, vad_init;
    char *vad_model_name, *ns_model_name;
};
afe_config_t* afe_config_init(const char*, srmodel_list_t*, int, int){
    if (fail==-1) return nullptr;
    ++configs;
    return new afe_config_t{};
}
void afe_config_free(afe_config_t* p){
    assert(!p->vad_model_name && !p->ns_model_name);
    --configs;
    delete p;
}
struct Interface {
    int* create_from_config(afe_config_t*){ if (fail==-3) return nullptr; ++contexts; return new int(160); }
    int get_feed_chunksize(int* p){return fail==-4 ? 0 : *p;}
    int get_fetch_chunksize(int* p){return fail==-5 ? 0 : *p;}
    void destroy(int* p){--contexts; delete p;}
} iface;
Interface* esp_afe_handle_from_config(afe_config_t*){return fail==-2 ? nullptr : &iface;}
using TaskFunction_t = void(*)(void*);
using BaseType_t = int;
using UBaseType_t = unsigned;
struct Worker { TaskFunction_t run; void* arg; } workers[3];
using TaskHandle_t = Worker*;
int notice=0;
int ulTaskNotifyTake(int,int){assert(notice);return notice;}
void vTaskDelete(void* p){assert(!p);++exits;}
int xTaskCreatePinnedToCore(TaskFunction_t run, const char*, int, void* arg, int, Worker** handle, int){
    if (++attempts == fail) { *handle=nullptr; return -1; }
    *handle=&workers[attempts-1];
    **handle={run,arg};
    return pdPASS;
}
int xTaskCreate(TaskFunction_t, const char*, int, void*, int, void*){
    return ++attempts == fail ? -1 : pdPASS;
}
void xTaskNotify(Worker* worker, int value, int) {
    notice=value;
    worker->run(worker->arg);
    notice=0;
}
int esp_timer_start_periodic(int, int){return fail==4 ? -1 : ESP_OK;}
void esp_timer_stop(int){}
struct Backend {
    AudioCodec* codec_=nullptr;
    Interface* afe_iface_=nullptr;
    int *afe_data_=nullptr, event_group_=1;
    ~Backend(){if(afe_data_) afe_iface_->destroy(afe_data_);}
    int stops=0;
    void Stop(){bits=0; ++stops;}
};
struct AfeWakeWord: Backend {
    std::mutex input_buffer_mutex_;
    unsigned session_=0;
    std::string last_detected_wake_word_;
    struct { void ClearHistory(){} } encoder_;
    srmodel_list_t* models_=nullptr;
    bool owns_models_=false;
    std::vector<std::string> wake_words_;
    void AudioDetectionTask(){}
    bool Initialize(AudioCodec* codec, srmodel_list_t* models_list) """ + block(wake,'bool AfeWakeWord::Initialize(') + """
    void Start() """ + block(wake,'void AfeWakeWord::Start(') + """
};
struct AfeAudioProcessor: Backend {
    std::mutex input_buffer_mutex_;
    int frame_samples_=0;
    std::vector<int> output_buffer_;
    void AudioProcessorTask(){}
    void Initialize(AudioCodec* codec, int frame_duration_ms, srmodel_list_t* models_list) """ + block(voice,'void AfeAudioProcessor::Initialize(') + """
    size_t GetFeedSize() """ + block(voice,'size_t AfeAudioProcessor::GetFeedSize(') + """
    void Start() """ + block(voice,'void AfeAudioProcessor::Start(') + """
};
struct AudioService {
    int event_group_=1, audio_power_timer_=1;
    bool service_stopped_=true, wake_word_initialized_=false, audio_processor_initialized_=false, audio_input_need_warmup_=false;
    std::mutex input_resampler_mutex_, audio_queue_mutex_, audio_power_mutex_;
    std::condition_variable audio_queue_cv_;
    bool voice_detected_ = false;
    int decoder_epoch_ = 0;
    unsigned voice_epoch_=0, testing_epoch_=0;
    std::deque<int> audio_encode_queue_, audio_decode_queue_, audio_playback_queue_;
    std::deque<int> audio_testing_queue_, audio_send_queue_, timestamp_queue_;
    void* input_resampler_=nullptr;
    AfeWakeWord wake, *wake_word_=&wake;
    AfeAudioProcessor voice, *audio_processor_=&voice;
    AudioCodec codec, *codec_=&codec;
    srmodel_list_t models, *models_list_=&models;
    void SetMusicMode(bool){}
    void ResetDecoder(){}
    void AudioInputTask(){++entered;}
    void AudioOutputTask(){++entered;}
    void OpusCodecTask(){++entered;}
    bool Start() """ + block(audio,'bool AudioService::Start(') + """
    void Stop() """ + block(audio,'void AudioService::Stop(') + """
    bool EnsureAudioProcessor() """ + block(audio,'bool AudioService::EnsureAudioProcessor(') + """
    void EnableWakeWordDetection(bool enable) """ + block(audio,'void AudioService::EnableWakeWordDetection(') + """
    void EnableVoiceProcessing(bool enable) """ + block(audio,'void AudioService::EnableVoiceProcessing(') + """
};
void check(){
    for(int error : {1,2,3,4}){
        AudioService svc;
        fail=error;
        attempts=entered=exits=0;
        assert(!svc.Start() && svc.service_stopped_);
        assert(entered==0 && exits==error-1);
        fail=attempts=exits=0;
        assert(svc.Start() && svc.Start());
        assert(entered==3 && attempts==3 && exits==3);
    }
    for(bool wake : {true,false}) for(int error : {-1,-2,-3,-4,-5,1}){
        AudioService svc;
        svc.service_stopped_=false;
        auto enable=[&](bool on){
            if(wake) svc.EnableWakeWordDetection(on);
            else svc.EnableVoiceProcessing(on);
        };
        auto running=wake ? AS_EVENT_WAKE_WORD_RUNNING : AS_EVENT_AUDIO_PROCESSOR_RUNNING;
        fail=error;
        bits=attempts=0;
        enable(true);
        assert(!bits && !svc.wake_word_initialized_ && !svc.audio_processor_initialized_);
        assert(configs==0 && contexts==0);
        enable(false);
        fail=attempts=0;
        enable(true);
        assert((bits & running) && contexts==1 && !configs);
        svc.voice_detected_=true;
        enable(false);
        if (!wake) {
            assert(!svc.voice_detected_);
            svc.audio_send_queue_.push_back(22);
            svc.timestamp_queue_.push_back(77);
            auto epoch=svc.voice_epoch_;
            enable(false);
            assert(svc.voice_epoch_!=epoch && svc.audio_send_queue_.empty() && svc.timestamp_queue_.empty());
        }
        enable(true);
        assert((bits & running) && attempts==1);
        assert(!wake || svc.wake.wake_words_.size()==1);
        if (wake) {
            int previous=svc.wake.stops;
            svc.Stop();
            assert(svc.wake.stops==previous+1);
        } else {
            svc.voice_detected_=true;
            svc.audio_send_queue_.push_back(22);
            svc.timestamp_queue_.push_back(77);
            int previous=svc.voice.stops;
            svc.Stop();
            assert(svc.voice.stops==previous+1 && !svc.voice_detected_);
            assert(svc.audio_send_queue_.empty() && svc.timestamp_queue_.empty());
            attempts=0;
            assert(svc.Start() && !(bits & running));
            enable(true);
            assert(bits & running);
        }
    }
    assert(!contexts && !configs);
}
#undef CONFIG_USE_AUDIO_PROCESSOR
#undef ESP_WN_PREFIX
#undef ESP_NSNET_PREFIX
#undef ESP_VADN_PREFIX
#undef ESP_LOGI
#undef ESP_LOGE
#undef ESP_LOGD
}
"""


def fixture():
    main = Path(__file__).resolve().parents[1] / 'esp32-s3r16n8-idf/main'
    app = (main / 'application.cc').read_text(encoding='utf-8')
    audio = (main / 'audio/audio_service.cc').read_text(encoding='utf-8')
    opened = block(app, 'protocol_->OnAudioChannelOpened(')
    incoming = block(app, 'protocol_->OnIncomingJson(')
    tts = incoming[incoming.index('auto type ='):incoming.index('else if (strcmp(type->valuestring, "stt")')]
    states = block(app, 'void Application::HandleStateChangedEvent()')
    speaking = states.split('case kDeviceStateSpeaking:')[1].split('break;')[0]
    speaking = speaking[speaking.index('if (listening_mode_'):]
    listening = states.split('case kDeviceStateListening:')[1].split('break;')[0]
    listening = listening[listening.index('if (play_popup_on_listening_'):listening.index('#ifdef')]
    assert 'ResetDecoder' not in speaking
    mcp = (main / 'mcp_server.cc').read_text(encoding='utf-8')
    integers = block(mcp, 'argument.type() == kPropertyTypeInteger && cJSON_IsNumber(value)')
    return (listening_fixture() + playback_fixture() + rate_fixture(audio)
            + encoder_fixture(audio) + wake_encoder_fixture(main) + voice_fixture(main, audio)
            + startup_fixture(main, audio)) + r'''
#include <atomic>
#include <cassert>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <condition_variable>
#include <cstdint>
#include <cstring>
#include <string>

#include <stdexcept>
struct IntArgument {
    int mode=0;
    std::string name(){ return "mode"; }
    template<class T> void set_value(T n){ mode=n; }
};
void check_mcp_integer() {
    auto parse=[](double d,int i) {
        IntArgument argument;
        bool found=false;
        struct { double valuedouble; int valueint; } number{d,i}, *value=&number;
        ''' + integers + '''
        assert(found);
        return argument.mode;
    };
    assert(parse(19.0,19)==19 && parse(0,0)==0 && parse(22,22)==22);
    for (double d : {-0.5,1.75,16.8,19.7,22.3,2147483648.}) {
        try { parse(d,d>2147483647 ? 2147483647 : int(d)); assert(false); }
        catch (const std::invalid_argument&) {}
    }
}

struct Field { bool string; const char* valuestring; };
struct Message { const Field* type; const Field* state; const Field* text; };
const Field* cJSON_GetObjectItem(const Message* root, const char* name) {
    if (!strcmp(name, "type")) return root->type;
    if (!strcmp(name, "state")) return root->state;
    if (!strcmp(name, "text")) return root->text;
    return nullptr;
}
bool cJSON_IsString(const Field* field) { return field && field->string; }
struct Display {
    std::string last;
    void SetChatMessage(const char*, const char* text) { last=text; }
};

using AudioStreamPacket = int;
enum { kDeviceStateIdle, kDeviceStateListening, kDeviceStateSpeaking,
       kListeningModeManualStop, kListeningModeAutoStop, kListeningModeRealtime,
       MAX_DECODE_PACKETS_IN_QUEUE=40 };

struct Audio {
    std::mutex audio_queue_mutex_, decoder_mutex_;
    std::condition_variable audio_queue_cv_;
    std::deque<int> audio_decode_queue_, audio_playback_queue_, audio_testing_queue_, timestamp_queue_;
    unsigned decoder_epoch_ = 0, spectrum_epoch_ = 1;
    bool service_stopped_ = false, output_resampler_ = true;
    void* opus_decoder_ = this;
    int resets = 0, resampler_resets = 0;
    bool running = true, fail_start = false;
    int waits = 0, stops = 0;
    bool IsAudioProcessorRunning() const { return running; }
    void EnableVoiceProcessing(bool enable) {
        if (!enable) ++stops;
        running = enable && !fail_start;
    }
    bool IsAfeWakeWord() const { return false; }
    void EnableWakeWordDetection(bool) {}
    void WaitForPlaybackQueueEmpty() {
        assert(!running);
        ++waits;
        audio_decode_queue_.clear();
    }
    struct { int decode_count=0; } debug_statistics_;
    void esp_opus_dec_reset(void*) { ++resets; }
    void esp_ae_rate_cvt_reset(bool) { ++resampler_resets; }
    void PushPacketToDecodeQueue(std::unique_ptr<int> p) { audio_decode_queue_.push_back(*p); }
    void ResetDecoder() ''' + block(audio, 'void AudioService::ResetDecoder()') + '''
    void publish(unsigned epoch, int task, bool decoded=true) {
        ''' + audio[audio.index("if (decoded && epoch"):audio.index("audio_queue_cv_.notify_all();",audio.index("if (decoded && epoch"))] + '''
    }
};
#define ESP_LOGI(...)
struct Protocol {
    int aborts = 0, starts = 0, stops = 0;
    bool open = true;
    bool IsAudioChannelOpened() const { return open; }
    void SendStopListening() { ++stops; }
    void SendStartListening(int) { ++starts; }
    void SendAbortSpeaking(int) { ++aborts; }
};
struct App {
    Protocol remote;
    Protocol *protocol_ = &remote;
    int state = kDeviceStateListening, listening_mode_ = kListeningModeAutoStop;
    bool changed = false, play_popup_on_listening_ = false;
    Audio audio_service_;
    std::atomic<unsigned> scheduled_audio_{0}, audio_generation_{0};
    std::atomic<bool> manual_listening_requested_{false};
    bool aborted_ = false;
    std::deque<std::function<void()>> fifo;
    void Schedule(std::function<void()> f) { fifo.push_back(std::move(f)); }
    void drain() { while(!fifo.empty()) { fifo.front()(); fifo.pop_front(); } }
    int GetDeviceState() { return state; }
    bool SetDeviceState(int next) {
        changed |= (state != next);
        state = next;
        return true;
    }
    void dispatch() {
        if (!changed) return;
        changed = false;
        switch (state) {
            case kDeviceStateSpeaking: ''' + speaking + ''' break;
            case kDeviceStateListening: ''' + listening + ''' break;
            default: break;
        }
    }
    const Field tts{true, "tts"};
    Display screen;
    void opened() {
        ''' + opened[1:opened.index('board.SetPowerSaveLevel')] + '''
    }
    void message(const Field* type_field, const Field* status, const Field* text=nullptr) {
        const Message data{type_field, status, text};
        const auto* root = &data;
        auto* display = &screen;
        ''' + tts + '''
    }
    void message(const Field* status) { message(&tts, status); }
    void start() { const Field event{true, "start"}; message(&event); }
    void stop() { const Field event{true, "stop"}; message(&event); }
    void incoming(std::unique_ptr<AudioStreamPacket> packet) ''' + block(app,'protocol_->OnIncomingAudio(') + '''
    void AbortSpeaking(int reason) ''' + block(app,'void Application::AbortSpeaking(') + '''
    void send(int value) { incoming(std::make_unique<int>(value)); }
    void SetListeningMode(int mode) ''' + block(app,'void Application::SetListeningMode(') + '''
};
int main() {
    startup::check();
    check_mcp_integer();
    turns::check();
    for (int hz : {100,1000}) {
        turns::Mic mic{hz};
        int16_t sample=0;
        assert(mic.Read(&sample,1)==0);
    }
    listening::check();
    check_playback();
    check_audio_power();
    check_rates();
    uplink::check_encoder();
    wake::check<wake::AfeWakeWord>(4096 * 6);
    wake::check<wake::CustomWakeWord>(4096 * 7);
    App failed;
    failed.changed = failed.audio_service_.fail_start = true;
    failed.audio_service_.running = false;
    failed.dispatch();
    assert(failed.state == kDeviceStateIdle && !failed.audio_service_.running);
    assert(failed.remote.starts == 1 && failed.remote.stops == 1);
    // Closing after enqueue must also invalidate start, stop and audio.
    App closed;
    closed.start(); closed.send(1); closed.stop();
    closed.remote.open=false;
    closed.state=kDeviceStateIdle;
    closed.drain(); closed.dispatch();
    assert(closed.state==kDeviceStateIdle && !closed.remote.starts && !closed.scheduled_audio_);
    assert(!closed.audio_service_.resets && closed.audio_service_.audio_decode_queue_.empty());

    // Replacing a channel must not let old callbacks interrupt valid playback.
    App replaced;
    replaced.start(); replaced.drain();
    assert(replaced.state==kDeviceStateSpeaking);
    replaced.start(); replaced.send(1); replaced.stop();
    const Field sentence{true, "sentence_start"}, old_line{true, "old"}, reply{true, "current"};
    replaced.message(&replaced.tts, &sentence, &old_line);
    replaced.opened();
    replaced.drain();
    assert(replaced.state==kDeviceStateSpeaking && replaced.audio_service_.resets==1);
    assert(replaced.audio_service_.audio_decode_queue_.empty() && !replaced.scheduled_audio_);
    assert(replaced.screen.last.empty());
    replaced.message(&replaced.tts, &sentence, &reply);
    replaced.drain();
    assert(replaced.screen.last=="current");

    // A manual release returns to Idle but deliberately leaves the channel open.
    App manual;
    manual.state=kDeviceStateIdle;
    manual.listening_mode_=kListeningModeManualStop;
    manual.audio_service_.running=false;
    manual.start(); manual.send(2); manual.drain();
    assert(manual.state==kDeviceStateSpeaking && manual.audio_service_.audio_decode_queue_.size()==1);
    manual.stop(); manual.drain();
    assert(manual.state==kDeviceStateIdle && !manual.remote.starts);

    // Run() processes a new press before scheduled replies. The listening
    // state event (which actually starts the mic) can run one batch later.
    for (bool already_recording : {false, true}) {
        for (bool split : {false, true}) {
            App held;
            held.state=kDeviceStateIdle;
            held.audio_service_.running=false;
            if (!already_recording) held.start();
            held.manual_listening_requested_=true;
            held.SetListeningMode(kListeningModeManualStop);
            if (already_recording) { held.dispatch(); held.start(); }
            held.message(&held.tts, &sentence, &old_line);
            held.send(1);
            if (split) { held.drain(); held.dispatch(); }
            held.stop(); held.drain(); held.dispatch();
            assert(held.state==kDeviceStateListening && held.audio_service_.running);
            assert(held.remote.starts==1 && !held.audio_service_.stops);
            assert(held.screen.last.empty() && held.audio_service_.audio_decode_queue_.empty());

            // Release still permits a reply without opening a new channel.
            held.manual_listening_requested_=false;
            held.audio_service_.EnableVoiceProcessing(false);
            held.SetDeviceState(kDeviceStateIdle);
            held.start(); held.send(2); held.drain();
            assert(held.state==kDeviceStateSpeaking && held.audio_service_.audio_decode_queue_.size()==1);
            held.stop(); held.drain();
            assert(held.state==kDeviceStateIdle);
        }
    }

    App guarded;
    const Field wrong_type{false, "start"}, number{false, nullptr}, valid{true, "start"};
    const Field no_value{true, nullptr}, unknown{true, "unknown"};
    for (int expected : {kDeviceStateListening, kDeviceStateSpeaking}) {
        guarded.message(nullptr, &valid);
        guarded.message(&number, &valid);
        guarded.message(&wrong_type);
        assert(guarded.fifo.empty());
        guarded.message(nullptr);
        guarded.message(&number);
        guarded.message(&no_value);
        guarded.message(&unknown);
        assert(guarded.fifo.empty() && guarded.state == expected);
        if (expected == kDeviceStateListening) guarded.start();
        else guarded.stop();
        guarded.drain();
        guarded.dispatch();
    }
    assert(guarded.state == kDeviceStateListening && guarded.remote.starts == 1);
    assert(guarded.audio_service_.resets == 1 && guarded.audio_service_.running);

    // A single event bit can represent both transitions for a short reply.
    for (bool split : {false, true}) {
        for (int mode : {kListeningModeAutoStop, kListeningModeManualStop, kListeningModeRealtime}) {
            App turn;
            auto& output = turn.audio_service_;
            turn.listening_mode_ = mode;
            turn.start(); turn.send(1);
            if (split) { turn.drain(); turn.dispatch(); }
            turn.stop(); turn.stop(); turn.drain();
            assert(output.audio_decode_queue_.size() == 1);
            assert(output.running == (mode == kListeningModeRealtime));
            turn.dispatch();
            assert(turn.state == (mode == kListeningModeManualStop ? kDeviceStateIdle : kDeviceStateListening));
            assert(output.stops == (mode != kListeningModeRealtime));
            assert(output.waits == (mode == kListeningModeAutoStop));
            assert(turn.remote.starts == output.waits);
            assert(output.running == (mode != kListeningModeManualStop));
        }
    }
    App cut;
    cut.start(); cut.send(1); cut.drain();
    cut.AbortSpeaking(1); cut.send(2); cut.stop(); cut.drain();
    assert(cut.audio_service_.audio_decode_queue_.empty());
    cut.dispatch();
    assert(cut.remote.aborts == 1 && cut.remote.starts == 1);

    App app;
    auto& audio = app.audio_service_;
    auto& packets = audio.audio_decode_queue_;
    packets.push_back(-1);
    app.start(); app.send(1); app.send(2); app.drain();
    assert(packets.size()==2 && packets.front()==1 && packets.back()==2);
    assert(audio.resets==1 && audio.resampler_resets==1);
    auto old=audio.decoder_epoch_;
    app.stop(); app.send(3); app.drain();
    assert(packets.size()==2);
    app.start(); app.drain(); app.send(4); app.drain();
    assert(packets.size()==1 && packets.front()==4);
    audio.publish(old,1);
    assert(audio.audio_playback_queue_.empty());
    audio.publish(audio.decoder_epoch_,4);
    assert(audio.audio_playback_queue_.front()==4);
    for(int i=0;i<19;++i) app.send(i+5);
    app.drain();
    assert(packets.size()==20);
    old=audio.decoder_epoch_;
    auto spectrum=audio.spectrum_epoch_;
    app.AbortSpeaking(1);
    app.send(24); app.drain();
    audio.publish(old,25);
    assert(app.aborted_ && app.remote.aborts==1);
    assert(packets.empty() && audio.audio_playback_queue_.empty());
    assert(audio.decoder_epoch_!=old && audio.spectrum_epoch_!=spectrum);
    app.start();
    for(int i=0;i<100;++i) app.send(i);
    assert(app.scheduled_audio_==40);
    app.drain();
    assert(app.scheduled_audio_==0 && packets.size()==40 && packets.front()==0);
    assert(audio.audio_playback_queue_.empty());
}
'''


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--cxx', default='c++')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / 'tts.cpp'
        exe = root / 'tts.exe'
        src.write_text(fixture(), encoding='utf-8')
        if Path(args.cxx).stem.lower() == 'cl':
            flags = ['/std:c++20', '/EHsc', '/utf-8', str(src), '/Fe:' + str(exe)]
        else:
            flags = ['-std=c++20', '-pthread', str(src), '-o', str(exe)]
        subprocess.run([args.cxx, *flags], check=True, cwd=root)
        subprocess.run([exe], check=True, cwd=root, timeout=15)
        print('PASS: manual OTA recovery and startup separation, MCP integer validation, wake input and callback isolation, manual priority, microphone timeout units, idle power transitions during I2S reads/writes, stale reads across restarts, setup recording and automatic exit, connection ordering, bounded activation retries, manual stop and encoder isolation, AFE turn boundaries, late fetch and queue admission, S3 task group and AFE startup rollback/retry, manual release and wake transitions, AFE/Custom wake clip errors and recovery, invalid TTS state, coalesced and split TTS turns, final playback windows, FFT failure recovery, stop/abort, decoder reset, sample-rate recovery, Opus encoder retry and bounded packet admission')
