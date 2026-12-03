"""What `ai_coc detect` finds on a screen, and the model that finds it.

The model is coc-vision's village detector, run on the CPU through
onnxruntime over the whole screen: it boxes every unit picture the game draws,
at any size and place (the battle card row, the army editor's cards and tiles,
the saved armies, the donation window, a chat request), every home village
building with its level range, and the bubbles the game floats over the map
(the boat's marker, the clock tower's, a full collector's), and names each
among its classes. Its export decodes inside the graph, peaks, the strongest
300 and no box overlapping a stronger one, so a picture comes back as one row
and nothing here suppresses duplicates. coc-vision owns the model, its
training and its data; this side only reads the two files its export writes,
kept in `data/models/` in the main checkout (`MODELS_DIR`).
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING
import logging

from PIL import Image
import numpy as np
from pydantic import BaseModel, PrivateAttr
import onnxruntime as ort

from ai_coc.models import Detection, ModelLabels
from ai_coc.parsers.frame import open_frame

if TYPE_CHECKING:
    from pathlib import Path

    from ai_coc.models import World

logger = logging.getLogger(__name__)

MODEL_FILE = "coc-village-v6c.onnx"
LABELS_FILE = "coc-village-v6c.labels.json"


def screen_input(png: bytes, width: int, height: int) -> np.ndarray:
    """The whole frame resized with Pillow's bilinear filter, as coc-vision resizes its screens, as a `(1, 3, height, width)` float32 batch in 0 to 1."""
    image = open_frame(png).resize((width, height), Image.Resampling.BILINEAR)
    return np.ascontiguousarray(np.asarray(image, np.float32).transpose(2, 0, 1)[None]) / 255


def reading_order(found: list[Detection]) -> list[Detection]:
    """Rows top to bottom, each left to right: a find joins the row above when its top is above the middle of that row's first box."""
    rows: list[list[Detection]] = []
    for one in sorted(found, key=lambda one: one.box[1]):
        if rows and one.box[1] < (rows[-1][0].box[1] + rows[-1][0].box[3]) / 2:
            rows[-1].append(one)
        else:
            rows.append([one])
    return [one for row in rows for one in sorted(row, key=lambda one: one.box[0])]


class VillageModel(BaseModel):
    """The village detector and its label file: boxes, how sure each is that a picture sits there, and one logit per class in the label file's order."""

    labels: ModelLabels
    _session: ort.InferenceSession = PrivateAttr()

    @classmethod
    def load(cls, folder: Path) -> VillageModel | None:
        """The model kept in `folder`, or None when either of its two files is not there."""
        model_file, labels = folder / MODEL_FILE, folder / LABELS_FILE
        if not model_file.is_file() or not labels.is_file():
            return None
        model = cls(labels=ModelLabels.model_validate_json(labels.read_bytes()))
        model._session = ort.InferenceSession(str(model_file), providers=["CPUExecutionProvider"])
        logger.info(
            "Loaded the village model %s: %d classes, game %s",
            model_file,
            len(model.labels.classes),
            model.labels.game_version,
        )
        return model

    def detect(self, png: bytes, world: World | None) -> list[Detection]:
        """Everything the model finds on the frame in reading order, named as its best class among `world`'s, or both villages' for None.

        A picture on screen can only be one of its own village's, so where the
        village is known the other's classes are left out before the best is
        taken. The score is the model's confidence that a picture is there
        times the softmax over the classes kept at the one named, and a find
        under the label file's `score_threshold` is not a picture.
        """
        started = time.monotonic()
        width, height = open_frame(png).size
        batch = screen_input(png, self.labels.input.width, self.labels.input.height)
        boxes, centres, logits = (
            np.asarray(out)[0]
            for out in self._session.run(None, {self._session.get_inputs()[0].name: batch})
        )
        live = centres > 0
        kept = [
            index
            for index, one in enumerate(self.labels.classes)
            if world is None or one.world == world
        ]
        scores = logits[live][:, kept]
        shares = np.exp(scores - scores.max(axis=1, keepdims=True))
        shares /= shares.sum(axis=1, keepdims=True)
        found: list[Detection] = []
        for box, row, centre in zip(boxes[live], shares, centres[live], strict=True):
            best = int(row.argmax())
            score = float(centre * row[best])
            if score < self.labels.output.score_threshold:
                continue
            named = self.labels.classes[kept[best]]
            left, top, right, bottom = (box * (width, height, width, height)).round().astype(int)
            found.append(
                Detection(
                    box=(int(left), int(top), int(right), int(bottom)),
                    key=named.key,
                    en=named.en,
                    zh=named.zh,
                    world=named.world,
                    kind=named.kind,
                    score=round(score, 4),
                )
            )
        logger.info(
            "Found %d picture(s) among %d classes of %s in %.0f ms",
            len(found),
            len(kept),
            world or "both villages",
            (time.monotonic() - started) * 1000,
        )
        return reading_order(found)
