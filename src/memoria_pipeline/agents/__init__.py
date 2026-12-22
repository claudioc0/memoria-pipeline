"""Agentes: estágios que chamam um LLM, sempre atrás de validadores determinísticos."""

from __future__ import annotations

from ..adapters import Registry
from ..llm import LLMProvider
from .cenas import CenasAgent, MontagemAdapter, ScenesValidationFailed
from .fatos import FatosAgent, FatosValidationFailed
from .roteiro import RoteiroAgent, ValidationFailed


def agent_registry(provider: LLMProvider) -> Registry:
    """Adaptadores dos estágios de agente já implementados."""
    return {
        "fatos": FatosAgent(provider),
        "roteiro": RoteiroAgent(provider),
        "cenas": CenasAgent(provider),
        "montagem": MontagemAdapter(),
    }


__all__ = [
    "CenasAgent",
    "FatosAgent",
    "FatosValidationFailed",
    "MontagemAdapter",
    "RoteiroAgent",
    "ScenesValidationFailed",
    "ValidationFailed",
    "agent_registry",
]
