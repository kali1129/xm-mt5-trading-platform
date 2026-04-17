"""Compatibility wrapper for the canonical feature pipeline module."""

from features.feature_pipeline import (
    FeaturePipeline,
    FeatureSchemaSnapshot,
    FeatureValidationIssue,
    FeatureValidationResult,
)

__all__ = [
    "FeaturePipeline",
    "FeatureSchemaSnapshot",
    "FeatureValidationIssue",
    "FeatureValidationResult",
]
