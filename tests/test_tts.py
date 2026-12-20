"""Replay the S3 TTS callbacks in arrival order using a host C++17 compiler."""
import argparse
from pathlib import Path
import subprocess
import tempfile


def block(text, marker):
    """Extract one C++ body, keeping nested callbacks intact."""
    begin = text.index('{', text.index(marker))
    depth = 1
    for end in range(begin + 1, len(text)):
        depth += (text[end] == '{') - (text[end] == '}')
        if not depth:
            return text[begin:end + 1]
    raise ValueError(marker)


def fixture():
    main = Path(__file__).resolve().parents[1] / 'esp32-s3r16n8-idf/main'
    app = (main / 'application.cc').read_text(encoding='utf-8')
    audio = (main / 'audio/audio_service.cc').read_text(encoding='utf-8')
    speaking = app.split('case kDeviceStateSpeaking:')[1].split('break;')[0]
    assert 'ResetDecoder' not in speaking
    return r'''
#include <atomic>
#include <cassert>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <condition_variable>
#include <cstdint>

using AudioStreamPacket = int;
enum { kDeviceStateIdle, kDeviceStateListening, kDeviceStateSpeaking,
       kListeningModeManualStop, MAX_DECODE_PACKETS_IN_QUEUE=40 };

struct Audio {
    std::mutex audio_queue_mutex_, decoder_mutex_;
    std::condition_variable audio_queue_cv_;
    std::deque<int> audio_decode_queue_, audio_playback_queue_, audio_testing_queue_, timestamp_queue_;
    unsigned decoder_epoch_ = 0, spectrum_epoch_ = 1;
    bool service_stopped_ = false, output_resampler_ = true;
    void* opus_decoder_ = this;
    int resets = 0, resampler_resets = 0;
    struct { int decode_count=0; } debug_statistics_;
    void esp_opus_dec_reset(void*) { ++resets; }
    void esp_ae_rate_cvt_reset(bool) { ++resampler_resets; }
    void PushPacketToDecodeQueue(std::unique_ptr<int> p) { audio_decode_queue_.push_back(*p); }
    void ResetDecoder() ''' + block(audio, 'void AudioService::ResetDecoder()') + '''
    void publish(unsigned epoch, int task, bool decoded=true) {
        ''' + audio[audio.index("if (decoded && epoch"):audio.index("audio_queue_cv_.notify_all();",audio.index("if (decoded && epoch"))] + '''
    }
};
struct App {
    int state = kDeviceStateListening, listening_mode_ = 0;
    Audio audio_service_;
    std::atomic<unsigned> scheduled_audio_{0};
    bool aborted_ = false;
    std::deque<std::function<void()>> fifo;
    void Schedule(std::function<void()> f) { fifo.push_back(std::move(f)); }
    void drain() { while(!fifo.empty()) { fifo.front()(); fifo.pop_front(); } }
    int GetDeviceState() { return state; }
    bool SetDeviceState(int next) { state=next; return true; }
    void start() ''' + block(app,'if (strcmp(state->valuestring, "start")') + '''
    void stop() ''' + block(app,'if (strcmp(state->valuestring, "stop")') + '''
    void incoming(std::unique_ptr<AudioStreamPacket> packet) ''' + block(app,'protocol_->OnIncomingAudio(') + '''
    void send(int value) { incoming(std::make_unique<int>(value)); }
};
int main() {
    App app;
    auto& audio = app.audio_service_;
    auto& packets = audio.audio_decode_queue_;
    packets.push_back(-1);
    app.start(); app.send(1); app.send(2); app.drain();
    assert(packets.size()==2 && packets.front()==1 && packets.back()==2);
    assert(audio.resets==1 && audio.resampler_resets==1);
    auto old=audio.decoder_epoch_;
    app.stop(); app.send(3); app.drain();
    assert(packets.size()==2);
    app.start(); app.drain(); app.send(4); app.drain();
    assert(packets.size()==1 && packets.front()==4);
    audio.publish(old,1);
    assert(audio.audio_playback_queue_.empty());
    audio.publish(audio.decoder_epoch_,4);
    assert(audio.audio_playback_queue_.front()==4);
    app.aborted_=true; app.send(5); app.drain();
    assert(packets.size()==1);
    app.start();
    for(int i=0;i<100;++i) app.send(i);
    assert(app.scheduled_audio_==40);
    app.drain();
    assert(app.scheduled_audio_==0 && packets.size()==40 && packets.front()==0);
    assert(audio.audio_playback_queue_.empty());
}
'''


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--cxx', default='c++')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / 'tts.cpp'
        exe = root / 'tts.exe'
        src.write_text(fixture(), encoding='utf-8')
        if Path(args.cxx).stem.lower() == 'cl':
            flags = ['/std:c++17', '/EHsc', '/utf-8', str(src), '/Fe:' + str(exe)]
        else:
            flags = ['-std=c++17', '-pthread', str(src), '-o', str(exe)]
        subprocess.run([args.cxx, *flags], check=True, cwd=root)
        subprocess.run([exe], check=True, cwd=root)
        print('PASS: TTS ordering, stop/abort, decoder reset and bounded packet admission')
