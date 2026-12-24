import pytest

from memoria_pipeline import InvalidTransition, Status, VideoState, topological_order


@pytest.fixture
def state() -> VideoState:
    return VideoState.new("demo", "Tema de teste", topological_order())


def test_stage_without_gate_runs_to_done(state):
    state.start("narracao")
    state.finish("narracao")
    assert state.status_of("narracao") == Status.DONE
    assert state.stages["narracao"].attempts == 1


def test_gate_requires_decision_and_keeps_feedback(state):
    state.start("roteiro")
    state.finish("roteiro", needs_approval=True)
    assert state.status_of("roteiro") == Status.AWAITING_APPROVAL
    state.decide("roteiro", approve=False, note="gancho fraco, abrir em cena concreta")
    assert state.status_of("roteiro") == Status.REJECTED
    assert state.feedback_for("roteiro") == ["gancho fraco, abrir em cena concreta"]
    state.start("roteiro")  # nova tentativa com a nota
    state.finish("roteiro", needs_approval=True)
    state.decide("roteiro", approve=True)
    assert state.status_of("roteiro") == Status.APPROVED
    assert state.stages["roteiro"].attempts == 2


def test_invalid_transitions_are_rejected(state):
    with pytest.raises(InvalidTransition):
        state.finish("roteiro")  # pending → done
    state.start("roteiro")
    with pytest.raises(InvalidTransition):
        state.decide("roteiro", approve=True)  # ainda não está aguardando aprovação


def test_redo_invalidates_downstream(state):
    for s in ("narracao", "narracao_qa"):
        state.start(s)
        state.finish(s)
    state.start("narracao")  # refazer a narração
    assert state.status_of("narracao_qa") == Status.PENDING


def test_per_chapter_status_is_derived(state):
    for cap in ("01", "02"):
        state.start("render", cap)
    state.finish("render", "01")
    assert state.status_of("render") == Status.RUNNING
    state.finish("render", "02")
    assert state.status_of("render") == Status.DONE
    state.start("capitulo_gate", "01")
    state.finish("capitulo_gate", "01", needs_approval=True)
    state.start("capitulo_gate", "02")
    state.finish("capitulo_gate", "02", needs_approval=True)
    state.decide("capitulo_gate", True, item="01")
    assert state.status_of("capitulo_gate") == Status.AWAITING_APPROVAL
    state.decide("capitulo_gate", False, "legenda cortada", item="02")
    assert state.status_of("capitulo_gate") == Status.REJECTED
    assert state.feedback_for("capitulo_gate", "02") == ["legenda cortada"]


def test_persistence_roundtrip(state, tmp_path):
    state.start("roteiro")
    state.finish("roteiro", needs_approval=True, note="v1")
    path = tmp_path / "state.yaml"
    state.save(path)
    again = VideoState.load(path)
    assert again.status_of("roteiro") == Status.AWAITING_APPROVAL
    assert again.stages["roteiro"].note == "v1"
    assert again.order == state.order


def test_readers_never_see_a_half_written_state(tmp_path):
    """A API lê o estado enquanto o trabalho em segundo plano grava: a troca do arquivo tem de ser atômica."""
    import threading

    path = tmp_path / "state.yaml"
    st = VideoState.new("demo", "Tema", topological_order(), chapters=["01", "02"])
    st.save(path)
    errors, slugs, stop = [], set(), threading.Event()

    def read():
        while not stop.is_set():
            try:
                slugs.add(VideoState.load(path).slug)
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

    readers = [threading.Thread(target=read, daemon=True) for _ in range(2)]
    for t in readers:
        t.start()
    try:
        for _ in range(20):
            st.save(path)
    finally:  # se gravar falhar, os leitores param e o teste reprova em vez de travar
        stop.set()
        for t in readers:
            t.join(10)
    assert errors == []
    assert slugs == {"demo"}
    assert [p.name for p in tmp_path.iterdir()] == ["state.yaml"]
