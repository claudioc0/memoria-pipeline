import pytest

from memoria_pipeline.numeros import check_numbers, fact_values, spoken_numbers
from memoria_pipeline.validators import Paragraph


def vals(text):
    return [s.value for s in spoken_numbers(text)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("mil novecentos e setenta e sete", [1977]),
        ("em dois mil e onze", [2011]),
        ("dois mil e vinte e um", [2021]),
        ("vinte e sete de julho", [27]),
        ("duzentos e trinta vírgula um milhões de reais", [230_100_000]),
        ("dezenove vírgula sete por cento", [19.7]),
        ("trezentos e treze vírgula sete por cento", [313.7]),
        ("quatrocentos milhões", [400_000_000]),
        ("cinco jardineiras, cada uma com vinte e quatro lugares", [5, 1, 24]),
        ("sessenta e seis ônibus e vinte e nove urbanos", [66, 29]),
        ("cem por cento", [100]),
        ("mil e quinhentos", [1500]),
        ("mais de oitocentos veículos", [800]),
    ],
)
def test_spoken_numbers(text, expected):
    assert vals(text) == expected


def test_fact_values_digits_words_and_scale():
    v = fact_values("vendida por R$ 400 milhões em 2011, com 19,7% e 1.234 itens e cinco jardineiras")
    assert {400, 400_000_000, 2011, 19.7, 1234, 5} <= v


def para(text, ch=1):
    return Paragraph(ch, text, ())


FACTS = "Em 1948 saiu a foto. Em 1951 chegou a Dutra. Vendida em 2011 por R$ 400 milhões. 66 ônibus novos."


def codes(issues):
    return [(i.code, i.severity) for i in issues]


def test_numbers_in_facts_pass_and_abbreviated_year_is_accepted():
    ok = para(
        "Em mil novecentos e quarenta e oito, saiu a foto. Em cinquenta e um, a Dutra. Eram sessenta e seis ônibus."
    )
    assert check_numbers([ok], FACTS) == []


def test_derived_number_is_a_warning_with_the_derivation():
    got = check_numbers([para("Três anos depois, chegou a Dutra.")], FACTS)
    assert codes(got) == [("numero-derivado", "warning")] and "1951 − 1948" in got[0].message


def test_wrong_arithmetic_and_invented_numbers_are_errors():
    assert codes(check_numbers([para("Cinco anos depois, chegou a Dutra.")], FACTS)) == [("numero", "error")]
    assert codes(check_numbers([para("Setenta e seis ônibus novos.")], FACTS)) == [("numero", "error")]
    # 5 consta nos fatos, mas como contagem de veículos, não como duração
    assert codes(check_numbers([para("Cinco anos depois.")], FACTS + " Eram 5 jardineiras.")) == [
        ("numero", "error")
    ]
    assert codes(check_numbers([para("Eram setecentos ônibus.")], FACTS)) == [("numero", "error")]


def test_small_counts_are_ignored_unless_they_are_durations():
    assert check_numbers([para("Havia duas versões e quatro donos.")], FACTS) == []
    assert codes(check_numbers([para("Durou dois anos.")], FACTS)) == [("numero", "error")]


def test_rounding_is_a_warning_and_year_pairs_win_over_noise():
    facts = "lucro de R$ 6.805 mil. Vendida em 2011. Comprada em 1977. Eram 37 ônibus e 3 vans."
    got = check_numbers(
        [para("O lucro foi de seis vírgula oito milhões."), para("Por trinta e quatro anos.")], facts
    )
    assert codes(got) == [("numero-arredondado", "warning"), ("numero-derivado", "warning")]
    assert "2011 − 1977" in got[1].message
    assert codes(check_numbers([para("Em mil novecentos e noventa e seis.")], facts)) == [
        ("numero", "error")
    ]  # ano não arredonda


def test_duration_from_facts_is_accepted():
    assert (
        check_numbers([para("A frota tinha dezesseis anos de idade média.")], "idade média de 16 anos") == []
    )
