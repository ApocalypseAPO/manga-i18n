"""Run real ONNX inference when the portable assets and baseline fixtures are present."""
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PIL import Image

from modules.detection.factory import DetectionEngineFactory
from modules.detection.processor import TextBlockDetector
from modules.ocr.factory import OCRFactory
from modules.ocr.processor import OCRProcessor
from modules.utils.pipeline_config import Config, inpaint_map
from modules.utils.download import ModelDownloader
from prepare_models import DEFAULT_MODELS


IMAGES = Path(__file__).resolve().parents[2] / "data" / "images"


class OfflineModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not all(ModelDownloader.is_downloaded(model) for model in DEFAULT_MODELS):
            raise unittest.SkipTest("Run prepare_models.py --download to enable model tests")

    @classmethod
    def tearDownClass(cls):
        OCRFactory._engines.clear()
        DetectionEngineFactory._engines.clear()

    def setUp(self):
        self.network = self.enterContext(patch("socket.socket.connect", side_effect=AssertionError))

    def tearDown(self):
        self.network.assert_not_called()

    @unittest.skipUnless(IMAGES.is_dir(), "Baseline pages not present")
    def test_detection_and_ocr(self):
        for folder, language, engines in (
            ("01_blackjack_v01_ja", "Japanese", ("Default", "Manga OCR")),
            ("02_pepper_e06_en", "English", ("Default",)),
            ("04_pepper_e06_ko", "Korean", ("Default", "Pororo")),
        ):
            with Image.open(sorted((IMAGES / folder).glob("*.jpg"))[0]) as page:
                image = np.array(page.convert("RGB"))
            for name in engines:
                with self.subTest(language=language, model=name):
                    tools = {"detector": "RT-DETR-v2", "ocr": name}
                    settings = SimpleNamespace(get_tool_selection=tools.get, is_gpu_enabled=lambda: False)
                    main = SimpleNamespace(settings_page=settings, lang_mapping={})
                    blocks = TextBlockDetector(settings).detect(image)[:3]
                    self.assertTrue(blocks)
                    ocr = OCRProcessor()
                    ocr.initialize(main, language)
                    ocr.process(image, blocks)
                    self.assertTrue(any(block.text for block in blocks))

    def test_inpainting_preserves_unmasked_pixels(self):
        image = np.random.default_rng(12).integers(0, 256, (256, 256, 3), dtype=np.uint8)
        mask = np.zeros(image.shape[:2], np.uint8)
        mask[110:160, 100:150] = 255
        for name, engine in inpaint_map.items():
            with self.subTest(model=name):
                model = engine(device="cpu", backend="onnx")
                result = model(image.copy(), mask.copy(), Config(hd_strategy="Original"))
                self.assertEqual(result.shape, image.shape)
                self.assertTrue(np.any(result != image))
                np.testing.assert_array_equal(result[mask == 0], image[mask == 0])
