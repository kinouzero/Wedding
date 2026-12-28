import json
import re


def validate(entries):
    challenges = {}
    for key, label in entries:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", key) or key in challenges:
            raise ValueError(f"Invalid or duplicate challenge ID: {key}")
        if not isinstance(label, str) or not 1 <= len(label.strip()) <= 100:
            raise ValueError(f"Expected a label of 1–100 characters for {key}")
        challenges[key] = label.strip()
    return challenges


def load_challenges(path):
    challenges = json.loads(
        path.read_text(encoding="utf-8"), object_pairs_hook=validate
    )
    if not isinstance(challenges, dict):
        raise TypeError("Expected an object mapping challenge IDs to labels")
    return challenges
