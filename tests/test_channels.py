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
    mqtt_header = (protocols / 'mqtt_protocol.h').read_text(encoding='utf-8')
    protocol = (protocols / 'protocol.cc').read_text(encoding='utf-8')
    app = (main / 'application.cc').read_text(encoding='utf-8')

    # Test real open/close logic. No codec, JSON parser, packet processing or
    # real-time delays are needed for the transport readiness checks.
    udp = block(mqtt, 'bool MqttProtocol::OpenAudioChannel()')
    packet = block(udp, '->OnMessage(')
    source = r'''
#include <atomic>
#include <cassert>
#include <functional>
#include <deque>
#include <memory>
#include <mutex>
#include <string>
#include <chrono>
#include <cstring>
#define ESP_LOGI(...)
#define ESP_LOGE(...)
#define ESP_LOGW(...)
#define MQTT_PROTOCOL_SERVER_HELLO_EVENT 1
#define MQTT_RECONNECT_INTERVAL_MS 60000
void esp_timer_start_once(int,int) {}
void esp_timer_stop(int) {}
struct Application {
    static Application& GetInstance(){ static Application a; return a; }
    std::deque<std::function<void()>> tasks;
    void Schedule(std::function<void()> f) { tasks.push_back(f); }
    void drain() {
        while (!tasks.empty()) {
            auto f=tasks.front(); tasks.pop_front(); f();
        }
    }
};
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
constexpr auto SERVER_NOT_FOUND="missing", SERVER_TIMEOUT="timeout", SERVER_NOT_CONNECTED="failed", SERVER_ERROR="send";
}
struct Settings {
    Settings(const char*, bool) {}
    std::string GetString(const char* key) { return key; }
    int GetInt(const char*, int fallback=1) { return fallback; }
};
namespace SystemInfo { std::string GetMacAddress(){ return ""; } }
struct Udp {
    static inline int live=0;
    static inline bool connect_ok=false;
    Udp() { ++live; }
    ~Udp() { --live; }
    static inline std::function<void()> during_connect;
    bool Connect(const std::string&, int) { if(during_connect) during_connect(); return connect_ok; }
    template<class T> void OnMessage(T) {}
};
struct Mqtt {
    static inline Mqtt* current=nullptr;
    bool online=false;
    std::function<void()> connected, disconnected;
    std::function<void(const std::string&, const std::string&)> message;
    void OnConnected(decltype(connected) fn){ connected=fn; }
    void OnDisconnected(decltype(disconnected) fn){ disconnected=fn; }
    void OnMessage(decltype(message) fn){ message=fn; }
    void SetKeepAlive(int) {}
    bool IsConnected() { return online; }
    bool Publish(const std::string&, const std::string&) { return online; }
    bool Connect(const std::string&,int,const std::string&,const std::string&,const std::string&) {
        current=this; recover(); return true;
    }
    void drop() { online=false; disconnected(); }
    void recover() { online=true; connected(); }
};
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
    auto CreateMqtt(int) { return std::make_unique<Mqtt>(); }
    auto CreateUdp(int) { return no_udp ? nullptr : std::make_unique<Udp>(); }
    auto CreateWebSocket(int) { return std::make_unique<WebSocket>(); }
};
struct AudioStreamPacket {};
struct cJSON { const char* valuestring; int valueint; };
cJSON* cJSON_ParseWithLength(const char* s,size_t) {
    static cJSON root; root.valuestring=s; return &root;
}
cJSON* cJSON_Parse(const char* s) { return cJSON_ParseWithLength(s,0); }
cJSON* cJSON_GetObjectItem(const cJSON* obj, std::string key) {
    static cJSON hello{"hello"}, transport{"websocket"}, message{"tts"}, tool{"mcp"};
    if (obj->valuestring[0]=='#' && key=="type") return &tool;
    if (obj->valuestring[0]=='!' && key=="session_id") {
        static cJSON sid{};
        sid.valuestring=obj->valuestring+1;
        return obj->valuestring[1] ? &sid : nullptr;
    }
    static cJSON bye{"goodbye"}, session{};
    if (obj->valuestring[0]=='-') {
        if (key=="type") return &bye;
        if (key=="session_id" && obj->valuestring[1]) { session.valuestring=obj->valuestring+1; return &session; }
        return nullptr;
    }
    if (key=="type") return obj->valuestring[0]=='!' ? &message : &hello;
    if (key=="transport") return &transport;
    if (key=="session_id") return const_cast<cJSON*>(obj);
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
    std::function<void()> on_connected_, on_disconnected_;
    bool IsTimeout() const ''' + block(protocol, 'bool Protocol::IsTimeout') + r'''
    void SetError(const std::string&) { error_occurred_=true; }
    virtual bool OpenAudioChannel()=0;
    virtual bool IsAudioChannelOpened() const=0;
};
struct MqttProtocol:Protocol {
    int event_group_handle_=2, reconnect_timer_=0;
    std::string publish_topic_, udp_server_;
    int udp_port_=0;
    std::shared_ptr<std::atomic<bool>> alive_=std::make_shared<std::atomic<bool>>(true);
    ''' + mqtt_header[mqtt_header.index('std::shared_ptr<std::atomic<bool>> client_alive_'):
                      mqtt_header.index('mbedtls_aes_context')] + r'''
    std::string GetHelloMessage() { return "hello"; }
    void ParseServerHello(const cJSON* root) {
        session_id_=root->valuestring;
        awaiting_hello_=false;
        last_incoming_time_=std::chrono::steady_clock::now();
        xEventGroupSetBits(event_group_handle_, MQTT_PROTOCOL_SERVER_HELLO_EVENT);
    }
    bool StartMqttClient(bool report_error) ''' + block(mqtt, 'bool MqttProtocol::StartMqttClient') + r'''
    bool SendText(const std::string& text) ''' + block(mqtt, 'bool MqttProtocol::SendText') + r'''
    bool OpenAudioChannel() override ''' + udp.replace(packet, '{}') + r'''
    void CloseAudioChannel(bool send_goodbye=true) ''' + block(mqtt, 'void MqttProtocol::CloseAudioChannel') + r'''
    bool IsAudioChannelOpened() const override ''' + block(mqtt, 'bool MqttProtocol::IsAudioChannelOpened') + r'''
    void CheckAudioChannel() ''' + block(mqtt, 'void MqttProtocol::CheckAudioChannel') + r'''
};
struct App {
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
    App app{&mqtt};
    auto& queue=Application::GetInstance();
    int retired=0;
    mqtt.on_audio_channel_closed_=[&]{ ++retired; };
    auto hello=[] { Mqtt::current->message("", "a"); };
    during_wait=hello;
    for (bool missing : {true,false}) {
        Board::GetInstance().no_udp=missing;
        app.state=App::kDeviceStateConnecting;
        assert(!app.EnsureAudioChannel(1,true));
        assert(!mqtt.IsAudioChannelOpened() && !opened && !Udp::live);
        assert(app.state==App::kDeviceStateIdle);
    }
    Udp::connect_ok=true;
    app.state=App::kDeviceStateConnecting;
    assert(app.EnsureAudioChannel(1,true) && opened==1 && Udp::live==1);

    Mqtt::current->drop();
    assert(!mqtt.IsAudioChannelOpened());
    Mqtt::current->recover();
    assert(!mqtt.IsAudioChannelOpened());
    queue.Schedule([&] { mqtt.CloseAudioChannel(); });  // Wi-Fi loss follows MQTT loss
    queue.drain();
    assert(retired==1 && !Udp::live);

    // Disconnect after hello, including while UDP is being connected.
    during_wait=[] { Mqtt::current->drop(); };
    assert(!mqtt.OpenAudioChannel() && !Udp::live && opened==1);
    during_wait=[&]{ hello(); Mqtt::current->drop(); Mqtt::current->recover(); };
    assert(!mqtt.OpenAudioChannel() && !Udp::live && opened==1);
    during_wait=hello;
    Udp::during_connect=[] { Mqtt::current->drop(); };
    assert(!mqtt.OpenAudioChannel() && !Udp::live && opened==1);
    Udp::during_connect={};
    assert(mqtt.OpenAudioChannel());
    queue.drain();
    assert(mqtt.IsAudioChannelOpened() && opened==2 && retired==1);
    mqtt.last_incoming_time_-=std::chrono::seconds(121);
    mqtt.CheckAudioChannel();
    mqtt.CheckAudioChannel();
    assert(!mqtt.IsAudioChannelOpened() && !Udp::live && retired==2);

    // A queued close belongs to the old channel, even without a session ID.
    assert(mqtt.OpenAudioChannel());
    for (auto bye : {"-a", "-"}) {
        queue.Schedule([&]{ assert(mqtt.OpenAudioChannel()); });
        Mqtt::current->message("",bye);
        queue.drain();
        assert(mqtt.IsAudioChannelOpened() && retired==2);
    }
    Mqtt::current->message("", "-other");
    queue.drain();
    assert(mqtt.IsAudioChannelOpened());
    Mqtt::current->message("", "-a");
    Mqtt::current->message("", "-a");
    queue.drain();
    assert(!Udp::live && retired==3);

    // A timed-out client's callbacks cannot complete another client's wait.
    during_wait={};
    assert(!mqtt.OpenAudioChannel());
    auto stale=*Mqtt::current;
    during_wait=[&]{ stale.message("", "old"); };
    assert(!mqtt.OpenAudioChannel() && mqtt.session_id_.empty());
    during_wait=[&]{ xEventGroupSetBits(mqtt.event_group_handle_, MQTT_PROTOCOL_SERVER_HELLO_EVENT); };
    assert(!mqtt.OpenAudioChannel() && !Udp::live);
    during_wait=[&]{ stale.drop(); Mqtt::current->message("", "new"); stale.message("", "old"); };
    assert(mqtt.OpenAudioChannel());
    Mqtt::current->message("", "duplicate");
    queue.drain();
    assert(mqtt.IsAudioChannelOpened() && mqtt.session_id_=="new");
    Mqtt::current->message("", "-");
    queue.drain();
    assert(!Udp::live && retired==4);
    during_wait=hello;
    assert(mqtt.OpenAudioChannel());
    Mqtt::current->drop();
    mqtt.CloseAudioChannel();  // Wi-Fi loss handled before the queued MQTT close
    queue.drain();
    assert(!Udp::live && retired==5);
    // The control socket survives local audio closure. Simulate TTS for
    // session a (!a), for another session (!b), without an ID (!) and MCP (#).
    int replies=0, tools=0;
    mqtt.on_incoming_json_=[&](const cJSON* msg) {
        if (msg->valuestring[0]=='!') ++replies;
        else if (msg->valuestring[0]=='#') ++tools;
    };
    during_wait=hello;
    assert(mqtt.OpenAudioChannel());
    Mqtt::current->message("", "!a");
    Mqtt::current->message("", "!");
    assert(replies==2);
    mqtt.CloseAudioChannel();
    Mqtt::current->message("", "!a");
    Mqtt::current->message("", "!");
    Mqtt::current->message("", "#");
    assert(replies==2 && tools==1);
    during_wait=[] { Mqtt::current->message("", "b"); };
    assert(mqtt.OpenAudioChannel());
    auto previous=mqtt.last_incoming_time_;
    Mqtt::current->message("", "!a");
    assert(replies==2 && previous==mqtt.last_incoming_time_);
    Mqtt::current->message("", "!b");
    assert(replies==3);
    Mqtt::current->drop();
    Mqtt::current->recover();
    Mqtt::current->message("", "!b");
    queue.drain();
    assert(replies==3 && !Udp::live);
    during_wait={};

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
        print('PASS: UDP readiness, MQTT disconnects, expiry and retries, deferred closes, TTS session filtering, independent MCP, WebSocket callback lifetime')
