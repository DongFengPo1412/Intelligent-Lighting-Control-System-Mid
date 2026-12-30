# Intelligent Lighting Control System — Mid

结合双 ESP32、Jetson Nano、在线语音与音频频谱的多模态灯光交互原型。

**简体中文** · [English](README.md) · [日本語](README_JA.md)

**深入阅读：** [模块与版本](docs/technical-notes.zh-CN.md#source-map) · [音频处理](docs/technical-notes.zh-CN.md#audio) · [显示与游戏](docs/technical-notes.zh-CN.md#display-games) · [视觉交互](docs/technical-notes.zh-CN.md#vision) · [部署操作](docs/setup.zh-CN.md)

Mid 是 **Basic → Mid → Pro** 三阶段项目的中阶课程原型，又名“智光魔方”。ESP32-S3 基于小智开源客户端连接在线语音服务，ESP32-WROOM-32 执行灯效和游戏，Jetson Nano 通过摄像头识别预设手势和已登记人脸，并经 UART 触发显示模式。

相较于 [Basic](https://github.com/DongFengPo1412/Intelligent-Lighting-Control-System-Basic) 的离线固定命令与随机音乐灯效，本阶段加入服务端语音工具调用、实际播放音频的 FFT 分析、视觉控制及俄罗斯方块。[Pro](https://github.com/DongFengPo1412/Intelligent-Lighting-Control-System-Pro) 是另一个独立工程，本页只描述 Mid。

![课程样机的双 ESP32、扬声器与拼接灯板](docs/images/hardware_overview.jpg)

课程照片记录的是四块 8×8 灯板，当前源码按单块 16×16 面板逐行蛇形映射。WROOM 和 S3 固件均已在本地完整构建。

## 系统架构

```mermaid
flowchart LR
    User[用户语音] --> S3[ESP32-S3 小智客户端]
    S3 <--> Service[在线语音服务与 MCP 工具调用]
    S3 --> DSP[播放 PCM 的 512 点 FFT]
    DSP -->|UART 频带数据| WROOM[ESP32-WROOM-32 模式与显示]
    S3 -->|UART 模式编号| WROOM
    Camera[摄像头] --> Jetson[Jetson 手势或人脸脚本]
    Jetson -->|UART 模式编号| WROOM
    Phone[手机 Blinker 六按钮] -->|Wi-Fi| WROOM
    WROOM --> Matrix[16x16 WS2812B]
```

S3 承担语音客户端与播放音频分析，WROOM 承担像素显示、串口分发及游戏更新。视觉脚本是分别启动的程序，没有统一的人脸／手势融合调度器。在线对话与点歌依赖外部服务；基本串口灯效和游戏逻辑可在 WROOM 上执行。

## 功能与具体实现

| 功能 | 实现方式 | 实现范围 |
| :--- | :--- | :--- |
| **语音控制** | 小智客户端处理音频和会话。`self.device.set_light_mode` 检查模式编号是否为受支持的整数，再经 UART 发送。 | 集成现成语音框架，没有本地自研大模型训练。音乐检索／播放依赖服务端工具。 |
| **灯效与表情** | FastLED 的填色、HSV、正弦变化与衰减函数，配合自编像素几何绘制。 | 模式 1–14 包括纯色、彩虹、呼吸、流星、星点、雨滴、波纹及表情；并非全部都是动态灯效。 |
| **播放频谱** | 对播放队列 PCM 加 Hann 窗、512 点 FFT、16 频带聚合、归一化与对数幅度压缩。 | 分析扬声器播放的数据，不是环境声音；WROOM 用经验衰减和颜色叠加呈现。 |
| **两种点阵游戏** | 贪吃蛇支持穿墙、自碰撞、吃食加速；俄罗斯方块支持七类形状、旋转、碰撞与消行。 | 模式 19／21 启动，20／22 用 5×3 字模显示得分，显示上限 9999。结束后可立即重开。 |
| **手机操作** | `BLINKER_WIFI` 路径绑定 W/S/A/D/E/F 六个按钮。 | 方向／旋转／下落与两种游戏入口；当前没有手机调色盘或通用灯效选择回调。 |
| **手势与人脸联动** | MediaPipe Hands 关键点规则分类；Haar 检测后用 OpenCV LBPH 比对登记人脸。 | 手掌／胜利／握拳映射 5／6／7，登记名 `ylk`／`zzc` 映射 1／2，即红／蓝。同一帧的指令冲突时保留当前模式。 |

[模式、算法、源码位置与限制](docs/technical-notes.zh-CN.md)

## 主要工程设计

- **按任务分配节点：** 将语音与播放分析、视觉处理、灯板执行分到三个计算节点，经文本串口协议连接，便于单独调试各输入路径。
- **共享坐标映射：** 普通绘图与频谱共同使用 `MatrixLayout::PixelIndex`，当前按单块 16×16 的奇偶行方向计算索引。
- **音频到显示：** S3 发送 `f,beat,b0,...,b15`。FFT 初始化、变换或位反转失败时跳过该窗的频谱帧，继续处理下一窗。WROOM 立即解析并刷新频谱，普通模式则在主循环按超过 30 ms 的间隔提交显示。
- **状态冲突处理：** S3、Jetson 和 USB 的完整合法串口模式命令可立即切换，包括从音乐模式退出；没有旧的 1.2 s UART 保护门。Blinker 的 E/F 游戏入口仍在音乐模式 15 下被拦截，因此各输入路径并非统一仲裁。

公式、频带边界、游戏细节和协议问题保留在[技术说明](docs/technical-notes.zh-CN.md)，部署与逐功能检查见[操作指南](docs/setup.zh-CN.md)。

## 课程演示与当前状态

| 灯板显示片段 | 手机游戏操作片段 |
| :---: | :---: |
| ![课程样机的灯板显示画面](docs/images/demo_music_spectrum.png) | ![课程演示中的手机按键与灯板](docs/images/demo_retro_arcade.png) |

[观看课程演示视频](https://www.bilibili.com/video/BV192GR6kEHy)。图片与视频用于展示课程原型，不构成 FFT 延迟、视觉识别率或当前单块灯板改版的性能证明。视觉演示画面见[技术说明](docs/technical-notes.zh-CN.md#vision)。

验证包括 34 组 WebAssembly 测试、[任务启动、配网录音、激活重试、按键监听、语音唤醒、AFE 监听轮次切换、I²S 空闲关停、TTS 时序、采样率切换恢复与 Opus 编码重试测试](tests/test_tts.py)。WROOM 和 S3 固件均已完成构建。S3 使用 ESP-IDF v5.5.4、`bread-compact-wifi` 板型、本地 `sdkconfig` 和已安装的依赖。

## 快速开始

1. 确认硬件对应当前单块蛇形映射还是历史拼接版，并检查实际供电及 UART 接线。
2. WROOM 使用 Arduino ESP32、FastLED 和 Blinker。保留 `Config.h`，将 `Config.example.h` 复制为 `Config.private.h` 后在本地填写凭证。
3. S3 使用 ESP-IDF；当前依赖清单要求 **>=5.5.2**。选择实际板型、音频引脚和资源后构建，不能只靠 `set-target` 完成硬件配置。
4. Jetson 需兼容的 OpenCV contrib、MediaPipe、NumPy、pyserial、摄像头及显示环境；先验证串口，再分别启动手势或人脸脚本。

完整命令、配置片段、按键和复现前置检查见[部署与操作](docs/setup.zh-CN.md)。

## 团队、后续工作与许可

这是团队课程项目，仓库由 **刘超然 / Chaoran Liu** 维护。课程 PPT 列出刘超然、张子琛、杨立科，但粒度不足以确认各模块的个人作者；未据此认定全部软件由某个人独立完成。

下一步在目标硬件上核对 Flash 容量、分区、面板布局和 UART 线序，并验证手机与串口入口的切模策略。静音帧、协议校验和游戏边界目前由离线回归覆盖。

[技术说明](docs/technical-notes.zh-CN.md) · [部署操作](docs/setup.zh-CN.md) · [Basic](https://github.com/DongFengPo1412/Intelligent-Lighting-Control-System-Basic) · [Pro](https://github.com/DongFengPo1412/Intelligent-Lighting-Control-System-Pro)

仓库采用 [MIT 许可证](LICENSE)。S3 工程保留小智客户端及其上游文档；ESP-DSP、ESP-SR、FastLED、Blinker、OpenCV、MediaPipe 等第三方组件保留各自许可。项目工作在于应用集成、控制协议、频谱显示、游戏与视觉事件联动，不把库算法本身归为自研。

## 维护修订与验证

静音帧包含节拍标志和 16 个频带，频谱严格校验字段数和范围，无效帧不刷新；超过500 ms没有有效帧后每30 ms继续衰减，零输入不再强制画底行。串口使用96字节固定缓存，超长或含 NUL 的帧整行丢弃至下一个分隔符，模式只允许0–16、19–22，所有发送端必须以CR/LF结束。合法显式模式（包括0）可以立即退出音乐，不再由旧保护门丢弃。

S3 GPIO17 TX→WROOM GPIO16 RX并共地；反向UART不使用，WROOM TX配置为-1，S3不分配GPIO18给RX。GPIO18留给灯控制器，不应再连接旧的WROOM→S3反向线。接线仍需按实际开发板确认。

S3 在音频输入、输出、Opus 编解码任务及电源管理定时器全部就绪后才启动音频服务。若 AFE 任务创建失败，对应的唤醒检测或通话处理保持关闭，下次启用时重试。

配网录音达到上限后，S3 会在回放结束后自动退出测试，无需再按 BOOT。退出时若 Wi-Fi 已连接，S3 就启动激活任务。若任务创建失败，S3 在后续两个时钟节拍各重试一次，连续失败后提示重新联网或重启。

手动 OTA 升级失败后，S3 在音频服务重启成功后回到待机状态，重新启用唤醒词检测。启动时的升级仍由激活流程接管。

S3 的 I²S 麦克风读取超时设为 200 ms。恢复监听时，语音前端（AFE）丢弃上一轮迟到的采样和残帧，并重新判断语音活动。每帧为 16 kHz 下的 960 个采样点（60 ms）。S3 的音频通道空闲超过 15 秒后可关闭。采集和播放任务会先启用所需通道，定时器不会在读写过程中关闭该通道。

重新启用唤醒检测后，S3 丢弃上一轮迟到的麦克风采样和 AFE 检测结果。按键和唤醒事件同时到达时，优先处理按键。按住说话时，若在音频通道就绪前松手，S3 会取消本次手动监听。监听期间松手，S3 会先丢弃尚未发送的语音，再发送停止指令。语音唤醒可复用已打开的通道，也可新建通道。打开失败时，S3 回到待机状态并恢复唤醒词检测。若 AFE 或 Custom 唤醒模块无法启动编码任务或生成有效的 Opus 帧，S3 会结束本次唤醒片段的发送，继续发送唤醒通知。下次唤醒使用新采集的音频。

S3 先校验 MQTT `hello` 应答，再统一应用会话标识、单声道 Opus 参数和 UDP 配置。UDP 连接成功且控制链路仍在线时才开始监听。应答参数无效或握手超时后，MQTT 使用新客户端重试。WebSocket 重试时重新建连。控制链路中断或接收超时会关闭音频通道。排队的 `goodbye` 仅对接收时的会话生效。[通道回归测试](tests/test_channels.py)覆盖应答不完整、掉线、迟到回调和重试。

使用 WebSocket 时，S3 在确认会话前校验单声道 Opus 参数。未指定采样率和帧长时，默认使用 24 kHz 和 60 ms。版本 1 直接传输 Opus，版本 2 和 3 只接收帧头完整、类型为音频且载荷长度与声明一致的帧。

MQTT 仅在音频会话有效时接收 TTS 消息，消息带有 `session_id` 时还会核对会话标识。通道关闭或切换后，主任务丢弃队列中属于旧通道的 TTS 事件和音频包。松开通话键后，S3 可在原通道接收回复。再次按住通话键开始录音时，排队中的上一轮 TTS 回复不会打断本次录音。MCP 指令独立于音频通道处理。

S3 忽略缺少 `state`、字段类型非字符串或状态值未知的 TTS 事件，保持当前播放和监听状态。音频包与 TTS 起止消息按主任务队列顺序处理，先重置解码器再接收本轮首包。自动模式下，即使回复很短，TTS 开始时也会暂停语音输入处理，待末包 PCM 输出和所有完整的 512 点频谱窗处理完毕后再恢复监听。主动打断则清空待播队列，并丢弃上一轮尚未提交的解码结果。退出音乐模式或重置解码器时丢弃不足一窗的尾样。

若 Opus 解码器或所需的输出重采样器初始化失败，S3 丢弃当前音频包，并在收到下一包时重试。重采样失败的 PCM 不会进入播放队列。

上行 Opus 编码器在启用前检查句柄、60 ms 帧长和输出缓冲区容量。初始化失败时丢弃当前帧，至少间隔 500 ms 后随新帧重试，不补发旧音频。

34 组 WebAssembly 用例覆盖协议解析、PCM 分窗、贪吃蛇边界及两款游戏结束后立即重开。静音窗只消耗自身的 512 个采样点，同一包内的后续有声窗可继续进入 FFT，不满一窗的尾部留到下一包。计分测试逐像素核对 0 至 9,999 的全部得分以及上下界外各一个值。

WROOM 使用占位凭据、Arduino ESP32 3.3.8、FastLED 3.9.15、Blinker 0.3.10230510 和 ArduinoJson 7.4.3 构建通过，程序占用 1,348,237 字节，静态 RAM 占用 60,588 字节。构建采用 4 MiB Flash 配置和 `min_spiffs` 分区，应用上限为 1,966,080 字节。烧录前请确认板载容量与分区。
