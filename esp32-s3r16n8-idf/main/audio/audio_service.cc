#ifdef IO
#undef IO
#endif
#ifdef IOR
#undef IOR
#endif
#ifdef IOW
#undef IOW
#endif

#include "audio_service.h"
#include <esp_log.h>
#include <cstring>
#include <cmath>          // <--- 【新增】彻底解决 'sqrt' was not declared 报错
#include <driver/uart.h>  // <--- 【新增】彻底解决 uart_write_bytes 和 UART_NUM_1 报错
#include "dsps_fft2r.h"
#include "dsps_wind_hann.h"

#define RATE_CVT_CFG(_src_rate, _dest_rate, _channel)        \
    (esp_ae_rate_cvt_cfg_t)                                  \
    {                                                        \
        .src_rate        = (uint32_t)(_src_rate),            \
        .dest_rate       = (uint32_t)(_dest_rate),           \
        .channel         = (uint8_t)(_channel),              \
        .bits_per_sample = ESP_AUDIO_BIT16,                  \
        .complexity      = 2,                                \
        .perf_type       = ESP_AE_RATE_CVT_PERF_TYPE_SPEED,  \
    }

#define OPUS_DEC_CFG(_sample_rate, _frame_duration_ms)                                                    \
    (esp_opus_dec_cfg_t)                                                                                  \
    {                                                                                                     \
        .sample_rate    = (uint32_t)(_sample_rate),                                                       \
        .channel        = ESP_AUDIO_MONO,                                                                 \
        .frame_duration = (esp_opus_dec_frame_duration_t)AS_OPUS_GET_FRAME_DRU_ENUM(_frame_duration_ms),  \
        .self_delimited = false,                                                                          \
    }

#if CONFIG_USE_AUDIO_PROCESSOR
#include "processors/afe_audio_processor.h"
#else
#include "processors/no_audio_processor.h"
#endif

#if CONFIG_IDF_TARGET_ESP32S3 || CONFIG_IDF_TARGET_ESP32P4
#include "wake_words/afe_wake_word.h"
#include "wake_words/custom_wake_word.h"
#else
#include "wake_words/esp_wake_word.h"
#endif

/* // =================== 【🌟新增：经典蓝牙 A2DP Sink 硬件底层依赖】 ===================
#include <esp_bt.h>
#include <esp_bt_main.h>
#include <esp_bt_device.h>
#include <esp_gap_bt_api.h>
#include <esp_a2dp_api.h>

// 声明底层经典蓝牙高频抛出音乐 PCM 数据的硬中断回调函数
static void bluetooth_a2dp_sink_data_cb(const uint8_t *data, uint32_t len);
// ==============================================================================
 */
#define TAG "AudioService"

AudioService::AudioService() {
    event_group_ = xEventGroupCreate();
}

AudioService::~AudioService() {
    if (event_group_ != nullptr) {
        vEventGroupDelete(event_group_);
    }
    if (opus_encoder_ != nullptr) {
        esp_opus_enc_close(opus_encoder_);
    }
    if (opus_decoder_ != nullptr) {
        esp_opus_dec_close(opus_decoder_);
    }
    if (input_resampler_ != nullptr) {
        esp_ae_rate_cvt_close(input_resampler_);
    }
    if (output_resampler_ != nullptr) {
        esp_ae_rate_cvt_close(output_resampler_);
    }
   /*  // =================== 【🌟新增：系统析构时彻底解绑并注销蓝牙协议栈】 ===================
    if (bluetooth_speaker_initialized_) {
        esp_a2d_sink_deinit();
        esp_bluedroid_deinit();
        esp_bluedroid_release();
        esp_bt_controller_deinit();
        esp_bt_controller_release();
    }
    // ================================================================================ */
}

// Called before the tasks start, then only from the codec task.
bool AudioService::EnsureEncoder() {
    if (opus_encoder_) return true;
    const int64_t now = esp_timer_get_time();
    if (now < encoder_retry_after_us_) return false;

    esp_opus_enc_config_t cfg = AS_OPUS_ENC_CONFIG();
    void* candidate = nullptr;
    int frame_bytes = 0, capacity = 0;
    auto status = esp_opus_enc_open(&cfg, sizeof(cfg), &candidate);
    if (status == ESP_AUDIO_ERR_OK && candidate) {
        status = esp_opus_enc_get_frame_size(candidate, &frame_bytes, &capacity);
    }
    const int samples = encoder_sample_rate_ * encoder_duration_ms_ / 1000;
    if (status != ESP_AUDIO_ERR_OK || !candidate ||
        frame_bytes != samples * static_cast<int>(sizeof(int16_t)) ||
        capacity <= 0 || capacity > UINT16_MAX) {
        if (candidate) esp_opus_enc_close(candidate);
        encoder_retry_after_us_ = now + 500000;
        ESP_LOGE(TAG, "Invalid Opus encoder: status=%d frame=%d buffer=%d", status, frame_bytes, capacity);
        return false;
    }
    encoder_frame_size_ = samples;
    encoder_outbuf_size_ = capacity;
    opus_encoder_ = candidate;
    return true;
}

void AudioService::Initialize(AudioCodec* codec) {
    codec_ = codec;
    codec_->Start();

    SetDecodeSampleRate(codec->output_sample_rate(), OPUS_FRAME_DURATION_MS);
    EnsureEncoder();

    if (codec->input_sample_rate() != 16000) {
        esp_ae_rate_cvt_cfg_t input_resampler_cfg = RATE_CVT_CFG(
            codec->input_sample_rate(), ESP_AUDIO_SAMPLE_RATE_16K, codec->input_channels());
        auto resampler_ret = esp_ae_rate_cvt_open(&input_resampler_cfg, &input_resampler_);
        if (input_resampler_ == nullptr) {
            ESP_LOGE(TAG, "Failed to create input resampler, error code: %d", resampler_ret);
        }
    }

#if CONFIG_USE_AUDIO_PROCESSOR
    audio_processor_ = std::make_unique<AfeAudioProcessor>();
#else
    audio_processor_ = std::make_unique<NoAudioProcessor>();
#endif

    audio_processor_->OnOutput([this](std::vector<int16_t>&& data) {
        PushTaskToEncodeQueue(kAudioTaskTypeEncodeToSendQueue, std::move(data));
    });

    audio_processor_->OnVadStateChange([this](bool speaking) {
        {
            std::lock_guard<std::mutex> lock(audio_queue_mutex_);
            if (!audio_processor_->IsCurrentOutput()) return;
            voice_detected_ = speaking;
        }
        if (callbacks_.on_vad_change) {
            callbacks_.on_vad_change(speaking);
        }
    });

    esp_timer_create_args_t audio_power_timer_args = {
        .callback = [](void* arg) {
            AudioService* audio_service = (AudioService*)arg;
            audio_service->CheckAndUpdateAudioPowerState();
        },
        .arg = this,
        .dispatch_method = ESP_TIMER_TASK,
        .name = "audio_power_timer",
        .skip_unhandled_events = true,
    };
    esp_timer_create(&audio_power_timer_args, &audio_power_timer_);
}

bool AudioService::Start() {
    if (!service_stopped_) return true;
    if (!event_group_ || !audio_power_timer_) return false;
    SetMusicMode(false);
    xEventGroupClearBits(event_group_, AS_EVENT_AUDIO_TESTING_RUNNING |
        AS_EVENT_WAKE_WORD_RUNNING | AS_EVENT_AUDIO_PROCESSOR_RUNNING);

    // A worker may be scheduled before xTaskCreate returns. Let each one
    // wait for the group result before touching the codec or any queue.
    TaskHandle_t workers[3];
    unsigned created = 0;
    auto launch = [&](TaskFunction_t run, const char* name, uint32_t stack, UBaseType_t priority,
                      BaseType_t core = tskNO_AFFINITY) {
        TaskHandle_t task = nullptr;
        if (xTaskCreatePinnedToCore(run, name, stack, this, priority, &task, core) != pdPASS || !task) {
            ESP_LOGE(TAG, "Failed to start %s", name);
            return false;
        }
        workers[created++] = task;
        return true;
    };
    constexpr uint32_t run_worker = 1, cancel_worker = 2;
    auto input = [](void* arg) {
        if (ulTaskNotifyTake(pdTRUE, portMAX_DELAY) == run_worker)
            static_cast<AudioService*>(arg)->AudioInputTask();
        vTaskDelete(nullptr);
    };
#if CONFIG_USE_AUDIO_PROCESSOR
    bool ready = launch(input, "audio_input", 2048 * 3, 8, 0);
#else
    bool ready = launch(input, "audio_input", 2048 * 4, 8);
#endif
    ready = ready && launch([](void* arg) {
        if (ulTaskNotifyTake(pdTRUE, portMAX_DELAY) == run_worker)
            static_cast<AudioService*>(arg)->AudioOutputTask();
        vTaskDelete(nullptr);
    }, "audio_output", 2048 * 4, 4);
    ready = ready && launch([](void* arg) {
        if (ulTaskNotifyTake(pdTRUE, portMAX_DELAY) == run_worker)
            static_cast<AudioService*>(arg)->OpusCodecTask();
        vTaskDelete(nullptr);
    }, "opus_codec", 2048 * 12, 2);
    {
        std::lock_guard<std::mutex> power(audio_power_mutex_);
        ready = ready && esp_timer_start_periodic(audio_power_timer_, 1000000) == ESP_OK;
        service_stopped_ = !ready;
    }
    for (unsigned i = 0; i < created; ++i) {
        xTaskNotify(workers[i], ready ? run_worker : cancel_worker, eSetValueWithOverwrite);
    }
    return ready;
}

void AudioService::Stop() {
    SetMusicMode(false);
    {
        std::lock_guard<std::mutex> power(audio_power_mutex_);
        service_stopped_ = true;
        esp_timer_stop(audio_power_timer_);
    }
    // OTA failure can restart this service without recreating the AFE worker.
    if (audio_processor_initialized_) audio_processor_->Stop();
    if (wake_word_initialized_) wake_word_->Stop();
    xEventGroupSetBits(event_group_, AS_EVENT_AUDIO_TESTING_RUNNING |
        AS_EVENT_WAKE_WORD_RUNNING |
        AS_EVENT_AUDIO_PROCESSOR_RUNNING);

    std::lock_guard<std::mutex> lock(audio_queue_mutex_);
    ++decoder_epoch_;
    ++voice_epoch_;
    if (testing_epoch_ & 1u) ++testing_epoch_;
    voice_detected_ = false;
    audio_send_queue_.clear();
    timestamp_queue_.clear();
    audio_encode_queue_.clear();
    audio_decode_queue_.clear();
    audio_playback_queue_.clear();
    audio_testing_queue_.clear();
    audio_queue_cv_.notify_all();
}

bool AudioService::ReadAudioData(std::vector<int16_t>& data, int sample_rate, int samples) {
    const bool resample = codec_->input_sample_rate() != sample_rate;
    const int frames = resample ? samples * codec_->input_sample_rate() / sample_rate : samples;
    data.resize(frames * codec_->input_channels());
    {
        std::unique_lock<std::mutex> power(audio_power_mutex_);
        if (service_stopped_) return false;
        if (!codec_->input_enabled()) {
            esp_timer_stop(audio_power_timer_);
            esp_timer_start_periodic(audio_power_timer_, AUDIO_POWER_CHECK_INTERVAL_MS * 1000);
            codec_->EnableInput(true);
        }
        ++input_reads_;
        power.unlock();
        const bool received = codec_->InputData(data);
        power.lock();
        --input_reads_;
        if (!received) return false;
        last_input_time_ = std::chrono::steady_clock::now();
        ++debug_statistics_.input_count;
    }

    if (resample && input_resampler_ != nullptr) {
        std::lock_guard<std::mutex> lock(input_resampler_mutex_);
        uint32_t in_sample_num = data.size() / codec_->input_channels();
        uint32_t output_samples = 0;
        esp_ae_rate_cvt_get_max_out_sample_num(input_resampler_, in_sample_num, &output_samples);
        auto resampled = std::vector<int16_t>(output_samples * codec_->input_channels());
        uint32_t actual_output = output_samples;
        esp_ae_rate_cvt_process(input_resampler_, (esp_ae_sample_t)data.data(), in_sample_num,
                               (esp_ae_sample_t)resampled.data(), &actual_output);
        resampled.resize(actual_output * codec_->input_channels());
        data = std::move(resampled);
    }

#if CONFIG_USE_AUDIO_DEBUGGER
    // 音频调试：发送原始音频数据
    if (audio_debugger_ == nullptr) {
        audio_debugger_ = std::make_unique<AudioDebugger>();
    }
    audio_debugger_->Feed(data);
#endif

    return true;
}

void AudioService::AudioInputTask() {
    while (true) {
        EventBits_t bits = xEventGroupWaitBits(event_group_, AS_EVENT_AUDIO_TESTING_RUNNING |
            AS_EVENT_WAKE_WORD_RUNNING | AS_EVENT_AUDIO_PROCESSOR_RUNNING,
            pdFALSE, pdFALSE, portMAX_DELAY);

        if (service_stopped_) {
            break;
        }
        if (audio_input_need_warmup_) {
            audio_input_need_warmup_ = false;
            vTaskDelay(pdMS_TO_TICKS(120));
            continue;
        }

        /* Used for audio testing in NetworkConfiguring mode by clicking the BOOT button */
        if (bits & AS_EVENT_AUDIO_TESTING_RUNNING) {
            uint32_t testing_epoch;
            {
                std::lock_guard<std::mutex> lock(audio_queue_mutex_);
                if (!(testing_epoch_ & 1u)) continue;
                if (audio_testing_queue_.size() >= AUDIO_TESTING_MAX_DURATION_MS / OPUS_FRAME_DURATION_MS) {
                    FinishAudioTestingLocked();
                    continue;
                }
                testing_epoch = testing_epoch_;
            }
            std::vector<int16_t> data;
            int samples = OPUS_FRAME_DURATION_MS * 16000 / 1000;
            if (ReadAudioData(data, 16000, samples)) {
                // If input channels is 2, we need to fetch the left channel data
                if (codec_->input_channels() == 2) {
                    auto mono_data = std::vector<int16_t>(data.size() / 2);
                    for (size_t i = 0, j = 0; i < mono_data.size(); ++i, j += 2) {
                        mono_data[i] = data[j];
                    }
                    data = std::move(mono_data);
                }
                PushTaskToEncodeQueue(kAudioTaskTypeEncodeToTestingQueue, std::move(data), testing_epoch);
                continue;
            }
        }

        /* Feed the wake word and/or audio processor */
        if (bits & (AS_EVENT_WAKE_WORD_RUNNING | AS_EVENT_AUDIO_PROCESSOR_RUNNING)) {
            // Stop/Start can finish while the microphone read is blocked.
            const auto session = audio_processor_->InputSession();
            const auto wake_session = (bits & AS_EVENT_WAKE_WORD_RUNNING) ? wake_word_->InputSession() : 0;
            const bool voice = (bits & AS_EVENT_AUDIO_PROCESSOR_RUNNING) && audio_processor_->IsRunning();
            int samples = 160; // 10ms
            std::vector<int16_t> data;
            if (ReadAudioData(data, 16000, samples)) {
                if (bits & AS_EVENT_WAKE_WORD_RUNNING) {
                    wake_word_->Feed(data, wake_session);
                }
                if (voice) {
                    audio_processor_->Feed(std::move(data), session);
                }
                continue;
            }
        }

        // Read timeout/error should not terminate the input task.
        vTaskDelay(pdMS_TO_TICKS(10));
    }

    ESP_LOGW(TAG, "Audio input task stopped");
}

void AudioService::AudioOutputTask() {
    while (true) {
        std::unique_lock<std::mutex> lock(audio_queue_mutex_);
        // 🌟【核心修复：为蓝牙模式开辟生存豁免权】
        // 只有在（队列为空且系统停止）且（蓝牙音箱模式也没有运行）时，线程才可以安全 break 退出。
        // 这样即使 service_stopped_ 为 true，只要你的手机蓝牙还在推流，这个任务就永远不会自杀！
        /* audio_queue_cv_.wait(lock, [this]() { 
            return !audio_playback_queue_.empty() || 
                   (service_stopped_ && !GetMusicMode()); 
        }); */
        audio_queue_cv_.wait(lock, [this]() { 
            return !audio_playback_queue_.empty() || service_stopped_; 
        });

        if (service_stopped_) {
            break;
        }

        auto task = std::move(audio_playback_queue_.front());
        audio_playback_queue_.pop_front();
        playing_ = true;
        audio_queue_cv_.notify_all();
        lock.unlock();

        {
            std::unique_lock<std::mutex> power(audio_power_mutex_);
            if (!service_stopped_) {
                if (!codec_->output_enabled()) {
                    esp_timer_stop(audio_power_timer_);
                    esp_timer_start_periodic(audio_power_timer_, AUDIO_POWER_CHECK_INTERVAL_MS * 1000);
                    codec_->EnableOutput(true);
                }
                ++output_writes_;
                power.unlock();
                codec_->OutputData(task->pcm);
                power.lock();
                --output_writes_;
                last_output_time_ = std::chrono::steady_clock::now();
                ++debug_statistics_.playback_count;
            }
        }

// The audio task exclusively owns the partial window and beat history.
if ((task->spectrum_epoch & 1u) && task->spectrum_epoch == spectrum_epoch_.load()) {
    const int FFT_SIZE = 512;
    static int16_t fft_accum[FFT_SIZE];
    static int fft_fill = 0;
    static uint32_t window_epoch = 0;
    static float hann_win[FFT_SIZE];
    static bool fft_ready = false;
    static float peak_tracker = 0.01f;
    static float prev_low_energy = 0.0f;

    if (window_epoch != task->spectrum_epoch) {
        window_epoch = task->spectrum_epoch;
        fft_fill = 0;
        prev_low_energy = 0.0f;
        peak_tracker = 0.01f;
    }

    // Consume all complete windows without truncating a large input packet.
    for (int16_t sample : task->pcm) {
        fft_accum[fft_fill++] = sample;
        if (fft_fill < FFT_SIZE) continue;
        fft_fill = 0;
        if (window_epoch != spectrum_epoch_.load()) break;
        // Silence resets the display and beat tracker for this window only.
        float sum_sq = 0.0f;
        for (int i = 0; i < FFT_SIZE; i++) {
            float s = (float)fft_accum[i] / 32768.0f;
            sum_sq += s * s;
        }
        float rms = sqrtf(sum_sq / FFT_SIZE);

        if (rms < 0.005f) {
            static const char kSilenceFrame[] = "f,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0\n";
            uart_write_bytes(UART_NUM_1, kSilenceFrame, sizeof(kSilenceFrame) - 1);
            prev_low_energy = 0.0f;
            peak_tracker = 0.01f;
            continue;
        }

        // Retry initialization on the next non-silent window, even in this packet.
        if (!fft_ready) {
            if (dsps_fft2r_init_fc32(nullptr, FFT_SIZE) != ESP_OK) continue;
            dsps_wind_hann_f32(hann_win, FFT_SIZE);
            fft_ready = true;
        }

        static float fft_buf[FFT_SIZE * 2];
        for (int i = 0; i < FFT_SIZE; i++) {
            fft_buf[i * 2]     = (float)fft_accum[i] / 32768.0f * hann_win[i];
            fft_buf[i * 2 + 1] = 0.0f;
        }

        if (dsps_fft2r_fc32(fft_buf, FFT_SIZE) != ESP_OK ||
            dsps_bit_rev_fc32(fft_buf, FFT_SIZE) != ESP_OK) {
            continue;  // Do not update beat/peak history or transmit invalid bins.
        }

        static float magnitude[FFT_SIZE / 2];
        for (int i = 0; i < FFT_SIZE / 2; i++) {
            float re = fft_buf[i * 2];
            float im = fft_buf[i * 2 + 1];
            magnitude[i] = sqrtf(re * re + im * im);
        }

        // 24kHz专属对数频带边界
        const int band_edges[17] = {
            1, 2, 3, 4, 5, 7, 9, 12, 16, 22, 30, 41, 56, 76, 103, 140, 200
        };

        // 自适应峰值归一化
        float raw_avgs[16] = {0.0f};
        float current_max = 0.0f;
        for (int b = 0; b < 16; b++) {
            float band_sum = 0.0f;
            int count = band_edges[b + 1] - band_edges[b];
            for (int i = band_edges[b]; i < band_edges[b + 1]; i++) {
                band_sum += magnitude[i];
            }
            raw_avgs[b] = band_sum / count;
            if (raw_avgs[b] > current_max) current_max = raw_avgs[b];
        }

        // 峰值追踪：快速上升，缓慢衰减
        peak_tracker *= 0.98f;
        if (current_max > peak_tracker) peak_tracker = current_max;
        if (peak_tracker < 0.01f) peak_tracker = 0.01f;

        // 频带映射
        int bands[16] = {0};
        for (int b = 0; b < 16; b++) {
            float normalized = raw_avgs[b] / peak_tracker;
            float log_val = logf(1.0f + normalized * 10.0f) / logf(11.0f);
            int val = (int)(log_val * 15.0f);
            if (b >= 10) val = (int)(val * 1.0f);
            if (b >= 13) val = val / 2;
            if (val > 15) val = 15;
            if (val < 0)  val = 0;
            bands[b] = val;
        }

        // 鼓点检测
        float low_energy = 0.0f;
        for (int i = band_edges[0]; i < band_edges[4]; i++) {
            low_energy += magnitude[i];
        }
        int is_beat = (low_energy > prev_low_energy * 1.3f &&
                       low_energy > 0.15f &&
                       rms > 0.015f) ? 1 : 0;
        prev_low_energy = low_energy * 0.6f + prev_low_energy * 0.4f;

        // 发送串口
        static char fft_cmd[128];
        int len = snprintf(fft_cmd, sizeof(fft_cmd), "f,%d", is_beat);
        for (int i = 0; i < 16; i++) {
            len += snprintf(fft_cmd + len, sizeof(fft_cmd) - len, ",%d", bands[i]);
        }
        snprintf(fft_cmd + len, sizeof(fft_cmd) - len, "\n");
        uart_write_bytes(UART_NUM_1, fft_cmd, strlen(fft_cmd));

        ESP_LOGI(TAG, "FFT beat=%d rms=%.3f | %d %d %d %d %d %d %d %d %d %d %d %d %d %d %d %d",
                 is_beat, rms,
                 bands[0],  bands[1],  bands[2],  bands[3],
                 bands[4],  bands[5],  bands[6],  bands[7],
                 bands[8],  bands[9],  bands[10], bands[11],
                 bands[12], bands[13], bands[14], bands[15]);

    }
}

        // Dequeuing a packet frees space, but the turn ends only after output.
        lock.lock();
#if CONFIG_USE_SERVER_AEC
        if (task->timestamp > 0 && task->decoder_epoch == decoder_epoch_) {
            timestamp_queue_.push_back(task->timestamp);
        }
#endif
        playing_ = false;
        audio_queue_cv_.notify_all();
    }

    ESP_LOGW(TAG, "Audio output task stopped");
}

void AudioService::OpusCodecTask() {
    while (true) {
        std::unique_lock<std::mutex> lock(audio_queue_mutex_);
        audio_queue_cv_.wait(lock, [this]() {
            return service_stopped_ ||
                (!audio_encode_queue_.empty() && audio_send_queue_.size() < MAX_SEND_PACKETS_IN_QUEUE) ||
                (!audio_decode_queue_.empty() && audio_playback_queue_.size() < MAX_PLAYBACK_TASKS_IN_QUEUE);
        });
        if (service_stopped_) {
            break;
        }

        /* Decode the audio from decode queue */
        if (!audio_decode_queue_.empty() && audio_playback_queue_.size() < MAX_PLAYBACK_TASKS_IN_QUEUE) {
            auto packet = std::move(audio_decode_queue_.front());
            audio_decode_queue_.pop_front();
            // Match ResetDecoder's queue -> decoder lock order. A reset can
            // invalidate this packet between decoding and publication.
            const auto epoch = decoder_epoch_;
            decoding_ = true;
            std::unique_lock<std::mutex> decoder_lock(decoder_mutex_);
            audio_queue_cv_.notify_all();
            lock.unlock();

            auto task = std::make_unique<AudioTask>();
            task->type = kAudioTaskTypeDecodeToPlaybackQueue;
            task->timestamp = packet->timestamp;
            task->decoder_epoch = epoch;
            task->spectrum_epoch = packet->spectrum_epoch;
            bool decoded = false;

            if (SetDecodeSampleRate(packet->sample_rate, packet->frame_duration)) {
                task->pcm.resize(decoder_frame_size_);
                esp_audio_dec_in_raw_t raw = {
                    .buffer = (uint8_t *)(packet->payload.data()),
                    .len = (uint32_t)(packet->payload.size()),
                    .consumed = 0,
                    .frame_recover = ESP_AUDIO_DEC_RECOVERY_NONE,
                };
                esp_audio_dec_out_frame_t out_frame = {
                    .buffer = (uint8_t *)(task->pcm.data()),
                    .len = (uint32_t)(task->pcm.size() * sizeof(int16_t)),
                    .decoded_size = 0,
                };
                esp_audio_dec_info_t dec_info = {};
                auto ret = esp_opus_dec_decode(opus_decoder_, &raw, &out_frame, &dec_info);
                if (ret == ESP_AUDIO_ERR_OK) {
                    task->pcm.resize(out_frame.decoded_size / sizeof(int16_t));
                    decoded = PreparePlaybackPcm(task->pcm);
                } else {
                    ESP_LOGE(TAG, "Failed to decode audio after resize, error code: %d", ret);
                }
            }
            decoder_lock.unlock();
            lock.lock();
            decoding_ = false;
            if (decoded && epoch == decoder_epoch_ && !service_stopped_) {
                audio_playback_queue_.push_back(std::move(task));
                debug_statistics_.decode_count++;
            }
            audio_queue_cv_.notify_all();
        }
        /* Encode the audio to send queue */
        if (!audio_encode_queue_.empty() && audio_send_queue_.size() < MAX_SEND_PACKETS_IN_QUEUE) {
            auto task = std::move(audio_encode_queue_.front());
            audio_encode_queue_.pop_front();
            audio_queue_cv_.notify_all();
            lock.unlock();

            auto packet = std::make_unique<AudioStreamPacket>();
            packet->frame_duration = OPUS_FRAME_DURATION_MS;
            packet->sample_rate = 16000;
            packet->timestamp = task->timestamp;

            if (!EnsureEncoder()) {
                // Drop this frame without delaying playback or queuing stale PCM.
                continue;
            }
            if (task->pcm.size() == static_cast<size_t>(encoder_frame_size_)) {
                std::vector<uint8_t> buf(encoder_outbuf_size_);
                esp_audio_enc_in_frame_t in = {
                    .buffer = (uint8_t *)(task->pcm.data()),
                    .len = (uint32_t)(encoder_frame_size_ * sizeof(int16_t)),
                };
                esp_audio_enc_out_frame_t out = {
                    .buffer = buf.data(),
                    .len = (uint32_t)encoder_outbuf_size_,
                    .encoded_bytes = 0,
                };
                auto ret = esp_opus_enc_process(opus_encoder_, &in, &out);
                if (ret == ESP_AUDIO_ERR_OK && out.encoded_bytes > 0 &&
                    static_cast<size_t>(out.encoded_bytes) <= buf.size()) {
                    packet->payload.assign(buf.data(), buf.data() + out.encoded_bytes);

                    if (task->type == kAudioTaskTypeEncodeToSendQueue) {
                        {
                            std::lock_guard<std::mutex> lock2(audio_queue_mutex_);
                            if (service_stopped_ || task->encode_epoch != voice_epoch_) continue;
                            audio_send_queue_.push_back(std::move(packet));
                        }
                        if (callbacks_.on_send_queue_available) {
                            callbacks_.on_send_queue_available();
                        }
                    } else if (task->type == kAudioTaskTypeEncodeToTestingQueue) {
                        std::lock_guard<std::mutex> lock2(audio_queue_mutex_);
                        if (service_stopped_ || task->encode_epoch != testing_epoch_ ||
                            audio_testing_queue_.size() >= AUDIO_TESTING_MAX_DURATION_MS / OPUS_FRAME_DURATION_MS) continue;
                        audio_testing_queue_.push_back(std::move(packet));
                    }
                    debug_statistics_.encode_count++;
                } else {
                    ESP_LOGE(TAG, "Failed to encode audio, error code: %d", ret);
                }
            } else {
                ESP_LOGE(TAG, "Invalid encoder frame size (got %u, expected %d)",
                         task->pcm.size(), encoder_frame_size_);
            }
            lock.lock();
        }
    }

    ESP_LOGW(TAG, "Opus codec task stopped");
}

bool AudioService::SetDecodeSampleRate(int sample_rate, int frame_duration) {
    const int output_rate = codec_->output_sample_rate();
    const bool resample = sample_rate != output_rate;
    if (opus_decoder_ && decoder_sample_rate_ == sample_rate && decoder_duration_ms_ == frame_duration &&
        (output_resampler_ != nullptr) == resample) {
        return true;
    }

    // Called before startup or with decoder_mutex_ held. Publish only a complete configuration.
    if (opus_decoder_) {
        esp_opus_dec_close(opus_decoder_);
        opus_decoder_ = nullptr;
    }
    if (output_resampler_) {
        esp_ae_rate_cvt_close(output_resampler_);
        output_resampler_ = nullptr;
    }
    decoder_sample_rate_ = decoder_duration_ms_ = decoder_frame_size_ = 0;

    esp_opus_dec_cfg_t opus_dec_cfg = OPUS_DEC_CFG(sample_rate, frame_duration);
    auto ret = esp_opus_dec_open(&opus_dec_cfg, sizeof(esp_opus_dec_cfg_t), &opus_decoder_);
    if (ret != ESP_AUDIO_ERR_OK || !opus_decoder_) {
        opus_decoder_ = nullptr;
        ESP_LOGE(TAG, "Failed to create audio decoder, error code: %d", ret);
        return false;
    }
    if (resample) {
        ESP_LOGI(TAG, "Resampling audio from %d to %d", sample_rate, output_rate);
        esp_ae_rate_cvt_cfg_t cfg = RATE_CVT_CFG(sample_rate, output_rate, ESP_AUDIO_MONO);
        auto status = esp_ae_rate_cvt_open(&cfg, &output_resampler_);
        if (status != ESP_AE_ERR_OK || !output_resampler_) {
            output_resampler_ = nullptr;
            esp_opus_dec_close(opus_decoder_);
            opus_decoder_ = nullptr;
            ESP_LOGE(TAG, "Failed to create output resampler, error code: %d", status);
            return false;
        }
    }
    decoder_sample_rate_ = sample_rate;
    decoder_duration_ms_ = frame_duration;
    decoder_frame_size_ = sample_rate / 1000 * frame_duration;
    return true;
}

bool AudioService::PreparePlaybackPcm(std::vector<int16_t>& pcm) {
    if (pcm.empty()) return false;
    if (decoder_sample_rate_ == codec_->output_sample_rate()) return true;
    if (!output_resampler_) return false;

    uint32_t capacity = 0;
    if (esp_ae_rate_cvt_get_max_out_sample_num(output_resampler_, pcm.size(), &capacity) != ESP_AE_ERR_OK ||
        capacity == 0) {
        return false;
    }
    std::vector<int16_t> resampled(capacity);
    uint32_t count = capacity;
    if (esp_ae_rate_cvt_process(output_resampler_, pcm.data(), pcm.size(), resampled.data(), &count) != ESP_AE_ERR_OK ||
        count == 0 || count > capacity) {
        return false;
    }
    resampled.resize(count);
    pcm = std::move(resampled);
    return true;
}

void AudioService::PushTaskToEncodeQueue(AudioTaskType type, std::vector<int16_t>&& pcm, uint32_t testing_epoch) {
    auto task = std::make_unique<AudioTask>();
    task->type = type;
    task->pcm = std::move(pcm);
    /* Push the task to the encode queue */
    std::unique_lock<std::mutex> lock(audio_queue_mutex_);

    // An old callback can still be waiting for space when listening resumes.
    const bool voice = type == kAudioTaskTypeEncodeToSendQueue;
    task->encode_epoch = voice ? voice_epoch_ : testing_epoch;
    auto stale = [this, voice, epoch = task->encode_epoch]() {
        if (voice) return epoch != voice_epoch_ || !audio_processor_->IsCurrentOutput();
        return !(epoch & 1u) || epoch != testing_epoch_;
    };
    audio_queue_cv_.wait(lock, [this, &stale]() {
        return service_stopped_ || stale() || audio_encode_queue_.size() < MAX_ENCODE_TASKS_IN_QUEUE;
    });
    if (service_stopped_ || stale()) return;

    /* If the task is to send queue, we need to set the timestamp */
    if (type == kAudioTaskTypeEncodeToSendQueue && !timestamp_queue_.empty()) {
        if (timestamp_queue_.size() <= MAX_TIMESTAMPS_IN_QUEUE) {
            task->timestamp = timestamp_queue_.front();
        } else {
            ESP_LOGW(TAG, "Timestamp queue (%u) is full, dropping timestamp", timestamp_queue_.size());
        }
        timestamp_queue_.pop_front();
    }

    audio_encode_queue_.push_back(std::move(task));
    audio_queue_cv_.notify_all();
}

bool AudioService::PushPacketToDecodeQueue(std::unique_ptr<AudioStreamPacket> packet, bool wait) {
    std::unique_lock<std::mutex> lock(audio_queue_mutex_);
    if (service_stopped_) return false;
    if (audio_decode_queue_.size() >= MAX_DECODE_PACKETS_IN_QUEUE) {
        if (wait) {
            audio_queue_cv_.wait(lock, [this]() { return service_stopped_ || audio_decode_queue_.size() < MAX_DECODE_PACKETS_IN_QUEUE; });
            if (service_stopped_) return false;
        } else {
            return false;
        }
    }
    packet->spectrum_epoch = spectrum_epoch_.load();
    audio_decode_queue_.push_back(std::move(packet));
    audio_queue_cv_.notify_all();
    return true;
}

std::unique_ptr<AudioStreamPacket> AudioService::PopPacketFromSendQueue() {
    std::lock_guard<std::mutex> lock(audio_queue_mutex_);
    if (audio_send_queue_.empty()) {
        return nullptr;
    }
    auto packet = std::move(audio_send_queue_.front());
    audio_send_queue_.pop_front();
    audio_queue_cv_.notify_all();
    return packet;
}

void AudioService::EncodeWakeWord() {
    if (wake_word_) {
        wake_word_->EncodeWakeWordData();
    }
}

std::string AudioService::TakeWakeWord() {
    return wake_word_ && !service_stopped_ ? wake_word_->TakeDetectedWakeWord() : std::string{};
}

std::unique_ptr<AudioStreamPacket> AudioService::PopWakeWordPacket() {
    if (!wake_word_) return nullptr;
    auto packet = std::make_unique<AudioStreamPacket>();
    if (wake_word_->GetWakeWordOpus(packet->payload)) {
        return packet;
    }
    return nullptr;
}

void AudioService::EnableWakeWordDetection(bool enable) {
    if (!wake_word_ || service_stopped_) {
        return;
    }

    ESP_LOGD(TAG, "%s wake word detection", enable ? "Enabling" : "Disabling");
    if (enable) {
        if (!wake_word_initialized_) {
            if (!wake_word_->Initialize(codec_, models_list_)) {
                ESP_LOGE(TAG, "Failed to initialize wake word");
                return;
            }
            wake_word_initialized_ = true;
        }
        // Reset input resampler to clear cached data from previous mode (e.g. AudioProcessor)
        // This prevents buffer overflow when switching between different feed sizes
        {
            std::lock_guard<std::mutex> lock(input_resampler_mutex_);
            if (input_resampler_ != nullptr) {
                esp_ae_rate_cvt_reset(input_resampler_);
            }
        }
        wake_word_->Start();
        xEventGroupSetBits(event_group_, AS_EVENT_WAKE_WORD_RUNNING);
    } else {
        wake_word_->Stop();
        xEventGroupClearBits(event_group_, AS_EVENT_WAKE_WORD_RUNNING);
    }
}

bool AudioService::EnsureAudioProcessor() {
    if (!audio_processor_initialized_) {
        audio_processor_->Initialize(codec_, OPUS_FRAME_DURATION_MS, models_list_);
        // Both AFE and the passthrough backend expose a positive frame size when ready.
        if (audio_processor_->GetFeedSize() == 0) {
            ESP_LOGE(TAG, "Audio processor unavailable");
            return false;
        }
        audio_processor_initialized_ = true;
    }
    return true;
}

void AudioService::EnableVoiceProcessing(bool enable) {
    if (service_stopped_) return;
    ESP_LOGD(TAG, "%s voice processing", enable ? "Enabling" : "Disabling");
    if (enable) {
        if (!EnsureAudioProcessor()) return;

        /* We should make sure no audio is playing */
        ResetDecoder();
        audio_input_need_warmup_ = true;
        // Reset input resampler to clear cached data from previous mode (e.g. WakeWord)
        // This prevents buffer overflow when switching between different feed sizes
        {
            std::lock_guard<std::mutex> lock(input_resampler_mutex_);
            if (input_resampler_ != nullptr) {
                esp_ae_rate_cvt_reset(input_resampler_);
            }
        }
        audio_processor_->Start();
        xEventGroupSetBits(event_group_, AS_EVENT_AUDIO_PROCESSOR_RUNNING);
    } else {
        audio_processor_->Stop();
        xEventGroupClearBits(event_group_, AS_EVENT_AUDIO_PROCESSOR_RUNNING);
        std::lock_guard<std::mutex> lock(audio_queue_mutex_);
        ++voice_epoch_;  // Reject in-flight encodes; clear already published packets under the same lock.
        audio_send_queue_.clear();
        timestamp_queue_.clear();
        voice_detected_ = false;
        audio_queue_cv_.notify_all();
    }
}

void AudioService::EnableAudioTesting(bool enable) {
    std::lock_guard<std::mutex> lock(audio_queue_mutex_);
    if (service_stopped_ || enable == bool(testing_epoch_ & 1u)) return;
    if (enable) {
        ++testing_epoch_;
        audio_testing_queue_.clear();
        xEventGroupSetBits(event_group_, AS_EVENT_AUDIO_TESTING_RUNNING);
    } else {
        FinishAudioTestingLocked();
    }
}

void AudioService::FinishAudioTestingLocked() {
    ++testing_epoch_;  // Invalidate capture, queued PCM and encodes still in progress.
    xEventGroupClearBits(event_group_, AS_EVENT_AUDIO_TESTING_RUNNING);
    audio_decode_queue_ = std::move(audio_testing_queue_);
    audio_queue_cv_.notify_all();
}

void AudioService::EnableDeviceAec(bool enable) {
    ESP_LOGI(TAG, "%s device AEC", enable ? "Enabling" : "Disabling");
    if (!service_stopped_ && EnsureAudioProcessor()) audio_processor_->EnableDeviceAec(enable);
}

void AudioService::SetCallbacks(AudioServiceCallbacks& callbacks) {
    callbacks_ = callbacks;
}

void AudioService::PlaySound(const std::string_view& ogg) {
    if (service_stopped_) return;
    // The playback worker enables TX when it has a decoded packet to write.
    const auto* buf = reinterpret_cast<const uint8_t*>(ogg.data());
    size_t size = ogg.size();

    auto demuxer = std::make_unique<OggDemuxer>();
    demuxer->OnDemuxerFinished([this](const uint8_t* data, int sample_rate, size_t size){
        auto packet = std::make_unique<AudioStreamPacket>();
        packet->sample_rate = sample_rate;
        packet->frame_duration = 60;
        packet->payload.resize(size);
        std::memcpy(packet->payload.data(), data, size);
        PushPacketToDecodeQueue(std::move(packet), true);
    });
    demuxer->Reset();
    demuxer->Process(buf, size);
}

bool AudioService::IsIdle() {
    std::lock_guard<std::mutex> lock(audio_queue_mutex_);
    return !(testing_epoch_ & 1u) && !decoding_ && !playing_ &&
        audio_encode_queue_.empty() && audio_decode_queue_.empty() &&
        audio_playback_queue_.empty() && audio_testing_queue_.empty();
}

void AudioService::WaitForPlaybackQueueEmpty() {
    std::unique_lock<std::mutex> lock(audio_queue_mutex_);
    audio_queue_cv_.wait(lock, [this]() { 
        return service_stopped_ ||
            (!decoding_ && !playing_ && audio_decode_queue_.empty() && audio_playback_queue_.empty());
    });
}

void AudioService::ResetDecoder() {
    std::lock_guard<std::mutex> lock(audio_queue_mutex_);
    std::unique_lock<std::mutex> decoder_lock(decoder_mutex_);
    if (opus_decoder_ != nullptr) {
        esp_opus_dec_reset(opus_decoder_);
    }
    if (output_resampler_) esp_ae_rate_cvt_reset(output_resampler_);
    ++decoder_epoch_;
    spectrum_epoch_ += 2;  // Keep the current mode, start a fresh FFT window.
    decoder_lock.unlock();
    timestamp_queue_.clear();
    audio_decode_queue_.clear();
    audio_playback_queue_.clear();
    audio_testing_queue_.clear();
    audio_queue_cv_.notify_all();
}

void AudioService::CheckAndUpdateAudioPowerState() {
    // The ESP timer task must not wait on an I2S write. The selected codec
    // also takes its TX write lock when changing RX power.
    std::unique_lock<std::mutex> power(audio_power_mutex_, std::try_to_lock);
    if (!power || service_stopped_ || output_writes_) return;
    auto now = std::chrono::steady_clock::now();
    auto input_elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(now - last_input_time_).count();
    auto output_elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(now - last_output_time_).count();
    if (!input_reads_ && input_elapsed > AUDIO_POWER_TIMEOUT_MS && codec_->input_enabled()) {
        codec_->EnableInput(false);
    }
    if (output_elapsed > AUDIO_POWER_TIMEOUT_MS && codec_->output_enabled()) {
        // Keep TX clock when duplex RX is active; otherwise RX may stall on some boards.
        if (!(codec_->duplex() && codec_->input_enabled())) {
            codec_->EnableOutput(false);
        }
    }
    if (!codec_->input_enabled() && !codec_->output_enabled()) {
        esp_timer_stop(audio_power_timer_);
    }
}

void AudioService::SetModelsList(srmodel_list_t* models_list) {
    models_list_ = models_list;

#if CONFIG_IDF_TARGET_ESP32S3 || CONFIG_IDF_TARGET_ESP32P4
    if (esp_srmodel_filter(models_list_, ESP_MN_PREFIX, NULL) != nullptr) {
        wake_word_ = std::make_unique<CustomWakeWord>();
    } else if (esp_srmodel_filter(models_list_, ESP_WN_PREFIX, NULL) != nullptr) {
        wake_word_ = std::make_unique<AfeWakeWord>();
    } else {
        wake_word_ = nullptr;
    }
#else
    if (esp_srmodel_filter(models_list_, ESP_WN_PREFIX, NULL) != nullptr) {
        wake_word_ = std::make_unique<EspWakeWord>();
    } else {
        wake_word_ = nullptr;
    }
#endif

    if (wake_word_) {
        wake_word_->OnWakeWordDetected([this](const std::string& wake_word) {
            if (callbacks_.on_wake_word_detected) {
                callbacks_.on_wake_word_detected(wake_word);
            }
        });
    }
}

bool AudioService::IsAfeWakeWord() {
#if CONFIG_IDF_TARGET_ESP32S3 || CONFIG_IDF_TARGET_ESP32P4
    return wake_word_ != nullptr && dynamic_cast<AfeWakeWord*>(wake_word_.get()) != nullptr;
#else
    return false;
#endif
}

