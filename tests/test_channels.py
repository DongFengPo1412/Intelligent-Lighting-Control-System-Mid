"""Exercise the S3 channel-open paths with a C++20 host compiler and fake transports."""
import argparse
from pathlib import Path
import subprocess
import tempfile

from test_tts import block


def fixture():
    main = Path(__file__).resolve().parents[1] / 'esp32-s3r16n8-idf/main'
    protocols = main / 'protocols'
    ws = (protocols / 'websocket_protocol.cc').read_text(encoding='utf-8')
    header = (protocols / 'websocket_protocol.h').read_text(encoding='utf-8')
    mqtt = (protocols / 'mqtt_protocol.cc').read_text(encoding='utf-8')
    app = (main / 'application.cc').read_text(encoding='utf-8')

    # Test real open/close logic. No codec, JSON parser, packet processing or
    # real-time delays are needed for the transport readiness checks.
    udp = block(mqtt, 'bool MqttProtocol::OpenAudioChannel()')
    packet = block(udp, '->OnMessage(')
    source = r'''
#include <atomic>
#include <cassert>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <chrono>
#include <cstring>
#define ESP_LOGI(...)
#define ESP_LOGE(...)
#define ESP_LOGW(...)
#define MQTT_PROTOCOL_SERVER_HELLO_EVENT 1
#define WEBSOCKET_PROTOCOL_SERVER_HELLO_EVENT 1
#define pdTRUE true
#define pdFALSE false
#define pdMS_TO_TICKS(n) (n)
using EventGroupHandle_t = int;
using EventBits_t = int;
int xEventGroupCreate() { return 2; }
void vEventGroupDelete(int) {}
void xEventGroupSetBits(int& event,int bit) { event |= bit; }
void xEventGroupClearBits(int& event,int bit) { event &= ~bit; }
std::function<void()> during_wait;
int xEventGroupWaitBits(int& event,int bit,bool clear,bool,int) {
    if (during_wait) during_wait();
    int result=event & bit;
    if (clear) event &= ~bit;
    return result;
}
namespace Lang::Strings {
constexpr auto SERVER_TIMEOUT="timeout", SERVER_NOT_CONNECTED="failed", SERVER_ERROR="send";
}
struct Settings {
    Settings(const char*, bool) {}
    std::string GetString(const char*) { return ""; }
    int GetInt(const char*) { return 1; }
};
namespace SystemInfo { std::string GetMacAddress(){ return ""; } }
struct Udp {
    static inline int live=0;
    static inline bool connect_ok=false;
    Udp() { ++live; }
    ~Udp() { --live; }
    bool Connect(const std::string&, int) { return connect_ok; }
    template<class T> void OnMessage(T) {}
};
struct Mqtt { bool IsConnected() { return true; } };
struct Callbacks {
    std::function<void(const char*,size_t,bool)> data;
    std::function<void()> disconnect;
    void hello(const char* id) { data(id,1,false); }
} current;
struct WebSocket {
    static inline bool connect_ok=true, send_ok=true;
    static inline int live=0;
    WebSocket() { ++live; }
    ~WebSocket() { --live; current.disconnect(); }
    bool IsConnected() { return connect_ok; }
    bool Connect(const char*) { return connect_ok; }
    bool Send(const std::string&) { return send_ok; }
    void SetHeader(const char*,const char*) {}
    void OnData(decltype(current.data) f) { current.data=f; }
    void OnDisconnected(decltype(current.disconnect) f) { current.disconnect=f; }
};
struct Board {
    static Board& GetInstance() { static Board instance; return instance; }
    Board* GetNetwork() { return this; }
    std::string GetUuid() { return ""; }
    bool no_udp=false;
    auto CreateUdp(int) { return no_udp ? nullptr : std::make_unique<Udp>(); }
    auto CreateWebSocket(int) { return std::make_unique<WebSocket>(); }
};
struct AudioStreamPacket {};
struct cJSON { const char* valuestring; int valueint; };
cJSON* cJSON_ParseWithLength(const char* s,size_t) {
    static cJSON root; root.valuestring=s; return &root;
}
const cJSON* cJSON_GetObjectItem(const cJSON* obj, std::string key) {
    static cJSON hello{"hello"}, transport{"websocket"}, message{"tts"};
    if (key=="type") return obj->valuestring[0]=='!' ? &message : &hello;
    if (key=="transport") return &transport;
    if (key=="session_id") return obj;
    return nullptr;
}
bool cJSON_IsObject(const cJSON*) { return false; }
bool cJSON_IsNumber(const cJSON*) { return false; }
bool cJSON_IsString(const cJSON* v) { return v!=nullptr; }
void cJSON_Delete(cJSON*) {}
struct Protocol {
    bool error_occurred_=false;
    std::string session_id_;
    int server_sample_rate_=24000,server_frame_duration_=60;
    std::chrono::steady_clock::time_point last_incoming_time_;
    std::function<void()> on_audio_channel_opened_,on_audio_channel_closed_;
    std::function<void(const cJSON*)> on_incoming_json_;
    bool IsTimeout() const { return false; }
    void SetError(const std::string&) { error_occurred_=true; }
    virtual bool OpenAudioChannel()=0;
    virtual bool IsAudioChannelOpened() const=0;
};
struct MqttProtocol:Protocol {
    Mqtt client;
    Mqtt* mqtt_=&client;
    int event_group_handle_=2,udp_port_=0;
    std::string udp_server_;
    std::mutex channel_mutex_;
    std::unique_ptr<Udp> udp_;
    bool StartMqttClient(bool) { return true; }
    std::string GetHelloMessage() { return ""; }
    bool SendText(const std::string&) { event_group_handle_|=1; return true; }
    bool OpenAudioChannel() override ''' + udp.replace(packet, '{}') + r'''
    bool IsAudioChannelOpened() const override ''' + block(mqtt, 'bool MqttProtocol::IsAudioChannelOpened') + r'''
};
struct Application {
    Protocol* protocol_;
    unsigned channel_request_=1;
    bool manual_listening_requested_=true;
    enum State {kDeviceStateConnecting,kDeviceStateIdle};
    State state=kDeviceStateConnecting;
    State GetDeviceState(){ return state; }
    void SetDeviceState(State s){ state=s; }
    bool EnsureAudioChannel(unsigned request,bool manual) ''' + block(app, 'bool Application::EnsureAudioChannel') + r'''
};
class WebsocketProtocol: public Protocol ''' + block(header, 'class WebsocketProtocol').replace(' override', '') + r''';
std::string WebsocketProtocol::GetHelloMessage() { return "hello"; }
'''
    for signature in ['WebsocketProtocol()', '~WebsocketProtocol()', 'SendText(',
                      'IsAudioChannelOpened(', 'CloseAudioChannel(', 'ResetSocket(',
                      'OpenAudioChannel(', 'ParseServerHello(']:
        marker = 'WebsocketProtocol::' + signature
        start = ws.rfind('\n', 0, ws.index(marker)) + 1
        source += ws[start:ws.index('{', start)] + block(ws, marker) + '\n'
    source = source.replace(block(source, 'if (binary)'), '{}')
    return source + r'''
int main() {
    MqttProtocol mqtt;
    int opened=0;
    mqtt.on_audio_channel_opened_=[&] { ++opened; };
    Application app{&mqtt};
    for (bool missing : {true,false}) {
        Board::GetInstance().no_udp=missing;
        app.state=Application::kDeviceStateConnecting;
        assert(!app.EnsureAudioChannel(1,true));
        assert(!mqtt.IsAudioChannelOpened() && !opened && !Udp::live);
        assert(app.state==Application::kDeviceStateIdle);
    }
    Udp::connect_ok=true;
    app.state=Application::kDeviceStateConnecting;
    assert(app.EnsureAudioChannel(1,true) && opened==1 && Udp::live==1);

    Callbacks old;
    {
        WebsocketProtocol ws;
        int ready=0, closed=0, messages=0;
        ws.on_audio_channel_opened_=[&] { assert(ws.IsAudioChannelOpened()); ++ready; };
        ws.on_audio_channel_closed_=[&] { assert(!ws.IsAudioChannelOpened()); ++closed; };
        ws.on_incoming_json_=[&](const cJSON*) { assert(ws.IsAudioChannelOpened()); ++messages; };
        WebSocket::connect_ok=false;
        assert(!ws.OpenAudioChannel() && !WebSocket::live);
        WebSocket::connect_ok=true;
        WebSocket::send_ok=false;
        assert(!ws.OpenAudioChannel() && !WebSocket::live);
        WebSocket::send_ok=true;
        assert(!ws.OpenAudioChannel() && !WebSocket::live);
        old=current;
        old.hello("late");
        assert(ws.session_id_.empty());
        during_wait=[&] { old.hello("old"); old.disconnect(); };
        assert(!ws.OpenAudioChannel() && !ready && !closed && ws.session_id_.empty());
        during_wait=[] { current.disconnect(); };
        assert(!ws.OpenAudioChannel() && !WebSocket::live && !closed);
        during_wait=[] { current.hello("new"); };
        assert(ws.OpenAudioChannel() && ready==1);
        old.hello("stale"); old.disconnect();
        assert(ws.session_id_=="new" && ws.IsAudioChannelOpened() && !closed);
        current.hello("!");
        assert(messages==1);
        current.disconnect();
        ws.CloseAudioChannel();
        assert(closed==1 && !ws.IsAudioChannelOpened());
        assert(ws.OpenAudioChannel() && ready==2);
        ws.CloseAudioChannel();
        assert(closed==2 && !WebSocket::live);
        assert(ws.OpenAudioChannel());
        old=current;
    }
    old.hello("late"); old.disconnect();
    assert(!WebSocket::live);
}
'''


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--cxx', default='c++')
    compiler = parser.parse_args().cxx
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src, exe = root / 'channels.cpp', root / 'channels.exe'
        src.write_text(fixture(), encoding='utf-8')
        if Path(compiler).stem.lower() == 'cl':
            flags = ['/std:c++20', '/EHsc', '/utf-8', str(src), '/Fe:' + str(exe)]
        else:
            flags = ['-std=c++20', '-pthread', str(src), '-o', str(exe)]
        subprocess.run([compiler, *flags], check=True, cwd=root)
        subprocess.run([exe], check=True, cwd=root, timeout=15)
        print('PASS: UDP creation and connection, WebSocket cleanup, retries and callback lifetime')
