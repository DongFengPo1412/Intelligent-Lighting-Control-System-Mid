"""Compile and execute real protocol/game functions with no connected devices."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile


def function(source,name):
    m=re.search(r'(?:void|int|bool)\s+'+name+r'\([^;]*?\)\s*\{',source)
    end=m.end();depth=1
    while depth:
        depth+=(source[end]=='{')-(source[end]=='}');end+=1
    return source[m.start():end]


def spectrum_fixture(audio):
    # Execute the production window and RMS branch. Replace only hardware/DSP.
    start=audio.index('if ((task->spectrum_epoch')
    dsp=audio.index('static float fft_buf[',start)
    return r'''
namespace Spectrum {
struct Samples {
    int16_t data[2048];
    int count;
    int16_t* begin() { return data; }
    int16_t* end() { return data+count; }
};
struct Task { Samples pcm; uint32_t spectrum_epoch; } input;
struct Epoch { uint32_t value; uint32_t load(){return value;} } spectrum_epoch_={1};
int events,tail;
const int UART_NUM_1=1, ESP_OK=0;
float sqrtf(float x) {return __builtin_sqrtf(x);}
void dsps_wind_hann_f32(float*,int){}
int dsps_fft2r_init_fc32(float*,int){return ESP_OK;}
void uart_write_bytes(int,const char*,int) {events=10*events+1;}
void feed(int length,int start,int stop,uint32_t epoch=1) {
    Task* task=&input;
    task->spectrum_epoch=epoch;
    task->pcm.count=length;
    for(int i=0;i<length;++i)task->pcm.data[i]=(i>=start&&i<stop)?2048:0;
    '''+audio[start:dsp]+'''
        events=10*events+2; // reached the FFT
    }
    tail=fft_fill;
    }
}
}
'''


def run(a,out):
    root=Path(__file__).parents[1];board=root/'esp32-wroom-32-arduino'
    game=(board/'GameEngine.h').read_text(encoding='utf-8')
    sketch=(board/(board.name+'.ino')).read_text(encoding='utf-8')
    display=(board/'DisplayManager.h').read_text(encoding='utf-8')
    audio=(root/'esp32-s3r16n8-idf/main/audio/audio_service.cc').read_text(encoding='utf-8')
    silence=re.search(r'kSilenceFrame\[\] = "([^"]+)"',audio).group(1).replace('\\n','')
    pre=r'''
#include "Protocol.h"
extern "C" void *memset(void *p,int v,unsigned long n){unsigned char*q=(unsigned char*)p;for(unsigned long i=0;i<n;i++)q[i]=v;return p;}
int currentMode=19,snakeX[256],snakeY[256],snakeLen,sDx,sDy,foodX,foodY,snakeScore,snakeSpeed;
unsigned long now=0,lastSnakeUpdate=0; bool snakeStarted=true;
unsigned long millis(){return now;} int random(int n){return n-1;}int max(int a,int b){return a>b?a:b;}
char pendingSnakeDirection=0;
#include <stdint.h>
#define PROGMEM
enum CRGB {Red,Lime,Green,White};
uint16_t rowBits[16];bool pixelError=false;
struct LEDs{void clear(){memset(rowBits,0,sizeof(rowBits));}} FastLED;
void drawPixel(int x,int y,CRGB color){
    if(x<0||x>=16||y<0||y>=16){pixelError=true;return;}
    if(color==White)rowBits[y]|=1u<<x;
}
int lastMode=19,tetrisScore,tetrisSpeed,pType,pRot,pX,pY;
bool tetrisStarted=false;
uint8_t tetrisField[16][16];
unsigned long lastTetUpdate;
void printModeName(int){}
'''
    core=display[display.index('const uint8_t PROGMEM numFont'):display.index('};',display.index('numFont'))+2]
    core+=function(display,'drawDigit')
    core+=game[game.index('const int BOARD_LEFT'):game.index('inline void drawGameScore')]
    core+='\n'.join(function(game,n) for n in ('drawGameScore','requestSnakeDirection','placeSnakeFood','initSnake','runSnake','checkTetCol','spawnTetrisPiece','initTetris'))
    core+=function(sketch,'initializeSelectedMode')
    core+=spectrum_fixture(audio)
    tests=r'''
extern "C" int run_tests(){
    using namespace LightingProtocol;int beat=-1,b[16],mode=-1;
    if(!ParseMode("15",mode)||mode!=15)return 1;
    if(ParseMode("17",mode)||ParseMode("18",mode)||ParseMode("abc",mode)||ParseMode("9999999",mode))return 2;
    if(!ParseMode("0",mode)||mode!=0)return 3;
    if(!ParseSpectrum(SILENCE,beat,b)||beat!=0)return 4;
    if(ParseSpectrum("f,0,0",beat,b))return 5;
    if(ParseSpectrum("f,2,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0",beat,b))return 6;
    if(ParseSpectrum("f,0,99,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0",beat,b))return 7;
    if(ParseSpectrum("f,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0x",beat,b))return 8;
    Line line;for(int i=0;i<100;++i)line.Push('9');line.Push('1');
    if(line.Push('\n'))return 9;
    line.Push('1');const char*s=line.Push('\n');if(!s||s[0]!='1'||s[1])return 10;
    const char badMode[]="19\0xx\n";
    for(unsigned i=0;i<sizeof(badMode)-1;++i)if(line.Push(badMode[i]))return 32;
    const char badSpectrum[]=SILENCE "\0x\r\n";
    for(unsigned i=0;i<sizeof(badSpectrum)-1;++i)if(line.Push(badSpectrum[i]))return 33;
    line.Push('2');line.Push('1');
    if(!ParseMode(line.Push('\r'),mode)||mode!=21||line.Push('\n'))return 34;
    snakeLen=255;for(int i=0;i<255;i++){snakeX[i]=i%16;snakeY[i]=i/16;}
    if(!placeSnakeFood()||foodX!=15||foodY!=15)return 11;
    snakeX[255]=15;snakeY[255]=15;snakeLen=256;if(placeSnakeFood())return 12;
    snakeLen=255;snakeX[0]=14;snakeY[0]=15;
    for(int i=0;i<254;i++){snakeX[i+1]=i%16;snakeY[i+1]=i/16;}
    sDx=1;sDy=0;foodX=15;foodY=15;snakeScore=0;snakeSpeed=1;now=10;
    runSnake();if(snakeLen!=256||snakeStarted||currentMode!=20||snakeScore!=1)return 13;
    // A same-game start arrives before the score mode can update lastMode.
    currentMode=19;initializeSelectedMode();
    if(!snakeStarted||snakeLen!=3||snakeScore!=0)return 15;
    foodX=15;foodY=15;now+=500;requestSnakeDirection('W');requestSnakeDirection('A');
    runSnake();if(sDx!=1||sDy!=0||snakeX[0]!=6)return 14;
    snakeScore=42;initializeSelectedMode();
    if(snakeScore!=42)return 16;
    currentMode=21;initializeSelectedMode();
    tetrisScore=120;memset(tetrisField,1,sizeof(tetrisField));spawnTetrisPiece();
    if(tetrisStarted||currentMode!=22||lastMode!=21)return 17;
    currentMode=21;initializeSelectedMode();
    if(!tetrisStarted||tetrisScore||tetrisField[0][0])return 18;
    tetrisScore=101;initializeSelectedMode();if(tetrisScore!=101)return 19;
    // Compare every lit pixel to the source font, including both display limits.
    for(int score=-1;score<=10000;score++){
        drawGameScore(score);
        int n=score<0?0:(score>9999?9999:score);
        int right=n<100?9:(n<1000?10:12);
        int step=n<100?5:4;
        uint16_t expected[16]={};
        for(int x=right;x>=0;x-=step,n/=10){
            for(int y=0;y<5;y++)for(int j=0;j<3;j++)
                if(numFont[n%10][y]&(4>>j))expected[5+y]|=1u<<(x+j);
        }
        for(int y=0;y<16;y++)if(pixelError||rowBits[y]!=expected[y])return 20;
    }
    // Event 1 = silent frame. Event 2 = a window reached the FFT.
    using namespace Spectrum;
    feed(1024,512,1024);
    if(events!=12 || tail!=0)return 21;
    events=0;feed(1024,0,512);
    if(events!=21 || tail!=0)return 22;
    events=0;feed(768,512,768);
    if(events!=1 || tail!=256)return 23;
    feed(256,0,256);
    if(events!=12 || tail!=0)return 24;
    events=0;feed(1536,512,1024);
    if(events!=121 || tail!=0)return 25;
    // Two 60 ms packets at 24 kHz consume five windows, retaining 320 samples.
    events=0;feed(1440,1024,1440);
    if(events!=11 || tail!=416)return 26;
    events=0;feed(1440,0,416);
    if(events!=221 || tail!=320)return 27;
    // A rapid music off/on invalidates both a queued packet and the old tail.
    events=0;feed(512,0,512);
    if(tail!=320 || events!=2)return 28;
    ++spectrum_epoch_.value;
    events=0;feed(512,0,512,2);
    ++spectrum_epoch_.value;
    feed(512,0,512,1);
    if(events)return 29;
    feed(512,0,0,3);
    if(events!=1 || tail!=0)return 30;
    // Compare every emitted window to an independent sample counter.
    int fill=0,voiced=0;
    for(int packet=0;packet<500;packet++){
        int n=packet<100?1440:1+(packet*631)%2048;
        int stop=packet<100?416:(packet*97)%n;
        int expected=0;
        for(int i=0;i<n;i++){
            voiced+=i<stop;
            if(++fill==512){
                expected=10*expected+(voiced>=4?2:1);
                fill=voiced=0;
            }
        }
        events=0;feed(n,0,stop,3);
        if(events!=expected || tail!=fill)return 31;
    }
    return 0;
}
'''
    tests=tests.replace('SILENCE','"'+silence+'"')
    out.mkdir(parents=True,exist_ok=True);cpp=out/'logic.cpp';wasm=out/'logic.wasm'
    cpp.write_text(pre+core+tests,encoding='utf-8');env=os.environ.copy();env['TMP']=env['TEMP']=str(out.resolve())
    subprocess.run([a.clang,'--target=wasm32','-std=c++11','-fno-builtin','-nostdlib','-nostdinc++','--sysroot='+a.sysroot,'-I',str(board),'-Wl,--no-entry','-Wl,--export=run_tests',str(cpp),'-o',str(wasm)],check=True,env=env)
    js='WebAssembly.instantiate(require("fs").readFileSync(process.argv[1])).then(x=>{let n=x.instance.exports.run_tests();console.log({cases:34,failedCase:n});process.exitCode=n;})'
    subprocess.run([a.node,'-e',js,str(wasm)],check=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--clang',required=True);p.add_argument('--sysroot',required=True);p.add_argument('--node',default='node');p.add_argument('--output-dir');a=p.parse_args()
    if a.output_dir:run(a,Path(a.output_dir))
    else:
        with tempfile.TemporaryDirectory(prefix='lighting-mid-tests-') as t:run(a,Path(t))
