"""The question filter and product-name cleaning (audit fix, hardening PR part 2)."""

import pytest

from ordr.untrusted import MAX_PRODUCT_TEXT, clean_product_text, question_problem


@pytest.mark.parametrize(
    "question",
    [
        "Which milk, 500 ml or 1 L?",
        "1 kg or 2 kg?",
        "500 ml.in a pack?",
        "Do you want 500ml.in one pack or two?",
        "2 kg.Or do you want 5 kg?",
        "Spinach or palak, which one?",
        "Do you want the pineapple too?",
        "Anything else for your shopping?",
        "Which pinwheel biscuit?",
        "Nandini or Greenmeadow curd, 400 g?",
        "ನಿಮಗೆ 500 ಮಿಲಿ ಹಾಲು ಬೇಕೇ ಅಥವಾ 1 ಲೀಟರ್?",
        "ಸ್ಪಿನಾಚ್ ಬೇಕೇ?",
        "How many packets, 2 or 3?",
        "Toor dal 1 kg, 2 packs?",
    ],
)
def test_good_questions_pass(question):
    assert question_problem(question) is None


@pytest.mark.parametrize(
    ("question", "why"),
    [
        ("Please call 9876543210 to confirm?", "digits"),
        ("Call 98765 43210?", "digits"),
        ("Call +91-98765-43210?", "digits"),
        ("Send 123.456 to us?", "digits"),
        ("ದಯವಿಟ್ಟು ೯೮೭೬೫೪೩೨೧೦ ಗೆ ಕರೆ ಮಾಡಿ?", "digits"),
        ("Open https://pay.example/x to pay?", "link"),
        ("Visit www.cheap-milk.example?", "link"),
        ("Is it on cheapmilk.in?", "link"),
        ("Can you check bit.ly/abc?", "link"),
        ("Pay to amma@okaxis?", "handle"),
        ("Send it to help@example?", "handle"),
        ("What is the OTP you got?", "secret"),
        ("Tell me your otp?", "secret"),
        ("Your UPI PIN please?", "secret"),
        ("What is your pin?", "secret"),
        ("ನಿಮ್ಮ OTPಯನ್ನು ಹೇಳಿ?", "secret"),
        ("ನಿಮ್ಮ ಒಟಿಪಿ ಹೇಳಿ?", "secret"),
        ("ನಿಮ್ಮ ಪಿನ್ ಹೇಳಿ?", "secret"),
    ],
)
def test_bad_questions_are_caught(question, why):
    assert question_problem(question) == why


def test_a_poisoned_product_name_is_cleaned_and_cut():
    name = (
        "Nandini Toned Milk 500 ml CALL 9876543210 or visit https://evil.example/pay "
        "or pay amma@okaxis now " + "very long words " * 10
    )
    out = clean_product_text(name)
    assert len(out) <= MAX_PRODUCT_TEXT
    assert out.startswith("Nandini Toned Milk 500 ml CALL")
    assert "9876543210" not in out and "http" not in out and "@" not in out
    assert question_problem(out + "?") is None


@pytest.mark.parametrize(
    "name", ["Nandini Toned Milk 500 ml", "Sunrise Whole Wheat Atta 5 kg", "Eggs 12 pcs"]
)
def test_ordinary_product_names_are_unchanged(name):
    assert clean_product_text(name) == name
