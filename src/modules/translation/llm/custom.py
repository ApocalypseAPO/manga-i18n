"""Chat completions served on this computer, without proxy or redirect forwarding."""
from urllib.parse import urlsplit, urlunsplit

import requests

from .base import BaseLLMTranslation


def local_base_url(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Missing local URL")
    parts = urlsplit(value.strip())
    hosts = {"localhost": "127.0.0.1", "127.0.0.1": "127.0.0.1", "::1": "[::1]"}
    if (parts.scheme not in {"http", "https"} or parts.hostname not in hosts
            or parts.username is not None or parts.query or parts.fragment or parts.port == 0):
        raise ValueError("Expected a local model URL such as http://127.0.0.1:1234/v1")
    host = hosts[parts.hostname]
    if parts.port is not None:
        host += f":{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path.rstrip("/"), "", ""))


class CustomTranslation(BaseLLMTranslation):
    def initialize(self, settings, source_lang, target_lang, **kwargs):
        super().initialize(settings, source_lang, target_lang, **kwargs)
        options = settings.get_llm_settings()
        self.api_base_url = local_base_url(options["api_url"])
        self.model = options["model"].strip()
        if not self.model:
            raise ValueError("Select a local model in Settings > LLMs.")
        self.timeout = 120

    def _perform_translation(self, user_prompt, system_prompt, image):
        content = user_prompt
        if self.img_as_llm_input and image is not None:
            encoded, mime = self.encode_image(image)
            content = [
                {"type": "text", "text": user_prompt},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}},
            ]
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content},
            ],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        with requests.Session() as session:
            session.trust_env = False
            response = session.post(
                f"{self.api_base_url}/chat/completions", json=payload,
                timeout=self.timeout, allow_redirects=False,
            )
            response.raise_for_status()
            if not 200 <= response.status_code < 300:
                raise RuntimeError("Local translation service returned a redirect.")
            return response.json()["choices"][0]["message"]["content"]
