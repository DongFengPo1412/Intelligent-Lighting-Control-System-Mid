"""Common local I/O for the five Jetson vision scripts (Python 3.6)."""
import os
from uuid import uuid4


class ModeSender:
    """Send at most one mode per frame, with bounded retries on local I/O errors."""

    def __init__(self, port):
        self.port = port
        self.last_sent = None
        self.pending = None
        self.attempts = 0
        self.resync = False

    def faces(self, names):
        modes = {'ylk': 1, 'zzc': 2}
        requested = {modes[name] for name in names if name in modes}
        if len(requested) > 1:
            # Do not let detection order choose a color or continue a pending retry.
            self.pending = None
            return False
        return self.send(requested.pop() if requested else None)

    def send(self, mode):
        if mode != self.pending:
            self.pending = mode
            self.attempts = 0
        if mode is None:
            self.last_sent = None
            return False
        if self.port is None or mode == self.last_sent or self.attempts >= 3:
            return False
        self.attempts += 1
        # The WROOM line parser discards a line containing NUL. Terminate any
        # partial digit before sending the next complete command, even on a change.
        frame = (b'\0\n' if self.resync else b'') + (str(mode) + '\n').encode('ascii')
        try:
            if not self.port.is_open or self.port.write(frame) != len(frame):
                raise OSError("port closed or incomplete write")
        except OSError as error:
            self.resync = True
            print("UART write failed ({}/3): {}".format(self.attempts, error))
            return False
        self.resync = False
        self.last_sent = mode
        print("UART mode written:", mode)
        return True


def train_faces(directory, recognizer, size=(100, 100)):
    import cv2
    import numpy as np

    names, samples, labels = [], [], []
    for name in sorted(os.listdir(directory)):
        folder = os.path.join(directory, name)
        if not os.path.isdir(folder):
            continue
        label = len(names)
        for filename in sorted(os.listdir(folder)):
            path = os.path.join(folder, filename)
            if filename.startswith('.') or not os.path.isfile(path):
                continue
            try:
                image = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
                if image is None or image.size == 0:
                    continue
                if size is not None:
                    image = cv2.resize(image, size)
                elif min(image.shape) < 10:  # LBPH defaults: radius 1 and an 8x8 grid
                    continue
            except cv2.error:
                continue
            if label == len(names):
                names.append(name)
            samples.append(image)
            labels.append(label)
    if samples:
        recognizer.train(samples, np.array(labels, dtype=np.int32))
        print("Training complete: {} people".format(len(names)))
    else:
        print("No usable face samples")
    return names


def save_face(directory, gray, faces):
    import cv2

    if len(faces) != 1:
        print("Show exactly one face and press S again")
        return False
    name = input("Enter name: ").strip()
    if not name or name in ('.', '..') or '/' in name or '\\' in name:
        print("Enter a single directory name")
        return False
    x, y, w, h = faces[0]
    crop = gray[y:y+h, x:x+w]
    if w <= 0 or h <= 0 or crop.size == 0:
        print('Empty face crop')
        return False
    folder = os.path.join(directory, name)
    try:
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, uuid4().hex + '.jpg')
        if not cv2.imwrite(path, crop):
            raise OSError("image write failed")
    except (OSError, ValueError, cv2.error) as error:
        print("Face save failed:", error)
        return False
    print("Saved:", path)
    return True
