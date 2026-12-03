"""Every dataset the console serves, by id."""

from __future__ import annotations

from typing import TYPE_CHECKING

from lemely.reference_admin.datasets import (
    boundaries,
    catalogue,
    corpus_files,
    exam_dates,
    mark_schemes,
)

if TYPE_CHECKING:
    from lemely.reference_admin.types import Dataset, DatasetId

REGISTRY: dict[DatasetId, Dataset] = {
    boundaries.DATASET.id: boundaries.DATASET,
    exam_dates.DATASET.id: exam_dates.DATASET,
    catalogue.DATASET.id: catalogue.DATASET,
    mark_schemes.DATASET.id: mark_schemes.DATASET,
    corpus_files.DATASET.id: corpus_files.DATASET,
}
