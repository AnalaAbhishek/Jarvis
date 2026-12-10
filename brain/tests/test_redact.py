from jarvis_brain.security.redact import redact, redact_obj, verhoeff_check_digit


def test_api_keys_and_tokens():
    t = "key sk-ant-api03-abcdefghijklmnopqrstuvwx and AKIAIOSFODNN7EXAMPLE and ghp_" + "a" * 36  # fake secret for the test; leakcheck: allow
    r = redact(t)
    assert "sk-ant" not in r.text and "AKIA" not in r.text and "ghp_" not in r.text
    assert {"api_key", "aws_key", "github_token"} <= set(r.kinds)


def test_password_phrases():
    r = redact("my password is hunter2 ok")
    assert "hunter2" not in r.text and r.found


def test_card_only_with_valid_luhn():
    assert "[REDACTED:card]" in redact("card 4111 1111 1111 1111 thanks").text
    assert "[REDACTED:card]" not in redact("order 1234 5678 9012 3456").text


def test_indian_ids():
    payload = "23456789012"
    aadhaar = payload + verhoeff_check_digit(payload)
    spaced = f"{aadhaar[:4]} {aadhaar[4:8]} {aadhaar[8:]}"
    assert "[REDACTED:aadhaar]" in redact(f"aadhaar {spaced}").text
    assert "[REDACTED:aadhaar]" not in redact("ref 2345 6789 0123").text  # fails the checksum
    assert "[REDACTED:pan]" in redact("PAN ABCDE1234F").text


def test_pii_is_opt_in():
    assert "a@example.com" in redact("mail a@example.com").text
    assert "a@example.com" not in redact("mail a@example.com", pii=True).text


def test_private_key_block():
    pem = "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----"  # fake secret for the test; leakcheck: allow
    assert "abc" not in redact(pem).text


def test_nested_objects():
    out = redact_obj({"a": ["password: xyz"], "n": 5})
    assert "xyz" not in str(out) and out["n"] == 5


def test_plain_text_untouched():
    assert redact("open Safari and play music").text == "open Safari and play music"
