from memoria_pipeline import BY_ID, STAGES, Kind, topological_order


def test_graph_is_acyclic_and_complete():
    order = topological_order()
    assert set(order) == {s.id for s in STAGES}
    pos = {s: i for i, s in enumerate(order)}
    for s in STAGES:
        assert all(pos[n] < pos[s.id] for n in s.needs)


def test_every_agent_stage_declares_validators_or_a_gate():
    # saída de LLM nunca segue sem checagem determinística ou sem decisão humana
    for s in STAGES:
        if s.kind == Kind.AGENT:
            assert s.validators or s.gate, s.id


def test_human_stages_are_gated():
    assert all(s.gate for s in STAGES if s.kind == Kind.HUMAN)


def test_per_chapter_stages_exist():
    assert {s.id for s in STAGES if s.per_chapter} >= {"cenas", "montagem", "render"}
    assert BY_ID["render"].needs == ("capitulo_gate",)
