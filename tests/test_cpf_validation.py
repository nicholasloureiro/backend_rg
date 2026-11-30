"""
Unit tests for the CPF validation utility.

CPF is the Brazilian individual taxpayer ID. The algorithm has two check
digits computed via weighted sums of the preceding digits.
"""
import pytest

from accounts.utils import (
    format_cpf,
    is_placeholder_cpf,
    normalize_cpf,
    validate_cpf,
)


class TestValidateCPF:
    @pytest.mark.parametrize("cpf", [
        "52998224725",  # real-world valid example
        "12345678909",  # valid test CPF
        "11144477735",  # valid test CPF
    ])
    def test_valid_cpfs_pass(self, cpf):
        assert validate_cpf(cpf) is True

    @pytest.mark.parametrize("cpf", [
        "00000000000",
        "11111111111",
        "99999999999",
    ])
    def test_all_same_digits_rejected(self, cpf):
        """CPFs with all identical digits are a well-known invalid pattern."""
        assert validate_cpf(cpf) is False

    @pytest.mark.parametrize("cpf", [
        "12345678900",  # wrong check digits
        "52998224724",  # valid except last digit
    ])
    def test_invalid_check_digits_rejected(self, cpf):
        assert validate_cpf(cpf) is False

    @pytest.mark.parametrize("cpf", [
        "",
        "123",
        "1234567890",   # 10 digits
        "123456789012", # 12 digits
    ])
    def test_wrong_length_rejected(self, cpf):
        assert validate_cpf(cpf) is False

    def test_none_rejected(self):
        assert validate_cpf(None) is False


class TestNormalizeCPF:
    """Given a CPF as typed, pasted or sent as a JSON number
    When it is normalized
    Then only its 11 digits remain and nothing raises
    """

    @pytest.mark.parametrize("raw, expected", [
        ("529.982.247-25", "52998224725"),
        (" 529 982 247/25 ", "52998224725"),
        ("52998224725", "52998224725"),
        (52998224725, "52998224725"),
        # JSON number loses the leading zero of the CPF
        (1234567890, "01234567890"),
        (None, ""),
        ("", ""),
        ("abc", ""),
        (True, ""),
        (["52998224725"], ""),
        ({"cpf": "52998224725"}, ""),
        (5.5, ""),
    ])
    def test_normalize(self, raw, expected):
        assert normalize_cpf(raw) == expected

    @pytest.mark.parametrize("raw", [
        "529.982.247-25",
        " 529.982.247-25 ",
        52998224725,
    ])
    def test_validate_normalizes_internally(self, raw):
        assert validate_cpf(raw) is True

    @pytest.mark.parametrize("raw", [
        "abc",
        "CRIANCA-0123456789AB",
        "INFANT-0123456789AB",
        ["52998224725"],
        {"cpf": 1},
        object(),
        True,
        0,
        -52998224725,
        5.5,
    ])
    def test_validate_never_raises(self, raw):
        assert validate_cpf(raw) is False


class TestPlaceholderCPF:
    @pytest.mark.parametrize("raw", [
        "CRIANCA-0A1B2C3D4E5F",
        "INFANT-0A1B2C3D4E5F",
        " crianca-0a1b2c3d4e5f",
    ])
    def test_both_prefixes_are_placeholders(self, raw):
        assert is_placeholder_cpf(raw) is True

    @pytest.mark.parametrize("raw", [None, "", "52998224725", 52998224725, ["CRIANCA-1"]])
    def test_real_or_missing_cpf_is_not_placeholder(self, raw):
        assert is_placeholder_cpf(raw) is False

    def test_format(self):
        assert format_cpf("52998224725") == "529.982.247-25"
        assert format_cpf("123") == ""
