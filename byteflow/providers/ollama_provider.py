"""
ByteFlow Ollama Provider
=========================
Wraps the Ollama Python client. Supports model aliases (q1, mb, l3, etc.)
and automatic model switching via voice commands.
"""
from __future__ import annotations


class OllamaProviderError(RuntimeError):
    """Actionable local-model failure without a raw service traceback."""


class OllamaProvider:
    def __init__(self, model: str = "llama3", num_predict: int = 2048):
        """
        model: full model name OR alias (q1, mb, l3, buddy, etc.)
        num_predict: max tokens per response
        """
        try:
            import ollama
        except ImportError as e:
            if getattr(e, "name", None) == "ollama":
                message = "OllamaProvider requires the 'ollama' package. Install it with: pip install ollama"
            else:
                message = "Ollama client could not initialize. Run byteflow doctor; check dependencies and proxy settings."
            raise ImportError(message) from None

        # Resolve alias → full model name
        from byteflow.model_registry import resolve_model
        self._ollama = ollama
        self.model = resolve_model(model)
        self.num_predict = num_predict

    def switch_model(self, model: str) -> str:
        """Switch to a different model. Returns the resolved model name."""
        from byteflow.model_registry import resolve_model
        self.model = resolve_model(model)
        return self.model

    def generate(self, prompt: str) -> str:
        try:
            response = self._ollama.chat(
                model=self.model,
                messages=[{"role": "user", "content": prompt}],
                options={"num_predict": self.num_predict},
            )
            text = response["message"]["content"]
            if not isinstance(text, str) or not text.strip():
                raise OllamaProviderError("Ollama returned no text. Try another prompt or model.")
            return text
        except OllamaProviderError:
            raise
        except (ConnectionError, TimeoutError, OSError):
            raise OllamaProviderError("Cannot reach Ollama. Start Ollama with ollama serve and run byteflow doctor.") from None
        except (KeyError, IndexError, TypeError):
            raise OllamaProviderError("Ollama returned an invalid response. Check its version and model.") from None
        except Exception as exc:
            code = getattr(exc, "status_code", None)
            if code == 404:
                raise OllamaProviderError(f"Model {self.model} is not installed. Run ollama pull {self.model} or select an installed model.") from None
            if isinstance(code, int):
                raise OllamaProviderError(f"Ollama request failed (HTTP {code}). Check the model and run byteflow doctor.") from None
            if exc.__class__.__module__.startswith("httpx"):
                raise OllamaProviderError("Ollama connection failed or timed out. Run byteflow doctor.") from None
            raise

    def list_local_models(self) -> list[str]:
        """List models currently installed in Ollama."""
        try:
            result = self._ollama.list()
            return [m.model for m in result.models]
        except Exception:
            return []

    def __repr__(self):
        return f"OllamaProvider(model={self.model!r})"
