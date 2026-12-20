import cv2
import os
import time
import pickle
import serial
from vision_io import ModeSender, train_faces, save_face

# ===================== 配置 =====================
FACE_DIR = "faces"
DATA_FILE = "face_data.pkl"

# 使用 J41 杜邦线引脚通信，固定为 /dev/ttyTHS1
SERIAL_PORT = "/dev/ttyTHS1"
BAUDRATE = 115200  # 需和ESP32的串口波特率一致
TIMEOUT = 1

if not os.path.exists(FACE_DIR):
    os.mkdir(FACE_DIR)

# 人脸检测器
face_cascade = cv2.CascadeClassifier(
    cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
)

# LBPH 识别器（OpenCV 自带，最适合 Jetson）
recognizer = cv2.face.LBPHFaceRecognizer_create()

# 初始化串口对象
ser = None
try:
    ser = serial.Serial(SERIAL_PORT, BAUDRATE, timeout=TIMEOUT, write_timeout=TIMEOUT)
    time.sleep(2)  # 给串口初始化时间
    print(f"✅ 串口已连接：{SERIAL_PORT}")
except Exception as e:
    print(f"⚠️  串口初始化失败：{e}")
    ser = None

# ===================== 主程序 =====================
cap = cv2.VideoCapture(0)
cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)

# 先训练
names = train_faces(FACE_DIR, recognizer, size=None)

print("\n==== 使用说明 ====")
print("S = 录入人脸")
print("Q = 退出")
print("T = 重新训练")
print("==================\n")

# 记录上一次发送的标识，避免重复发送
sender = ModeSender(ser)

while True:
    ret, frame = cap.read()
    if not ret or frame is None or frame.size == 0:
        break

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    faces = face_cascade.detectMultiScale(gray, 1.1, 4)
    recognized = []
    for (x, y, w, h) in faces:
        roi_gray = gray[y:y+h, x:x+w]
        cv2.rectangle(frame, (x, y), (x+w, y+h), (0,255,0), 2)

        if not names:
            continue
        try:
            idx, conf = recognizer.predict(roi_gray)
            if conf < 80 and 0 <= idx < len(names):
                current_name = names[idx]
                cv2.putText(frame, f"{current_name} {int(conf)}",
                            (x, y-5), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0,255,0), 2)
                recognized.append(current_name)
            else:
                cv2.putText(frame, "Unknown",
                            (x, y-5), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0,0,255), 2)
        except cv2.error:
            cv2.putText(frame, "Detecting", (x, y-5),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255,255,0), 2)
    sender.faces(recognized)

    cv2.putText(frame, "S:Save  T:Train  Q:Quit",
                (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255,255,255), 2)
    cv2.imshow("Jetson Face System", frame)

    key = cv2.waitKey(1) & 0xFF
    if key == ord('q'):
        break

    # 录入人脸
    if key == ord('s'):
        save_face(FACE_DIR, gray, faces)

    # 重新训练
    if key == ord('t'):
        names = train_faces(FACE_DIR, recognizer, size=None)
        sender.send(None)

# 释放资源
cap.release()
cv2.destroyAllWindows()
if ser and ser.is_open:
    ser.close()
    print("🔌 串口已关闭")
