"""What `ai_coc detect` finds on a screen, and the model that finds it.

The one model today is coc-vision's unit classifier, run on the CPU through
onnxruntime over each card of the battle row (`card_groups`), cut at the box
coc-vision cut its real cards with; a detector that finds its own boxes is
meant to take its place behind the same command. coc-vision owns the model,
its training and its data; this side only reads the two files its export
writes, kept in `~/.ai_coc/models/` (`MODELS_DIR`).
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
from ai_coc.parsers.scout import card_groups

if TYPE_CHECKING:
    from pathlib import Path
    from collections.abc import Sequence

    from ai_coc.models import World

logger = logging.getLogger(__name__)

UNIT_MODEL = "coc-cards.onnx"
UNIT_LABELS = "coc-cards.labels.json"
# A battle card's box on the 1600x900 screen, 112 by 153: its centre plus or
# minus this much across, and these rows. The box coc-vision cut its real
# cards with, so a card the model was checked on and one read here are the
# same picture.
CARD_BOX_HALF_WIDTH = 56
CARD_BOX_TOP, CARD_BOX_BOTTOM = 735, 888

Box = tuple[int, int, int, int]


def card_box(centre: int) -> Box:
    """The box of the battle card whose centre `card_groups` read at `centre`."""
    return (
        centre - CARD_BOX_HALF_WIDTH,
        CARD_BOX_TOP,
        centre + CARD_BOX_HALF_WIDTH,
        CARD_BOX_BOTTOM,
    )


def crops(png: bytes, boxes: Sequence[Box], width: int, height: int) -> np.ndarray:
    """Each box cut out, resized with Pillow's bilinear filter as coc-vision resizes its real cards, as a `(boxes, 3, height, width)` float32 batch in 0 to 1; at least one box."""
    image = open_frame(png)
    cut = [
        np.asarray(image.crop(box).resize((width, height), Image.Resampling.BILINEAR), np.float32)
        for box in boxes
    ]
    return np.ascontiguousarray(np.stack(cut).transpose(0, 3, 1, 2)) / 255


class UnitModel(BaseModel):
    """The unit model and its label file: one logit per class, in the label file's order."""

    labels: ModelLabels
    _session: ort.InferenceSession = PrivateAttr()

    @classmethod
    def load(cls, folder: Path) -> UnitModel | None:
        """The model kept in `folder`, or None when either of its two files is not there."""
        model_file, labels = folder / UNIT_MODEL, folder / UNIT_LABELS
        if not model_file.is_file() or not labels.is_file():
            return None
        model = cls(labels=ModelLabels.model_validate_json(labels.read_bytes()))
        model._session = ort.InferenceSession(str(model_file), providers=["CPUExecutionProvider"])
        logger.info(
            "Loaded the unit model %s: %d classes, game %s",
            model_file,
            len(model.labels.classes),
            model.labels.game_version,
        )
        return model

    def detect(self, png: bytes, world: World | None) -> list[Detection]:
        """Every battle card on the frame, left to right, named as its best class among `world`'s, or both villages' for None.

        A card on screen can only be one of its own village's, so where the
        village is known the other's classes are left out before the best is
        taken. The score is the softmax over the classes kept. `card_groups`
        reads a row only on a battle or scout screen; on a village it can put
        boxes on the HUD's buttons, which score 0.04 to 0.09 over both
        villages' classes (`hud_day.png`) against 0.79 or more for a real card.
        """
        boxes = [card_box(centre) for group in card_groups(png) for centre in group]
        if not boxes:
            return []
        started = time.monotonic()
        batch = crops(png, boxes, self.labels.input.width, self.labels.input.height)
        logits = np.asarray(
            self._session.run(None, {self._session.get_inputs()[0].name: batch})[0]
        )
        kept = [
            index
            for index, one in enumerate(self.labels.classes)
            if world is None or one.world == world
        ]
        scores = logits[:, kept]
        shares = np.exp(scores - scores.max(axis=1, keepdims=True))
        shares /= shares.sum(axis=1, keepdims=True)
        logger.info(
            "Named %d card(s) among %d classes of %s in %.0f ms",
            len(boxes),
            len(kept),
            world or "both villages",
            (time.monotonic() - started) * 1000,
        )
        found: list[Detection] = []
        for box, row in zip(boxes, shares, strict=True):
            best = int(row.argmax())
            named = self.labels.classes[kept[best]]
            found.append(
                Detection(
                    box=box,
                    key=named.key,
                    en=named.en,
                    zh=named.zh,
                    world=named.world,
                    kind=named.kind,
                    score=round(float(row[best]), 4),
                )
            )
        return found
