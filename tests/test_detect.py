"""`ai_coc detect`: the screen the village model takes, how its finds are scaled, named and ordered, the village its answer is kept to, the report and its picture.

No test loads the model, which coc-vision owns and which lives outside the
repository: a stub stands in for the onnxruntime session.
"""

from __future__ import annotations

import io
from types import SimpleNamespace
from typing import TYPE_CHECKING, get_args
from pathlib import Path
from unittest.mock import patch

from PIL import Image
import numpy as np
import pytest

from ai_coc import cli, commands
from ai_coc.models import RunLog, FrameLog, Detection, ModelLabels, PressReport, DetectOutcome
from ai_coc.drawing import draw_detections
from ai_coc.parsers.scout import card_groups, counted_cards
from ai_coc.adapters.detect import (
    MODEL_FILE,
    LABELS_FILE,
    VillageModel,
    screen_input,
    reading_order,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

FRAMES = Path(__file__).parent / "frames"
# A home village battle before its first drop, loot panel and all, and a
# builder base one, which draws none; a home village and a builder base.
DAY = FRAMES / "battle_flat_reference.png"
NIGHT = FRAMES / "night_flat_reference.png"
DAY_VILLAGE = FRAMES / "hud_day.png"
NIGHT_VILLAGE = FRAMES / "night_dock_view.png"
LABELS = ModelLabels.model_validate({
    "game_version": "19.32.4",
    "input": {"layout": "NCHW", "height": 72, "width": 128},
    "output": {"score_threshold": 0.3, "max_detections": 100},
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
# Two finds and an empty row: a card low on the screen (a Barbarian, unless
# the builder base's class may answer) and a spell higher up.
BOXES = [[0.1, 0.8, 0.2, 0.98], [0.5, 0.1, 0.6, 0.3], [0.0, 0.0, 0.0, 0.0]]
SCORES = [0.9, 0.6, 0.0]
LOGITS = [[1.0, 0.0, 5.0], [0.0, 4.0, 0.0], [0.0, 0.0, 0.0]]


class StubSession:
    """Answers the same boxes, scores and logits for every screen it is fed, and keeps each batch."""

    def __init__(
        self,
        boxes: Sequence[Sequence[float]],
        scores: Sequence[float],
        logits: Sequence[Sequence[float]],
    ) -> None:
        self.outputs = [
            np.array([boxes], np.float32),
            np.array([scores], np.float32),
            np.array([logits], np.float32),
        ]
        self.fed: list[np.ndarray] = []

    def get_inputs(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="input")]

    def run(self, _outputs: None, feed: dict[str, np.ndarray]) -> list[np.ndarray]:
        self.fed.append(feed["input"])
        return self.outputs


def _model(
    boxes: Sequence[Sequence[float]] = BOXES,
    scores: Sequence[float] = SCORES,
    logits: Sequence[Sequence[float]] = LOGITS,
) -> tuple[VillageModel, StubSession]:
    model = VillageModel(labels=LABELS)
    session = StubSession(boxes, scores, logits)
    model._session = session
    return model, session


def _found(left: int, top: int) -> Detection:
    return Detection(
        box=(left, top, left + 50, top + 50),
        key="day/Barbarian",
        en="Barbarian",
        zh="野蠻人",
        world="day",
        kind="troops",
        score=0.9,
    )


def test_the_whole_screen_goes_in_resized_and_scaled() -> None:
    """The model takes the whole frame at its label file's size, resized as coc-vision resizes its screens."""
    batch = screen_input(DAY.read_bytes(), 128, 72)
    assert batch.shape == (1, 3, 72, 128)
    assert batch.dtype == np.float32
    with Image.open(DAY) as frame:
        small = frame.convert("RGB").resize((128, 72), Image.Resampling.BILINEAR)
    np.testing.assert_allclose(batch[0], np.asarray(small, np.float32).transpose(2, 0, 1) / 255)


def test_a_find_is_scaled_to_the_screen_and_named_among_its_villages_classes() -> None:
    """The builder base class has the highest logit on the card, so only the village held to keeps it out."""
    model, session = _model()
    day = model.detect(DAY.read_bytes(), "day")
    assert session.fed[0].shape == (1, 3, 72, 128)
    # The spell sits higher, so it reads first; the empty row is no find.
    assert [(one.en, one.box) for one in day] == [
        ("Rage Spell", (800, 90, 960, 270)),
        ("Barbarian", (160, 720, 320, 882)),
    ]
    assert day[1].score == pytest.approx(0.9 * np.e / (np.e + 1), abs=1e-4)
    assert day[0].score == pytest.approx(0.6 * np.exp(4) / (np.exp(4) + 1), abs=1e-4)
    night = model.detect(DAY.read_bytes(), "night")
    assert [(one.en, one.score) for one in night] == [
        ("Raged Barbarian", pytest.approx(0.6)),
        ("Raged Barbarian", pytest.approx(0.9)),
    ]
    assert model.detect(DAY.read_bytes(), None)[1].en == "Raged Barbarian"


def test_a_find_under_the_threshold_is_not_a_picture() -> None:
    """A sure box whose class is a toss-up between two scores under the label file's threshold."""
    model, _ = _model([[0.1, 0.1, 0.2, 0.2]], [0.55], [[0.0, 0.0, 9.0]])
    assert model.detect(DAY.read_bytes(), "day") == []
    assert len(model.detect(DAY.read_bytes(), "night")) == 1


def test_finds_read_in_rows_top_to_bottom_and_each_left_to_right() -> None:
    """A box joins the row above while its top is above the middle of that row's first box."""
    found = [_found(300, 104), _found(100, 100), _found(200, 300), _found(500, 120)]
    assert [one.box[:2] for one in reading_order(found)] == [
        (100, 100),
        (300, 104),
        (500, 120),
        (200, 300),
    ]


def test_either_file_missing_is_no_model(tmp_path: Path) -> None:
    (tmp_path / LABELS_FILE).write_text(LABELS.model_dump_json(), encoding="utf-8")
    assert VillageModel.load(tmp_path) is None
    (tmp_path / LABELS_FILE).unlink()
    (tmp_path / MODEL_FILE).write_bytes(b"")
    assert VillageModel.load(tmp_path) is None


@pytest.fixture
def stubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    model, _ = _model(logits=[[3.0, 0.0, 1.0], [0.0, 4.0, 0.0], [0.0, 0.0, 0.0]])
    monkeypatch.setattr(VillageModel, "load", lambda _folder: model)


@pytest.mark.usefixtures("stubbed")
def test_the_village_comes_from_the_flag_or_whatever_the_frame_shows(tmp_path: Path) -> None:
    """A village's own buttons, a home village battle's loot panel, or both villages where neither shows."""
    frames = FrameLog(directory=tmp_path / "frames")
    assert commands.detect(DAY, None, frames).world == "day"
    assert commands.detect(DAY_VILLAGE, None, frames).world == "day"
    assert commands.detect(NIGHT_VILLAGE, None, frames).world == "night"
    night = commands.detect(NIGHT, None, frames)
    assert (night.outcome, night.world) == ("detected", None)
    assert {one.world for one in night.found} == {"day"}
    assert commands.detect(NIGHT, "night", frames).world == "night"


def test_only_a_find_on_the_card_row_gets_a_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A card the attack loop reads a count on gets it; a picture higher up at the same x does not."""
    png = DAY.read_bytes()
    centre = counted_cards(png, [c for group in card_groups(png) for c in group])[0]
    left, right = (centre - 54) / 1600, (centre + 54) / 1600
    model, _ = _model(
        [[left, 743 / 900, right, 888 / 900], [left, 300 / 900, right, 445 / 900]],
        [0.9, 0.9],
        [[3.0, 0.0, 0.0], [3.0, 0.0, 0.0]],
    )
    monkeypatch.setattr(VillageModel, "load", lambda _folder: model)
    upper, card = commands.detect(DAY, None, FrameLog(directory=tmp_path / "frames")).found
    assert card.count is not None
    assert upper.count is None


def test_a_row_that_sits_lower_still_gets_its_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`cards_full.png`'s row starts lower, where the detector boxes its cards from y 749 to 752 down to 872."""
    frame = FRAMES / "cards_full.png"
    png = frame.read_bytes()
    centres = counted_cards(png, [c for group in card_groups(png) for c in group])
    model, _ = _model(
        [[(c - 54) / 1600, 751 / 900, (c + 54) / 1600, 872 / 900] for c in centres],
        [0.9] * len(centres),
        [[3.0, 0.0, 0.0]] * len(centres),
    )
    monkeypatch.setattr(VillageModel, "load", lambda _folder: model)
    found = commands.detect(frame, "day", FrameLog(directory=tmp_path / "frames")).found
    assert len(found) == len(centres)
    assert found[0].count == 12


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
    first = report.found[0]
    assert lines[0].startswith(f"{list(first.box)} {first.centre} 狂暴法術 法術 ")
    both = commands.detect(NIGHT, None, frames)
    assert (
        commands
        .detect_text(both)
        .splitlines()[5]
        .startswith(f"{list(both.found[1].box)} {both.found[1].centre} 野蠻人 日世界部隊 ")
    )


def test_a_find_s_centre_is_the_middle_of_its_box() -> None:
    assert _found(100, 200).centre == (125, 225)
    assert _found(100, 200).model_dump()["centre"] == (125, 225)


@pytest.mark.usefixtures("stubbed")
def test_find_keeps_only_the_target_by_its_english_or_chinese_name(tmp_path: Path) -> None:
    """The English name in any case or the Chinese one; a class the village held to leaves out is not found."""
    frames = FrameLog(directory=tmp_path / "frames")
    everything = commands.detect(DAY, None, frames)
    for target in ("barbarian", "野蠻人"):
        report = commands.detect(DAY, None, frames, target)
        assert (report.outcome, report.target) == ("found", target)
        assert [one.en for one in report.found] == ["Barbarian"]
        assert report.press is None
    assert {one.en for one in everything.found} == {"Barbarian", "Rage Spell"}
    missing = commands.detect(DAY, None, frames, "Raged Barbarian")
    assert (missing.outcome, missing.found) == ("not_found", [])
    assert commands.detect_text(missing).splitlines()[-1] == "Raged Barbarian: 這張畫面上沒找到"


@pytest.mark.usefixtures("stubbed")
def test_find_draws_only_its_matches(tmp_path: Path) -> None:
    frames = FrameLog(directory=tmp_path / "frames")
    spell = commands.detect(DAY, None, frames).found[0]
    report = commands.detect(DAY, None, frames, "Barbarian")
    assert report.annotated is not None
    with Image.open(report.annotated) as drawn, Image.open(DAY) as frame:
        left, top, _right, _bottom = spell.box
        assert drawn.getpixel((left, top + 70)) == frame.convert("RGB").getpixel((left, top + 70))


@pytest.mark.usefixtures("stubbed")
def test_a_name_no_class_carries_is_answered_before_any_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(commands, "_attached", lambda _frames: pytest.fail("captured"))
    report = commands.detect(None, None, FrameLog(directory=tmp_path / "frames"), "Boat", True)
    assert (report.outcome, report.frame, report.press) == ("unknown_target", None, None)
    assert commands.detect_text(report).endswith(": Boat")


@pytest.mark.usefixtures("stubbed")
def test_tap_presses_the_best_match_s_centre_and_nothing_when_none_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pressed: list[tuple[int, int]] = []

    def press(point: tuple[int, int], frames: FrameLog) -> PressReport:
        pressed.append(point)
        return PressReport(
            gesture="tap", points=[point], outcome="pressed", frame=frames.directory / "after.png"
        )

    monkeypatch.setattr(commands, "tap", press)
    frames = FrameLog(directory=tmp_path / "frames")
    model, _ = _model(
        [[0.1, 0.1, 0.2, 0.2], [0.5, 0.5, 0.6, 0.6]], [0.8, 0.95], [[3.0, 0.0, 0.0]] * 2
    )
    monkeypatch.setattr(VillageModel, "load", lambda _folder: model)
    report = commands.detect(DAY, "day", frames, "Barbarian", True)
    assert pressed == [(880, 495)]
    assert report.press is not None
    shown = commands.detect_text(report).splitlines()
    assert shown[-2:] == [commands.press_line(report.press), str(frames.directory / "after.png")]
    commands.detect(DAY, "day", frames, "Rage Spell", True)
    assert pressed == [(880, 495)]


@pytest.mark.usefixtures("stubbed")
def test_the_picture_is_the_frame_with_every_box_drawn(tmp_path: Path) -> None:
    report = commands.detect(DAY, None, FrameLog(directory=tmp_path / "frames"))
    assert report.annotated is not None
    with Image.open(report.annotated) as drawn, Image.open(DAY) as frame:
        assert drawn.size == frame.size
        left, top, _right, _bottom = report.found[0].box
        assert drawn.getpixel((left, top + 70)) != frame.convert("RGB").getpixel((left, top + 70))
        # Nothing is drawn far from the boxes.
        assert drawn.getpixel((400, 450)) == frame.convert("RGB").getpixel((400, 450))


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
    assert MODEL_FILE in shown
    assert LABELS_FILE in shown
    assert str(commands.MODELS_DIR) in shown
    unframed = commands.detect(tmp_path / "gone.png", None, frames)
    assert unframed.outcome == "no_frame"
    assert str(tmp_path / "gone.png") in commands.detect_text(unframed)


def test_only_a_tapping_detect_claims_the_emulator(tmp_path: Path) -> None:
    run = RunLog(directory=tmp_path)
    with patch.object(commands, "claim") as claimed:
        cli._claim_for(cli._parser().parse_args(["detect", "--find", "Boat"]), run)
        claimed.assert_not_called()
        cli._claim_for(cli._parser().parse_args(["detect", "--find", "Boat", "--tap"]), run)
        assert claimed.call_args.args[0] == "detect"


@pytest.mark.parametrize("line", [["--tap"], ["--tap", "--find", "Boat", "--frame", "shot.png"]])
def test_tap_needs_a_find_on_the_screen_as_it_is(line: list[str]) -> None:
    with (
        patch("sys.argv", ["ai_coc", "detect", *line]),
        patch("sys.stderr", new_callable=io.StringIO),
        pytest.raises(SystemExit),
    ):
        cli.main()


def test_every_outcome_has_its_own_line() -> None:
    assert set(commands.DETECT_LINES) == set(get_args(DetectOutcome))
    assert len(set(commands.DETECT_LINES.values())) == len(commands.DETECT_LINES)
