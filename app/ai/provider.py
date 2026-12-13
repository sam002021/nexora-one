from abc import ABC, abstractmethod
from typing import Any, Dict, Optional
import httpx

from app.config import get_settings


class AIProvider(ABC):
    name: str = "base"

    @abstractmethod
    def generate(self, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
        """Return {'text': str, 'model': str, 'provider': str, 'error': Optional[str]}."""
        raise NotImplementedError


class GeminiProvider(AIProvider):
    name = "gemini"

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        settings = get_settings()
        self.api_key = api_key if api_key is not None else settings.GEMINI_API_KEY
        self.model = model or settings.GEMINI_MODEL
        self.timeout = settings.AI_TIMEOUT_SECONDS

    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_key.strip())

    def generate(self, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
        if not self.is_configured():
            return {
                "text": "",
                "model": self.model,
                "provider": self.name,
                "error": "GEMINI_API_KEY is not configured on the server.",
            }

        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={self.api_key}"
        )
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 1024},
        }
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, json=payload)
                resp.raise_for_status()
                data = resp.json()
            candidates = data.get("candidates", [])
            if not candidates:
                return {
                    "text": "",
                    "model": self.model,
                    "provider": self.name,
                    "error": "No response candidates returned by Gemini.",
                }
            parts = candidates[0].get("content", {}).get("parts", [])
            text = "".join(p.get("text", "") for p in parts).strip()
            return {"text": text, "model": self.model, "provider": self.name, "error": None}
        except Exception as exc:
            return {
                "text": "",
                "model": self.model,
                "provider": self.name,
                "error": f"Gemini API request failed: {str(exc)}",
            }
