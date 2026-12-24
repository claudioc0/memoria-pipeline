"""Agentes: estágios que chamam um LLM, sempre atrás de validadores determinísticos."""

from __future__ import annotations

from ..adapters import Registry
from ..critic import VisualCritic
from ..embeddings import RetrieverFactory
from ..llm import LLMProvider
from ..rag import BM25
from .cenas import (
    CenasAgent,
    MontagemAdapter,
    ScenesValidationFailed,
    VisualReviewFailed,
    hyperframes_check,
)
from .fatos import FatosAgent, FatosValidationFailed
from .imagens_prompts import ImagePromptsAgent, ImagePromptsFailed
from .roteiro import RoteiroAgent, ValidationFailed


def agent_registry(
    provider: LLMProvider, visual_review: bool = False, retriever: RetrieverFactory = BM25
) -> Registry:
    """Adaptadores dos estágios de agente já implementados.

    `visual_review=True` liga o crítico visual na montagem (renderiza quadros e custa chamadas com imagem).
    `retriever` é o recuperador do agente de fatos em dossiês longos.
    """
    cenas = CenasAgent(provider)
    montagem = (
        MontagemAdapter(hyperframes_check, VisualCritic(provider), cenas)
        if visual_review
        else MontagemAdapter()
    )
    return {
        "fatos": FatosAgent(provider, retriever=retriever),
        "imagens_prompts": ImagePromptsAgent(provider),
        "roteiro": RoteiroAgent(provider),
        "cenas": cenas,
        "montagem": montagem,
    }


__all__ = [
    "CenasAgent",
    "FatosAgent",
    "FatosValidationFailed",
    "ImagePromptsAgent",
    "ImagePromptsFailed",
    "MontagemAdapter",
    "RoteiroAgent",
    "ScenesValidationFailed",
    "ValidationFailed",
    "VisualReviewFailed",
    "agent_registry",
]
