"""coc-vision's field models, one a village, which read its battlefield off a frame.

For every cell of a grid a quarter of the frame's size each answers how sure
it is that the cell lies on the map (the home village's 50 tiles, the builder
base's 34), that the game refuses a troop there, and that a wall stands there;
`parsers.ground` turns the first two into this battle's lattice, the troop
line and `draw`'s pointing grid. coc-vision owns the models, their training
and their data. The two files each export writes ship inside the package
(`weights/`), so a model always matches the code that reads it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
import logging
from pathlib import Path
import functools

import numpy as np
from pydantic import BaseModel, PrivateAttr
import onnxruntime as ort

from ai_coc.models import World, LatticeFit, FieldLabels
from ai_coc.parsers.ground import base_grid, fit_lattice
from ai_coc.adapters.detect import screen_input

if TYPE_CHECKING:
    from ai_coc.models import Lattice, BaseGrid, LatticeGap

logger = logging.getLogger(__name__)

WEIGHTS = Path(__file__).resolve().parents[1] / "weights"
# Each village's model, as its export names it, and the plane it marks the map on.
MODELS: dict[World, str] = {"day": "field_v3", "night": "field_night_v1"}
MAP_PLANES: dict[World, str] = {"day": "playable", "night": "inner_ground"}
# What a battle plays where its village's model is missing.
WITHOUT_MODEL: dict[World, str] = {
    "day": "home battles play their plan on the reference camera",
    "night": "builder base battles play their preset flank",
}


class GroundModel(BaseModel):
    """A village's field model and its label file."""

    world: World
    labels: FieldLabels
    _session: ort.InferenceSession = PrivateAttr()

    @classmethod
    def load(cls, folder: Path, world: World = "day") -> GroundModel | None:
        """`world`'s model kept in `folder`, or None when either of its two files is not there."""
        model_file = folder / f"{MODELS[world]}.onnx"
        labels = folder / f"{MODELS[world]}.labels.json"
        if not model_file.is_file() or not labels.is_file():
            return None
        model = cls(world=world, labels=FieldLabels.model_validate_json(labels.read_bytes()))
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
        return planes[names.index(MAP_PLANES[self.world])], planes[names.index("no_deploy")]


@functools.cache
def ground_model(world: World = "day") -> GroundModel | None:
    """`world`'s field model shipped with the package, loaded once; None, said once, when its files are missing."""
    model = GroundModel.load(WEIGHTS, world)
    if model is None:
        logger.warning("The %s field model is not in %s: %s", world, WEIGHTS, WITHOUT_MODEL[world])
    return model


def fit_field(png: bytes, world: World = "day") -> LatticeFit:
    """This battle's lattice of `world`'s map off the frame, with what the fit measured on the way; `no_model` without the model."""
    model = ground_model(world)
    return (
        LatticeFit(found="no_model") if model is None else fit_lattice(model.read(png)[0], world)
    )


def read_field(png: bytes, world: World = "day") -> tuple[Lattice, np.ndarray] | LatticeGap:
    """This battle's lattice of `world`'s map off the frame and the model's refused ground, or why the frame gives no lattice."""
    if (model := ground_model(world)) is None:
        return "no_model"
    on_map, no_deploy = model.read(png)
    found = fit_lattice(on_map, world).found
    return found if isinstance(found, str) else (found, no_deploy)


def read_grid(png: bytes) -> BaseGrid | None:
    """The pointing grid off the frame (`parsers.ground.base_grid`); None where no lattice fits or no refused ground reads."""
    field = read_field(png)
    return None if isinstance(field, str) else base_grid(field[1], field[0])


def read_refused(png: bytes) -> np.ndarray | None:
    """The model's refused ground off the frame, whether a lattice fits or not; None without the model."""
    model = ground_model()
    return None if model is None else model.read(png)[1]
