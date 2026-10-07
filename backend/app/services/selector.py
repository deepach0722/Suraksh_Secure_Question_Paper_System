import random


def select_questions(questions, count):
    """Select exactly `count` existing questions randomly from the full bank.

    No question generation, rewriting, classification, or AI selection is used.
    The returned numbers are 1-based and remain in randomized order.
    """
    if count < 1:
        raise ValueError("Number of questions must be at least 1.")
    if count > len(questions):
        raise ValueError(
            f"Only {len(questions)} questions were detected in the uploaded file."
        )
    return random.sample(range(1, len(questions) + 1), count)
