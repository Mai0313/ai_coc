"""`ai_coc detect`: the boxes and crops the unit model takes, the village its answer is kept to, the report and its picture.

No test loads the model, which coc-vision owns and which lives outside the
repository: a stub stands in for the onnxruntime session.
"""

from __future__ import annotations

import io
from types import SimpleNamespace
from typing import TYPE_CHECKING, get_args
from pathlib import Path

from PIL import Image
import numpy as np
import pytest

from ai_coc import commands
from ai_coc.models import FrameLog, ModelLabels, DetectOutcome
from ai_coc.drawing import draw_detections
from ai_coc.parsers.scout import card_groups
from ai_coc.adapters.detect import UNIT_MODEL, UNIT_LABELS, UnitModel, crops, card_box

if TYPE_CHECKING:
    from collections.abc import Sequence

FRAMES = Path(__file__).parent / "frames"
# A home village battle before its first drop, loot panel and all, and a
# builder base one, which draws none.
DAY = FRAMES / "battle_flat_reference.png"
NIGHT = FRAMES / "night_flat_reference.png"
LABELS = ModelLabels.model_validate({
    "game_version": "19.32.4",
    "input": {"layout": "NCHW", "height": 176, "width": 128},
    "classes": [
        {
            "key": "day/Barbarian",
            "en": "Barbarian",
            "zh": "野蠻人",
            "world": "day",
            "kind": "troops",
        },
        {
            "key": "day/Rage Spell",
            "en": "Rage Spell",
            "zh": "狂暴法術",
            "world": "day",
            "kind": "spells",
        },
        {
            "key": "night/Raged Barbarian",
            "en": "Raged Barbarian",
            "zh": "狂暴野蠻人",
            "world": "night",
            "kind": "troops",
        },
    ],
})


class StubSession:
    """Answers the same logits for every picture it is fed, and keeps each batch."""

    def __init__(self, logits: Sequence[float]) -> None:
        self.logits = np.array(logits, np.float32)
        self.fed: list[np.ndarray] = []

    def get_inputs(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="input")]

    def run(self, _outputs: None, feed: dict[str, np.ndarray]) -> list[np.ndarray]:
        self.fed.append(feed["input"])
        return [np.tile(self.logits, (len(feed["input"]), 1))]


def _model(logits: Sequence[float]) -> tuple[UnitModel, StubSession]:
    model = UnitModel(labels=LABELS)
    session = StubSession(logits)
    model._session = session
    return model, session


def _centres(png: bytes) -> list[int]:
    return [centre for group in card_groups(png) for centre in group]


def test_a_card_is_the_contracts_box_at_its_centre_resized_and_scaled() -> None:
    """The box coc-vision cut its cards with: the centre plus or minus 56 across, rows 735 to 888."""
    png = DAY.read_bytes()
    boxes = [card_box(centre) for centre in _centres(png)]
    assert boxes[0] == (_centres(png)[0] - 56, 735, _centres(png)[0] + 56, 888)
    batch = crops(png, boxes, 128, 176)
    assert batch.shape == (len(boxes), 3, 176, 128)
    assert batch.dtype == np.float32
    assert batch.min() >= 0.0
    assert batch.max() <= 1.0
    with Image.open(DAY) as frame:
        first = frame.convert("RGB").crop(boxes[0]).resize((128, 176), Image.Resampling.BILINEAR)
    np.testing.assert_allclose(batch[0], np.asarray(first, np.float32).transpose(2, 0, 1) / 255)


def test_a_card_is_named_among_its_own_villages_classes_alone() -> None:
    """The builder base class has the highest logit, so only the village held to keeps it out."""
    model, session = _model([1.0, 0.0, 5.0])
    png = DAY.read_bytes()
    day = model.detect(png, "day")
    assert [one.box for one in day] == [card_box(centre) for centre in _centres(png)]
    assert len(session.fed[0]) == len(day)
    assert (day[0].en, day[0].score) == ("Barbarian", pytest.approx(np.e / (np.e + 1), abs=1e-4))
    night = model.detect(png, "night")
    assert (night[0].en, night[0].score) == ("Raged Barbarian", 1.0)
    assert model.detect(png, None)[0].en == "Raged Barbarian"


def test_a_frame_without_a_card_row_runs_nothing() -> None:
    model, session = _model([1.0, 0.0, 5.0])
    assert model.detect((FRAMES / "home_storages.png").read_bytes(), "day") == []
    assert session.fed == []


def test_either_file_missing_is_no_model(tmp_path: Path) -> None:
    (tmp_path / UNIT_LABELS).write_text(LABELS.model_dump_json(), encoding="utf-8")
    assert UnitModel.load(tmp_path) is None
    (tmp_path / UNIT_LABELS).unlink()
    (tmp_path / UNIT_MODEL).write_bytes(b"")
    assert UnitModel.load(tmp_path) is None


@pytest.fixture
def stubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    model, _ = _model([3.0, 0.0, 1.0])
    monkeypatch.setattr(UnitModel, "load", lambda _folder: model)


@pytest.mark.usefixtures("stubbed")
def test_the_loot_panel_keeps_the_home_village_and_its_absence_keeps_both(tmp_path: Path) -> None:
    frames = FrameLog(directory=tmp_path / "frames")
    day = commands.detect(DAY, None, frames)
    assert (day.outcome, day.world) == ("detected", "day")
    # A count is read only on a card that shows one, as the attack loop reads it.
    assert any(one.count for one in day.found)
    night = commands.detect(NIGHT, None, frames)
    assert night.world is None
    assert {one.world for one in night.found} == {"day"}
    assert commands.detect(NIGHT, "night", frames).world == "night"


@pytest.mark.usefixtures("stubbed")
def test_the_text_leads_with_the_picture_and_gives_one_line_per_find(tmp_path: Path) -> None:
    frames = FrameLog(directory=tmp_path / "frames")
    report = commands.detect(DAY, None, frames)
    shown = commands.detect_text(report).splitlines()
    assert shown[:3] == [
        str(frames.directory / "annotated.png"),
        f"畫面 {DAY.resolve()}",
        "只認日世界的",
    ]
    lines = shown[4:]
    assert len(lines) == len(report.found)
    assert lines[0].startswith(f"{list(report.found[0].box)} 野蠻人 部隊 ")
    both = commands.detect(NIGHT, None, frames)
    assert (
        commands
        .detect_text(both)
        .splitlines()[4]
        .startswith(f"{list(both.found[0].box)} 野蠻人 日世界部隊 ")
    )


@pytest.mark.usefixtures("stubbed")
def test_the_picture_is_the_frame_with_every_box_drawn(tmp_path: Path) -> None:
    report = commands.detect(DAY, None, FrameLog(directory=tmp_path / "frames"))
    assert report.annotated is not None
    with Image.open(report.annotated) as drawn, Image.open(DAY) as frame:
        assert drawn.size == frame.size
        left, top, _right, _bottom = report.found[0].box
        assert drawn.getpixel((left, top + 70)) != frame.convert("RGB").getpixel((left, top + 70))
        # Nothing is drawn far from the boxes.
        assert drawn.getpixel((800, 300)) == frame.convert("RGB").getpixel((800, 300))


def test_nothing_found_draws_the_frame_as_it_is() -> None:
    with (
        Image.open(io.BytesIO(draw_detections(DAY.read_bytes(), []))) as drawn,
        Image.open(DAY) as frame,
    ):
        assert drawn.tobytes() == frame.convert("RGB").tobytes()


@pytest.mark.usefixtures("stubbed")
def test_without_a_frame_it_keeps_the_screen_it_captured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    screen = SimpleNamespace(
        display_for=lambda _package: None, screenshot=lambda *_: DAY.read_bytes()
    )
    monkeypatch.setattr(commands, "_attached", lambda _frames: screen)
    frames = FrameLog(directory=tmp_path / "frames")
    report = commands.detect(None, None, frames)
    assert report.frame == frames.directory / "screen.png"
    assert report.frame.read_bytes() == DAY.read_bytes()
    assert report.world == "day"


def test_a_missing_model_or_frame_finds_nothing_and_says_so(tmp_path: Path) -> None:
    frames = FrameLog(directory=tmp_path / "frames")
    unmodelled = commands.detect(DAY, None, frames)
    assert (unmodelled.outcome, unmodelled.found, unmodelled.annotated) == ("no_model", [], None)
    shown = commands.detect_text(unmodelled)
    assert UNIT_MODEL in shown
    assert UNIT_LABELS in shown
    assert str(commands.MODELS_DIR) in shown
    unframed = commands.detect(tmp_path / "gone.png", None, frames)
    assert unframed.outcome == "no_frame"
    assert str(tmp_path / "gone.png") in commands.detect_text(unframed)


def test_every_outcome_has_its_own_line() -> None:
    assert set(commands.DETECT_LINES) == set(get_args(DetectOutcome))
    assert len(set(commands.DETECT_LINES.values())) == len(commands.DETECT_LINES)
