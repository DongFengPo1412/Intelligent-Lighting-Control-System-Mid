#pragma once

#include "audio_service.h"
#include <esp_log.h>
#include <freertos/idf_additions.h>

// AFE and MultiNet both retain a short, mono 16 kHz clip. Keep one PSRAM
// worker per detector so a cancelled connection cannot reuse a live task stack.
class WakeWordEncoder {
public:
    explicit WakeWordEncoder(size_t stack_bytes) : stack_bytes_(stack_bytes) {}

    ~WakeWordEncoder() {
        if (worker_) {
            std::unique_lock<std::mutex> lock(mutex_);
            ready_.wait(lock, [this] { return !encoding_; });
            // The worker has released the codec and no longer touches this
            // object before its next notification. IDF suspends it before deletion.
            lock.unlock();
            vTaskDeleteWithCaps(worker_);
        }
    }

    void ClearHistory() {
        std::lock_guard<std::mutex> lock(mutex_);
        history_.clear();  // Leave an already submitted clip with the encoder.
    }

    void Store(const int16_t* data, size_t samples) {
        std::lock_guard<std::mutex> lock(mutex_);
        history_.emplace_back(data, data + samples);
        if (history_.size() > 2000 / 30) history_.pop_front();
    }

    void Start() {
        std::unique_lock<std::mutex> lock(mutex_);
        // A previous channel may have closed without draining its packets.
        ready_.wait(lock, [this] { return !encoding_; });
        packets_.clear();
        if (history_.empty()) return;
        if (!worker_) {
            TaskHandle_t task = nullptr;
            auto status = xTaskCreateWithCaps([](void* arg) {
                static_cast<WakeWordEncoder*>(arg)->Run();
            }, "encode_wake_word", stack_bytes_, this, 2, &task, MALLOC_CAP_SPIRAM);
            if (status != pdPASS || !task) {
                ESP_LOGE("WakeWordEncoder", "Cannot start wake audio task");
                history_.clear();
                return;
            }
            worker_ = task;
        }
        clip_.swap(history_);
        encoding_ = true;
        xTaskNotifyGive(worker_);
    }

    bool Take(std::vector<uint8_t>& packet) {
        std::unique_lock<std::mutex> lock(mutex_);
        ready_.wait(lock, [this] { return !encoding_ || !packets_.empty(); });
        if (packets_.empty()) {
            packet.clear();
            return false;
        }
        packet.swap(packets_.front());
        packets_.pop_front();
        return true;
    }

private:
    void Run() {
        for (;;) {
            if (!ulTaskNotifyTake(pdTRUE, portMAX_DELAY)) continue;
            esp_opus_enc_config_t cfg = AS_OPUS_ENC_CONFIG();
            void* encoder = nullptr;
            auto status = esp_opus_enc_open(&cfg, sizeof(cfg), &encoder);
            if (status == ESP_AUDIO_ERR_OK && encoder) {
                Encode(encoder);
            } else {
                ESP_LOGE("WakeWordEncoder", "Opus open failed: %d", status);
            }
            if (encoder) esp_opus_enc_close(encoder);

            // Complete even a failed or empty clip. The application can now
            // send the wake notification without waiting for another packet.
            std::lock_guard<std::mutex> lock(mutex_);
            clip_.clear();
            encoding_ = false;
            ready_.notify_all();
        }
    }

    void Encode(void* encoder) {
        constexpr size_t samples = 16000 * OPUS_FRAME_DURATION_MS / 1000;
        int bytes = 0, capacity = 0;
        auto status = esp_opus_enc_get_frame_size(encoder, &bytes, &capacity);
        if (status != ESP_AUDIO_ERR_OK || bytes != static_cast<int>(samples * sizeof(int16_t)) ||
            capacity <= 0 || capacity > UINT16_MAX) {
            ESP_LOGE("WakeWordEncoder", "Invalid Opus frame: %d, %d bytes, capacity %d", status, bytes, capacity);
            return;
        }
        std::vector<int16_t> pcm;
        std::vector<uint8_t> output(capacity);
        for (const auto& chunk : clip_) {
            pcm.insert(pcm.end(), chunk.begin(), chunk.end());
            while (pcm.size() >= samples) {
                esp_audio_enc_in_frame_t in = {};
                esp_audio_enc_out_frame_t out = {};
                in.buffer = reinterpret_cast<uint8_t*>(pcm.data());
                in.len = bytes;
                out.buffer = output.data();
                out.len = capacity;
                status = esp_opus_enc_process(encoder, &in, &out);
                if (status != ESP_AUDIO_ERR_OK || !out.encoded_bytes || out.encoded_bytes > output.size()) {
                    ESP_LOGE("WakeWordEncoder", "Invalid Opus packet: %d, %u bytes", status, out.encoded_bytes);
                    return;
                }
                {
                    std::lock_guard<std::mutex> lock(mutex_);
                    packets_.emplace_back(output.begin(), output.begin() + out.encoded_bytes);
                    ready_.notify_all();
                }
                pcm.erase(pcm.begin(), pcm.begin() + samples);
            }
        }
    }

    const size_t stack_bytes_;
    TaskHandle_t worker_ = nullptr;
    std::mutex mutex_;
    std::condition_variable ready_;
    bool encoding_ = false;
    std::deque<std::vector<int16_t>> history_, clip_;
    std::deque<std::vector<uint8_t>> packets_;
};
