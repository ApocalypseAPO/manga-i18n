from modules.utils.device import resolve_device, torch_available
from .base import OCREngine
from .ppocr import PPOCRv5Engine
from .manga_ocr.mobile import MangaOCRMobileONNXEngine
from .pororo.onnx_engine import PororoOCREngineONNX


class OCRFactory:
    """Factory for creating appropriate OCR engines based on settings."""
    
    _engines = {}  # Cache of created engines
    _DEFAULT_BACKEND = "onnx"

    @classmethod
    def create_engine(
        cls, 
        settings, 
        source_lang_english: str, 
        ocr_model: str, 
        backend: str | None = None
    ) -> OCREngine:
        """
        Create or retrieve an appropriate OCR engine based on settings.
        
        Args:
            settings: Settings object with OCR configuration
            source_lang_english: Source language in English
            ocr_model: OCR model to use
            backend: Optional backend override ('onnx' or 'torch')
            
        Returns:
            Appropriate OCR engine instance
        """
        effective_backend = cls._resolve_backend(backend)

        device = resolve_device(settings.is_gpu_enabled(), effective_backend)
        key = (ocr_model, source_lang_english, effective_backend, device)
        if key not in cls._engines:
            cls._engines[key] = cls._create_new_engine(
                settings, source_lang_english, ocr_model, effective_backend
            )
        return cls._engines[key]

    @classmethod
    def _resolve_backend(cls, backend: str | None = None) -> str:
        effective_backend = (backend or cls._DEFAULT_BACKEND).lower()
        if effective_backend == "torch" and not torch_available():
            return "onnx"
        return effective_backend
    
    @classmethod
    def _create_new_engine(
        cls, 
        settings, 
        source_lang_english: str, 
        ocr_model: str, 
        backend: str | None = None
    ) -> OCREngine:
        """Create a new OCR engine instance based on model and language."""
        effective_backend = cls._resolve_backend(backend)
        
        if ocr_model == "Manga OCR":
            return cls._create_manga_ocr(settings, effective_backend)
        if ocr_model == "Pororo":
            return cls._create_pororo_ocr(settings, effective_backend)
        if ocr_model != "Default":
            raise ValueError(f"Unknown OCR model {ocr_model!r}")

        # Auto supplies script buckets, manual selection supplies language names.
        languages = {
            "Japanese": "ja", "japanese": "ja", "Korean": "ko", "korean": "ko",
            "Chinese": "ch", "chinese": "ch", "English": "en",
            "Russian": "ru", "cyrillic": "ru", "latin": "latin",
            **dict.fromkeys(("French", "Spanish", "Italian", "German", "Dutch"), "latin"),
        }
        return cls._create_ppocr(settings, languages.get(source_lang_english, "fallback"), effective_backend)

    @staticmethod
    def _create_manga_ocr(settings, backend: str = 'onnx') -> OCREngine:
        device = resolve_device(settings.is_gpu_enabled(), backend)
        
        if backend.lower() == 'torch' and torch_available():
            from .manga_ocr.engine import MangaOCREngine
            engine = MangaOCREngine()
            engine.initialize(device=device)
        else:
            engine = MangaOCRMobileONNXEngine()
            engine.initialize(device=device)
        
        return engine
    
    @staticmethod
    def _create_pororo_ocr(settings, backend: str = 'onnx') -> OCREngine:
        device = resolve_device(settings.is_gpu_enabled(), backend)
        
        if backend.lower() == 'torch' and torch_available():
            from .pororo.engine import PororoOCREngine
            engine = PororoOCREngine()
            engine.initialize(device=device, use_text_lines=True)
        else:
            engine = PororoOCREngineONNX()
            engine.initialize(device=device, use_text_lines=True)
        
        return engine
    
    @staticmethod
    def _create_ppocr(settings, lang: str, backend: str = 'onnx') -> OCREngine:
        # The manga and v6-small fallback checkpoints are ONNX assets.
        if lang in {'ja', 'ch', 'fallback'}:
            backend = 'onnx'
        device = resolve_device(settings.is_gpu_enabled(), backend)
        if backend.lower() == 'torch' and torch_available():
            from .ppocr.torch.engine import PPOCRv5TorchEngine
            device = resolve_device(settings.is_gpu_enabled(), 'onnx')
            engine = PPOCRv5TorchEngine()
            engine.initialize(lang=lang, device=device, use_text_lines=True)
        else:
            engine = PPOCRv5Engine()
            engine.initialize(lang=lang, device=device, use_text_lines=True)
        
        return engine
