"""Detector regression tests without downloading any model weights."""
import unittest
from unittest.mock import Mock, patch

import numpy as np

from app.services.face_recognition import FaceAnalyzer


class FaceScaleTests(unittest.TestCase):
    def setUp(self):
        self.analyzer = FaceAnalyzer("buffalo_l", "", False, 960, 0.6, 40)
        self.model = self.analyzer._app = Mock()
        self.recognizer = Mock()
        self.model.models = {"recognition": self.recognizer}
        self.recognizer.get.side_effect = lambda image, face: setattr(
            face, "embedding", np.ones(512, dtype=np.float32)
        )

    def detect(self, image, input_size):
        boxes = {
            320: [[80, 60, 180, 160, 0.8]],
            960: [[82, 60, 182, 160, 0.9]],
            1536: [[400, 50, 445, 100, 0.85], [900, 70, 910, 85, 0.7]],
        }[input_size[0]]
        return np.array(boxes), np.zeros((len(boxes), 5, 2))

    @patch("app.services.face_recognition.decode_image")
    def test_large_group_photo_combines_detections_once_and_filters_tiny_faces(self, decode):
        decode.return_value = np.zeros((500, 3000, 3), dtype=np.uint8)
        self.model.det_model.detect.side_effect = self.detect
        faces = self.analyzer.analyze(b"album", album=True)
        self.assertEqual([f.bbox for f in faces], [(82, 60, 182, 160), (400, 50, 445, 100)])
        self.assertEqual(self.recognizer.get.call_count, 2)
        self.assertAlmostEqual(float(np.linalg.norm(faces[0].embedding)), 1.0, delta=1e-6)

    @patch("app.services.face_recognition.decode_image")
    def test_closeup_selfie_recovered_at_smaller_scale(self, decode):
        decode.return_value = np.zeros((200, 2000, 3), dtype=np.uint8)
        self.model.det_model.detect.side_effect = [
            (np.empty((0, 5)), None), self.detect(None, (320, 320)),
        ]
        faces = self.analyzer.analyze(b"selfie")
        self.assertEqual(len(faces), 1)
        self.assertEqual(self.model.det_model.detect.call_args.kwargs["input_size"], (320, 320))
