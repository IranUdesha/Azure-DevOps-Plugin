import pytest

from phr_devops.core.naming import client_code, client_name, mentions_template, swap_template


@pytest.mark.parametrize("value", ["ril", "RIL", "PHR-RIL", "phr-ril", "Phr-Ril", "  ril  "])
def test_client_name_canonical(value):
    assert client_name(value) == "PHR-RIL"


def test_client_name_keeps_inner_hyphen_and_digits():
    assert client_name("abc-2") == "PHR-ABC-2"
    assert client_name("PHR-ZZTEST") == "PHR-ZZTEST"


@pytest.mark.parametrize("value", ["", "   ", "PHR-", "phr-", "-RIL", "PHR--RIL", "R IL", "RIL!",
                                   "PHR_RIL", "R\nIL", "RIL\nX", "ril/x", None])
def test_client_name_rejects_invalid(value):
    with pytest.raises(ValueError):
        client_name(value)


@pytest.mark.parametrize("value", ["PHR-RIL", "phr-ril", "ril", "RIL"])
def test_client_code(value):
    assert client_code(value) == "RIL"


def test_client_code_rejects_invalid():
    with pytest.raises(ValueError):
        client_code("PHR-")


# ------------------------------------------------- template code substitution
@pytest.mark.parametrize("text, expected", [
    ("PHR-ABC", "PHR-RIL"),
    ("ABC", "RIL"),
    ("ABC_DB", "RIL_DB"),
    ("db_ABC", "db_RIL"),
    ("src/ABC/x.cs", "src/RIL/x.cs"),
    ("ABC.sln", "RIL.sln"),
    ("ABC-2", "ABC-2"),  # another client code (PHR-ABC-2), not the template
    ("name: PHR-ABC (ABC)", "name: PHR-RIL (RIL)"),
    ("ABC ABC\nABC", "RIL RIL\nRIL"),
    ('"ABC"', '"RIL"'),
    (r"\PHR-ABC\ABC", r"\PHR-RIL\RIL"),
])
def test_swap_template_whole_tokens(text, expected):
    assert swap_template(text, "PHR-ABC", "PHR-RIL") == expected


@pytest.mark.parametrize("text", ["ABCD", "FABC", "ABC1", "1ABC", "PHR-ABCD", "XABCX", "abc", "Abc",
                                  "phr-abc", "", "nothing here"])
def test_swap_template_leaves_other_words_and_other_cases(text):
    assert swap_template(text, "PHR-ABC", "RIL") == text


@pytest.mark.parametrize("template, client", [("ABC", "ril"), ("phr-abc", "PHR-RIL"), ("PHR-ABC", "Ril")])
def test_swap_template_accepts_codes_and_names(template, client):
    assert swap_template("PHR-ABC/ABC", template, client) == "PHR-RIL/RIL"


def test_swap_template_same_code_is_identity():
    assert swap_template("PHR-ABC ABC", "ABC", "phr-abc") == "PHR-ABC ABC"


def test_swap_template_escapes_regex_and_handles_hyphen_codes():
    assert swap_template("PHR-AB-1 AB-1x AB-12", "PHR-AB-1", "ZZ") == "PHR-ZZ AB-1x AB-12"


@pytest.mark.parametrize("template, client", [("", "RIL"), ("ABC", ""), ("PHR-", "RIL"), ("ABC", "R IL"),
                                              (None, "RIL")])
def test_swap_template_rejects_invalid_codes(template, client):
    with pytest.raises(ValueError):
        swap_template("ABC", template, client)


def test_swap_template_needs_text():
    with pytest.raises(TypeError):
        swap_template(None, "ABC", "RIL")  # type: ignore[arg-type]


@pytest.mark.parametrize("text", ["PHR-ABC", "ABC", "src/ABC/x", "ABC_DB", "abc", "phr-abc.sln",
                                  "see Abc."])
def test_mentions_template_true(text):
    assert mentions_template(text, "PHR-ABC")


@pytest.mark.parametrize("text", ["ABCD", "FABC", "abc1", "PHR-ABCD", "", "README.md"])
def test_mentions_template_false(text):
    assert not mentions_template(text, "ABC")


def test_mentions_template_non_string_is_false():
    assert not mentions_template(None, "ABC")  # type: ignore[arg-type]
    assert not mentions_template(b"ABC", "ABC")  # type: ignore[arg-type]


# ------------------------------------------- hyphenated client codes (review fix)
from phr_devops.core.naming import is_template_token as _itt, swap_template as _sw


@pytest.mark.parametrize("text", ["PHR-ABC-UK", "PHR-XY-ABC", "ABC-2", "PHR-ABC-Developers", "XY-ABC"])
def test_hyphen_joined_codes_are_other_clients(text):
    assert _sw(text, "ABC", "RIL") == text
    assert not _itt(text, "ABC")


@pytest.mark.parametrize("text,expected", [
    ("PHR-ABC", "PHR-RIL"), ("PHR-ABC Developers", "PHR-RIL Developers"),
    (r"[Proj]\PHR-ABC Readers", r"[Proj]\PHR-RIL Readers"), ("ABC_DB", "RIL_DB"),
    ("src/ABC/x", "src/RIL/x"), ("ABC-", "RIL-"), ("PHR-ABC.", "PHR-RIL."),
])
def test_swap_still_replaces_real_template_tokens(text, expected):
    assert _sw(text, "PHR-ABC", "ril") == expected
    assert _itt(text, "ABC")
