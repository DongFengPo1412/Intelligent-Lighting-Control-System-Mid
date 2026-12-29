#include "mqtt_protocol.h"
#include "board.h"
#include "application.h"
#include "settings.h"

#include <esp_log.h>
#include <cstring>
#include <utility>
#include <arpa/inet.h>
#include "assets/lang_config.h"

#define TAG "MQTT"

MqttProtocol::MqttProtocol() {
    event_group_handle_ = xEventGroupCreate();

    // Initialize reconnect timer
    esp_timer_create_args_t reconnect_timer_args = {
        .callback = [](void* arg) {
            MqttProtocol* protocol = (MqttProtocol*)arg;
            auto& app = Application::GetInstance();
            if (app.GetDeviceState() == kDeviceStateIdle) {
                ESP_LOGI(TAG, "Reconnecting to MQTT server");
                auto alive = protocol->alive_;  // Capture alive flag
                app.Schedule([protocol, alive]() {
                    if (*alive && Application::GetInstance().GetDeviceState() == kDeviceStateIdle &&
                        (!protocol->mqtt_ || !protocol->mqtt_->IsConnected())) {
                        protocol->StartMqttClient(false);
                    }
                });
            }
        },
        .arg = this,
    };
    esp_timer_create(&reconnect_timer_args, &reconnect_timer_);
}

MqttProtocol::~MqttProtocol() {
    ESP_LOGI(TAG, "MqttProtocol deinit");
    
    // Mark as dead first to prevent any pending scheduled tasks from executing
    *alive_ = false;
    if (client_alive_) *client_alive_ = false;
    
    if (reconnect_timer_ != nullptr) {
        esp_timer_stop(reconnect_timer_);
        esp_timer_delete(reconnect_timer_);
    }

    udp_.reset();
    mqtt_.reset();
    
    if (event_group_handle_ != nullptr) {
        vEventGroupDelete(event_group_handle_);
    }
}

bool MqttProtocol::Start() {
    return StartMqttClient(false);
}

bool MqttProtocol::StartMqttClient(bool report_error) {
    if (client_alive_) *client_alive_ = false;
    if (mqtt_ != nullptr) {
        ESP_LOGW(TAG, "Mqtt client already started");
        mqtt_.reset();
    }

    Settings settings("mqtt", false);
    auto endpoint = settings.GetString("endpoint");
    auto client_id = settings.GetString("client_id");
    auto username = settings.GetString("username");
    auto password = settings.GetString("password");
    int keepalive_interval = settings.GetInt("keepalive", 240);
    publish_topic_ = settings.GetString("publish_topic");

    if (endpoint.empty()) {
        ESP_LOGW(TAG, "MQTT endpoint is not specified");
        if (report_error) {
            SetError(Lang::Strings::SERVER_NOT_FOUND);
        }
        return false;
    }

    auto network = Board::GetInstance().GetNetwork();
    mqtt_ = network->CreateMqtt(0);
    if (!mqtt_) return false;
    auto client = client_alive_ = std::make_shared<std::atomic<bool>>(true);
    mqtt_->SetKeepAlive(keepalive_interval);

    mqtt_->OnDisconnected([this, client]() {
        if (!*client) return;
        {
            std::lock_guard<std::mutex> lock(session_mutex_);
            interrupted_ = true;
            if (awaiting_hello_) {
                awaiting_hello_ = false;
                xEventGroupSetBits(event_group_handle_, MQTT_PROTOCOL_SERVER_HELLO_EVENT);
            }
        }
        // The main task owns the socket. Automatic MQTT reconnection alone
        // cannot make the old UDP stream usable again.
        Application::GetInstance().Schedule([this, alive = alive_]() {
            if (*alive && interrupted_ && udp_) CloseAudioChannel(false);
        });
        if (on_disconnected_ != nullptr) {
            on_disconnected_();
        }
        ESP_LOGI(TAG, "MQTT disconnected, schedule reconnect in %d seconds", MQTT_RECONNECT_INTERVAL_MS / 1000);
        esp_timer_start_once(reconnect_timer_, MQTT_RECONNECT_INTERVAL_MS * 1000);
    });

    mqtt_->OnConnected([this, client]() {
        if (!*client) return;
        if (on_connected_ != nullptr) {
            on_connected_();
        }
        esp_timer_stop(reconnect_timer_);
    });

    mqtt_->OnMessage([this, client](const std::string& topic, const std::string& payload) {
        if (!*client) return;
        const unsigned generation = channel_generation_;
        cJSON* root = cJSON_Parse(payload.c_str());
        if (root == nullptr) {
            ESP_LOGE(TAG, "Failed to parse json message %s", payload.c_str());
            return;
        }
        cJSON* type = cJSON_GetObjectItem(root, "type");
        if (!cJSON_IsString(type)) {
            ESP_LOGE(TAG, "Message type is invalid");
            cJSON_Delete(root);
            return;
        }

        if (strcmp(type->valuestring, "hello") == 0) {
            std::lock_guard<std::mutex> lock(session_mutex_);
            if (*client && generation == channel_generation_ && awaiting_hello_) {
                hello_rejected_ = !ParseServerHello(root);
                awaiting_hello_ = false;
                xEventGroupSetBits(event_group_handle_, MQTT_PROTOCOL_SERVER_HELLO_EVENT);
            }
            cJSON_Delete(root);
            return;
        } else if (strcmp(type->valuestring, "goodbye") == 0) {
            auto id = cJSON_GetObjectItem(root, "session_id");
            if (!id || cJSON_IsString(id)) {
                Application::GetInstance().Schedule([this, alive = alive_, generation,
                        has_id = id != nullptr, session = std::string(id ? id->valuestring : "")]() {
                    if (*alive && generation == channel_generation_ && udp_ &&
                        (!has_id || session == session_id_)) CloseAudioChannel(false);
                });
            }
        } else if (strcmp(type->valuestring, "tts") == 0) {
            // MQTT outlives the UDP stream. Admit TTS only for its live session.
            // Queue while holding the session lock so it cannot acquire a newer
            // channel's generation between the ID check and the application callback.
            auto id = cJSON_GetObjectItem(root, "session_id");
            std::lock_guard<std::mutex> lock(session_mutex_);
            if (*client && generation == channel_generation_ && accepting_tts_ && !interrupted_ &&
                (!id || (cJSON_IsString(id) && id->valuestring && session_id_ == id->valuestring))) {
                last_incoming_time_ = std::chrono::steady_clock::now();
                if (on_incoming_json_) on_incoming_json_(root);
            }
            cJSON_Delete(root);
            return;
        } else if (on_incoming_json_ != nullptr) {
            on_incoming_json_(root);
        }
        cJSON_Delete(root);
        std::lock_guard<std::mutex> lock(session_mutex_);
        if (*client && generation == channel_generation_) last_incoming_time_ = std::chrono::steady_clock::now();
    });

    ESP_LOGI(TAG, "Connecting to endpoint %s", endpoint.c_str());
    std::string broker_address;
    int broker_port = 8883;
    size_t pos = endpoint.find(':');
    if (pos != std::string::npos) {
        broker_address = endpoint.substr(0, pos);
        broker_port = std::stoi(endpoint.substr(pos + 1));
    } else {
        broker_address = endpoint;
    }
    if (!mqtt_->Connect(broker_address, broker_port, client_id, username, password)) {
        ESP_LOGE(TAG, "Failed to connect to endpoint, code=%d", mqtt_->GetLastError());
        SetError(Lang::Strings::SERVER_NOT_CONNECTED);
        return false;
    }

    replace_client_ = false;
    ESP_LOGI(TAG, "Connected to endpoint");
    return true;
}

bool MqttProtocol::SendText(const std::string& text) {
    if (!mqtt_ || publish_topic_.empty()) {
        return false;
    }
    if (!mqtt_->Publish(publish_topic_, text)) {
        ESP_LOGE(TAG, "Failed to publish message: %s", text.c_str());
        SetError(Lang::Strings::SERVER_ERROR);
        return false;
    }
    return true;
}

bool MqttProtocol::SendAudio(std::unique_ptr<AudioStreamPacket> packet) {
    std::lock_guard<std::mutex> lock(channel_mutex_);
    if (!udp_ || interrupted_) {
        return false;
    }

    std::string nonce(aes_nonce_);
    *(uint16_t*)&nonce[2] = htons(packet->payload.size());
    *(uint32_t*)&nonce[8] = htonl(packet->timestamp);
    *(uint32_t*)&nonce[12] = htonl(++local_sequence_);

    std::string encrypted;
    encrypted.resize(aes_nonce_.size() + packet->payload.size());
    memcpy(encrypted.data(), nonce.data(), nonce.size());

    size_t nc_off = 0;
    uint8_t stream_block[16] = {0};
    if (mbedtls_aes_crypt_ctr(&aes_ctx_, packet->payload.size(), &nc_off, (uint8_t*)nonce.c_str(), stream_block,
        (uint8_t*)packet->payload.data(), (uint8_t*)&encrypted[nonce.size()]) != 0) {
        ESP_LOGE(TAG, "Failed to encrypt audio data");
        return false;
    }

    return udp_->Send(encrypted) > 0;
}

void MqttProtocol::CloseAudioChannel(bool send_goodbye) {
    {
        std::lock_guard<std::mutex> lock(channel_mutex_);
        // Wi-Fi loss can follow a control disconnect before Idle is processed.
        if (!udp_) return;
        {
            std::lock_guard<std::mutex> session_lock(session_mutex_);
            accepting_tts_ = false;
        }
        udp_.reset();
    }

    ESP_LOGI(TAG, "Closing audio channel, send_goodbye: %d", send_goodbye);

    // Only send goodbye when client initiates the close
    // Don't send if server already sent goodbye (to avoid ping-pong)
    if (send_goodbye && !interrupted_ && mqtt_ && mqtt_->IsConnected()) {
        std::string message = "{";
        message += "\"session_id\":\"" + session_id_ + "\",";
        message += "\"type\":\"goodbye\"";
        message += "}";
        SendText(message);
    }

    if (on_audio_channel_closed_ != nullptr) {
        on_audio_channel_closed_();
    }
}

bool MqttProtocol::OpenAudioChannel() {
    // Retire a timed-out channel before the new hello changes session state.
    {
        std::lock_guard<std::mutex> lock(session_mutex_);
        accepting_tts_ = false;
    }
    {
        std::lock_guard<std::mutex> lock(channel_mutex_);
        udp_.reset();
    }
    if (replace_client_ || !mqtt_ || !mqtt_->IsConnected()) {
        ESP_LOGI(TAG, "MQTT is not connected, try to connect now");
        if (!StartMqttClient(true)) {
            return false;
        }
    }

    error_occurred_ = false;
    {
        std::lock_guard<std::mutex> lock(session_mutex_);
        ++channel_generation_;
        interrupted_ = false;
        session_id_.clear();
        server_sample_rate_ = 24000;
        server_frame_duration_ = 60;
        xEventGroupClearBits(event_group_handle_, MQTT_PROTOCOL_SERVER_HELLO_EVENT);
        awaiting_hello_ = true;
        hello_rejected_ = false;
    }
    if (!SendText(GetHelloMessage())) {
        std::lock_guard<std::mutex> lock(session_mutex_);
        awaiting_hello_ = false;
        hello_rejected_ = false;
        replace_client_ = true;
        return false;
    }

    auto bits = xEventGroupWaitBits(event_group_handle_, MQTT_PROTOCOL_SERVER_HELLO_EVENT,
                                    pdTRUE, pdFALSE, pdMS_TO_TICKS(10000));
    bool hello_received;
    bool hello_rejected;
    {
        std::lock_guard<std::mutex> lock(session_mutex_);
        // A wakeup without a parsed reply cannot complete this handshake.
        hello_received = (bits & MQTT_PROTOCOL_SERVER_HELLO_EVENT) && !awaiting_hello_ && !hello_rejected_;
        hello_rejected = hello_rejected_;
        awaiting_hello_ = false;
        hello_rejected_ = false;
    }
    if (interrupted_ || !mqtt_->IsConnected()) {
        replace_client_ = true;
        SetError(Lang::Strings::SERVER_NOT_CONNECTED);
        return false;
    }
    if (!hello_received) {
        // A hello carries no request ID. Retire this MQTT client before retry.
        replace_client_ = true;
        if (hello_rejected) ESP_LOGE(TAG, "Invalid audio channel parameters in server hello");
        SetError(hello_rejected ? Lang::Strings::SERVER_NOT_CONNECTED : Lang::Strings::SERVER_TIMEOUT);
        return false;
    }

    std::lock_guard<std::mutex> lock(channel_mutex_);
    auto network = Board::GetInstance().GetNetwork();
    auto udp = network->CreateUdp(2);
    if (!udp) {
        ESP_LOGE(TAG, "Failed to create UDP audio socket");
        SetError(Lang::Strings::SERVER_NOT_CONNECTED);
        return false;
    }
    udp->OnMessage([this](const std::string& data) {
        /*
         * UDP Encrypted OPUS Packet Format:
         * |type 1u|flags 1u|payload_len 2u|ssrc 4u|timestamp 4u|sequence 4u|
         * |payload payload_len|
         */
        // The negotiated header is 16 bytes, independent of the size of std::string.
        if (data.size() <= aes_nonce_.size()) {
            ESP_LOGE(TAG, "Invalid audio packet size: %u", data.size());
            return;
        }
        if (data[0] != 0x01) {
            ESP_LOGE(TAG, "Invalid audio packet type: %x", data[0]);
            return;
        }
        uint32_t timestamp = ntohl(*(uint32_t*)&data[8]);
        uint32_t sequence = ntohl(*(uint32_t*)&data[12]);
        if (sequence < remote_sequence_) {
            ESP_LOGW(TAG, "Received audio packet with old sequence: %lu, expected: %lu", sequence, remote_sequence_);
            return;
        }
        if (sequence != remote_sequence_ + 1) {
            ESP_LOGW(TAG, "Received audio packet with wrong sequence: %lu, expected: %lu", sequence, remote_sequence_ + 1);
        }

        size_t decrypted_size = data.size() - aes_nonce_.size();
        size_t nc_off = 0;
        uint8_t stream_block[16] = {0};
        auto nonce = (uint8_t*)data.data();
        auto encrypted = (uint8_t*)data.data() + aes_nonce_.size();
        auto packet = std::make_unique<AudioStreamPacket>();
        packet->sample_rate = server_sample_rate_;
        packet->frame_duration = server_frame_duration_;
        packet->timestamp = timestamp;
        packet->payload.resize(decrypted_size);
        int ret = mbedtls_aes_crypt_ctr(&aes_ctx_, decrypted_size, &nc_off, nonce, stream_block, encrypted, (uint8_t*)packet->payload.data());
        if (ret != 0) {
            ESP_LOGE(TAG, "Failed to decrypt audio data, ret: %d", ret);
            return;
        }
        if (on_incoming_audio_ != nullptr) {
            on_incoming_audio_(std::move(packet));
        }
        remote_sequence_ = sequence;
        std::lock_guard<std::mutex> lock(session_mutex_);
        last_incoming_time_ = std::chrono::steady_clock::now();
    });

    if (!udp->Connect(udp_server_, udp_port_) || interrupted_ || !mqtt_->IsConnected()) {
        ESP_LOGE(TAG, "Failed to connect UDP audio socket");
        SetError(Lang::Strings::SERVER_NOT_CONNECTED);
        return false;
    }
    udp_ = std::move(udp);

    if (on_audio_channel_opened_ != nullptr) {
        on_audio_channel_opened_();
    }
    {
        std::lock_guard<std::mutex> session_lock(session_mutex_);
        accepting_tts_ = true;
    }
    return true;
}

std::string MqttProtocol::GetHelloMessage() {
    // 发送 hello 消息申请 UDP 通道
    cJSON* root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "type", "hello");
    cJSON_AddNumberToObject(root, "version", 3);
    cJSON_AddStringToObject(root, "transport", "udp");
    cJSON* features = cJSON_CreateObject();
#if CONFIG_USE_SERVER_AEC
    cJSON_AddBoolToObject(features, "aec", true);
#endif
    cJSON_AddBoolToObject(features, "mcp", true);
    cJSON_AddItemToObject(root, "features", features);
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

bool MqttProtocol::ParseServerHello(const cJSON* root) {
    // Publish session state only after the complete reply matches our mono Opus path.
    auto present = [](const cJSON* v) { return v && !cJSON_IsNull(v); };
    auto integer = [](const cJSON* v) {
        return cJSON_IsNumber(v) && v->valuedouble == static_cast<double>(v->valueint);
    };
    auto text = [](const cJSON* v) { return cJSON_IsString(v) && v->valuestring; };
    if (!cJSON_IsObject(root)) return false;

    auto transport = cJSON_GetObjectItem(root, "transport");
    auto session = cJSON_GetObjectItem(root, "session_id");
    if (!text(transport) || strcmp(transport->valuestring, "udp") != 0 ||
        (present(session) && !text(session))) return false;

    auto audio = cJSON_GetObjectItem(root, "audio_params");
    if (present(audio) && !cJSON_IsObject(audio)) return false;
    auto format = cJSON_GetObjectItem(audio, "format");
    auto channels = cJSON_GetObjectItem(audio, "channels");
    auto rate = cJSON_GetObjectItem(audio, "sample_rate");
    auto duration = cJSON_GetObjectItem(audio, "frame_duration");
    if ((present(format) && (!text(format) || strcmp(format->valuestring, "opus") != 0)) ||
        (present(channels) && (!integer(channels) || channels->valueint != 1)) ||
        (present(rate) && !integer(rate)) || (present(duration) && !integer(duration))) return false;

    const int sample_rate = present(rate) ? rate->valueint : 24000;
    const int frame_ms = present(duration) ? duration->valueint : 60;
    switch (sample_rate) {
        case 8000: case 12000: case 16000: case 24000: case 48000: break;
        default: return false;
    }
    // Integer durations mapped by AS_OPUS_GET_FRAME_DRU_ENUM in audio_service.h.
    switch (frame_ms) {
        case 5: case 10: case 20: case 40: case 60: case 80: case 100: case 120: break;
        default: return false;
    }

    auto udp = cJSON_GetObjectItem(root, "udp");
    if (!cJSON_IsObject(udp)) return false;
    auto server = cJSON_GetObjectItem(udp, "server");
    auto port = cJSON_GetObjectItem(udp, "port");
    auto key = cJSON_GetObjectItem(udp, "key");
    auto nonce = cJSON_GetObjectItem(udp, "nonce");
    if (!text(server) || !server->valuestring[0] || !integer(port) ||
        port->valueint < 1 || port->valueint > 65535 ||
        !text(key) || strlen(key->valuestring) != 32 ||
        !text(nonce) || strlen(nonce->valuestring) != 32) return false;

    const auto decoded_key = DecodeHexString(key->valuestring);
    auto decoded_nonce = DecodeHexString(nonce->valuestring);
    if (decoded_key.size() != 16 || decoded_nonce.size() != 16) return false;

    mbedtls_aes_init(&aes_ctx_);
    if (mbedtls_aes_setkey_enc(&aes_ctx_, reinterpret_cast<const unsigned char*>(decoded_key.data()), 128) != 0) {
        return false;
    }
    session_id_ = present(session) ? session->valuestring : "";
    server_sample_rate_ = sample_rate;
    server_frame_duration_ = frame_ms;
    udp_server_ = server->valuestring;
    udp_port_ = port->valueint;
    aes_nonce_ = std::move(decoded_nonce);
    local_sequence_ = 0;
    remote_sequence_ = 0;
    last_incoming_time_ = std::chrono::steady_clock::now();
    return true;
}

// 辅助函数，将单个十六进制字符转换为对应的数值
static inline bool TryCharToHex(char c, uint8_t& value) {
    if (c >= '0' && c <= '9') {
        value = static_cast<uint8_t>(c - '0');
        return true;
    }
    if (c >= 'A' && c <= 'F') {
        value = static_cast<uint8_t>(c - 'A' + 10);
        return true;
    }
    if (c >= 'a' && c <= 'f') {
        value = static_cast<uint8_t>(c - 'a' + 10);
        return true;
    }
    return false;
}

std::string MqttProtocol::DecodeHexString(const std::string& hex_string) {
    if (hex_string.size() % 2 != 0) {
        return {};
    }
    std::string decoded;
    decoded.reserve(hex_string.size() / 2);
    for (size_t i = 0; i < hex_string.size(); i += 2) {
        uint8_t hi = 0;
        uint8_t lo = 0;
        if (!TryCharToHex(hex_string[i], hi) || !TryCharToHex(hex_string[i + 1], lo)) {
            return {};
        }
        decoded.push_back(static_cast<char>((hi << 4) | lo));
    }
    return decoded;
}

bool MqttProtocol::IsAudioChannelOpened() const {
    std::lock_guard<std::mutex> lock(session_mutex_);
    return udp_ && !interrupted_ && mqtt_ && mqtt_->IsConnected() && !error_occurred_ && !IsTimeout();
}

void MqttProtocol::CheckAudioChannel() {
    if (udp_ && !IsAudioChannelOpened()) CloseAudioChannel(false);
}
