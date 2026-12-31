#include "websocket_protocol.h"
#include "board.h"
#include "system_info.h"
#include "application.h"
#include "settings.h"

#include <cstring>
#include <cJSON.h>
#include <esp_log.h>
#include <arpa/inet.h>
#include "assets/lang_config.h"

#define TAG "WS"

WebsocketProtocol::WebsocketProtocol() {
    event_group_handle_ = xEventGroupCreate();
}

WebsocketProtocol::~WebsocketProtocol() {
    ResetSocket();
    if (event_group_handle_) vEventGroupDelete(event_group_handle_);
}

bool WebsocketProtocol::Start() {
    // Only connect to server when audio channel is needed
    return true;
}

bool WebsocketProtocol::SendAudio(std::unique_ptr<AudioStreamPacket> packet) {
    if (websocket_ == nullptr || !websocket_->IsConnected()) {
        return false;
    }

    if (version_ == 2) {
        std::string serialized;
        serialized.resize(sizeof(BinaryProtocol2) + packet->payload.size());
        auto bp2 = (BinaryProtocol2*)serialized.data();
        bp2->version = htons(version_);
        bp2->type = 0;
        bp2->reserved = 0;
        bp2->timestamp = htonl(packet->timestamp);
        bp2->payload_size = htonl(packet->payload.size());
        memcpy(bp2->payload, packet->payload.data(), packet->payload.size());

        return websocket_->Send(serialized.data(), serialized.size(), true);
    } else if (version_ == 3) {
        std::string serialized;
        serialized.resize(sizeof(BinaryProtocol3) + packet->payload.size());
        auto bp3 = (BinaryProtocol3*)serialized.data();
        bp3->type = 0;
        bp3->reserved = 0;
        bp3->payload_size = htons(packet->payload.size());
        memcpy(bp3->payload, packet->payload.data(), packet->payload.size());

        return websocket_->Send(serialized.data(), serialized.size(), true);
    } else {
        return websocket_->Send(packet->payload.data(), packet->payload.size(), true);
    }
}

bool WebsocketProtocol::SendText(const std::string& text) {
    if (websocket_ == nullptr || !websocket_->IsConnected()) {
        return false;
    }

    if (!websocket_->Send(text)) {
        ESP_LOGE(TAG, "Failed to send text: %s", text.c_str());
        SetError(Lang::Strings::SERVER_ERROR);
        return false;
    }

    return true;
}

bool WebsocketProtocol::IsAudioChannelOpened() const {
    auto attempt = attempt_.load();
    if (!attempt) return false;
    std::lock_guard<std::recursive_mutex> lock(attempt->mutex);
    return attempt->active && attempt->opened && websocket_->IsConnected() &&
           !error_occurred_ && !IsTimeout();
}

void WebsocketProtocol::CloseAudioChannel(bool send_goodbye) {
    (void)send_goodbye;  // Websocket doesn't need to send goodbye message
    ResetSocket(true);
}

void WebsocketProtocol::ResetSocket(bool notify) {
    auto attempt = attempt_.exchange(nullptr);
    bool was_open = false;
    if (attempt) {
        std::lock_guard<std::recursive_mutex> lock(attempt->mutex);
        was_open = attempt->active && attempt->opened;
        attempt->active = false;
    }
    // Disconnect may synchronously call OnDisconnected or wait for a reader.
    websocket_.reset();
    session_id_.clear();
    last_incoming_time_ = {};
    if (notify && was_open && on_audio_channel_closed_) on_audio_channel_closed_();
}

bool WebsocketProtocol::OpenAudioChannel() {
    ResetSocket();
    if (!event_group_handle_) return false;
    xEventGroupClearBits(event_group_handle_, WEBSOCKET_PROTOCOL_SERVER_HELLO_EVENT);
    server_sample_rate_ = 24000;
    server_frame_duration_ = 60;
    Settings settings("websocket", false);
    std::string url = settings.GetString("url");
    std::string token = settings.GetString("token");
    // Resolve every connection independently, even after a v2/v3 session.
    const int version = settings.GetInt("version");
    version_ = version == 0 ? 1 : version;
    if (version_ < 1 || version_ > 3) {
        ESP_LOGE(TAG, "Unsupported WebSocket protocol version: %d", version_);
        return false;
    }

    error_occurred_ = false;

    auto network = Board::GetInstance().GetNetwork();
    websocket_ = network->CreateWebSocket(1);
    if (websocket_ == nullptr) {
        ESP_LOGE(TAG, "Failed to create websocket");
        return false;
    }

    if (!token.empty()) {
        // If token not has a space, add "Bearer " prefix
        if (token.find(" ") == std::string::npos) {
            token = "Bearer " + token;
        }
        websocket_->SetHeader("Authorization", token.c_str());
    }
    websocket_->SetHeader("Protocol-Version", std::to_string(version_).c_str());
    websocket_->SetHeader("Device-Id", SystemInfo::GetMacAddress().c_str());
    websocket_->SetHeader("Client-Id", Board::GetInstance().GetUuid().c_str());

    auto attempt = std::make_shared<Attempt>();
    attempt_.store(attempt);
    websocket_->OnData([this, attempt](const char* data, size_t len, bool binary) {
        std::lock_guard<std::recursive_mutex> lock(attempt->mutex);
        if (!attempt->active) return;
        if (binary) {
            if (!data || len == 0 || attempt->awaiting_hello || attempt->hello_rejected) {
                ESP_LOGE(TAG, "Empty or premature audio payload: %u", static_cast<unsigned>(len));
                return;
            }
            const uint8_t* payload = nullptr;
            size_t payload_size = 0;
            uint32_t timestamp = 0;
            if (version_ == 2 || version_ == 3) {
                uint16_t msg_type = 0;
                const size_t header_size = (version_ == 2) ? sizeof(BinaryProtocol2) : sizeof(BinaryProtocol3);
                if (!data || len < header_size) {
                    ESP_LOGE(TAG, "Invalid v%d binary packet size: %u", version_, static_cast<unsigned>(len));
                    return;
                }
                if (version_ == 2) {
                    BinaryProtocol2 bp2;
                    memcpy(&bp2, data, sizeof(BinaryProtocol2));
                    if (ntohs(bp2.version) != 2) return;
                    msg_type = ntohs(bp2.type);
                    timestamp = ntohl(bp2.timestamp);
                    payload_size = ntohl(bp2.payload_size);
                } else {
                    BinaryProtocol3 bp3;
                    memcpy(&bp3, data, sizeof(BinaryProtocol3));
                    msg_type = bp3.type;
                    payload_size = ntohs(bp3.payload_size);
                }
                const size_t available = len - header_size;
                if (msg_type != 0) {
                    ESP_LOGE(TAG, "Unsupported v%d binary message type: %u", version_, static_cast<unsigned>(msg_type));
                    return;
                }
                if (payload_size == 0 || payload_size != available) {
                    ESP_LOGE(TAG, "Invalid v%d binary payload size: %u (available: %u)",
                             version_, static_cast<unsigned>(payload_size), static_cast<unsigned>(available));
                    return;
                }
                payload = reinterpret_cast<const uint8_t*>(data) + header_size;
            } else {
                payload = reinterpret_cast<const uint8_t*>(data);
                payload_size = len;
            }
            if (on_incoming_audio_ != nullptr) {
                on_incoming_audio_(std::make_unique<AudioStreamPacket>(AudioStreamPacket{
                    .sample_rate = server_sample_rate_,
                    .frame_duration = server_frame_duration_,
                    .timestamp = timestamp,
                    .payload = std::vector<uint8_t>(payload, payload + payload_size),
                }));
            }
        } else {
            // Parse JSON data
            auto root = cJSON_ParseWithLength(data, len);
            auto type = cJSON_GetObjectItem(root, "type");
            if (cJSON_IsString(type) && type->valuestring) {
                if (strcmp(type->valuestring, "hello") == 0) {
                    const bool accepted = attempt->awaiting_hello && ParseServerHello(root);
                    if (attempt->awaiting_hello) {
                        attempt->hello_rejected = !accepted;
                        attempt->awaiting_hello = false;
                        xEventGroupSetBits(event_group_handle_, WEBSOCKET_PROTOCOL_SERVER_HELLO_EVENT);
                    }
                    cJSON_Delete(root);
                    if (!accepted) {
                        return;
                    }
                } else {
                    if (on_incoming_json_ != nullptr) {
                        on_incoming_json_(root);
                    }
                    cJSON_Delete(root);
                }
            } else {
                ESP_LOGE(TAG, "Missing message type");
                cJSON_Delete(root);
                return;
            }
        }
        last_incoming_time_ = std::chrono::steady_clock::now();
    });

    websocket_->OnDisconnected([this, attempt]() {
        std::lock_guard<std::recursive_mutex> lock(attempt->mutex);
        if (!attempt->active) return;
        attempt->active = false;
        if (!attempt->opened) {
            // Wake the waiter to fail immediately when the handshake is interrupted.
            xEventGroupSetBits(event_group_handle_, WEBSOCKET_PROTOCOL_SERVER_HELLO_EVENT);
            return;
        }
        ESP_LOGI(TAG, "Websocket disconnected");
        if (on_audio_channel_closed_ != nullptr) {
            on_audio_channel_closed_();
        }
    });

    ESP_LOGI(TAG, "Connecting to websocket server: %s with version: %d", url.c_str(), version_);
    if (!websocket_->Connect(url.c_str())) {
        ESP_LOGE(TAG, "Failed to connect to websocket server, code=%d", websocket_->GetLastError());
        ResetSocket();
        SetError(Lang::Strings::SERVER_NOT_CONNECTED);
        return false;
    }

    // Send hello message to describe the client
    auto message = GetHelloMessage();
    if (!SendText(message)) {
        ResetSocket();
        return false;
    }

    // Wait for server hello
    EventBits_t bits = xEventGroupWaitBits(event_group_handle_, WEBSOCKET_PROTOCOL_SERVER_HELLO_EVENT, pdTRUE, pdFALSE, pdMS_TO_TICKS(10000));
    bool hello_rejected = false;
    {
        std::lock_guard<std::recursive_mutex> lock(attempt->mutex);
        hello_rejected = attempt->hello_rejected;
        if ((bits & WEBSOCKET_PROTOCOL_SERVER_HELLO_EVENT) && attempt->active &&
            !attempt->awaiting_hello && !attempt->hello_rejected && websocket_->IsConnected()) {
            attempt->opened = true;
            if (on_audio_channel_opened_) on_audio_channel_opened_();
            return true;
        }
    }
    ResetSocket();
    if (hello_rejected) {
        ESP_LOGE(TAG, "Invalid audio channel parameters in server hello");
    } else {
        ESP_LOGE(TAG, "Failed to receive server hello");
    }
    SetError((bits || hello_rejected) ? Lang::Strings::SERVER_NOT_CONNECTED : Lang::Strings::SERVER_TIMEOUT);
    return false;
}

std::string WebsocketProtocol::GetHelloMessage() {
    // keys: message type, version, audio_params (format, sample_rate, channels)
    cJSON* root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "type", "hello");
    cJSON_AddNumberToObject(root, "version", version_);
    cJSON* features = cJSON_CreateObject();
#if CONFIG_USE_SERVER_AEC
    cJSON_AddBoolToObject(features, "aec", true);
#endif
    cJSON_AddBoolToObject(features, "mcp", true);
    cJSON_AddItemToObject(root, "features", features);
    cJSON_AddStringToObject(root, "transport", "websocket");
    cJSON* audio_params = cJSON_CreateObject();
    cJSON_AddStringToObject(audio_params, "format", "opus");
    cJSON_AddNumberToObject(audio_params, "sample_rate", 16000);
    cJSON_AddNumberToObject(audio_params, "channels", 1);
    cJSON_AddNumberToObject(audio_params, "frame_duration", OPUS_FRAME_DURATION_MS);
    cJSON_AddItemToObject(root, "audio_params", audio_params);
    auto json_str = cJSON_PrintUnformatted(root);
    std::string message(json_str);
    cJSON_free(json_str);
    cJSON_Delete(root);
    return message;
}

bool WebsocketProtocol::ParseServerHello(const cJSON* root) {
    // Publish session state only after the complete reply matches our mono Opus path.
    auto present = [](const cJSON* v) { return v && !cJSON_IsNull(v); };
    auto integer = [](const cJSON* v) {
        return cJSON_IsNumber(v) && v->valuedouble == static_cast<double>(v->valueint);
    };
    auto text = [](const cJSON* v) { return cJSON_IsString(v) && v->valuestring; };
    if (!cJSON_IsObject(root)) {
        return false;
    }

    auto transport = cJSON_GetObjectItem(root, "transport");
    auto session = cJSON_GetObjectItem(root, "session_id");
    if (!text(transport) || strcmp(transport->valuestring, "websocket") != 0 ||
        (present(session) && !text(session))) {
        ESP_LOGE(TAG, "Unsupported transport or invalid session_id");
        return false;
    }

    auto audio_params = cJSON_GetObjectItem(root, "audio_params");
    if (present(audio_params) && !cJSON_IsObject(audio_params)) {
        ESP_LOGE(TAG, "Invalid audio_params");
        return false;
    }
    auto format = cJSON_GetObjectItem(audio_params, "format");
    auto channels = cJSON_GetObjectItem(audio_params, "channels");
    auto rate = cJSON_GetObjectItem(audio_params, "sample_rate");
    auto duration = cJSON_GetObjectItem(audio_params, "frame_duration");
    if ((present(format) && (!text(format) || strcmp(format->valuestring, "opus") != 0)) ||
        (present(channels) && (!integer(channels) || channels->valueint != 1)) ||
        (present(rate) && !integer(rate)) ||
        (present(duration) && !integer(duration))) {
        ESP_LOGE(TAG, "Unsupported audio_params");
        return false;
    }

    const int sample_rate = present(rate) ? rate->valueint : 24000;
    const int frame_ms = present(duration) ? duration->valueint : 60;
    switch (sample_rate) {
        case 8000: case 12000: case 16000: case 24000: case 48000: break;
        default:
            ESP_LOGE(TAG, "Unsupported sample_rate: %d", sample_rate);
            return false;
    }
    // Integer durations mapped by AS_OPUS_GET_FRAME_DRU_ENUM in audio_service.h.
    switch (frame_ms) {
        case 5: case 10: case 20: case 40: case 60: case 80: case 100: case 120: break;
        default:
            ESP_LOGE(TAG, "Unsupported frame_duration: %d", frame_ms);
            return false;
    }

    session_id_ = present(session) ? session->valuestring : "";
    if (!session_id_.empty()) {
        ESP_LOGI(TAG, "Session ID: %s", session_id_.c_str());
    }
    server_sample_rate_ = sample_rate;
    server_frame_duration_ = frame_ms;
    return true;
}
