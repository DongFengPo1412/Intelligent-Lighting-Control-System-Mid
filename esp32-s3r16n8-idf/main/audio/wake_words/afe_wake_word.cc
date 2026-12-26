#include "afe_wake_word.h"
#include <esp_log.h>
#include <cstdlib>
#include <sstream>

#define DETECTION_RUNNING_EVENT 1

#define TAG "AfeWakeWord"

AfeWakeWord::AfeWakeWord() {
    event_group_ = xEventGroupCreate();
}

AfeWakeWord::~AfeWakeWord() {
    if (afe_data_ != nullptr) {
        afe_iface_->destroy(afe_data_);
    }

    if (owns_models_ && models_ != nullptr) {
        esp_srmodel_deinit(models_);
    }

    if (event_group_) vEventGroupDelete(event_group_);
}

bool AfeWakeWord::Initialize(AudioCodec* codec, srmodel_list_t* models_list) {
    codec_ = codec;
    int ref_num = codec_->input_reference() ? 1 : 0;

    if (afe_data_) return true;
    if (!event_group_) event_group_ = xEventGroupCreate();
    if (!event_group_) return false;

    // ESP-SR shares a model list across retries. A list supplied by AudioService is borrowed.
    if (!models_) {
        owns_models_ = models_list == nullptr;
        models_ = owns_models_ ? esp_srmodel_init("model") : models_list;
    }
    if (models_ == nullptr || models_->num <= 0) {
        ESP_LOGE(TAG, "Failed to initialize wakenet model");
        return false;
    }
    wake_words_.clear();
    for (int i = 0; i < models_->num; i++) {
        ESP_LOGI(TAG, "Model %d: %s", i, models_->model_name[i]);
        if (strstr(models_->model_name[i], ESP_WN_PREFIX) != NULL) {
            auto words = esp_srmodel_get_wake_words(models_, models_->model_name[i]);
            if (!words) return false;
            std::stringstream ss(words);
            std::free(words);
            std::string word;
            while (std::getline(ss, word, ';')) {
                wake_words_.push_back(word);
            }
        }
    }

    if (wake_words_.empty()) return false;
    std::string input_format;
    for (int i = 0; i < codec_->input_channels() - ref_num; i++) {
        input_format.push_back('M');
    }
    for (int i = 0; i < ref_num; i++) {
        input_format.push_back('R');
    }
    afe_config_t* afe_config = afe_config_init(input_format.c_str(), models_, AFE_TYPE_SR, AFE_MODE_HIGH_PERF);
    if (!afe_config) return false;
    afe_config->aec_init = codec_->input_reference();
    afe_config->aec_mode = AEC_MODE_SR_HIGH_PERF;
    afe_config->afe_perferred_core = 1;
    afe_config->afe_perferred_priority = 1;
    afe_config->memory_alloc_mode = AFE_MEMORY_ALLOC_MORE_PSRAM;
    
    afe_iface_ = esp_afe_handle_from_config(afe_config);
    afe_data_ = afe_iface_ ? afe_iface_->create_from_config(afe_config) : nullptr;
    afe_config_free(afe_config);
    if (!afe_data_) return false;

    if (afe_iface_->get_feed_chunksize(afe_data_) <= 0 ||
        afe_iface_->get_fetch_chunksize(afe_data_) <= 0 ||
        xTaskCreate([](void* arg) {
            auto this_ = (AfeWakeWord*)arg;
            this_->AudioDetectionTask();
            vTaskDelete(NULL);
        }, "audio_detection", 4096, this, 3, nullptr) != pdPASS) {
        afe_iface_->destroy(afe_data_);
        afe_data_ = nullptr;
        ESP_LOGE(TAG, "Failed to start wake word detection task");
        return false;
    }
    return true;
}

void AfeWakeWord::OnWakeWordDetected(std::function<void(const std::string& wake_word)> callback) {
    wake_word_detected_callback_ = callback;
}

void AfeWakeWord::Start() {
    std::lock_guard<std::mutex> lock(input_buffer_mutex_);
    if (xEventGroupGetBits(event_group_) & DETECTION_RUNNING_EVENT) return;
    ++session_;
    last_detected_wake_word_.clear();
    encoder_.ClearHistory();
    xEventGroupSetBits(event_group_, DETECTION_RUNNING_EVENT);
}

void AfeWakeWord::Stop() {
    std::lock_guard<std::mutex> lock(input_buffer_mutex_);
    StopLocked();
    last_detected_wake_word_.clear();
}

void AfeWakeWord::StopLocked() {
    if (event_group_) xEventGroupClearBits(event_group_, DETECTION_RUNNING_EVENT);
    ++session_;
    if (afe_data_ != nullptr) {
        afe_iface_->reset_buffer(afe_data_);
    }
    input_buffer_.clear();
}

void AfeWakeWord::Feed(const std::vector<int16_t>& data, uint32_t session) {
    if (afe_data_ == nullptr) {
        return;
    }

    std::lock_guard<std::mutex> lock(input_buffer_mutex_);
    if (session != InputSession() || !(xEventGroupGetBits(event_group_) & DETECTION_RUNNING_EVENT)) {
        return;
    }
    input_buffer_.insert(input_buffer_.end(), data.begin(), data.end());
    size_t chunk_size = afe_iface_->get_feed_chunksize(afe_data_) * codec_->input_channels();
    while (input_buffer_.size() >= chunk_size) {
        afe_iface_->feed(afe_data_, input_buffer_.data());
        input_buffer_.erase(input_buffer_.begin(), input_buffer_.begin() + chunk_size);
    }
}

size_t AfeWakeWord::GetFeedSize() {
    if (afe_data_ == nullptr) {
        return 0;
    }
    return afe_iface_->get_feed_chunksize(afe_data_);
}

void AfeWakeWord::AudioDetectionTask() {
    auto fetch_size = afe_iface_->get_fetch_chunksize(afe_data_);
    auto feed_size = afe_iface_->get_feed_chunksize(afe_data_);
    ESP_LOGI(TAG, "Audio detection task started, feed size: %d fetch size: %d",
        feed_size, fetch_size);

    while (true) {
        xEventGroupWaitBits(event_group_, DETECTION_RUNNING_EVENT, pdFALSE, pdTRUE, portMAX_DELAY);

        const auto session = InputSession();
        if (!(xEventGroupGetBits(event_group_) & DETECTION_RUNNING_EVENT)) continue;
        // Never hold the input lock during a blocking fetch. Recheck before
        // touching the result or stopping a detector that may have restarted.
        auto res = afe_iface_->fetch_with_delay(afe_data_, pdMS_TO_TICKS(40));
        std::lock_guard<std::mutex> lock(input_buffer_mutex_);
        if (session != InputSession() || !(xEventGroupGetBits(event_group_) & DETECTION_RUNNING_EVENT) ||
            !res || res->ret_value == ESP_FAIL || !res->data || res->data_size <= 0) continue;

        // Store the wake word data for voice recognition, like who is speaking
        encoder_.Store(res->data, res->data_size / sizeof(int16_t));

        if (res->wakeup_state == WAKENET_DETECTED) {
            const auto index = res->wakenet_model_index;
            if (index < 1 || static_cast<size_t>(index) > wake_words_.size()) continue;
            StopLocked();
            last_detected_wake_word_ = wake_words_[index - 1];

            if (wake_word_detected_callback_) {
                wake_word_detected_callback_(last_detected_wake_word_);
            }
        }
    }
}

void AfeWakeWord::EncodeWakeWordData() {
    encoder_.Start();
}

bool AfeWakeWord::GetWakeWordOpus(std::vector<uint8_t>& opus) {
    return encoder_.Take(opus);
}
