#ifndef _WEBSOCKET_PROTOCOL_H_
#define _WEBSOCKET_PROTOCOL_H_


#include "protocol.h"

#include <atomic>
#include <memory>
#include <mutex>
#include <web_socket.h>
#include <freertos/FreeRTOS.h>
#include <freertos/event_groups.h>

#define WEBSOCKET_PROTOCOL_SERVER_HELLO_EVENT (1 << 0)

class WebsocketProtocol : public Protocol {
public:
    WebsocketProtocol();
    ~WebsocketProtocol();

    bool Start() override;
    bool SendAudio(std::unique_ptr<AudioStreamPacket> packet) override;
    bool OpenAudioChannel() override;
    void CloseAudioChannel(bool send_goodbye = true) override;
    bool IsAudioChannelOpened() const override;

private:
    // Retained callbacks may outlive the socket. Invalidate their own attempt
    // before destroying the socket or reusing the event group.
    struct Attempt {
        // Handlers can query IsAudioChannelOpened() synchronously.
        std::recursive_mutex mutex;
        bool active = true;
        bool opened = false;
        bool awaiting_hello = true;
        bool hello_rejected = false;
    };
    std::atomic<std::shared_ptr<Attempt>> attempt_;
    void ResetSocket(bool notify = false);
    EventGroupHandle_t event_group_handle_;
    std::unique_ptr<WebSocket> websocket_;
    int version_ = 1;

    bool ParseServerHello(const cJSON* root);
    bool SendText(const std::string& text) override;
    std::string GetHelloMessage();
};

#endif
