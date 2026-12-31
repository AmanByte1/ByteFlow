"""Synchronous providers used by Agent; Ollama remains the default."""
from .ollama_provider import OllamaProvider
from .nvidia_provider import NVIDIAProvider


def create_provider(name="ollama", model=None):
    if name == "ollama":
        return OllamaProvider(model=model or "llama3")
    if name == "nvidia":
        return NVIDIAProvider(model=model)
    raise ValueError("Unknown provider; select ollama or nvidia")
