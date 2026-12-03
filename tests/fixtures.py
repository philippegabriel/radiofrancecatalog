"""Shared fixtures for job and database tests."""


def vector(texts: list[str]) -> list[list[float]]:
    """Return normalized vectors without loading a model."""
    return [[1.0] + [0.0] * 255 for _ in texts]
