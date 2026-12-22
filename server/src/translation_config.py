"""Pure builder for the translator recipe — no agora_agent import."""


def build_translation_instructions(target_lang: str) -> str:
    """The agent's V3 `instructions`: translate every user message into target_lang."""
    return (
        f"You are a translation assistant. Translate the user's message into "
        f"{target_lang}. Output only the translation, with no extra commentary, "
        f"quotation marks, or explanations."
    )
