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

    # Test real open/close and ServerHello validation logic. No codec,
    # socket I/O or real-time delays are needed for these checks.
    udp = block(mqtt, 'bool MqttProtocol::OpenAudioChannel()')
    packet = block(udp, '->OnMessage(')
    try_char_to_hex = mqtt[mqtt.index('static inline bool TryCharToHex'):
                           mqtt.index('std::string MqttProtocol::DecodeHexString')]
    source = r'''
#include <atomic>
#include <bit>
#include <cassert>
#include <cctype>
#include <climits>
#include <cstdint>
#include <cstdlib>
#include <functional>
#include <deque>
#include <memory>
#include <mutex>
#include <string>
#include <chrono>
#include <cstring>
#include <utility>
#include <vector>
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
    static inline int ws_version=1;
    Settings(const char*, bool) {}
    std::string GetString(const char* key) { return key; }
    int GetInt(const char* key, int fallback=1) {
        return std::strcmp(key, "version")==0 ? ws_version : fallback;
    }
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
    static inline int next_id=0;
    int id=++next_id;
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
    void text(const std::string& msg) { data(msg.data(), msg.size(), false); }
    void binary(const std::vector<uint8_t>& frame) {
        data(frame.empty() ? nullptr : reinterpret_cast<const char*>(frame.data()), frame.size(), true);
    }
} current;
struct WebSocket {
    static inline bool connect_ok=true, send_ok=true;
    static inline int live=0;
    WebSocket() { ++live; }
    ~WebSocket() { --live; current.disconnect(); }
    bool IsConnected() { return connect_ok; }
    bool Connect(const char*) { return connect_ok; }
    bool Send(const std::string&) { return send_ok; }
    static inline std::string announced;
    void SetHeader(const char* key,const char* value) {
        if (std::strcmp(key, "Protocol-Version")==0) announced=value;
    }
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
struct AudioStreamPacket {
    int sample_rate=0;
    int frame_duration=0;
    uint32_t timestamp=0;
    std::vector<uint8_t> payload;
    uint32_t spectrum_epoch=0;
};
#pragma pack(push, 1)
struct BinaryProtocol2 {
    uint16_t version;
    uint16_t type;
    uint32_t reserved;
    uint32_t timestamp;
    uint32_t payload_size;
};
struct BinaryProtocol3 {
    uint8_t type;
    uint8_t reserved;
    uint16_t payload_size;
};
#pragma pack(pop)
inline uint16_t ws_bswap16(uint16_t v) { return static_cast<uint16_t>((v >> 8) | (v << 8)); }
inline uint32_t ws_bswap32(uint32_t v) {
    return ((v & 0xFFu) << 24) | ((v & 0xFF00u) << 8) | ((v & 0xFF0000u) >> 8) | ((v >> 24) & 0xFFu);
}
inline uint16_t htons(uint16_t v) { return std::endian::native == std::endian::little ? ws_bswap16(v) : v; }
inline uint16_t ntohs(uint16_t v) { return htons(v); }
inline uint32_t htonl(uint32_t v) { return std::endian::native == std::endian::little ? ws_bswap32(v) : v; }
inline uint32_t ntohl(uint32_t v) { return htonl(v); }
struct mbedtls_aes_context { unsigned char key[16]{}; bool initialized=false; };
void mbedtls_aes_init(mbedtls_aes_context* ctx) { ctx->initialized=true; }
int mbedtls_aes_setkey_enc(mbedtls_aes_context* ctx, const unsigned char* key, unsigned int keybits) {
    if (!ctx || !key || keybits != 128) return -1;
    std::memcpy(ctx->key, key, 16);
    return 0;
}
struct cJSON {
    enum Type { Invalid=0, Null=1, False=2, True=4, Number=8, String=16, Array=32, Object=64 };
    int type=String;
    const char* valuestring=nullptr;
    int valueint=0;
    double valuedouble=0.0;
    std::string storage;
    std::string key;
    std::vector<std::unique_ptr<cJSON>> children;
    bool allocated=false;
};
namespace JsonTest {
void skip_ws(const char*& p) {
    while (*p && (*p==' ' || *p=='\t' || *p=='\r' || *p=='\n')) ++p;
}
bool parse_string(const char*& p, std::string& out) {
    if (*p!='"') return false;
    ++p;
    out.clear();
    while (*p && *p!='"') {
        if (*p=='\\' && p[1]) ++p;
        out.push_back(*p++);
    }
    if (*p!='"') return false;
    ++p;
    return true;
}
std::unique_ptr<cJSON> parse_value(const char*& p);
std::unique_ptr<cJSON> parse_array(const char*& p) {
    auto node=std::make_unique<cJSON>();
    node->type=cJSON::Array; node->allocated=true;
    ++p; skip_ws(p);
    if (*p==']') { ++p; return node; }
    while (true) {
        auto item=parse_value(p);
        if (!item) return nullptr;
        node->children.push_back(std::move(item));
        skip_ws(p);
        if (*p==',') { ++p; skip_ws(p); continue; }
        if (*p==']') { ++p; return node; }
        return nullptr;
    }
}
std::unique_ptr<cJSON> parse_object(const char*& p) {
    auto node=std::make_unique<cJSON>();
    node->type=cJSON::Object; node->allocated=true;
    ++p; skip_ws(p);
    if (*p=='}') { ++p; return node; }
    while (true) {
        std::string k;
        if (!parse_string(p, k)) return nullptr;
        skip_ws(p);
        if (*p!=':') return nullptr;
        ++p; skip_ws(p);
        auto val=parse_value(p);
        if (!val) return nullptr;
        val->key=std::move(k);
        node->children.push_back(std::move(val));
        skip_ws(p);
        if (*p==',') { ++p; skip_ws(p); continue; }
        if (*p=='}') { ++p; return node; }
        return nullptr;
    }
}
std::unique_ptr<cJSON> parse_value(const char*& p) {
    skip_ws(p);
    if (*p=='{') return parse_object(p);
    if (*p=='[') return parse_array(p);
    if (*p=='"') {
        auto node=std::make_unique<cJSON>();
        node->type=cJSON::String; node->allocated=true;
        if (!parse_string(p, node->storage)) return nullptr;
        node->valuestring=node->storage.c_str();
        return node;
    }
    if (std::strncmp(p, "null", 4)==0 && !std::isalnum((unsigned char)p[4])) {
        p+=4;
        auto node=std::make_unique<cJSON>();
        node->type=cJSON::Null; node->allocated=true;
        return node;
    }
    if (std::strncmp(p, "true", 4)==0 && !std::isalnum((unsigned char)p[4])) {
        p+=4;
        auto node=std::make_unique<cJSON>();
        node->type=cJSON::True; node->valueint=1; node->allocated=true;
        return node;
    }
    if (std::strncmp(p, "false", 5)==0 && !std::isalnum((unsigned char)p[5])) {
        p+=5;
        auto node=std::make_unique<cJSON>();
        node->type=cJSON::False; node->valueint=0; node->allocated=true;
        return node;
    }
    if (*p=='-' || std::isdigit((unsigned char)*p)) {
        char* end=nullptr;
        double d=std::strtod(p, &end);
        if (end==p) return nullptr;
        p=end;
        auto node=std::make_unique<cJSON>();
        node->type=cJSON::Number; node->allocated=true;
        node->valuedouble=d;
        if (d>=static_cast<double>(INT_MAX)) node->valueint=INT_MAX;
        else if (d<=static_cast<double>(INT_MIN)) node->valueint=INT_MIN;
        else node->valueint=static_cast<int>(d);
        return node;
    }
    return nullptr;
}
}
cJSON* cJSON_ParseWithLength(const char* s,size_t) {
    if (!s) return nullptr;
    const char* p=s;
    JsonTest::skip_ws(p);
    if (*p=='{' || *p=='[' || *p=='"' || std::isdigit((unsigned char)*p) ||
        (*p=='-' && std::isdigit((unsigned char)p[1])) ||
        std::strcmp(p, "null")==0 || std::strcmp(p, "true")==0 || std::strcmp(p, "false")==0) {
        auto parsed=JsonTest::parse_value(p);
        if (!parsed) return nullptr;
        JsonTest::skip_ws(p);
        if (*p!='\0') return nullptr;
        return parsed.release();
    }
    static cJSON root;
    root.type=cJSON::Object;
    root.valuestring=s;
    root.allocated=false;
    return &root;
}
cJSON* cJSON_Parse(const char* s) { return cJSON_ParseWithLength(s,0); }
cJSON* cJSON_GetObjectItem(const cJSON* obj, std::string key) {
    if (!obj) return nullptr;
    if (obj->allocated) {
        if (obj->type!=cJSON::Object) return nullptr;
        for (const auto& child : obj->children) {
            if (child->key==key) return child.get();
        }
        return nullptr;
    }
    static cJSON hello{cJSON::String,"hello"}, transport{cJSON::String,"websocket"},
                 message{cJSON::String,"tts"}, tool{cJSON::String,"mcp"}, ws_sid{cJSON::String};
    if (obj->valuestring[0]=='#' && key=="type") return &tool;
    if (obj->valuestring[0]=='!' && key=="session_id") {
        static cJSON sid{cJSON::String};
        sid.valuestring=obj->valuestring+1;
        return obj->valuestring[1] ? &sid : nullptr;
    }
    static cJSON bye{cJSON::String,"goodbye"}, session{cJSON::String};
    if (obj->valuestring[0]=='-') {
        if (key=="type") return &bye;
        if (key=="session_id" && obj->valuestring[1]) { session.valuestring=obj->valuestring+1; return &session; }
        return nullptr;
    }
    if (key=="type") return obj->valuestring[0]=='!' ? &message : &hello;
    if (key=="transport") return &transport;
    if (key=="session_id") { ws_sid.valuestring=obj->valuestring; return &ws_sid; }
    return nullptr;
}
bool cJSON_IsObject(const cJSON* v) { return v!=nullptr && v->type==cJSON::Object; }
bool cJSON_IsNumber(const cJSON* v) { return v!=nullptr && v->type==cJSON::Number; }
bool cJSON_IsString(const cJSON* v) { return v!=nullptr && v->type==cJSON::String; }
bool cJSON_IsNull(const cJSON* v) { return v!=nullptr && v->type==cJSON::Null; }
void cJSON_Delete(cJSON* v) { if (v && v->allocated) delete v; }
''' + try_char_to_hex + r'''
struct Protocol {
    bool error_occurred_=false;
    std::string session_id_;
    int server_sample_rate_=24000,server_frame_duration_=60;
    std::chrono::steady_clock::time_point last_incoming_time_;
    std::function<void()> on_audio_channel_opened_,on_audio_channel_closed_;
    std::function<void(std::unique_ptr<AudioStreamPacket>)> on_incoming_audio_;
    std::function<void(const cJSON*)> on_incoming_json_;
    std::function<void()> on_connected_, on_disconnected_;
    bool IsTimeout() const ''' + block(protocol, 'bool Protocol::IsTimeout') + r'''
    std::string error;
    void SetError(const std::string& text) { error=text; error_occurred_=true; }
    virtual bool OpenAudioChannel()=0;
    virtual bool IsAudioChannelOpened() const=0;
};
struct MqttProtocol:Protocol {
    int event_group_handle_=2, reconnect_timer_=0;
    std::string publish_topic_;
    std::shared_ptr<std::atomic<bool>> alive_=std::make_shared<std::atomic<bool>>(true);
    ''' + mqtt_header[mqtt_header.index('std::shared_ptr<std::atomic<bool>> client_alive_'):
                      mqtt_header.index('mbedtls_aes_context')] + r'''
    mbedtls_aes_context aes_ctx_{};
    std::string aes_nonce_;
    std::string udp_server_;
    int udp_port_=0;
    uint32_t local_sequence_=0;
    uint32_t remote_sequence_=0;
    std::string GetHelloMessage() { return "hello"; }
    std::string DecodeHexString(const std::string& hex_string) ''' + block(mqtt, 'std::string MqttProtocol::DecodeHexString') + r'''
    bool ParseServerHello(const cJSON* root) ''' + block(mqtt, 'bool MqttProtocol::ParseServerHello') + r'''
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
    return source + r'''
int main() {
    MqttProtocol mqtt;
    int opened=0;
    mqtt.on_audio_channel_opened_=[&] { ++opened; };
    App app{&mqtt};
    auto& queue=Application::GetInstance();
    int retired=0;
    mqtt.on_audio_channel_closed_=[&]{ ++retired; };
    auto mqtt_hello=[](const std::string& sid) {
        return std::string(R"({"type":"hello","transport":"udp","session_id":")") + sid +
               R"(","udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})";
    };
    auto hello=[&] { Mqtt::current->message("", mqtt_hello("a")); };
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
    during_wait=[&]{ stale.message("", mqtt_hello("old")); };
    assert(!mqtt.OpenAudioChannel() && mqtt.session_id_.empty());
    during_wait=[&]{ xEventGroupSetBits(mqtt.event_group_handle_, MQTT_PROTOCOL_SERVER_HELLO_EVENT); };
    assert(!mqtt.OpenAudioChannel() && !Udp::live);
    during_wait=[&]{ stale.drop(); Mqtt::current->message("", mqtt_hello("new")); stale.message("", mqtt_hello("old")); };
    assert(mqtt.OpenAudioChannel());
    Mqtt::current->message("", mqtt_hello("duplicate"));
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
    during_wait=[&] { Mqtt::current->message("", mqtt_hello("b")); };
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

    // Malformed or incomplete MQTT server hellos must fail atomically and recover on retry.
    const char* bad_hellos[] = {
        "{bad",
        "[]",
        R"({"type":"hello","udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":123,"udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"websocket","udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","session_id":123,"udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","audio_params":[],"udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","audio_params":{"sample_rate":0},"udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","audio_params":{"frame_duration":30},"udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","audio_params":{"sample_rate":48001},"udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","audio_params":{"format":"pcm"},"udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","audio_params":{"channels":2},"udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","audio_params":{"sample_rate":16000.5},"udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","audio_params":{"frame_duration":"60"},"udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","session_id":"polluted"})",
        R"({"type":"hello","transport":"udp","udp":[]})",
        R"({"type":"hello","transport":"udp","udp":{"server":"","port":8888,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","udp":{"server":"127.0.0.1","port":0,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","udp":{"server":"127.0.0.1","port":65536,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","udp":{"server":"127.0.0.1","port":"8888","key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","udp":{"server":"127.0.0.1","port":8888,"key":"0011","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeefg","nonce":"ffeeddccbbaa99887766554433221100"}})",
        R"({"type":"hello","transport":"udp","session_id":"polluted","audio_params":{"sample_rate":48000,"frame_duration":20},"udp":{"server":"9.9.9.9","port":9999,"key":"00112233445566778899aabbccddeeff","nonce":"bad"}})",
        R"({"type":"hello","transport":"udp","udp":{"server":"127.0.0.1","port":8888,"key":"00112233445566778899aabbccddeeff"}})"
    };
    for (const char* payload : bad_hellos) {
        const auto prev_server = mqtt.udp_server_;
        const int prev_port = mqtt.udp_port_;
        const auto prev_nonce = mqtt.aes_nonce_;
        const auto prev_incoming = mqtt.last_incoming_time_;
        const int prev_client_id = Mqtt::current->id;
        during_wait=[&] { Mqtt::current->message("", payload); };
        assert(!mqtt.OpenAudioChannel());
        assert(mqtt.error_occurred_ && mqtt.replace_client_);
        // Only a parsed hello can reject the handshake immediately.
        assert(mqtt.error == (std::strstr(payload, "\"hello\"") ? "failed" : "timeout"));
        assert(!Udp::live && mqtt.session_id_.empty());
        assert(mqtt.server_sample_rate_==24000 && mqtt.server_frame_duration_==60);
        assert(mqtt.udp_server_==prev_server && mqtt.udp_port_==prev_port && mqtt.aes_nonce_==prev_nonce);
        assert(mqtt.last_incoming_time_==prev_incoming);
        // A fresh retry retires the previous client and succeeds cleanly.
        during_wait=[&] {
            assert(Mqtt::current->id != prev_client_id);
            Mqtt::current->message("", R"({"type":"hello","transport":"udp","audio_params":{"format":"opus","sample_rate":16000,"frame_duration":20},"udp":{"server":"10.0.0.2","port":65535,"key":"00112233445566778899AABBCCDDEEFF","nonce":"FFEEDDCCBBAA99887766554433221100"}})");
        };
        assert(mqtt.OpenAudioChannel());
        assert(mqtt.IsAudioChannelOpened() && mqtt.session_id_.empty());
        assert(mqtt.server_sample_rate_==16000 && mqtt.server_frame_duration_==20);
        assert(mqtt.udp_server_=="10.0.0.2" && mqtt.udp_port_==65535 && mqtt.aes_nonce_.size()==16);
        mqtt.CloseAudioChannel();
        assert(!Udp::live);
    }
    // Optional fields omitted or explicitly null remain compatible.
    during_wait=[&] {
        Mqtt::current->message("", R"({"type":"hello","transport":"udp","session_id":null,"audio_params":null,"udp":{"server":"10.0.0.3","port":1,"key":"00112233445566778899aabbccddeeff","nonce":"ffeeddccbbaa99887766554433221100"}})");
    };
    assert(mqtt.OpenAudioChannel());
    assert(mqtt.session_id_.empty() && mqtt.server_sample_rate_==24000 && mqtt.server_frame_duration_==60);
    assert(mqtt.udp_server_=="10.0.0.3" && mqtt.udp_port_==1);
    mqtt.CloseAudioChannel();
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

    // WebSocket hello parameter validation, atomic failure, and clean retry.
    {
        WebsocketProtocol ws;
        int ready=0;
        ws.on_audio_channel_opened_=[&] { ++ready; };
        const char* bad_ws_hellos[] = {
            "{bad",
            "[]",
            R"({"type":"hello"})",
            R"({"type":"hello","transport":123})",
            R"({"type":"hello","transport":"udp"})",
            R"({"type":"hello","transport":"websocket","session_id":123})",
            R"({"type":"hello","transport":"websocket","audio_params":[]})",
            R"({"type":"hello","transport":"websocket","audio_params":{"format":"pcm"}})",
            R"({"type":"hello","transport":"websocket","audio_params":{"channels":2}})",
            R"({"type":"hello","transport":"websocket","audio_params":{"channels":0}})",
            R"({"type":"hello","transport":"websocket","audio_params":{"channels":1.5}})",
            R"({"type":"hello","transport":"websocket","audio_params":{"sample_rate":0}})",
            R"({"type":"hello","transport":"websocket","audio_params":{"sample_rate":44100}})",
            R"({"type":"hello","transport":"websocket","audio_params":{"sample_rate":16000.5}})",
            R"({"type":"hello","transport":"websocket","audio_params":{"frame_duration":30}})",
            R"({"type":"hello","transport":"websocket","audio_params":{"frame_duration":"60"}})",
            R"({"type":"hello","transport":"websocket","session_id":"polluted","audio_params":{"sample_rate":44100,"frame_duration":20}})"
        };
        for (const char* payload : bad_ws_hellos) {
            Settings::ws_version=1;
            const auto prev_incoming=ws.last_incoming_time_;
            during_wait=[&] { current.text(payload); };
            assert(!ws.OpenAudioChannel());
            assert(!WebSocket::live && !ws.IsAudioChannelOpened());
            assert(ws.error_occurred_ && ws.session_id_.empty());
            assert(ws.error == (std::strstr(payload, "\"hello\"") ? "failed" : "timeout"));
            assert(ws.server_sample_rate_==24000 && ws.server_frame_duration_==60);
            assert(ws.last_incoming_time_==prev_incoming);

            // Next valid handshake must recover cleanly.
            during_wait=[&] {
                current.text(R"({"type":"hello","transport":"websocket","session_id":"ok","audio_params":{"format":"opus","channels":1,"sample_rate":16000,"frame_duration":20}})");
            };
            assert(ws.OpenAudioChannel());
            assert(ws.IsAudioChannelOpened() && ws.session_id_=="ok");
            assert(ws.server_sample_rate_==16000 && ws.server_frame_duration_==20);
            // Duplicate hello after open must not mutate negotiated parameters.
            current.text(R"({"type":"hello","transport":"websocket","session_id":"hijack","audio_params":{"sample_rate":48000,"frame_duration":40}})");
            assert(ws.session_id_=="ok" && ws.server_sample_rate_==16000 && ws.server_frame_duration_==20);
            ws.CloseAudioChannel();
            assert(!WebSocket::live);
        }

        // Null/omitted optional fields keep default 24000 Hz / 60 ms.
        during_wait=[&] {
            current.text(R"({"type":"hello","transport":"websocket","session_id":null,"audio_params":null})");
        };
        assert(ws.OpenAudioChannel());
        assert(ws.session_id_.empty() && ws.server_sample_rate_==24000 && ws.server_frame_duration_==60);
        ws.CloseAudioChannel();

        // Audio frame boundary verification for v1 (preserved), v2, and v3.
        std::vector<std::unique_ptr<AudioStreamPacket>> received;
        ws.on_incoming_audio_=[&](std::unique_ptr<AudioStreamPacket> p) {
            received.push_back(std::move(p));
        };

        // v1: raw Opus payload passes through untouched.
        Settings::ws_version=1;
        during_wait=[&] {
            current.text(R"({"type":"hello","transport":"websocket","audio_params":{"format":"opus","channels":1,"sample_rate":16000,"frame_duration":20}})");
        };
        assert(ws.OpenAudioChannel());
        current.binary({0xAA, 0xBB, 0xCC});
        assert(received.size()==1);
        assert(received[0]->sample_rate==16000 && received[0]->frame_duration==20 && received[0]->timestamp==0);
        assert((received[0]->payload == std::vector<uint8_t>{0xAA, 0xBB, 0xCC}));
        received.clear();
        ws.CloseAudioChannel();

        // v2: header completeness, message type, and exact payload range checks.
        auto make_v2=[&](uint16_t type, uint32_t ts, uint32_t declared_len, const std::vector<uint8_t>& body) {
            std::vector<uint8_t> out(sizeof(BinaryProtocol2) + body.size());
            BinaryProtocol2 hdr{htons(2), htons(type), 0, htonl(ts), htonl(declared_len)};
            std::memcpy(out.data(), &hdr, sizeof(hdr));
            if (!body.empty()) std::memcpy(out.data() + sizeof(hdr), body.data(), body.size());
            return out;
        };
        Settings::ws_version=2;
        during_wait=[&] {
            current.text(R"({"type":"hello","transport":"websocket","audio_params":{"format":"opus","channels":1,"sample_rate":24000,"frame_duration":60}})");
        };
        assert(ws.OpenAudioChannel());
        const auto v2_open_time=ws.last_incoming_time_;
        // Malformed/inconsistent v2 frames must be dropped without refreshing timestamp.
        current.data(nullptr, 4, true);
        current.binary({});
        current.binary(std::vector<uint8_t>(sizeof(BinaryProtocol2) - 1, 0));
        current.binary(make_v2(0, 100, 0, {}));                    // empty payload
        current.binary(make_v2(1, 100, 3, {1, 2, 3}));             // non-OPUS type (JSON)
        current.binary(make_v2(0, 100, 4, {1, 2, 3}));             // truncated payload
        current.binary(make_v2(0, 100, 0xFFFFFFFFu, {1, 2, 3}));   // overflow-sized payload
        current.binary(make_v2(0, 100, 2, {1, 2, 3}));             // trailing extra bytes
        assert(received.empty() && ws.last_incoming_time_==v2_open_time);
        // Valid v2 frame is delivered intact.
        current.binary(make_v2(0, 987654, 3, {0x11, 0x22, 0x33}));
        assert(received.size()==1);
        assert(received[0]->sample_rate==24000 && received[0]->frame_duration==60 && received[0]->timestamp==987654);
        assert((received[0]->payload == std::vector<uint8_t>{0x11, 0x22, 0x33}));
        received.clear();
        ws.CloseAudioChannel();

        // v3: header completeness, message type, and exact payload range checks.
        auto make_v3=[&](uint8_t type, uint16_t declared_len, const std::vector<uint8_t>& body) {
            std::vector<uint8_t> out(sizeof(BinaryProtocol3) + body.size());
            BinaryProtocol3 hdr{type, 0, htons(declared_len)};
            std::memcpy(out.data(), &hdr, sizeof(hdr));
            if (!body.empty()) std::memcpy(out.data() + sizeof(hdr), body.data(), body.size());
            return out;
        };
        Settings::ws_version=3;
        during_wait=[&] {
            current.text(R"({"type":"hello","transport":"websocket","audio_params":{"format":"opus","channels":1,"sample_rate":48000,"frame_duration":10}})");
        };
        assert(ws.OpenAudioChannel());
        const auto v3_open_time=ws.last_incoming_time_;
        current.data(nullptr, 4, true);
        current.binary({});
        current.binary(std::vector<uint8_t>(sizeof(BinaryProtocol3) - 1, 0));
        current.binary(make_v3(0, 0, {}));                         // empty payload
        current.binary(make_v3(1, 3, {1, 2, 3}));                  // non-OPUS type
        current.binary(make_v3(0, 5, {1, 2, 3}));                  // truncated payload
        current.binary(make_v3(0, 2, {1, 2, 3}));                  // trailing extra bytes
        assert(received.empty() && ws.last_incoming_time_==v3_open_time);
        current.binary(make_v3(0, 4, {0x44, 0x55, 0x66, 0x77}));
        assert(received.size()==1);
        assert(received[0]->sample_rate==48000 && received[0]->frame_duration==10 && received[0]->timestamp==0);
        assert((received[0]->payload == std::vector<uint8_t>{0x44, 0x55, 0x66, 0x77}));
        received.clear();
        ws.CloseAudioChannel();
        // No stale framing on reconnect. Unsupported versions never reach the peer.
        for (int version : {2, 0, 3, 0, 4, -1, 1}) {
            Settings::ws_version=version;
            WebSocket::announced.clear();
            if (version < 0 || version > 3) {
                assert(!ws.OpenAudioChannel() && !WebSocket::live);
                assert(WebSocket::announced.empty() && !ws.IsAudioChannelOpened());
                continue;
            }
            assert(ws.OpenAudioChannel());
            assert(WebSocket::announced==std::to_string(version ? version : 1));
            current.binary({0x11,0x22,0x33});
            assert(received.size()==(version<=1 ? 1u : 0u));
            received.clear();
            ws.CloseAudioChannel();
        }
        Settings::ws_version=1;
        during_wait={};
    }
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
        print('PASS: UDP readiness, MQTT hello validation and atomic retries, MQTT disconnects, expiry and retries, deferred closes, TTS session filtering, independent MCP, WebSocket callback lifetime, WebSocket hello validation and v2/v3 audio framing')
