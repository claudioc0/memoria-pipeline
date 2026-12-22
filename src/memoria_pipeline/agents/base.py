"""Laço comum dos agentes: pedir, validar com código, devolver os problemas ao modelo, repetir."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Generic, TypeVar

from ..llm import LLMProvider, LLMRequest
from ..state import Cost
from ..validators import Issue, blocking

T = TypeVar("T")


def read_text_tolerant(path: Path) -> str:
    """UTF-8 primeiro; arquivos convertidos de PDF no Windows costumam estar em cp1252."""
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


@dataclass
class Generation(Generic[T]):
    value: T | None
    issues: list[Issue]
    attempts: list[dict]
    cost: Cost

    @property
    def ok(self) -> bool:
        return self.value is not None and not blocking(self.issues)


def generate_validated(
    provider: LLMProvider,
    system: str,
    first_prompt: str,
    retry_prompt: Callable[[str, list[Issue]], str],
    parse: Callable[[str], T],
    validate: Callable[[T], list[Issue]],
    render: Callable[[T], str],
    max_attempts: int = 3,
) -> Generation[T]:
    """Cada tentativa é uma requisição nova (sem histórico): o rascunho e os problemas vão no próprio prompt."""
    cost, attempts = Cost(), []
    value: T | None = None
    issues: list[Issue] = []
    prompt = first_prompt
    for n in range(1, max_attempts + 1):
        resp = provider.complete(LLMRequest(system, prompt))
        cost.add(resp.cost())
        try:
            value = parse(resp.text)
            issues = validate(value)
        except ValueError as exc:
            issues = [Issue("formato", str(exc))]
        attempts.append(
            {"tentativa": n, "problemas": [i.line() for i in issues], "request_id": resp.request_id}
        )
        if not blocking(issues):
            break
        if value is not None:
            prompt = retry_prompt(render(value), issues)
    return Generation(value, issues, attempts, cost)
