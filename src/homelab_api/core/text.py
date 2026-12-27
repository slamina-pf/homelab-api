"""Text input every module can store."""

from pydantic import AfterValidator


def _no_nul(value: str) -> str:
    # PostgreSQL text can't hold U+0000; without this the INSERT fails with a 500.
    if "\x00" in value:
        raise ValueError("Text can't contain the NUL character")
    return value


# Add to the ``Annotated`` type of every free-text field:
# ``Annotated[str, StringConstraints(max_length=80), NO_NUL]``.
NO_NUL = AfterValidator(_no_nul)
