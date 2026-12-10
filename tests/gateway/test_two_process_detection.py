"""Two-process fast emotion detection: word-boundary matching must not fire on
technical messages (N set) and must still catch true frustration (P set)."""

from gateway.two_process_architecture import FastEmotionDetector

# Technical/ops messages: NONE may trigger a non-neutral emotion.
NEGATIVE_MESSAGES = [
    "когда будет готов отчёт",
    "токен обновлён, перезайди",
    "invoke tool for this task",
    "пока не запускал проверку",
    "окно терминала закрыто",
    "try again in five minutes",
    "the job is still running",
    "run the test again later",
    "invoke the skill again",
    "покажи окно логов",
    "window invoke not found",
    "still not reproducible",
]

# True frustration messages: ALL must trigger.
POSITIVE_MESSAGES = [
    "ничего не работает",
    "опять всё сломалось",
    "снова та же ошибка",
]


def test_technical_messages_do_not_trigger():
    detector = FastEmotionDetector()
    for message in NEGATIVE_MESSAGES:
        result = detector.detect(message)
        assert result["dominant"] == "neutral", (
            f"false positive on {message!r}: {result['emotions']}"
        )


def test_true_frustration_still_detected():
    detector = FastEmotionDetector()
    for message in POSITIVE_MESSAGES:
        result = detector.detect(message)
        assert result["dominant"] == "frustration", (
            f"missed frustration in {message!r}: {result['emotions']}"
        )
        assert result["emotions"]["frustration"] > 0


def test_substring_fragments_do_not_match():
    """Boundary regressions: fragments of technical words must not match."""
    detector = FastEmotionDetector()
    for message in ("когданибудь", "окностройка", "покатест"):
        assert detector.detect(message)["dominant"] == "neutral", message
