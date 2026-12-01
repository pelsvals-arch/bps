"""Baseline models, features and trainer."""

from __future__ import annotations

from typing import TYPE_CHECKING

__all__ = ["build_features", "EloRating", "GlickoRating", "ModelRun", "Trainer"]

if TYPE_CHECKING:
    from .baseline import EloRating, GlickoRating
    from .features import build_features
    from .trainer import ModelRun, Trainer


def __getattr__(name: str):
    if name in {"EloRating", "GlickoRating"}:
        from .baseline import EloRating, GlickoRating

        return {"EloRating": EloRating, "GlickoRating": GlickoRating}[name]
    if name == "build_features":
        from .features import build_features

        return build_features
    if name in {"ModelRun", "Trainer"}:
        from .trainer import ModelRun, Trainer

        return {"ModelRun": ModelRun, "Trainer": Trainer}[name]
    raise AttributeError(name)
