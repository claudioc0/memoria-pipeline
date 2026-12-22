from pathlib import Path

import pytest

from memoria_pipeline import Status
from memoria_pipeline.legacy import import_video_yaml, normalize_status

FIX = Path(__file__).parent / "fixtures"


def test_clean_file_imports():
    st = import_video_yaml(FIX / "video.limpo.yaml")
    assert st.slug == "exemplo-limpo"
    assert st.status_of("roteiro") == Status.APPROVED
    assert st.status_of("render") == Status.PENDING
    assert st.climas == {1: "nostalgico", 2: "tenso"}


def test_file_with_unquoted_colons_and_control_chars_is_repaired():
    # o mesmo tipo de arquivo que o PyYAML rejeita ("mapping values are not allowed here")
    st = import_video_yaml(FIX / "video.quebrado.yaml")
    assert st.slug == "exemplo-quebrado"
    assert st.status_of("fatos") == Status.DONE
    assert st.status_of("montagem") == Status.RUNNING
    assert "cap 3" in st.stages["cenas"].note


def test_orphan_line_from_corrupted_file_is_ignored():
    # uma quebra de linha virou caractere de controle e a chave "narracao" sumiu: sobra texto sem chave
    st = import_video_yaml(FIX / "video.corrompido.yaml")
    assert st.slug == "exemplo-corrompido"
    assert st.status_of("roteiro") == Status.APPROVED
    assert st.status_of("imagens") == Status.DONE


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("feito", Status.DONE),
        ("aprovado", Status.APPROVED),
        ("pendente", Status.PENDING),
        ("aguardando usuário assistir", Status.AWAITING_APPROVAL),
        ("em andamento  # cap 2", Status.RUNNING),
        ("24/11: final pronto, 16:14, aguarda publicar", Status.DONE),
        ({"01": "feito", "02": "feito"}, Status.DONE),
        ({"01": "feito", "02": "pendente"}, Status.RUNNING),
    ],
)
def test_normalize_status(raw, expected):
    assert normalize_status(raw)[0] == expected
