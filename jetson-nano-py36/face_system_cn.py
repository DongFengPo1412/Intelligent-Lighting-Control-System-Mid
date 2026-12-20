import cv2
import os
import time
import serial
from vision_io import ModeSender, train_faces, save_face

# ===================== 配置 =====================
FACE_DIR = "faces"
if not os.path.exists(FACE_DIR):
    os.makedirs(FACE_DIR, exist_ok=True)

# 串口配置（统一 115200 波特率，与 ESP32 保持一致）
SERIAL_PORT = "/dev/ttyTHS1"  # Jetson 40-Pin 串口引脚对应的设备节点
BAUDRATE = 115200
TIMEOUT = 1

ser = None

# ===================== 串口初始化 =====================
def init_serial():
    global ser
    try:
        ser = serial.Serial(SERIAL_PORT, BAUDRATE, timeout=TIMEOUT, write_timeout=TIMEOUT)
        time.sleep(2)
        print(f"✅ 串口连接成功：{SERIAL_PORT} @ {BAUDRATE}")
        return True
    except Exception as e:
        print(f"❌ 串口连接失败：{e}")
        print("⚠️  请检查接线和串口设备所属组权限，调整用户组后重新登录")
        ser = None
        return False

# 人脸检测器（绝对路径加载，避免空指针）
face_cascade = cv2.CascadeClassifier(
    cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
)
# 人脸识别器
recognizer = cv2.face.LBPHFaceRecognizer_create()


# ===================== 主程序（核心修复） =====================
if __name__ == "__main__":
    # 初始化串口
    init_serial()

    # 强制指定摄像头索引0，加超时重试
    cap = cv2.VideoCapture(0, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("❌ Camera open failed, retrying...")
        cap.release()
        cap = cv2.VideoCapture(0)
        if not cap.isOpened():
            print("❌ Camera init failed, exit")
            cap.release()
            if ser and ser.is_open:
                ser.close()
            raise SystemExit(1)

    # Jetson Nano 最优分辨率，避免画面卡顿/黑屏
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    cap.set(cv2.CAP_PROP_FPS, 30)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # 清空缓冲区，避免旧帧堆积

    # 预热摄像头，跳过前5帧（解决首帧黑屏）
    for _ in range(5):
        ret, _ = cap.read()
        time.sleep(0.05)

    # 初始化训练
    names = train_faces(FACE_DIR, recognizer)

    print("\n===== Hotkeys =====")
    print("S = Save face")
    print("T = Retrain model")
    print("Q = Quit")
    print("===================\n")

    sender = ModeSender(ser)

    failures = 0
    while True:
        ret, frame = cap.read()
        if not ret or frame is None or frame.size == 0:
            failures += 1
            if failures == 1:
                print("Camera read failed, retrying")
            if cv2.waitKey(50) & 0xFF == ord('q') or failures >= 5:
                break
            time.sleep(0.05)
            continue
        failures = 0

        # 镜像画面，使用更自然
        frame = cv2.flip(frame, 1)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        # 人脸检测（Jetson优化参数）
        faces = face_cascade.detectMultiScale(gray, 1.1, 4, minSize=(50, 50))

        # 绘制人脸框 + 识别结果
        recognized = []
        if names and len(faces) > 0:
            for (x, y, w, h) in faces:
                cv2.rectangle(frame, (x, y), (x+w, y+h), (0, 255, 0), 2)
                roi_gray = gray[y:y+h, x:x+w]
                roi_gray = cv2.resize(roi_gray, (100, 100))

                try:
                    idx, conf = recognizer.predict(roi_gray)
                    if conf < 80 and 0 <= idx < len(names):
                        name = names[idx]
                        cv2.putText(frame, f"{name} ({int(conf)})",
                                    (x, y-10), cv2.FONT_HERSHEY_SIMPLEX,
                                    0.7, (0, 255, 0), 2)

                        recognized.append(name)
                    else:
                        cv2.putText(frame, "Unknown",
                                    (x, y-10), cv2.FONT_HERSHEY_SIMPLEX,
                                    0.7, (0, 0, 255), 2)
                except cv2.error:
                    cv2.putText(frame, "Detecting",
                                (x, y-10), cv2.FONT_HERSHEY_SIMPLEX,
                                0.7, (255, 255, 0), 2)
        sender.faces(recognized)

        # 绘制操作提示
        cv2.putText(frame, "S:Save  T:Train  Q:Quit",
                    (10, 30), cv2.FONT_HERSHEY_SIMPLEX,
                    0.6, (255, 255, 255), 2)

        # 强制窗口刷新，避免黑屏
        cv2.imshow("Jetson Face Recognition", frame)
        key = cv2.waitKey(1) & 0xFF

        # 按键逻辑
        if key == ord('q'):
            break
        elif key == ord('s'):
            save_face(FACE_DIR, gray, faces)
        elif key == ord('t'):
            names = train_faces(FACE_DIR, recognizer)
            sender.send(None)

    # 释放资源
    cap.release()
    cv2.destroyAllWindows()
    if ser and ser.is_open:
        ser.close()
