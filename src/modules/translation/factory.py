from .llm.custom import CustomTranslation


class TranslationFactory:
    """Local clients are lightweight and hold no session between requests."""

    @staticmethod
    def create_engine(settings, source_lang: str, target_lang: str, translator_key: str):
        if translator_key != "Custom":
            raise ValueError(f"Unknown translator {translator_key!r}")
        engine = CustomTranslation()
        engine.initialize(settings, source_lang, target_lang)
        return engine
