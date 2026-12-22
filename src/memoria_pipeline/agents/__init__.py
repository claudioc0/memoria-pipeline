"""Agentes: estágios que chamam um LLM, sempre atrás de validadores determinísticos."""

from __future__ import annotations

from ..adapters import Registry
from ..llm import LLMProvider
from .fatos import FatosAgent, FatosValidationFailed
from .roteiro import RoteiroAgent, ValidationFailed


def agent_registry(provider: LLMProvider) -> Registry:
    """Adaptadores dos estágios de agente já implementados."""
    return {"fatos": FatosAgent(provider), "roteiro": RoteiroAgent(provider)}


__all__ = ["FatosAgent", "FatosValidationFailed", "RoteiroAgent", "ValidationFailed", "agent_registry"]
