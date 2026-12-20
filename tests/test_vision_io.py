"""Host tests for Jetson I/O. No camera, UART or enrollment images required."""
from pathlib import Path
import os
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, call, patch

import cv2
import numpy as np

JETSON = Path(__file__).resolve().parents[1] / 'jetson-nano-py36'
sys.path.insert(0, str(JETSON))
from vision_io import ModeSender, save_face, train_faces


class VisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(temp.name)
        for name in ('ylk', 'zzc'):
            folder = Path('faces') / name
            folder.mkdir(parents=True)
            (folder / '.gitkeep').touch()
        self.image = np.arange(10000, dtype=np.uint8).reshape(100, 100)
        self.box = (0, 0, 100, 100)
        self.port = Mock(is_open=True)
        self.port.write.side_effect = len
        self.sender = ModeSender(self.port)
        self.log = patch('builtins.print')
        self.log.start()
        self.addCleanup(self.log.stop)

    def test_conflicts_and_unknowns(self):
        for frame in (['ylk', 'zzc'], ['zzc', 'ylk']):
            self.assertFalse(self.sender.faces(frame))
        self.port.write.assert_not_called()
        self.assertTrue(self.sender.faces(['other', 'ylk', 'ylk']))
        for frame in (['ylk', 'zzc'], ['ylk'], ['ylk', 'other']):
            self.assertFalse(self.sender.faces(frame))
        self.sender.faces([])
        self.assertTrue(self.sender.faces(['ylk']))
        self.assertTrue(self.sender.faces(['zzc']))
        self.assertEqual(self.port.write.call_args_list, [call(b'1\n'), call(b'1\n'), call(b'2\n')])

    def test_short_write_then_different_mode(self):
        self.port.write.side_effect = [1, 4]
        self.assertFalse(self.sender.send(1))
        self.assertIsNone(self.sender.last_sent)
        self.assertTrue(self.sender.send(2))
        self.port.write.assert_called_with(b'\0\n2\n')

    def test_retry_limit_and_reacquisition(self):
        self.port.write.side_effect = OSError('timeout')
        for _ in range(10):
            self.assertFalse(self.sender.send(0))
        self.assertEqual(self.port.write.call_count, 3)
        self.assertIsNone(self.sender.last_sent)
        self.sender.send(None)
        self.port.write.side_effect = len
        self.assertTrue(self.sender.send(0))
        self.assertFalse(self.sender.send(0))

    def test_lbph_empty_partial_and_complete(self):
        (Path('faces/ylk') / 'bad.png').write_bytes(b'broken')
        for size in ((100, 100), None):
            self.assertEqual(train_faces('faces', Mock(), size), [])
        self.assertTrue(cv2.imwrite('faces/zzc/one.png', self.image))
        for size in ((100, 100), None):
            lbph = cv2.face.LBPHFaceRecognizer_create()
            self.assertEqual(train_faces('faces', lbph, size), ['zzc'])
            self.assertEqual(lbph.predict(self.image)[0], 0)
        self.assertTrue(cv2.imwrite('faces/ylk/one.png', 255 - self.image))
        self.assertEqual(train_faces('faces', lbph), ['ylk', 'zzc'])
        self.assertEqual(lbph.predict(self.image)[0], 1)

    def test_single_face_and_unique_save(self):
        with patch('builtins.input', return_value='ylk') as prompt:
            self.assertFalse(save_face('faces', self.image, []))
            self.assertFalse(save_face('faces', self.image, [self.box, self.box]))
            prompt.assert_not_called()
            self.assertFalse(save_face('faces', self.image, [(0, 0, 0, 0)]))
            for _ in range(2):
                self.assertTrue(save_face('faces', self.image, [self.box]))
        self.assertEqual(len(list(Path('faces/ylk').glob('*.jpg'))), 2)

    def test_save_errors(self):
        with patch('builtins.input', return_value='ylk'), patch('cv2.imwrite') as write:
            write.side_effect = [False, cv2.error('invalid image'), OSError('no space')]
            for _ in range(3):
                with patch('builtins.print') as log:
                    self.assertFalse(save_face('faces', self.image, [self.box]))
                    self.assertEqual(log.call_args[0][0], 'Face save failed:')

    def launch(self, filename, frames):
        serial, mp, camera = MagicMock(), MagicMock(), MagicMock()
        serial.Serial.return_value = self.port
        camera.VideoCapture.return_value.read.side_effect = frames
        camera.waitKey.return_value = -1
        camera.CascadeClassifier.return_value.detectMultiScale.return_value = [self.box] * 2
        camera.face.LBPHFaceRecognizer_create.return_value.predict.side_effect = [
            (label, 20) for label in (0, 1, 1, 0, 0, 0, 0, 0)]
        hand = SimpleNamespace(landmark=[SimpleNamespace(x=0, y=0)] * 21)
        mp.solutions.hands.Hands.return_value.process.return_value.multi_hand_landmarks = [hand]
        with patch.dict(sys.modules, {'cv2': camera, 'mediapipe': mp, 'serial': serial}), \
                patch('time.sleep'), patch('vision_io.train_faces', return_value=['ylk', 'zzc']):
            runpy.run_path(str(JETSON / filename), run_name='__main__')
        camera.VideoCapture.return_value.release.assert_called_once()
        self.port.close.assert_called_once()
        return camera

    def test_all_entry_points_retry_once_then_deduplicate(self):
        for name, mode in [('face_system_cn.py', 1), ('face_system.py', 1),
                           ('face_pyserial.py', 1), ('run_gesture.py', 0), ('run_gesture2.py', 7)]:
            self.port.reset_mock()
            self.port.write.side_effect = [OSError('unavailable'), 4]
            warmup = 5 if name == 'face_system_cn.py' else 0
            self.launch(name, [(True, self.image)] * (warmup + 4) + [(False, None)] * 5)
            data = (str(mode) + '\n').encode()
            self.assertEqual(self.port.write.call_args_list, [call(data), call(b'\0\n' + data)], name)

    def test_empty_frames_stop(self):
        camera = self.launch('face_system_cn.py', [(False, None)] * 10)
        self.assertEqual(camera.waitKey.call_count, 5)
        self.port.write.assert_not_called()


if __name__ == '__main__':
    unittest.main()
