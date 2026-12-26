#ifndef WAKE_WORD_H
#define WAKE_WORD_H

#include <atomic>
#include <cstdint>
#include <mutex>
#include <string>
#include <vector>
#include <functional>

#include <model_path.h>
#include "audio_codec.h"

class WakeWord {
public:
    virtual ~WakeWord() = default;
    
    virtual bool Initialize(AudioCodec* codec, srmodel_list_t* models_list) = 0;
    uint32_t InputSession() const { return session_.load(); }
    virtual void Feed(const std::vector<int16_t>& data, uint32_t session) = 0;
    virtual void OnWakeWordDetected(std::function<void(const std::string& wake_word)> callback) = 0;
    virtual void Start() = 0;
    virtual void Stop() = 0;
    virtual size_t GetFeedSize() = 0;
    virtual void EncodeWakeWordData() = 0;
    virtual bool GetWakeWordOpus(std::vector<uint8_t>& opus) = 0;
    // The event bit may survive a stop/restart. Consume only a pending detection.
    std::string TakeDetectedWakeWord() {
        std::lock_guard<std::mutex> lock(input_buffer_mutex_);
        std::string word;
        word.swap(last_detected_wake_word_);
        return word;
    }

protected:
    std::mutex input_buffer_mutex_;
    std::atomic<uint32_t> session_{0};
    std::string last_detected_wake_word_;
};

#endif
