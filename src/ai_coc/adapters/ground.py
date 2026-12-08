"""coc-vision's field model, which reads the home village battlefield off a frame.

For every cell of a grid a quarter of the frame's size it answers how sure it
is that the cell lies on the 50-tile map, that the game refuses a troop there,
and that a wall stands there; `parsers.ground` turns the first two into this
battle's lattice, the troop line and `draw`'s pointing grid. coc-vision owns the model, its training
and its data. The two files its export writes ship inside the package
(`weights/`), so the model always matches the code that reads it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
import logging
from pathlib import Path
import functools

import numpy as np
from pydantic import BaseModel, PrivateAttr
import onnxruntime as ort

from ai_coc.models import LatticeFit, FieldLabels
from ai_coc.parsers.ground import base_grid, fit_lattice
from ai_coc.adapters.detect import screen_input

if TYPE_CHECKING:
    from ai_coc.models import Lattice, BaseGrid, LatticeGap

logger = logging.getLogger(__name__)

WEIGHTS = Path(__file__).resolve().parents[1] / "weights"
MODEL_FILE = "field_v3.onnx"
LABELS_FILE = "field_v3.labels.json"


class GroundModel(BaseModel):
    """The field model and its label file."""

    labels: FieldLabels
    _session: ort.InferenceSession = PrivateAttr()

    @classmethod
    def load(cls, folder: Path) -> GroundModel | None:
        """The model kept in `folder`, or None when either of its two files is not there."""
        model_file, labels = folder / MODEL_FILE, folder / LABELS_FILE
        if not model_file.is_file() or not labels.is_file():
            return None
        model = cls(labels=FieldLabels.model_validate_json(labels.read_bytes()))
        model._session = ort.InferenceSession(str(model_file), providers=["CPUExecutionProvider"])
        logger.info("Loaded the field model %s: %s", model_file, ", ".join(model.labels.channels))
        return model

    def read(self, png: bytes) -> tuple[np.ndarray, np.ndarray]:
        """How sure the model is, cell by cell, that the map lies there and that the game refuses a troop there."""
        height, width = self.labels.image_size
        batch = screen_input(png, width, height)
        (logits,) = self._session.run(None, {self._session.get_inputs()[0].name: batch})
        planes = 1 / (1 + np.exp(-np.asarray(logits, np.float64)[0]))
        names = self.labels.channels
        return planes[names.index("playable")], planes[names.index("no_deploy")]


@functools.cache
def ground_model() -> GroundModel | None:
    """The field model shipped with the package, loaded once; None, said once, when its files are missing."""
    model = GroundModel.load(WEIGHTS)
    if model is None:
        logger.warning(
            "The field model is not in %s: home battles play their plan on the reference camera",
            WEIGHTS,
        )
    return model


def fit_field(png: bytes) -> LatticeFit:
    """This battle's lattice off the frame, with what the fit measured on the way; `no_model` without the model."""
    model = ground_model()
    return LatticeFit(found="no_model") if model is None else fit_lattice(model.read(png)[0])


def read_field(png: bytes) -> tuple[Lattice, np.ndarray] | LatticeGap:
    """This battle's lattice off the frame and the model's refused ground, or why the frame gives no lattice."""
    if (model := ground_model()) is None:
        return "no_model"
    playable, no_deploy = model.read(png)
    found = fit_lattice(playable).found
    return found if isinstance(found, str) else (found, no_deploy)


def read_grid(png: bytes) -> BaseGrid | None:
    """The pointing grid off the frame (`parsers.ground.base_grid`); None where no lattice fits or no refused ground reads."""
    field = read_field(png)
    return None if isinstance(field, str) else base_grid(field[1], field[0])


def read_refused(png: bytes) -> np.ndarray | None:
    """The model's refused ground off the frame, whether a lattice fits or not; None without the model."""
    model = ground_model()
    return None if model is None else model.read(png)[1]
