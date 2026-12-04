import pytest

from phr_devops.core.naming import client_code, client_name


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
