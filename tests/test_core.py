import io
import os
import json
import math
import time
import string
from pathlib import Path
from datetime import UTC, datetime, timedelta
import tempfile
import unittest
import itertools
from contextlib import AbstractContextManager
from unittest.mock import ANY, MagicMock, call, patch
from collections.abc import Callable, Iterator

from PIL import Image, ImageDraw, ImageChops
import pytest
from pydantic import ValidationError

from ai_coc import plans, models, commands
from ai_coc.ui import world as world_ui
from ai_coc.ui import attack
from ai_coc.ui import runner as shared
from ai_coc.models import (
    Loan,
    World,
    Caller,
    RunLog,
    LoanEnd,
    FrameLog,
    OreStock,
    ProbeRay,
    TileSpan,
    AppConfig,
    BattleRow,
    GameLevel,
    LootOffer,
    ScoutView,
    TouchNode,
    AttackPlan,
    AttackStep,
    CartReport,
    GameEntity,
    SheetOffer,
    StarsReset,
    AdbEndpoint,
    RunnerState,
    ScreenPoint,
    ShieldState,
    AttackReport,
    AttackSeries,
    GameEntities,
    LegacyExport,
    VillageStock,
    AttackOptions,
    DisplayTarget,
    GeminiSetting,
    LootOverrides,
    VillageExport,
    BoundarySurvey,
    GeminiSettings,
    GivebackReport,
    LootThresholds,
    StorageCapacity,
    VillageDocument,
)
from ai_coc.parsers import scout as scout_parser
from ai_coc.parsers import building as building_parser
from ai_coc.prompts import PROMPTS, PROMPT_DIR
from ai_coc.ui.clan import ClanRunner
from ai_coc.ui.attack import (
    SPEED_UP,
    CARD_TAPS,
    PLAYFIELD,
    RAGE_SPAN,
    CARD_ROW_Y,
    DEPLOY_END,
    DROP_FIELD,
    END_BATTLE,
    STAR_LOOKS,
    DROP_STRIDE,
    LINE_POINTS,
    NEXT_BUTTON,
    NUDGE_REACH,
    DEPLOY_LINES,
    DEPLOY_START,
    PLAN_TIMEOUT,
    REFUSED_NEAR,
    BOOST_BUTTONS,
    ABANDON_BUTTON,
    BATTLE_TIMEOUT,
    DROPS_PER_PASS,
    DEPLOY_ATTEMPTS,
    RESULT_ATTEMPTS,
    UNREADABLE_SKIPS,
    AttackRunner,
    GameLeftError,
    BattleGoneError,
    merged,
    spaced,
    push_out,
    day_cards,
    push_line,
    deploy_line,
    drop_points,
    planned_line,
    single_spots,
    deploy_candidates,
)
from ai_coc.ui.runner import SessionTakenError
from ai_coc.ui.upkeep import UpkeepRunner
from ai_coc.adapters.ai import GeminiClient
from ai_coc.adapters.adb import (
    EV_ABS,
    EV_KEY,
    EV_SYN,
    BTN_TOUCH,
    SYN_REPORT,
    ABS_MT_POSITION_X,
    ABS_MT_POSITION_Y,
    ABS_MT_TRACKING_ID,
    AdbController,
    pinch_events,
    focused_display,
    physical_display,
)
from ai_coc.parsers.clan import panel_top, donatable_cards, reinforce_button
from ai_coc.parsers.home import (
    RESET_BOX,
    chest_skip,
    boat_marker,
    cart_marker,
    daily_stars,
    plate_count,
    reward_chest,
    shield_state,
    free_builders,
    stars_reset_in,
    collect_bubbles,
    build_panel_open,
    clock_tower_marker,
)
from ai_coc.parsers.field import view_shift, pinch_zoomed, screen_changed
from ai_coc.parsers.frame import open_frame
from ai_coc.parsers.scout import (
    SPEED_BOX,
    CART_PLANK,
    STAR_CLAIM,
    SEARCH_HOME,
    SPEED_GREEN,
    TOPUP_CLOSE,
    CART_COLLECT_BOX,
    CART_PLANK_ABOVE,
    CART_PLANK_BESIDE,
    EVENT_NOTICE_CLOSE,
    LOOT_INK_BRIGHTNESS,
    STOCK_DIGIT_TOLERANCE,
    NIGHT_COUNT_WHITE_RATIO,
    topup_ad,
    _read_row,
    in_battle,
    ore_stock,
    read_gems,
    _lit_floor,
    card_count,
    live_cards,
    read_scout,
    read_stock,
    star_bonus,
    star_claim,
    battle_over,
    card_groups,
    event_ended,
    field_units,
    home_search,
    ore_tooltip,
    panel_drawn,
    _plank_ratio,
    battle_speed,
    battle_stars,
    card_drained,
    chest_reward,
    freeze_cards,
    open_tooltip,
    ore_capacity,
    shield_sheet,
    skip_offered,
    welcome_back,
    _button_ratio,
    _dimmed_floor,
    army_strength,
    counted_cards,
    session_taken,
    loading_screen,
    loot_cart_load,
    loot_cart_open,
    selected_cards,
    loot_cart_ready,
    attack_menu_open,
    storage_capacity,
    idle_disconnected,
    night_attack_menu,
    read_builder_stock,
    searching_opponent,
)
from ai_coc.parsers.world import DAY_GEMS_PLUS, DAY_SHIELD_PLUS, NIGHT_GEMS_PLUS, current_world
from ai_coc.parsers.glyphs import nearest, ink_mask, signature, digits_from, glyph_columns
from ai_coc.adapters.config import ConfigStore, dotenv_value
from ai_coc.parsers.village import (
    merge,
    growth,
    clock_tower,
    from_legacy,
    parse_village,
    regular_slots,
    upgrade_timers,
    helper_cooldowns,
    parse_village_text,
)
from ai_coc.parsers.boundary import DEPLOY_BOUND, village_box
from ai_coc.parsers.building import (
    PRICE_ROWS,
    PRICE_TOLERANCE,
    reel_ore,
    free_boost,
    helper_hut,
    sheet_open,
    boost_sheet,
    game_dialog,
    helper_rows,
    sheet_offer,
    helper_plate,
    helper_prompt,
    helper_ticked,
    selection_row,
    sheet_running,
    upgrade_sheet,
    convert_offered,
    panel_wall_menu,
    prospector_plate,
    research_running,
    helper_stop_prompt,
)
from ai_coc.parsers.settings import export_row, window_open, settings_open, more_settings_open

FRAMES = Path(__file__).parent / "frames"


def _frames(case: unittest.TestCase) -> FrameLog:
    """A run's frames in a directory of the test's own, removed when it ends."""
    return FrameLog(directory=Path(case.enterContext(tempfile.TemporaryDirectory())) / "frames")


# A plan has to carry both ends of its line and each of the three lists the
# planner is asked to fill, so tests that do not care about any of them still
# have to supply them. They are required on purpose: a field with a default is
# optional in the JSON schema, and that is how a live run came back naming
# neither a hero nor a freeze point against a screen holding four hero cards.
def _step(
    act: str, *points: tuple[float, float], who: str = "unknown", seconds: int = 0
) -> AttackStep:
    """One step of a tactic, with the fields it does not use filled in anyway.

    All four are required on purpose: a field with a default is optional in the
    JSON schema, and that is how a live run came back naming neither a hero nor
    a freeze point against a screen holding four hero cards. So a step that
    needs no points still says so.
    """
    return AttackStep(
        act=act, who=who, at=[ScreenPoint(x_pct=x, y_pct=y) for x, y in points], seconds=seconds
    )


# The drop line lives on the plan's first `troops` step, so a plan that has to
# carry a line at all carries one of these.
_LINE_ENDS = ((37.5, 12.2), (14.4, 42.2))
_ANSWERED = {"steps": [_step("troops", *_LINE_ENDS)]}
_LINE = _ANSWERED

# Trimmed from a live MuMu instance: the launcher holds display 0 and the game
# sits on its own, with the logical and physical ids numbered apart.
WINDOW_DISPLAYS = """WINDOW MANAGER DISPLAY CONTENTS (dumpsys window displays)
  Display: mDisplayId=3 (organized)
    mCurrentFocus=null
    mFocusedApp=null
  Display: mDisplayId=0 (organized)
    mCurrentFocus=null
    mFocusedApp=ActivityRecord{202723142 u0 app.lawnchair/.LawnchairLauncher t2}
  Display: mDisplayId=2 (organized)
    mCurrentFocus=Window{964a007 u0 com.supercell.clashofclans/com.supercell.titan.GameApp}
    mFocusedApp=ActivityRecord{14144584 u0 com.supercell.clashofclans/com.supercell.titan.GameApp}
"""

# The same instance after another app took the focus on a display of its own:
# only the topmost display keeps mCurrentFocus, so the game is left with mFocusedApp.
UNFOCUSED_DISPLAYS = """WINDOW MANAGER DISPLAY CONTENTS (dumpsys window displays)
  Display: mDisplayId=2 (organized)
    mCurrentFocus=null
    mFocusedApp=ActivityRecord{14144584 u0 com.supercell.clashofclans/com.supercell.titan.GameApp}
  Display: mDisplayId=4 (organized)
    mCurrentFocus=Window{f551b42 u0 com.android.documentsui/com.android.documentsui.files.FilesActivity}
    mFocusedApp=ActivityRecord{185215537 u0 com.android.documentsui/.files.FilesActivity}
"""

DISPLAY_DEVICES = """Display Devices: size=3
  DisplayDeviceInfo{"mumuscreen000": uniqueId="local:4619827820427265280", 1080 x 1920}
  DisplayDeviceInfo{"mumuscreen001": uniqueId="local:4619827767814508545", 1080 x 1920}
  DisplayDeviceInfo{"mumuscreen002": uniqueId="local:4619826888814064386", 1080 x 1920}
Logical Displays: size=3
  mDisplayId=0
    mBaseDisplayInfo=DisplayInfo{"mumuscreen000", displayId 0, displayGroupId 0, FLAG_SECURE}
  mDisplayId=2
    mBaseDisplayInfo=DisplayInfo{"mumuscreen001", displayId 2, displayGroupId 0, FLAG_SECURE}
  mDisplayId=3
    mBaseDisplayInfo=DisplayInfo{"mumuscreen002", displayId 3, displayGroupId 0, FLAG_SECURE}
"""


class CoreTests(unittest.TestCase):
    def test_a_village_keeps_what_this_release_does_not_understand(self) -> None:
        """A section the game adds later, and a field on a row nobody declared."""
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / "village.json"
            source.write_text(
                json.dumps({
                    "tag": "#TEST",
                    "buildings2": [{"data": 1000055, "lvl": 8, "cnt": 2, "future": 1}],
                    "future_section": {"x": 1},
                }),
                encoding="utf-8",
            )
            document = parse_village(source)
            assert document.tag == "#TEST"
            [row] = document.entries("buildings2")
            assert row.cnt == 2
            assert (row.model_extra or {})["future"] == 1

    def test_village_entry_keeps_unknown_fields(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / "village.json"
            source.write_text(
                json.dumps({
                    "player_tag": "#ALIAS",
                    "units": [
                        {"id": 4000041, "level": "3", "count": None, "unreleased": True},
                        {"name": "no data id"},
                    ],
                }),
                encoding="utf-8",
            )
            document = parse_village(source)
            assert document.tag == "#ALIAS"
            # The row without a data_id is dropped; the other keeps its unknown field.
            [row] = document.entries("units")
            assert (row.data, row.lvl, row.cnt) == (4000041, 3, None)
            assert (row.model_extra or {})["unreleased"] is True

    def test_every_section_is_read_rather_than_a_written_down_list(self) -> None:
        """A list of twelve section names was dropping ten of the game's own.

        Measured against a real export: `helpers`, `decos`, `obstacles`,
        `skins`, `house_parts` and their builder-base twins never reached the
        snapshot, including three helpers.
        """
        document = parse_village_text(
            json.dumps({
                "tag": "#TEST",
                "buildings": [{"data": 1000001, "lvl": 16, "gear_up": 1}],
                "helpers": [{"data": 93000000, "lvl": 1, "helper_cooldown": 36772}],
                "obstacles": [{"data": 8000009, "cnt": 7}],
                "a_section_added_next_release": [{"data": 99000001, "lvl": 2}],
            })
        )
        assert set(document.sections()) == {
            "buildings",
            "helpers",
            "obstacles",
            "a_section_added_next_release",
        }
        # Whatever the row carried beyond the declared fields is still on it,
        # which is what makes "nothing is thrown away" true rather than a claim
        # about the sections alone.
        [building] = document.entries("buildings")
        assert (building.model_extra or {})["gear_up"] == 1
        [helper] = document.entries("helpers")
        assert helper.helper_cooldown == 36772

    def test_a_section_of_bare_ids_is_read_too(self) -> None:
        """`skins` and `house_parts` are written as numbers, not objects."""
        document = parse_village_text(
            json.dumps({"tag": "#TEST", "skins": [52000379], "house_parts": [82000000]})
        )
        assert [row.data for row in document.entries("skins")] == [52000379]
        assert [row.data for row in document.entries("house_parts")] == [82000000]

    def test_the_export_time_and_boosts_survive(self) -> None:
        """Neither is a section, and both are read: the timestamp says which export this is."""
        document = parse_village_text(
            json.dumps({"tag": "#TEST", "timestamp": 1788624472, "boosts": {"clocktower": 77842}})
        )
        assert document.timestamp == 1788624472
        assert document.boosts.model_dump() == {"clocktower": 77842}

    def test_a_timer_on_a_row_is_a_declared_field_and_only_written_where_it_is(self) -> None:
        document = parse_village_text(
            json.dumps({
                "tag": "#TEST",
                "heroes": [{"data": 28000001, "lvl": 13, "timer": 29199}, {"data": 28000000}],
            })
        )
        rows = document.entries("heroes")
        assert [row.timer for row in rows] == [29199, None]
        assert rows[1].model_dump() == {"data": 28000000}

    def test_display_lookup_picks_the_game_over_the_launcher(self) -> None:
        logical = focused_display(WINDOW_DISPLAYS, "com.supercell.clashofclans")
        assert logical == "2"
        assert physical_display(DISPLAY_DEVICES, logical) == "4619827767814508545"

    def test_display_lookup_survives_another_display_taking_the_focus(self) -> None:
        assert focused_display(UNFOCUSED_DISPLAYS, "com.supercell.clashofclans") == "2"

    def test_display_lookup_is_empty_when_the_package_has_no_window(self) -> None:
        assert focused_display(WINDOW_DISPLAYS, "com.example.absent") == ""
        assert physical_display(DISPLAY_DEVICES, "9") == ""


AT = 1791626042


def _village(sections: dict[str, list[object]], **boosts: int) -> VillageDocument:
    """The game's export at its fixed moment, holding the sections given as the game writes them."""
    return VillageDocument.model_validate({
        "tag": "#TEST",
        "timestamp": AT,
        "boosts": boosts,
        **sections,
    })


def _exported(*rows: tuple[str, int, int | None], **boosts: int) -> VillageExport:
    """An export merged at a fixed moment with no tables, one row per (section, data_id, timer)."""
    sections: dict[str, list[object]] = {}
    for section, data_id, timer in rows:
        row: dict[str, object] = {"data": data_id, "lvl": 1}
        if timer is not None:
            row["timer"] = timer
        sections.setdefault(section, []).append(row)
    return merge(_village(sections, **boosts), None, AT)


def _tables(*entities: GameEntity) -> GameEntities:
    """Synthetic game tables whose town hall and builder hall are 1 and 2."""
    return GameEntities(
        game_version="1.2.3",
        reading=1,
        halls={"town_hall": 1, "builder_hall": 2},
        entities=[
            GameEntity(
                data_id=1,
                zh="大本營",
                en="Town Hall",
                world="day",
                table="buildings",
                max_lvl=3,
                levels=[GameLevel(lvl=lvl, cost={"gold": lvl}, time=lvl) for lvl in (1, 2, 3)],
            ),
            *entities,
        ],
    )


def _gated(data_id: int, top: int = 4) -> GameEntity:
    """A building whose level N needs town hall N, priced N thousand gold and N hours."""
    return GameEntity(
        data_id=data_id,
        zh=f"建築{data_id}",
        en=f"Building {data_id}",
        world="day",
        table="buildings",
        max_lvl=top,
        levels=[
            GameLevel(
                lvl=lvl, needs={"town_hall": lvl}, cost={"gold": lvl * 1000}, time=lvl * 3600
            )
            for lvl in range(1, top + 1)
        ],
    )


def _helpers() -> GameEntities:
    """The Builder's Apprentice and the Lab Assistant, each level adding its own number."""
    return _tables(
        *(
            GameEntity(
                data_id=data_id,
                world="day",
                table="villager_apprentices",
                max_lvl=top,
                levels=[GameLevel(lvl=lvl, multiplier=lvl) for lvl in range(1, top + 1)],
                speeds="builder" if data_id == 93000000 else "lab",
            )
            for data_id, top in ((93000000, 8), (93000001, 12))
        )
    )


class UpgradeTimerTests(unittest.TestCase):
    """The export's normal-speed timers worked through whatever speed-up is running.

    The numbers are the 2026-10-10 export taken with all four speed-ups on.
    """

    def _seconds(self, export: VillageExport) -> dict[tuple[str, str], int]:
        return {(timer.world, timer.section): timer.seconds for timer in upgrade_timers(export)}

    def test_each_speed_up_runs_its_own_slots_at_its_own_rate(self) -> None:
        export = _exported(
            ("heroes", 28000001, 29199),
            ("units", 4000110, 417558),
            ("pets", 73000011, 272446),
            ("heroes2", 28000000, 220905),
            builder_boost=4665,
            lab_boost=3406,
            pet_boost=3539,
            clocktower_boost=613,
        )
        assert self._seconds(export) == {
            # Done inside the potion: a tenth of the timer, rounded up.
            ("day", "heroes"): 2920,
            # Outlasts it: 24 times faster for 3406 s, then at normal speed.
            ("day", "units"): 3406 + 417558 - 24 * 3406,
            ("day", "pets"): 3539 + 272446 - 24 * 3539,
            # The clock tower speeds the builder base up ten times.
            ("night", "heroes"): 613 + 220905 - 10 * 613,
        }

    def test_a_snack_speeds_its_slots_up_alone_and_on_top_of_a_potion(self) -> None:
        """Saved exports: the Study Soup of 2026-11-29, and the Builder Bite under a potion of 2026-11-28."""
        rows = (("heroes", 28000000, 90000), ("units", 4000004, 90000), ("pets", 73000010, 90000))
        soup = _exported(*rows, lab_consumable=1962)
        assert self._seconds(soup) == {
            ("day", "heroes"): 90000,
            ("day", "units"): 1962 + 90000 - 4 * 1962,
            ("day", "pets"): 1962 + 90000 - 4 * 1962,
        }
        both = _exported(*rows, builder_boost=4393, builder_consumable=218)
        assert self._seconds(both)["day", "heroes"] == 4393 + 90000 - 11 * 218 - 10 * (4393 - 218)
        assert {timer.section: timer.boost for timer in upgrade_timers(both)} == {
            "heroes": "builder_boost",
            "units": None,
            "pets": None,
        }

    def test_a_slot_with_no_speed_up_running_takes_its_timer(self) -> None:
        export = _exported(("buildings", 1000011, 96192), ("units2", 4000033, 5227))
        [first, second] = upgrade_timers(export)
        assert (first.world, first.section, first.seconds, first.boost) == (
            "night",
            "units",
            5227,
            None,
        )
        assert (second.world, second.role, second.seconds) == ("day", "builder", 96192)

    def test_a_section_nobody_has_seen_timed_is_reported_unboosted(self) -> None:
        with self.assertLogs("ai_coc.parsers.village", "WARNING"):
            export = _exported(("a_section_added_next2", 99000001, 4000), clocktower_boost=600)
        [timer] = upgrade_timers(export)
        assert (timer.world, timer.role, timer.seconds, timer.boost) == ("night", None, 4000, None)

    def test_a_trap_holds_a_builder_and_a_siege_machine_a_research_slot(self) -> None:
        export = _exported(
            ("traps", 12000000, 20000), ("siege_machines", 4000051, 48000), builder_boost=3600
        )
        roles = {timer.section: (timer.role, timer.seconds) for timer in upgrade_timers(export)}
        assert roles == {"traps": ("builder", 2000), "siege_machines": ("lab", 48000)}

    def test_the_finish_is_the_export_moment_plus_the_real_time(self) -> None:
        export = _exported(("heroes", 28000001, 29199), builder_boost=4665)
        [timer] = upgrade_timers(export)
        finished = datetime.fromisoformat(timer.done_at).timestamp()
        assert finished == AT + 2920
        # The row in the file says the same instant.
        assert export.day["heroes"][0].done_at == timer.done_at

    def test_a_working_helper_adds_its_multiplier_to_the_potion(self) -> None:
        """Two exports 357 s apart on 2026-11-12: the apprentice at 8 ran a builder potion's 10 at 18, the assistant at 12 a lab potion's 24 at 36."""
        document = _village(
            {
                "heroes": [{"data": 28000006, "lvl": 81, "timer": 54133, "helper_timer": 2697}],
                "siege_machines": [
                    {"data": 4000087, "lvl": 5, "timer": 471582, "helper_timer": 2723}
                ],
                "buildings": [{"data": 1000084, "lvl": 3, "timer": 176115}],
                "helpers": [{"data": 93000000, "lvl": 8}, {"data": 93000001, "lvl": 12}],
            },
            builder_boost=2990,
            lab_boost=2901,
        )
        export = merge(document, _helpers(), AT)
        timers = {timer.section: timer for timer in upgrade_timers(export)}
        # Both until the helper's work ends, then the potion alone, then normal speed.
        assert timers["heroes"].seconds == 2990 + 54133 - 18 * 2697 - 10 * (2990 - 2697)
        assert timers["siege_machines"].seconds == 2901 + 471582 - 36 * 2723 - 24 * (2901 - 2723)
        assert timers["buildings"].seconds == 2990 + 176115 - 10 * 2990
        assert [timers[one].helper for one in ("heroes", "siege_machines", "buildings")] == [
            93000000,
            93000001,
            None,
        ]
        assert datetime.fromisoformat(timers["heroes"].helper_until or "").timestamp() == AT + 2697
        # The file says the same instant, and a helper's row carries what times
        # a job without the tables.
        assert export.day["heroes"][0].done_at == timers["heroes"].done_at
        assert [(row.speeds, row.multiplier) for row in export.day["helpers"]] == [
            ("builder", 8),
            ("lab", 12),
        ]
        # Saved and read back, as `status --last` and `watch` read it.
        saved = VillageExport.model_validate_json(export.model_dump_json())
        assert upgrade_timers(saved) == upgrade_timers(export)

    def test_a_helper_alone_adds_its_multiplier_to_normal_speed_and_can_outlast_a_potion(
        self,
    ) -> None:
        document = _village(
            {
                "heroes": [{"data": 28000006, "lvl": 81, "timer": 90000, "helper_timer": 3600}],
                "units": [{"data": 4000010, "lvl": 13, "timer": 90000, "helper_timer": 3600}],
                "helpers": [{"data": 93000000, "lvl": 8}, {"data": 93000001, "lvl": 12}],
            },
            lab_boost=600,
        )
        timers = {
            timer.section: timer.seconds
            for timer in upgrade_timers(merge(document, _helpers(), AT))
        }
        assert timers == {
            "heroes": 3600 + 90000 - 9 * 3600,
            "units": 3600 + 90000 - 36 * 600 - 13 * 3000,
        }

    def test_a_helper_an_export_cannot_time_is_left_out_but_still_on_the_row(self) -> None:
        """A file saved before helper rows carried their multiplier, or with no tables."""
        document = _village(
            {
                "heroes": [{"data": 28000006, "lvl": 81, "timer": 54133, "helper_timer": 2697}],
                "helpers": [{"data": 93000000, "lvl": 8}],
            },
            builder_boost=2990,
        )
        [timer] = upgrade_timers(merge(document, None, AT))
        assert (timer.seconds, timer.helper) == (2990 + 54133 - 10 * 2990, None)
        assert timer.helper_until is not None

    def test_a_goblins_job_is_marked_on_its_timer(self) -> None:
        export = merge(
            _village({"units": [{"data": 4000059, "lvl": 4, "timer": 9, "extra": True}]}), None, AT
        )
        assert [timer.extra for timer in upgrade_timers(export)] == [True]

    def test_the_regular_slots_are_the_huts_bobs_hut_and_the_laboratory(self) -> None:
        """The rows of the export of 2026-11-28, a hut being upgraded added; the builder base's lab is not one."""
        export = merge(
            _village({
                "buildings": [
                    {"data": 1000015, "lvl": 1, "cnt": 4},
                    {"data": 1000015, "lvl": 1, "timer": 600},
                    {"data": 1000064, "lvl": 1, "cnt": 1},
                    {"data": 1000007, "lvl": 17, "cnt": 1},
                ],
                "buildings2": [{"data": 1000046, "lvl": 10, "cnt": 1}],
            }),
            None,
            AT,
        )
        assert regular_slots(export) == {"builder": 6, "lab": 1}
        # Before B.O.B. Control is unlocked there is no hut for it.
        assert regular_slots(
            merge(_village({"buildings": [{"data": 1000015, "lvl": 1, "cnt": 5}]}), None, AT)
        ) == {"builder": 5, "lab": 0}

    def test_rows_with_no_timer_are_not_upgrades(self) -> None:
        assert upgrade_timers(_exported(("buildings", 1000015, None))) == []

    def test_each_timer_carries_its_rows_caps_and_next_upgrade(self) -> None:
        """What `status` says can come after it, without the agent opening the export."""
        document = _village({
            "buildings": [{"data": 1, "lvl": 3}, {"data": 2, "lvl": 2, "timer": 60}]
        })
        [timer] = upgrade_timers(merge(document, _tables(_gated(2)), AT))
        assert (timer.max_lvl, timer.limited_lvl) == (4, 3)
        assert timer.next is not None
        assert timer.next.lvl == 4

    def test_a_guardian_is_a_builders_job_the_builder_potion_speeds_up(self) -> None:
        """The Smasher's row of 2026-11-28, upgrading 1 to 2 under a builder potion."""
        smasher = GameEntity(
            data_id=107000001,
            zh="粉碎者",
            en="Smasher",
            world="day",
            table="guardians",
            max_lvl=3,
            levels=[
                GameLevel(lvl=1),
                GameLevel(lvl=2, cost={"elixir": 13_000_000}, time=432_000),
                GameLevel(lvl=3, cost={"elixir": 16_000_000}, time=604_800),
            ],
        )
        row = {"data": 107000001, "lvl": 1, "timer": 343046, "helper_timer": 0}
        export = merge(_village({"guardians": [row]}, builder_boost=7000), _tables(smasher), AT)
        [timer] = upgrade_timers(export)
        assert (timer.role, timer.boost) == ("builder", "builder_boost")
        assert timer.seconds == 7000 + 343046 - 10 * 7000
        assert timer.next is not None
        assert (timer.next.lvl, timer.next.cost) == (3, {"elixir": 16_000_000})
        # A file saved while guardians had no slot is timed as one that has it.
        old = export.model_copy(
            update={
                "day": {
                    "guardians": [export.day["guardians"][0].model_copy(update={"role": None})]
                }
            }
        )
        assert upgrade_timers(old) == [timer]

    def test_the_clock_tower_is_ready_when_neither_of_its_counters_is_running(self) -> None:
        tower = ("buildings2", 1000039, None)
        ready = clock_tower(_exported(tower))
        assert ready is not None
        assert (ready.ready_in, ready.boosting) == (0, None)
        cooling = _exported(tower, clocktower_boost=613, clocktower_cooldown=79813)
        tower_now = clock_tower(cooling)
        assert tower_now is not None
        assert (tower_now.ready_in, tower_now.boosting) == (79813, 613)
        assert cooling.clock_tower_ready_at == tower_now.ready_at

    def test_a_helper_with_no_cooldown_can_be_sent_now(self) -> None:
        export = merge(
            _village({
                "helpers": [
                    {"data": 93000000, "lvl": 8, "helper_cooldown": 79823},
                    {"data": 93000001, "lvl": 12},
                ]
            }),
            None,
            AT,
        )
        [ready, cooling] = helper_cooldowns(export)
        assert (ready.data_id, ready.ready_in) == (93000001, 0)
        assert (cooling.data_id, cooling.ready_in) == (93000000, 79823)
        assert datetime.fromisoformat(cooling.ready_at).timestamp() == AT + 79823
        # Only the one cooling down carries the instant in the file, and no helper takes a slot.
        assert [row.ready_at for row in export.day["helpers"]] == [cooling.ready_at, None]
        assert [row.role for row in export.day["helpers"]] == [None, None]

    def test_a_helper_recurs_on_the_running_job_of_its_slot_that_carries_the_key(self) -> None:
        """A finished job keeps `helper_recurrent` too, and is no job to go back to."""
        export = merge(
            _village({
                "heroes": [{"data": 28000004, "lvl": 56, "timer": 3600, "helper_recurrent": True}],
                "siege_machines": [{"data": 4000087, "lvl": 6, "helper_recurrent": True}],
                "helpers": [
                    {"data": 93000000, "lvl": 8, "speeds": "builder", "multiplier": 8},
                    {"data": 93000001, "lvl": 12, "speeds": "lab", "multiplier": 12},
                ],
            }),
            None,
            AT,
        )
        recurring = {
            one.data_id: (one.recurring, one.multiplier) for one in helper_cooldowns(export)
        }
        assert recurring == {93000000: ("#28000004", 8), 93000001: (None, 12)}

    def test_no_clock_tower_or_one_being_upgraded_says_nothing(self) -> None:
        assert clock_tower(_exported(("buildings2", 1000034, None))) is None
        upgrading = _exported(("buildings2", 1000039, 3600))
        assert clock_tower(upgrading) is None
        assert upgrading.clock_tower_ready_at is None


class MergeTests(unittest.TestCase):
    """The game's export with its tables merged in: what each row gains, and what it keeps."""

    def test_a_row_keeps_every_key_the_game_wrote_and_gains_names_levels_and_its_next_upgrade(
        self,
    ) -> None:
        document = _village({
            "buildings": [
                {"data": 1, "lvl": 2, "cnt": 1},
                {"data": 5, "lvl": 1, "gear_up": 1, "types": [{"data": 7, "lvl": 1}]},
            ]
        })
        export = merge(document, _tables(_gated(5)), AT)
        written = json.loads(export.model_dump_json())
        assert written["day"]["buildings"][1] == {
            "data": 5,
            "lvl": 1,
            "gear_up": 1,
            "types": [{"data": 7, "lvl": 1}],
            "zh": "建築5",
            "en": "Building 5",
            "role": "builder",
            "max_lvl": 4,
            # Town hall 2 allows level 2 of a building whose level N needs town hall N.
            "limited_lvl": 2,
            "next": {"lvl": 2, "cost": {"gold": 2000}, "time": 7200},
        }
        assert (export.halls, export.game_version) == ({"town_hall": 2}, "1.2.3")
        # And it reads back as itself.
        assert VillageExport.model_validate_json(export.model_dump_json()) == export

    def test_an_upgrading_row_offers_the_level_after_the_one_it_is_buying(self) -> None:
        rows = [{"data": 5, "lvl": 1, "timer": 60}, {"data": 5, "lvl": 3, "timer": 60}]
        export = merge(_village({"buildings": rows}), _tables(_gated(5)), AT)
        buying, last = export.day["buildings"]
        assert buying.next is not None
        assert buying.next.lvl == 3
        # Past the last level the next upgrade is null, and still written.
        assert last.next is None
        assert json.loads(last.model_dump_json())["next"] is None

    def test_a_table_that_prices_nothing_gives_no_next_upgrade(self) -> None:
        guardian = GameEntity(
            data_id=107000000,
            zh="遠襲者",
            en="Longshot",
            world="day",
            table="guardians",
            max_lvl=5,
            levels=[GameLevel(lvl=lvl) for lvl in range(1, 6)],
        )
        export = merge(
            _village({"guardians": [{"data": 107000000, "lvl": 1}]}), _tables(guardian), AT
        )
        assert json.loads(export.model_dump_json())["day"]["guardians"] == [
            {
                "data": 107000000,
                "lvl": 1,
                "zh": "遠襲者",
                "en": "Longshot",
                "role": "builder",
                "max_lvl": 5,
            }
        ]

    def test_the_builder_base_goes_under_night_and_what_is_bought_or_cleared_is_left_out(
        self,
    ) -> None:
        document = _village({
            "buildings2": [{"data": 2, "lvl": 1}],
            "decos": [{"data": 18000003, "cnt": 1}],
            "obstacles2": [{"data": 8000055, "cnt": 1}],
            "skins": [52000379],
            "house_parts": [82000000],
            "sceneries": [60000096],
        })
        export = merge(document, None, AT)
        assert (list(export.day), list(export.night)) == ([], ["buildings"])

    def test_a_level_past_the_tables_says_the_tables_are_behind(self) -> None:
        with self.assertLogs("ai_coc.parsers.village", "WARNING") as logged:
            merge(_village({"buildings": [{"data": 5, "lvl": 9}]}), _tables(_gated(5)), AT)
        assert "behind the game" in logged.output[0]

    def test_without_tables_a_row_keeps_what_needs_none(self) -> None:
        document = _village({"heroes": [{"data": 28000000, "lvl": 3, "timer": 100}]})
        export = merge(document, None, AT)
        [row] = export.day["heroes"]
        assert json.loads(row.model_dump_json()) == {
            "data": 28000000,
            "lvl": 3,
            "timer": 100,
            "role": "builder",
            "done_at": row.done_at,
        }
        assert (export.halls, export.game_version) == ({}, None)

    def test_a_file_saved_before_the_merge_converts_to_the_game_keys(self) -> None:
        old = LegacyExport.model_validate({
            "tag": "#TEST",
            "exported_at": "2026-10-10T09:54:02+00:00",
            "timestamp": AT,
            "boosts": {"builder_boost": 100},
            "outcome": "exported",
            "entities": [
                {
                    "data_id": 1,
                    "level": 2,
                    "count": 1,
                    "section": "buildings",
                    "name": "Town Hall",
                },
                {"data_id": 5, "level": 1, "count": 3, "section": "buildings", "name": None},
                {
                    "data_id": 5,
                    "level": 1,
                    "count": 1,
                    "section": "buildings",
                    "name": None,
                    "timer": 500,
                    "extra": True,
                },
                {
                    "data_id": 1000097,
                    "level": None,
                    "count": 1,
                    "section": "buildings",
                    "types": [],
                },
                {"data_id": 52000379, "level": None, "count": 1, "section": "skins", "name": None},
            ],
        })
        export = from_legacy(old, _tables(_gated(5)))
        written = json.loads(export.model_dump_json())
        assert [
            {
                key: row[key]
                for key in row
                if key in ("data", "lvl", "cnt", "timer", "extra", "types")
            }
            for row in written["day"]["buildings"]
        ] == [
            {"data": 1, "lvl": 2},
            {"data": 5, "lvl": 1, "cnt": 3},
            {"data": 5, "lvl": 1, "timer": 500, "extra": True},
            {"data": 1000097, "types": []},
        ]
        assert "name" not in written["day"]["buildings"][0]
        assert written["day"]["buildings"][0]["zh"] == "大本營"
        assert "skins" not in written["day"]
        assert export.exported_at == datetime.fromtimestamp(AT, UTC).astimezone().isoformat()
        # Its own moment and boosts, not today's.
        assert (
            datetime.fromisoformat(written["day"]["buildings"][2]["done_at"]).timestamp()
            == AT + 50
        )


def _levels(*rows: tuple[str, int, int, int]) -> VillageExport:
    """An export holding (section, data_id, level, count) rows, named by synthetic tables."""
    sections: dict[str, list[object]] = {}
    for section, data_id, level, count in rows:
        sections.setdefault(section, []).append({"data": data_id, "lvl": level, "cnt": count})
    named = [
        GameEntity(
            data_id=data_id,
            zh=f"n{data_id}",
            world="day",
            table="buildings",
            max_lvl=99,
            levels=[],
        )
        for data_id in range(2, 10)
    ]
    return merge(_village(sections), _tables(*named), AT)


class GrowthTests(unittest.TestCase):
    """What was upgraded between two exports, counted per level."""

    def test_only_what_changed_is_listed_the_builders_first_heroes_leading(self) -> None:
        start = _levels(
            ("buildings", 2, 18, 25),
            ("buildings", 2, 19, 300),
            ("units", 3, 4, 1),
            ("heroes", 4, 57, 1),
            ("buildings", 5, 10, 1),
        )
        end = _levels(
            ("buildings", 2, 19, 325),
            ("units", 3, 6, 1),
            ("heroes", 4, 58, 1),
            ("buildings", 5, 10, 1),
        )
        changes = growth(start, end)
        assert [(c.role, c.section, c.data_id, c.zh) for c in changes] == [
            ("builder", "heroes", 4, "n4"),
            ("builder", "buildings", 2, "n2"),
            ("lab", "units", 3, "n3"),
        ]
        assert (changes[1].before, changes[1].after) == ({18: 25, 19: 300}, {19: 325})

    def test_each_village_is_kept_apart(self) -> None:
        changes = growth(_levels(("heroes2", 5, 25, 1)), _levels(("heroes2", 5, 26, 1)))
        assert [(c.world, c.role, c.before, c.after) for c in changes] == [
            ("night", "builder", {25: 1}, {26: 1})
        ]

    def test_pets_equipment_helpers_and_obstacles_are_left_out(self) -> None:
        start = _levels(
            ("pets", 6, 7, 1),
            ("equipment", 7, 10, 1),
            ("helpers", 8, 1, 1),
            ("obstacles", 9, 1, 3),
        )
        end = _levels(
            ("pets", 6, 8, 1),
            ("equipment", 7, 11, 1),
            ("helpers", 8, 2, 1),
            ("obstacles", 9, 1, 1),
        )
        assert growth(start, end) == []

    def test_a_new_building_has_nothing_before_it(self) -> None:
        [change] = growth(_levels(), _levels(("buildings", 9, 1, 1)))
        assert (change.before, change.after) == ({}, {1: 1})

    def test_a_guardian_saved_before_it_had_a_slot_is_no_new_building(self) -> None:
        start = _levels(("guardians", 107000001, 1, 1))
        old = start.model_copy(
            update={
                "day": {"guardians": [start.day["guardians"][0].model_copy(update={"role": None})]}
            }
        )
        [change] = growth(old, _levels(("guardians", 107000001, 2, 1)))
        assert (change.role, change.before, change.after) == ("builder", {1: 1}, {2: 1})

    def test_a_row_with_no_level_is_not_counted(self) -> None:
        """The Crafting Station writes no `lvl`."""
        start = merge(_village({"buildings": [{"data": 1000097}]}), None, AT)
        assert growth(start, _levels()) == []


class SettingsMenuTests(unittest.TestCase):
    """The three screens the village export sits behind, on live frames of each.

    Every step of `export` is a fixed coordinate, so these readers are what
    stands between a menu that did not open and a tap landing wherever the
    coordinate happens to point. On the unscrolled page that is a settings
    toggle, which flips a game setting and reports nothing.
    """

    def test_the_settings_page_needs_both_its_button_and_its_account_band(self) -> None:
        """The button alone answers on a battle result screen, whose 回營 lands in the same box."""
        assert settings_open((FRAMES / "hud_settings.png").read_bytes())
        assert not settings_open((FRAMES / "hud_more_settings_top.png").read_bytes())
        assert not settings_open((FRAMES / "battle_result.png").read_bytes())
        assert not settings_open((FRAMES / "shield_sheet.png").read_bytes())

    def test_the_more_settings_page_is_read_at_any_scroll_position(self) -> None:
        """The back arrow, which is the one feature the settings page does not have."""
        assert more_settings_open((FRAMES / "hud_more_settings_top.png").read_bytes())
        assert more_settings_open((FRAMES / "hud_more_settings_export_row.png").read_bytes())
        assert not more_settings_open((FRAMES / "hud_settings.png").read_bytes())

    def test_the_export_row_answers_only_where_the_copy_button_really_is(self) -> None:
        assert export_row((FRAMES / "hud_more_settings_export_row.png").read_bytes()) == (
            1163,
            571,
        )
        # The top of the same page: the copy coordinate is over a settings
        # toggle there, so this is the reading that must not be a tap.
        assert export_row((FRAMES / "hud_more_settings_top.png").read_bytes()) is None
        # And the settings page, whose pale panel fills the box the white JSON
        # label is looked for in. It is the green button test that rules this
        # one out, which is why neither feature is read alone.
        assert export_row((FRAMES / "hud_settings.png").read_bytes()) is None

    def test_every_page_of_the_profile_window_shows_its_x(self) -> None:
        """Which is what the export checks before it taps 設定, and before it closes."""
        for name in (
            "hud_settings.png",
            "hud_more_settings_top.png",
            "hud_more_settings_export_row.png",
        ):
            assert window_open((FRAMES / name).read_bytes()), name
        assert not window_open((FRAMES / "hud_day.png").read_bytes())

    def test_no_other_recorded_screen_reads_as_one_of_these(self) -> None:
        """Swept over every other committed frame: battles, villages, menus, dialogs.

        A false positive here is worse than a false negative, because these
        readers exist to authorise a tap.
        """
        others = sorted(
            path
            for path in FRAMES.glob("*.png")
            if not path.name.startswith(("hud_settings", "hud_more_settings"))
        )
        assert len(others) > 50
        for path in others:
            png = path.read_bytes()
            try:
                readings = (settings_open(png), more_settings_open(png), export_row(png))
            except ValueError:
                continue  # a fixture masked to another size, not a screen
            assert readings == (False, False, None), path.name


# Where the storage bars and the loot panel sat before the 2026-10 overhaul. The
# frames recorded then still pin how those rows are read — the trims, the gloss,
# the village showing through, the panel fading in — so they are read at that
# place rather than thrown away.
LEGACY_GEOMETRY = {
    "STOCK_ROW_BOUNDS": ((33, 72), (117, 156), (200, 239)),
    "STOCK_RIGHT": 1512,
    "PANEL_LEFT": 74,
    "PANEL_RIGHT": 215,
    "ROW_BOUNDS": ((126, 156), (173, 203), (220, 250)),
}


def _at_legacy_geometry(case: unittest.TestCase) -> None:
    """Read this test case's frames at the place the bars and the loot panel had before the overhaul."""
    for name, value in LEGACY_GEOMETRY.items():
        patcher = patch.object(scout_parser, name, value)
        patcher.start()
        case.addCleanup(patcher.stop)


def _legacy_stock(png: bytes, builder: bool = False) -> VillageStock | None:
    """`read_stock`, or `read_builder_stock`, at the bars' place before the overhaul."""
    with (
        patch.object(scout_parser, "STOCK_ROW_BOUNDS", LEGACY_GEOMETRY["STOCK_ROW_BOUNDS"]),
        patch.object(scout_parser, "STOCK_RIGHT", LEGACY_GEOMETRY["STOCK_RIGHT"]),
    ):
        return (read_builder_stock if builder else read_stock)(png)


def _covered(png: bytes, y: int) -> bytes:
    """This frame with the corner's + button at height `y` painted over, as a drifting reward would."""
    image = Image.open(io.BytesIO(png)).convert("RGB")
    image.paste((40, 40, 40), (1320, y - 25, 1375, y + 25))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


class WorldTests(unittest.TestCase):
    """Which village a frame shows, read off the green + buttons in the corner column."""

    def test_the_home_village_carries_the_shields_button(self) -> None:
        assert current_world((FRAMES / "hud_day.png").read_bytes()) == "day"

    def test_the_builder_base_carries_one_button_higher_up(self) -> None:
        """It has no shield and no dark elixir, and a real-time mode cannot grow a shield."""
        assert current_world((FRAMES / "hud_night.png").read_bytes()) == "night"

    def test_either_home_button_alone_still_names_the_home_village(self) -> None:
        """Something drifting over one button does not hand the village to the other map."""
        day = (FRAMES / "hud_day.png").read_bytes()
        assert current_world(_covered(day, DAY_SHIELD_PLUS)) == "day"
        assert current_world(_covered(day, DAY_GEMS_PLUS)) == "day"
        assert current_world(_covered(_covered(day, DAY_GEMS_PLUS), DAY_SHIELD_PLUS)) is None

    def test_the_home_gems_height_is_not_believed_beside_the_builder_bases_button(self) -> None:
        """That height is open map on the builder base; only the shield's is structural."""
        day = Image.open(FRAMES / "hud_day.png").convert("RGB")
        night = Image.open(FRAMES / "hud_night.png").convert("RGB")
        box = (1320, DAY_GEMS_PLUS - 25, 1375, DAY_GEMS_PLUS + 25)
        night.paste(day.crop(box), box[:2])
        out = io.BytesIO()
        night.save(out, format="PNG")
        assert current_world(out.getvalue()) == "night"

    def test_the_build_panel_reads_as_no_village(self) -> None:
        """It moves the column left, and its green progress bars carry no cross."""
        for name in (
            "hud_day_build_panel.png",
            "hud_day_lab_panel.png",
            "hud_night_build_panel.png",
        ):
            assert current_world((FRAMES / name).read_bytes()) is None, name

    def test_a_tooltip_over_the_buttons_reads_as_no_village(self) -> None:
        """A tooltip hangs under its bar, over the buttons below it.

        The builder base's gold one covers its only button and the home
        village's dark one both of its own; the elixir one leaves the shield's.
        `read_ceilings` taps a tooltip it left open shut again.
        """
        assert current_world((FRAMES / "hud_tip_night_gold.png").read_bytes()) is None
        assert current_world((FRAMES / "hud_tip_day_dark.png").read_bytes()) is None
        assert current_world((FRAMES / "hud_tip_day_elixir.png").read_bytes()) == "day"

    def test_only_the_village_frames_read_as_a_village(self) -> None:
        """Battles, the scout screen, settings and every frame from before the overhaul are neither."""
        villages = {
            "hud_day.png": "day",
            "hud_day_shield_split.png": "day",
            "hud_tip_day_gold.png": "day",
            "hud_tip_day_elixir.png": "day",
            "hud_tip_day_gold_pale.png": "day",
            "hud_tip_day_elixir_pale.png": "day",
            "hud_night.png": "night",
            "home_markers_lit_orange.png": "day",
            "hero_hall_menu_maxed.png": "day",
            "menu_upgrading.png": "day",
            "night_stock_leading_three.png": "night",
            "night_cart_marker.png": "night",
            "night_clock_ready.png": "night",
            "night_clock_selected.png": "night",
            "night_clock_boosting.png": "night",
            "night_menu_beside_progress_bar.png": "night",
            "night_dock_view.png": "night",
            "night_cart_no_marker.png": "night",
            "night_cart_full.png": "night",
            "hud_day_shield_up.png": "day",
            "hud_day_shield_minutes.png": "day",
            "daily_stars_none.png": "day",
            "daily_stars_four.png": "day",
            "view_wall_selected.png": "night",
            "view_wall_batch_selected.png": "night",
            "night_pinch_in_before.png": "night",
            "night_pinch_in_after.png": "night",
            "night_pinch_edge_before.png": "night",
            "night_pinch_edge_after.png": "night",
            "night_pinch_corner_before.png": "night",
            "night_pinch_corner_after.png": "night",
        }
        for path in sorted(FRAMES.glob("*.png")):
            try:
                world = current_world(path.read_bytes())
            except ValueError:
                continue  # a fixture masked to another size, not a screen
            assert world == villages.get(path.name), path.name

    def test_the_screen_size_is_checked(self) -> None:
        small = io.BytesIO()
        Image.new("RGB", (800, 450)).save(small, format="PNG")
        with pytest.raises(ValueError, match="1600x900"):
            current_world(small.getvalue())


class StockTests(unittest.TestCase):
    """The storage bars in the corner, read at their place since the overhaul."""

    def test_the_home_village_reads_three_rows(self) -> None:
        assert read_stock((FRAMES / "hud_day.png").read_bytes()) == VillageStock(
            gold=38180400, elixir=28000000, dark=334555
        )

    def test_a_leading_three_is_a_digit_and_not_the_village(self) -> None:
        """A real 3 reads 24 off these bars, where the old trim line of 23 cut
        both 3s and read 3 361 479 as 61 479.
        """
        night = (FRAMES / "night_stock_leading_three.png").read_bytes()
        assert read_builder_stock(night) == VillageStock(gold=6000000, elixir=3361479, dark=0)

    def test_the_builder_base_storages_are_read_two_rows_deep(self) -> None:
        """Three would read the gems bar, which sits at exactly the dark row's y.

        `read_stock` on the builder base reports the gem count as dark elixir,
        so that village is read two rows deep and its `dark` is 0.
        """
        night = (FRAMES / "hud_night.png").read_bytes()
        assert read_builder_stock(night) == VillageStock(gold=6000000, elixir=5600000, dark=0)
        assert read_stock(night) == VillageStock(gold=6000000, elixir=5600000, dark=5708)

    def test_the_gems_bar_is_the_fourth_row_at_home_and_the_third_on_the_builder_base(
        self,
    ) -> None:
        for name, world, gems in (
            ("hud_day", "day", 5708),
            ("hud_day_shield_up", "day", 4319),
            ("hud_night", "night", 5708),
            ("night_cart_full", "night", 2227),
            ("view_wall_selected", "night", 3107),
        ):
            assert read_gems((FRAMES / f"{name}.png").read_bytes(), world) == gems, name

    def test_a_tooltip_over_the_gems_row_reads_its_own_figure_and_the_storages_fail(self) -> None:
        """Why the gems are read only off a frame whose storages read: 寶庫中 ： 0 over a dimmed 5 708."""
        tip = (FRAMES / "hud_tip_day_elixir.png").read_bytes()
        assert current_world(tip) == "day"
        assert read_gems(tip, "day") == 0
        assert read_stock(tip) is None

    def test_a_battle_draws_the_same_bars(self) -> None:
        """Which is why `_home` will not take a battle for the village off them."""
        battle = (FRAMES / "hud_battle.png").read_bytes()
        assert read_stock(battle) is not None
        assert in_battle(battle)

    def test_a_collector_marker_behind_the_dark_row_does_not_hide_the_village(self) -> None:
        """The dark row has its own left edge because its number is the shortest.

        Measured live: a collector's own full marker floated behind that row and
        laid ink from x 1300 to 1338, which failed the row — and `read_stock`
        failing is how `_home` decides it is not on the home village.

        Gold is what stops the other two rows moving with it. This frame holds
        14 000 000, whose leading digit reaches back past the marker: given the
        dark row's edge it reads back 4 000 000, which is the truncation this
        project treats as the dangerous kind of wrong.
        """
        stock = _legacy_stock((FRAMES / "home_marker_over_bars.png").read_bytes())
        assert stock is not None
        assert (stock.gold, stock.elixir, stock.dark) == (14000000, 17254813, 460500)

    def test_a_marker_plate_behind_a_bar_neither_eats_nor_adds_a_leading_digit(self) -> None:
        """Three parks of one village, each read wrong while the plate counted as ink.

        A collector marker's cream plate seen through a bar's translucent end
        is pale where the digits are white, and it joined the leading digit:
        4 317 549 read as 317 549 on the jungle park, 8 780 030 as 780 030 on a
        bought scenery's, and a scrap of plate in front of the 4 read as a
        leading 1, 14 317 549.
        """
        cases = {
            "stock_plates_behind_bars.png": (8756807, 4317549, 382282),
            "stock_plates_behind_bars_bought.png": (8780030, 4337824, 382282),
            "stock_plate_scrap_leading.png": (8756807, 4317549, 382282),
            # Read None for the same reason before, a plate fused to the 1 of 10.
            "day_shield_first_number_fused.png": (8522469, 10673893, 436817),
        }
        for name, (gold, elixir, dark) in cases.items():
            stock = _legacy_stock((FRAMES / name).read_bytes())
            assert stock == VillageStock(gold=gold, elixir=elixir, dark=dark), name

    def test_white_scenery_in_a_gap_does_not_fuse_two_digits(self) -> None:
        """A pale decoration behind the dark bar's empty end filled the gap of 114 647.

        It is as unsaturated as the digits and only a few levels dimmer, so it
        took the digits' core to tell them apart; without it the frame read
        None and a farming run stalled on its baseline.
        """
        stock = _legacy_stock((FRAMES / "stock_white_behind_dark_bar.png").read_bytes())
        assert stock == VillageStock(gold=4354835, elixir=1965891, dark=114647)

    def test_a_village_showing_through_the_bars_is_left_out_of_the_digits(self) -> None:
        """The shoreline behind a bar at 45% once fused the 779 of 10 779 278.

        It is paler than the digits are white, and `STOCK_BAR_SATURATION`
        leaves it out of the ink.
        """
        frame = (FRAMES / "home_storages_camera_bleed.png").read_bytes()
        assert _legacy_stock(frame) == VillageStock(gold=7508791, elixir=10779278, dark=400000)


class WorldChoiceTests(unittest.TestCase):
    """Which village a series plays, which is never one it had to sail to."""

    def _series(self, plan: str | None = None) -> tuple[AttackSeries, MagicMock]:
        with (
            patch.object(commands, "_controller"),
            patch.object(commands, "_settle_game", return_value=None),
            patch.object(commands, "_planner", return_value=None),
            patch.object(commands.ConfigStore, "load", return_value=AppConfig()),
            patch.object(commands, "_rest", return_value=None),
            patch.object(commands, "AttackRunner") as runner,
            patch.object(world_ui, "cross") as sailed,
        ):
            runner.return_value.run.return_value = AttackReport(outcome="stock_full")
            runner.return_value.configure_mock(played=None, holding=None, capacity=None, cart=None)
            series = commands.attack(AttackOptions(plan=plan, rounds=1), _frames(self))
        sailed.assert_not_called()
        return series, runner

    def test_with_no_plan_the_runner_plays_the_village_it_finds(self) -> None:
        """Left for the runner to read, so a frame that is no village yet is not a guess."""
        _, runner = self._series()
        assert runner.call_args.kwargs["world"] is None
        assert runner.return_value.run.call_count == 1

    def test_a_plan_pins_the_village_it_was_written_for(self) -> None:
        _, runner = self._series("night_flat")
        assert runner.call_args.kwargs["world"] == "night"


class NightAttackTests(unittest.TestCase):
    """The builder base half of the attack loop, and the two screens only it has."""

    def _runner(self) -> AttackRunner:
        return AttackRunner(
            adb=AdbController(endpoint=AdbEndpoint(port=16384)),
            display=DisplayTarget(logical_id="1", physical_id="2"),
            world="night",
            thresholds=LootThresholds(),
        )

    def test_the_attack_dialog_needs_its_panel_as_well_as_its_button(self) -> None:
        """A village is mostly grass, and the button it offers is green.

        Measured through the button's own box, a home village battlefield reads
        up to 0.69 of button green against the dialog's own 0.63 — so the green
        alone is not a screen. What no battlefield has behind it is the dialog's
        cream panel.
        """
        assert night_attack_menu((FRAMES / "night_menu.png").read_bytes())
        for other in ("night_searching", "night_cards", "world_day", "attack_menu"):
            assert not night_attack_menu((FRAMES / f"{other}.png").read_bytes()), other

    def test_the_matchmaker_is_read_off_its_cancel_button(self) -> None:
        """It has no timer and no other feature; the red button is the whole screen."""
        assert searching_opponent((FRAMES / "night_searching.png").read_bytes())
        for other in ("night_menu", "night_cards", "world_day", "battle_result"):
            assert not searching_opponent((FRAMES / f"{other}.png").read_bytes()), other

    def test_the_home_search_is_read_off_its_return_plate(self) -> None:
        """Searching or given up, by the 回營 plate over the blur, and on no other committed frame."""
        found = {path.name for path in FRAMES.glob("*.png") if home_search(path.read_bytes())}
        assert found == {"search_failed.png", "searching_home.png"}

    def test_the_card_row_puts_the_machine_first_where_the_home_village_puts_it_last(self) -> None:
        """Which is why the split is read off the `xN` corner rather than off a group index.

        The home village orders its row troops-then-heroes and the builder base
        leads with the machine, so a positional split is wrong in one of the
        two. Only troops carry a count in either.
        """
        png = (FRAMES / "night_cards.png").read_bytes()
        groups = card_groups(png)
        assert groups == [[164], [307, 433, 560, 686, 813]]
        slots = [slot for group in groups for slot in group]
        assert counted_cards(png, slots) == [307, 433, 560, 686, 813]

    def test_the_builder_base_count_fails_rather_than_reading_wrongly(self) -> None:
        """It writes `4x` where the home village writes `x4`, half as big again.

        Its digits miss every template far enough that the 4 comes back as a 9,
        which `COUNT_DIGIT_TOLERANCE` would accept. None costs the fallback tap
        count; a 9 costs the burst that follows it.
        """
        png = (FRAMES / "night_cards.png").read_bytes()
        assert all(card_count(png, slot) is None for slot in (307, 433, 560, 686, 813))

    def test_the_machine_goes_in_ahead_of_the_troops(self) -> None:
        """The other way round from the home village, where the heroes follow the army.

        Here the machine is the army's cover, so it lands first and the troops
        follow once it has walked into the fire. How long that is comes off the
        plan, which is why `troops_after` is required on it.
        """
        runner = self._runner()
        order: list[str] = []
        with (
            patch.object(AttackRunner, "_settle_camera", return_value=b""),
            patch.object(AttackRunner, "_settle_zoom", return_value=b""),
            patch.object(attack, "card_groups", return_value=[[164], [307]]),
            patch.object(attack, "counted_cards", return_value=[307]) as counted,
            patch.object(attack, "live_cards", return_value=[164]),
            patch.object(AttackRunner, "_night_plan", return_value=plans.default_night()),
            patch.object(AttackRunner, "_flank", return_value=(DEPLOY_LINES["top_left"], None)),
            patch.object(
                AttackRunner,
                "_drop_singles",
                side_effect=lambda *a, **k: (order.append("machine"), ([164], [164]))[1],
            ),
            patch.object(AttackRunner, "_hold", side_effect=lambda *a: order.append("hold")),
            patch.object(
                AttackRunner, "_spread_night", side_effect=lambda *a: order.append("troops") or []
            ),
        ):
            assert runner._deploy_night(b"") == ([164], [307])
        assert order == ["machine", "hold", "troops"]
        # Troops are told from the machine on the builder base's own line.
        assert counted.call_args.args[2] == NIGHT_COUNT_WHITE_RATIO

    def test_the_flat_plan_names_side_a_by_tile_and_carries_no_spells(self) -> None:
        plan = plans.default_night()
        assert plan.tile_span == TileSpan(side="A", start=34, end=0)
        assert plan.troops_after > 0
        assert not plan.hero_points
        # A battle whose frame gives no lattice plays the top-left preset flank.
        assert deploy_candidates(plan)[0] == DEPLOY_LINES["top_left"]

    def test_a_stage_that_ends_on_a_village_ends_the_round(self) -> None:
        """The ordinary attack: one deployment, and the game goes home afterwards."""
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b""),
            patch.object(attack, "read_builder_stock", return_value=None),
            patch.object(AttackRunner, "_find_opponent", return_value=b""),
            patch.object(AttackRunner, "_deploy_night", return_value=([164], [307])) as deployed,
            patch.object(AttackRunner, "_wait_out_night"),
            patch.object(AttackRunner, "_next_stage", return_value=None),
        ):
            report = runner.run()
        assert (report.world, report.phases) == ("night", 1)
        assert deployed.call_count == 1

    def test_the_stages_played_before_another_device_took_over_still_count(self) -> None:
        """`takeover` counts this village's battles by `phases`.

        Measured 2026-10-09: a round taken over in its second stage reported 0.
        """
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b""),
            patch.object(attack, "read_builder_stock", return_value=None),
            patch.object(AttackRunner, "_find_opponent", return_value=b""),
            patch.object(AttackRunner, "_deploy_night", return_value=([164], [307])),
            patch.object(
                AttackRunner, "_wait_out_night", side_effect=[None, SessionTakenError("taken")]
            ),
            patch.object(AttackRunner, "_next_stage", return_value=b""),
        ):
            report = runner.run()
        assert (report.outcome, report.phases) == ("session_taken", 2)

    def test_a_stage_another_device_took_over_is_left_at_once(self) -> None:
        """The card row shows through the dialog, which would read as a second stage."""
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "battle_over", return_value=False),
            patch.object(attack, "refuse_taken", side_effect=SessionTakenError("taken")),
            patch.object(attack, "card_drained") as drained,
            patch.object(AdbController, "tap_many") as tapped,
            pytest.raises(SessionTakenError),
        ):
            runner._wait_out_night([164], [307])
        drained.assert_not_called()
        tapped.assert_not_called()

    def test_a_second_stage_puts_the_army_down_again(self) -> None:
        """**Nothing predicts it.** The game offers a second base after a first attack

        takes the whole of one, and the condition for that is the sort of rule
        that changes between releases — so the loop asks the question that
        cannot go stale, which is whether it is back on a village, and plays
        whatever else it is shown.
        """
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b""),
            patch.object(attack, "read_builder_stock", return_value=None),
            patch.object(AttackRunner, "_find_opponent", return_value=b""),
            patch.object(AttackRunner, "_deploy_night", return_value=([164], [307])) as deployed,
            patch.object(AttackRunner, "_wait_out_night"),
            patch.object(AttackRunner, "_next_stage", side_effect=[b"", None]),
        ):
            report = runner.run()
        assert report.phases == 2
        assert deployed.call_count == 2

    def test_the_stages_are_capped_even_if_the_game_keeps_offering(self) -> None:
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b""),
            patch.object(attack, "read_builder_stock", return_value=None),
            patch.object(AttackRunner, "_find_opponent", return_value=b""),
            patch.object(AttackRunner, "_deploy_night", return_value=([], [307])),
            patch.object(AttackRunner, "_wait_out_night"),
            patch.object(AttackRunner, "_next_stage", return_value=b""),
        ):
            report = runner.run()
        assert report.phases == attack.NIGHT_PHASES

    def test_a_pass_that_drained_nothing_ends_the_row_rather_than_moving_the_flank(self) -> None:
        """`live_cards` is the home village's spent-card test and does not hold here.

        A builder base card greys when the troops it put out die, not when it
        empties: measured over one recorded attack, all five read `0x` on the
        frame after the first pass while every one was still in colour, and they
        greyed one at a time over the next thirty seconds. Believed, that cost
        four more passes into empty cards — and since each drained nothing, the
        flank was pushed 280 px away from a village the army had already reached.
        """
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "card_drained", side_effect=[[307], []]),
            patch.object(AdbController, "tap_many") as tapped,
        ):
            runner._spread_night([307, 433], ((600, 110), (230, 380)), 0)
        # Two cards over two passes: the one that drained, and the one that
        # proved the row empty. No third, and no pushed-out line.
        assert tapped.call_count == 4

    def test_a_row_that_keeps_draining_keeps_getting_passes(self) -> None:
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "card_drained", return_value=[307]),
            patch.object(AdbController, "tap_many") as tapped,
        ):
            runner._spread_night([307], ((600, 110), (230, 380)), 0)
        assert tapped.call_count == attack.DEPLOY_PASSES

    def test_the_army_spreads_across_the_lanes_as_well_as_along_them(self) -> None:
        """One line puts the whole builder-base army in single file.

        Measured on a recorded round, six troop cards emptied onto the twelve
        points of one 458 px flank — about two troops a point, and every one of
        them inside a splash radius of its neighbour. Consecutive taps change
        lane so a card that runs dry partway through has still crossed the band.
        """
        lanes = [
            [(x, 100 * lane) for x in range(0, 1200, 100)] for lane in range(attack.NIGHT_LANES)
        ]
        drops = attack.night_drops(lanes, 0, 6)
        assert [y for _, y in drops] == [0, 100, 200, 0, 100, 200]
        # And still walks the line, rather than stacking the band on one point.
        assert len({x for x, _ in drops}) == 6

    def test_a_round_that_put_nothing_down_reports_no_phase(self) -> None:
        """Counted, such a round says 已進攻並回營 for a battle nothing was played in.

        It is load-bearing rather than cosmetic: `commands.attack` reads
        `phases` to decide whether a round really fought, so a phantom one is
        counted toward the emulator restart and the loot cart, and skips the
        wait the loop would otherwise take.
        """
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b""),
            patch.object(attack, "read_builder_stock", return_value=None),
            patch.object(AttackRunner, "_find_opponent", return_value=b""),
            patch.object(AttackRunner, "_deploy_night", return_value=None),
            patch.object(AttackRunner, "_wait_out_night") as waited,
        ):
            report = runner.run()
        assert (report.phases, waited.call_count) == (0, 0)
        assert report.outcome == "nothing_deployed"

    def test_a_night_round_that_deployed_claims_no_loot_it_never_read(self) -> None:
        """**`deployed`, not `took_loot`**, and the difference is measured.

        Nothing on this village reads loot: its elixir is paid into a cart, and
        the box the home village's panel is read from is battlefield here — 0
        readings gained across 3 214 recorded builder base frames. So a round
        that put troops out can say that and no more, and sharing the home
        village's name for it would put two meanings under one outcome.
        """
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b""),
            patch.object(attack, "read_builder_stock", return_value=None),
            patch.object(AttackRunner, "_find_opponent", return_value=b""),
            patch.object(AttackRunner, "_deploy_night", return_value=([], b"")),
            patch.object(AttackRunner, "_wait_out_night"),
            patch.object(AttackRunner, "_next_stage", return_value=None),
        ):
            report = runner.run()
        assert (report.outcome, report.phases) == ("deployed", 1)

    def test_a_stop_during_the_matchmaker_is_not_a_village_with_nobody_queueing(self) -> None:
        """`_find_opponent` answers None for both, and `takeover` acts on them differently."""
        runner = self._runner()
        runner.should_stop = lambda: True
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b""),
            patch.object(attack, "read_builder_stock", return_value=None),
            patch.object(AttackRunner, "_find_opponent", return_value=None),
        ):
            assert runner.run().outcome == "stopped"

    def test_an_opening_pass_that_landed_nothing_pushes_the_flank_out(self) -> None:
        """Nothing probes the line any more, so the first pass is what tests it.

        A later pass draining nothing is an empty row — one pass taps
        `DROPS_PER_PASS` against a card holding about four. The first one is a
        line the base has grown over, and pushing it out is what the three probe
        troops used to buy.
        """
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "card_drained", side_effect=[[], [307], []]),
            patch.object(AdbController, "tap_many"),
            patch.object(attack, "deploy_line", return_value=[(600, 110)]) as drawn,
        ):
            runner._spread_night([307], ((600, 110), (230, 380)), 0)
        # One band for the opening line and one for the pushed one, and no
        # third: the pass after the one that landed is an empty row, not a bad
        # flank. Each band is `NIGHT_LANES` lines, so the whole of it moves.
        assert [call.args[1:] for call in drawn.call_args_list] == [
            tuple(push_line(((600, 110), (230, 380)), step + lane, attack.SCREEN_CENTRE))
            for step in (0, 1)
            for lane in range(attack.NIGHT_LANES)
        ]

    def test_a_result_screen_that_will_not_close_gets_back_pressed_at_it(self) -> None:
        """The game's own popups sit over the result and answer nothing at 回營.

        They close on a red X in their own corner, so tapping where the button
        would be does nothing however often it is repeated — measured live, one
        held a run for 40 minutes.
        """
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "battle_over", return_value=True),
            patch.object(AdbController, "tap"),
            patch.object(AdbController, "back") as pressed,
        ):
            runner._leave_result()
        assert pressed.call_count == 1

    def test_a_result_screen_that_closes_is_never_pressed_at(self) -> None:
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "battle_over", side_effect=[True, False]),
            patch.object(AdbController, "tap"),
            patch.object(AdbController, "back") as pressed,
        ):
            runner._leave_result()
        assert pressed.call_count == 0

    def test_the_last_tap_landing_is_not_answered_with_back(self) -> None:
        """That tap is unchecked and is the one most likely to have worked.

        The button only comes alive once the stars have flown in, which is what
        the retries are for — so the village can be back by then, and `back`
        there is 確定退出遊戲嗎.
        """
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            # True for every check inside the loop, then False for the read that
            # guards the press: the final tap worked.
            patch.object(
                attack, "battle_over", side_effect=[True] * attack.RESULT_ATTEMPTS + [False]
            ),
            patch.object(AdbController, "tap"),
            patch.object(AdbController, "back") as pressed,
        ):
            runner._leave_result()
        assert pressed.call_count == 0

    def test_a_popup_over_the_base_is_pressed_away_rather_than_tapped_behind(self) -> None:
        """The 攻擊 tap lands on the popup, so the round would spend every attempt on it.

        Measured live on an event reward page: five attempts a round, then
        畫面不在建築大師基地, then the same again — 18 rounds of it, with nothing
        between rounds to clear the screen.
        """
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(
                runner, "_frame", return_value=(FRAMES / "event_reward.png").read_bytes()
            ),
            patch.object(attack, "uncovered", return_value=None) as cleared,
            patch.object(AdbController, "tap") as tapped,
        ):
            assert runner._open_attack_menu() is None
        assert cleared.call_count == attack.HOME_ATTEMPTS
        # And never at 攻擊, which is what was being spent behind the popup.
        assert tapped.call_count == 0

    def test_the_menu_it_opens_tells_the_journal_when_the_stars_reset(self) -> None:
        """The minute under way is added, so no wake lands before the reset, and it is read once."""
        runner = self._runner()
        runner.world = "day"
        village = (FRAMES / "hud_day.png").read_bytes()
        menu = (FRAMES / "attack_menu_stars_reset.png").read_bytes()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", side_effect=[village, menu] * 2),
            patch.object(AttackRunner, "_settle_ceilings"),
            patch.object(AttackRunner, "_visit_cart", return_value=village),
            patch.object(AdbController, "tap"),
            patch.object(attack, "stars_reset_in", wraps=stars_reset_in) as read,
            self.assertLogs(attack.logger, "INFO") as said,
        ):
            before = datetime.now().astimezone()
            assert runner._open_attack_menu() == village
            assert runner._open_attack_menu() == village
            assert read.call_count == 1
            # Past, it is read again on the next menu.
            runner.stars_reset = before
            runner._note_stars_reset(menu)
            assert read.call_count == 2
        told = [one.journal for one in said.records if hasattr(one, "journal")]
        assert [type(one) for one in told] == [StarsReset] * 2
        ahead = told[0].reset_at - before
        assert timedelta(hours=22, minutes=20) <= ahead < timedelta(hours=22, minutes=21)

    def test_a_repainted_card_row_ends_the_stage(self) -> None:
        """A stage can end without a result screen, and waiting for one cost a whole second stage.

        The game opened it with a fresh timer and the surviving troops back in
        their cards; `battle_over` stayed False because a live battle is not a
        result, and the loop spent four minutes tapping a dead machine's card.
        """
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "battle_over", return_value=False),
            patch.object(attack, "refuse_taken"),
            patch.object(attack, "card_drained", side_effect=[[], [307]]),
            patch.object(attack, "selected_cards", return_value=[]),
            patch.object(attack, "battle_speed", return_value=None),
            patch.object(AdbController, "tap_many") as tapped,
        ):
            runner._wait_out_night([164], [307])
        # Two passes: the quiet one, then the repaint that ends it. The quiet
        # one offers the ability once a second for the length of the poll.
        assert tapped.call_count == round(attack.ABILITY_POLL / attack.ABILITY_TAP)

    def test_a_card_losing_the_selection_does_not_end_the_stage(self) -> None:
        """An ability tap moves the selection, which repaints a card's corner too.

        Measured 2026-10-08: a troop card let go of by one ended a second stage
        still in its countdown, and the next three rounds met that battle.
        """
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "battle_over", return_value=False),
            patch.object(attack, "refuse_taken"),
            patch.object(attack, "card_drained", side_effect=[[1052], [1052]]),
            # Selected in the first frame and not the second, then at rest in both.
            patch.object(attack, "selected_cards", side_effect=[[1052], [], [], []]),
            patch.object(attack, "battle_speed", return_value=None),
            patch.object(AdbController, "tap_many") as tapped,
        ):
            runner._wait_out_night([164], [1052])
        # The let-go is played through, and the repaint after it ends the stage.
        assert tapped.call_count == round(attack.ABILITY_POLL / attack.ABILITY_TAP)

    def test_the_head_start_offers_the_ability_every_second(self) -> None:
        """The recharge is about 14 s and a tap costs 50 ms, so only the capture is paced."""
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep") as slept,
            patch.object(AdbController, "tap_many") as tapped,
        ):
            runner._hold(4, [164])
        assert tapped.call_count == 4
        assert slept.call_count == 4

    def test_a_stage_with_no_troop_cards_still_ends_on_the_result(self) -> None:
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "battle_over", side_effect=[False, True]),
            patch.object(attack, "refuse_taken"),
            patch.object(attack, "battle_speed", return_value=None),
            patch.object(AdbController, "tap_many"),
        ):
            runner._wait_out_night([164], [])

    def test_the_last_minute_of_a_stage_is_put_on_4x_once(self) -> None:
        """The same toggle as the home village's, so a second tap would undo it."""
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(runner, "_tap") as tapped,
            patch.object(attack, "battle_over", side_effect=[False] * 3 + [True]),
            patch.object(attack, "refuse_taken"),
            patch.object(attack, "battle_speed", side_effect=[1, 4, 4]),
            patch.object(AdbController, "tap_many"),
        ):
            runner._wait_out_night([164], [])
        tapped.assert_called_once_with(SPEED_UP)

    def test_the_flank_keeps_moving_until_something_lands(self) -> None:
        """Reading the pass index instead gave it exactly one push.

        The pass after the pushed one has an index of 1, so it read as an empty
        row and returned with the whole army still in its cards — against the
        four-step ladder the probing used to walk.
        """
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "card_drained", side_effect=[[], [], [307], []]),
            patch.object(AdbController, "tap_many"),
            patch.object(attack, "deploy_line", return_value=[(600, 110)]) as drawn,
        ):
            assert runner._spread_night([307], ((600, 110), (230, 380)), 0) is not None
        # Pushed twice before anything landed, and not again once it had.
        assert [call.args[1:] for call in drawn.call_args_list] == [
            tuple(push_line(((600, 110), (230, 380)), step + lane, attack.SCREEN_CENTRE))
            for step in (0, 1, 2)
            for lane in range(attack.NIGHT_LANES)
        ]

    def test_a_flank_that_never_takes_a_troop_is_not_a_deployment(self) -> None:
        """`commands.attack` reads `phases` as "did this round really fight"."""
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            patch.object(attack, "card_drained", return_value=[]),
            patch.object(AdbController, "tap_many"),
            patch.object(attack, "deploy_line", return_value=[(600, 110)]),
        ):
            assert runner._spread_night([307], ((600, 110), (230, 380)), 0) is None

    def test_a_machine_that_died_in_the_stage_before_is_not_sent_out_again(self) -> None:
        """The second stage opens with whatever survived, so a dead machine is the norm.

        Its card stays on the row greyed out, and `_drop_singles` would spend its
        whole ladder of spots on it — five taps, each with a settle and a
        capture — before reporting that it took nothing. Skipping it also skips
        the head start, which is the machine's and nobody else's.
        """
        runner = self._runner()
        order: list[str] = []
        with (
            patch.object(AttackRunner, "_settle_camera", return_value=b""),
            patch.object(AttackRunner, "_settle_zoom", return_value=b""),
            patch.object(attack, "card_groups", return_value=[[164], [307]]),
            patch.object(attack, "counted_cards", return_value=[307]),
            # The machine card is grey: its unit died in the stage before.
            patch.object(attack, "live_cards", return_value=[]),
            patch.object(AttackRunner, "_night_plan", return_value=plans.default_night()),
            patch.object(AttackRunner, "_flank", return_value=(DEPLOY_LINES["top_left"], None)),
            patch.object(attack, "deploy_line", return_value=[(600, 110)]),
            patch.object(
                AttackRunner,
                "_drop_singles",
                side_effect=lambda *a, **k: (order.append("machine"), ([], []))[1],
            ),
            patch.object(AttackRunner, "_hold", side_effect=lambda *a: order.append("hold")),
            patch.object(
                AttackRunner, "_spread_night", side_effect=lambda *a: order.append("troops") or []
            ),
        ):
            assert runner._deploy_night(b"") == ([], [307])
        assert order == ["troops"]

    def test_the_second_stage_sends_the_preselected_machine_from_the_field(self) -> None:
        """The surviving machine's card comes back selected, so the field is tapped, not the card.

        Measured on five recorded second stages: the card is drawn at the
        selected width with a white border. Dropping it the usual way spent
        five retries on its ability button and held the troops behind a machine
        already fighting; a tap on the card would only deselect it, and one
        blind tap on the field was swallowed on a live round.
        """
        runner = self._runner()
        order: list[str] = []
        with (
            patch.object(AttackRunner, "_settle_camera", return_value=b""),
            patch.object(AttackRunner, "_settle_zoom", return_value=b""),
            patch.object(attack, "card_groups", return_value=[[164], [307]]),
            patch.object(attack, "counted_cards", return_value=[307]),
            patch.object(attack, "live_cards", return_value=[164]),
            patch.object(AttackRunner, "_night_plan", return_value=plans.default_night()),
            patch.object(AttackRunner, "_flank", return_value=(DEPLOY_LINES["top_left"], None)),
            patch.object(attack, "deploy_line", return_value=[(600, 110)]),
            patch.object(attack.time, "sleep"),
            patch.object(runner, "_frame", return_value=b""),
            # The first spot is swallowed; the second sends it.
            patch.object(attack, "selected_cards", side_effect=[[164], []]),
            patch.object(AdbController, "tap", side_effect=lambda *a: order.append("field")),
            patch.object(
                AttackRunner, "_drop_singles", side_effect=lambda *a, **k: order.append("machine")
            ),
            patch.object(AttackRunner, "_hold", side_effect=lambda *a: order.append("hold")),
            patch.object(
                AttackRunner, "_spread_night", side_effect=lambda *a: order.append("troops") or []
            ),
        ):
            assert runner._deploy_night(b"", 1) == ([164], [307])
        assert order == ["field", "field", "hold", "troops"]

    def test_a_preselected_card_is_read_by_its_white_border(self) -> None:
        """The border is what says the next tap on the field deploys this card."""
        selected = (FRAMES / "night_stage2_cards.png").read_bytes()
        assert selected_cards(selected, [164, 307]) == [164]
        resting = (FRAMES / "night_cards.png").read_bytes()
        assert selected_cards(resting, [164, 307]) == []

    def test_a_selected_machine_card_is_still_a_card(self) -> None:
        """The second stage opens with the machine's card preselected, 118 px wide.

        At the resting ceiling it came apart into two pieces a 1 px sliver of
        its own border kept from rejoining, and the row read as six troops and
        no machine on every recorded second stage.
        """
        png = (FRAMES / "night_stage2_cards.png").read_bytes()
        groups = card_groups(png)
        assert groups == [[164], [307, 433, 560, 686, 813, 939]]
        slots = [slot for group in groups for slot in group]
        assert counted_cards(png, slots) == [307, 433, 560, 686, 813, 939]
        assert live_cards(png, [164]) == [164]

    def test_the_builder_base_counts_a_troop_card_the_home_line_would_call_a_machine(self) -> None:
        """Its counts read lower, and a troop card taken for a machine is never spread.

        Measured 2026-10-08: every `1x` survivor read 0.1474, under the home line,
        and was tapped for an ability once a second instead; a selected troop
        card reads lower again. The machine, selected or not, stays out.
        """
        selected = (FRAMES / "battle_speed_night_1x.png").read_bytes()
        assert 804 not in counted_cards(selected, [804])
        assert counted_cards(selected, [804], NIGHT_COUNT_WHITE_RATIO) == [804]
        reading = commands.read(selected)
        assert 804 in reading.night_counted
        assert 804 not in reading.counted
        stage2 = (FRAMES / "night_stage2_cards.png").read_bytes()
        assert counted_cards(stage2, [164, 307, 939], NIGHT_COUNT_WHITE_RATIO) == [307, 939]
        for name, machine in (("night_cards.png", 164), ("night_battle.png", 163)):
            png = (FRAMES / name).read_bytes()
            assert counted_cards(png, [machine], NIGHT_COUNT_WHITE_RATIO) == [], name

    def test_every_live_machine_is_offered_its_ability_whatever_the_drop_read_said(self) -> None:
        """`field_units` misses a machine whose health bar is no longer green.

        Offering the ability only to the cards read as landed left a machine on
        the field with its ability ready and untouched for the rest of the
        stage; the tap is harmless on a card still holding its unit.
        """
        runner = self._runner()
        held: list[list[int]] = []
        with (
            patch.object(AttackRunner, "_settle_camera", return_value=b""),
            patch.object(AttackRunner, "_settle_zoom", return_value=b""),
            patch.object(attack, "card_groups", return_value=[[164], [307]]),
            patch.object(attack, "counted_cards", return_value=[307]),
            patch.object(attack, "live_cards", return_value=[164]),
            patch.object(AttackRunner, "_night_plan", return_value=plans.default_night()),
            patch.object(AttackRunner, "_flank", return_value=(DEPLOY_LINES["top_left"], None)),
            patch.object(attack, "deploy_line", return_value=[(600, 110)]),
            # The read says nothing landed.
            patch.object(AttackRunner, "_drop_singles", return_value=([], [])),
            patch.object(
                AttackRunner, "_hold", side_effect=lambda seconds, cards: held.append(cards)
            ),
            patch.object(AttackRunner, "_spread_night", return_value=[(600, 110)]),
        ):
            assert runner._deploy_night(b"") == ([164], [307])
        assert held == [[164]]

    def test_a_full_builder_base_stands_down_before_the_search(self) -> None:
        """Its own ceilings, and asked before the search rather than after it.

        The search costs nothing in game but waits on a live player — measured,
        one ran to five and a half minutes — which is the real price of a round
        that had nowhere to put what it won.

        The ceilings are this builder base's real ones, and dark carries none at
        all: that village has no dark elixir bar to tap, so nothing compares the
        0 `read_builder_stock` reports against anything.
        """
        runner = AttackRunner(
            adb=AdbController(endpoint=AdbEndpoint(port=16384)),
            display=DisplayTarget(logical_id="1", physical_id="2"),
            world="night",
            thresholds=LootThresholds(),
            stop_at=90,
        )
        runner._capacity = StorageCapacity(gold=2_050_000, elixir=2_450_000)
        # And the cart, which that village banks elixir in past its storages.
        runner._cart = CartReport(outcome="locked_holding", held=1_500_000, capacity=1_600_000)
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b""),
            patch.object(
                attack,
                "read_builder_stock",
                return_value=VillageStock(gold=1_900_000, elixir=2_300_000, dark=0),
            ),
            patch.object(AttackRunner, "_find_opponent") as searched,
            patch.object(AdbController, "back"),
        ):
            report = runner.run()
        assert report.stock_full
        assert searched.call_count == 0

    def test_a_builder_base_short_of_its_limits_keeps_farming(self) -> None:
        """**All** the watched resources, not any one of them, the same as the home village."""
        runner = AttackRunner(
            adb=AdbController(endpoint=AdbEndpoint(port=16384)),
            display=DisplayTarget(logical_id="1", physical_id="2"),
            world="night",
            thresholds=LootThresholds(),
            stop_at=90,
        )
        runner._capacity = StorageCapacity(gold=2_050_000, elixir=2_450_000)
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b""),
            patch.object(
                attack,
                "read_builder_stock",
                # Gold is past 90% of its 2 050 000 and elixir is not, which is
                # one round more rather than a run standing down.
                return_value=VillageStock(gold=1_900_000, elixir=2_000_000, dark=0),
            ),
            patch.object(AttackRunner, "_find_opponent", return_value=None) as searched,
        ):
            report = runner.run()
        assert not report.stock_full
        assert searched.call_count == 1

    def test_nobody_matched_is_reported_rather_than_deployed_into(self) -> None:
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b""),
            patch.object(attack, "read_builder_stock", return_value=None),
            patch.object(AttackRunner, "_find_opponent", return_value=None),
            patch.object(AttackRunner, "_deploy_night") as deployed,
        ):
            report = runner.run()
        assert (report.phases, deployed.call_count) == (0, 0)


class ParkCameraTests(unittest.TestCase):
    """Running the camera into the map corner every remembered coordinate was measured from."""

    def _park(
        self,
        shifts: list[tuple[int, int]],
        world: str = "day",
        markers: tuple[tuple[int, int] | None, ...] = ((442, 542),),
        corner: bool = False,
        zooms: list[bool] | None = None,
    ) -> tuple[MagicMock, bool]:
        adb = MagicMock()
        with (
            patch.object(world_ui.time, "sleep") as self.slept,
            patch.object(world_ui, "view_shift", side_effect=shifts),
            patch.object(world_ui, "pinch_zoomed", side_effect=zooms, return_value=True),
            patch.object(world_ui, "current_world", return_value=world if self.village else None),
            patch.object(world_ui, "boat_marker", side_effect=markers) as self.looked,
        ):
            parked = world_ui.park_camera(
                adb, DisplayTarget(logical_id="1", physical_id="2"), world, corner=corner
            )
        return adb, parked

    looked: MagicMock
    slept: MagicMock
    # Whether a village still reads on the frame after a pinch that slid.
    village = True
    # A park pinches out, proves it with a pinch in, and pinches out again.
    OUT = ("out", "in", "out")

    def test_a_bought_scenery_is_dragged_to_the_middle_before_its_pinch(self) -> None:
        """A pinch about the middle can change the village's size and not where it sits.

        Pinched in from the corner, the same gesture left the village up to
        100 px from one park to the next.
        """
        adb, parked = self._park([(0, 0)] * 2, markers=(None,))
        assert parked is True
        drag = call.swipe(
            *world_ui.CENTRE_DRAGS["bought"],
            world_ui.CENTRE_MS,
            DisplayTarget(logical_id="1", physical_id="2"),
        )
        pinch = call.zoom(
            "in",
            1,
            world_ui.COC_PACKAGE,
            DisplayTarget(logical_id="1", physical_id="2"),
            world_ui.CENTRED_PINCH,
        )
        assert adb.mock_calls.index(drag) < adb.mock_calls.index(pinch)
        # No marker at the far corner is what says the scenery was bought, and
        # the park settles once: no pinch at the corner to confirm it first.
        assert [c.args[0] for c in adb.zoom.call_args_list] == [*self.OUT, "in"]
        assert adb.swipe.call_count == world_ui.PARK_STILL + 1

    def test_the_builder_base_is_dragged_to_the_middle_and_not_pinched(self) -> None:
        """It has no scenery to buy, so its far zoom is the scale everything was measured at."""
        adb, _ = self._park([(0, 0), (0, 0)], world="night", markers=())
        assert adb.swipe.call_args_list[-1].args[:2] == world_ui.CENTRE_DRAGS["night"]
        assert [c.args[0] for c in adb.zoom.call_args_list] == [*self.OUT]

    def test_a_bought_scenery_is_brought_back_to_where_a_free_one_parks(self) -> None:
        """Its far zoom draws no markers at all, so nothing measured on a free one holds there.

        Measured on one: from its park, this one gesture put the village at the
        jungle park's size and pixels, and every marker came back.
        """
        adb, parked = self._park([(0, 0), (0, 0)], markers=(None, (467, 536)), corner=True)
        assert parked is True
        assert adb.zoom.call_args_list[-1] == call(
            "in",
            1,
            world_ui.COC_PACKAGE,
            DisplayTarget(logical_id="1", physical_id="2"),
            world_ui.BOUGHT_PINCH,
        )

    def test_a_pinch_that_brings_no_marker_back_is_undone(self) -> None:
        """A free scenery whose marker something covered, which the pinch carries off screen.

        Left in, every coordinate the run went on to tap would be off by twice
        the scale with nothing saying so.
        """
        adb, parked = self._park([(0, 0)] * 4, markers=(None, None), corner=True)
        assert parked is True
        assert [c.args[0] for c in adb.zoom.call_args_list] == [*self.OUT, "in", *self.OUT]
        assert adb.swipe.call_count == 2 * world_ui.PARK_STILL

    def test_a_free_scenery_is_left_at_its_far_zoom(self) -> None:
        """Its park has the boat's marker on screen, which is what tells the two apart."""
        adb, _ = self._park([(0, 0), (0, 0)])
        assert [c.args[0] for c in adb.zoom.call_args_list] == [*self.OUT]
        assert adb.swipe.call_args_list[-1].args[:2] == world_ui.CENTRE_DRAGS["free"]

    def test_the_builder_base_has_no_scenery_to_tell_apart(self) -> None:
        """Its boat's marker sits under the button column at every park."""
        adb, _ = self._park([(0, 0), (0, 0)], world="night", markers=())
        self.looked.assert_not_called()
        assert [c.args[0] for c in adb.zoom.call_args_list] == [*self.OUT]

    def test_the_swipes_stop_when_the_picture_does(self) -> None:
        """A fixed count was the bug: five was half what this account needed.

        Measured live, a home village parked once still moved (131, -65) when
        parked again, and the boat sat 130 px below every candidate spot for it.
        """
        adb, parked = self._park([(131, -65), (65, -33), (0, 0), (0, 0)], corner=True)
        assert parked is True
        assert adb.swipe.call_count == 4

    def test_one_still_reading_is_not_a_clamp(self) -> None:
        """A swipe the game swallowed looks exactly like a camera that has arrived."""
        adb, parked = self._park([(0, 0), (65, -33), (0, 0), (0, 0)], corner=True)
        assert parked is True
        assert adb.swipe.call_count == 4

    def test_the_camera_is_pinched_out_before_a_single_swipe_is_read(self) -> None:
        """The walk is only bounded at the far zoom, so the park establishes it itself.

        Measured at the far limit, the home village crosses its whole 352 px
        range in one swipe and the builder base does not measurably pan at all.
        Measured two pinches in, the camera runs off the village into the map's
        dark border, was still moving after fourteen swipes, and `view_shift`
        read a real 221 px move as (0, 0) — the answer that means *arrived*. So
        every reading below depends on the pinch having happened first.
        """
        adb, parked = self._park([(0, 0), (0, 0)])
        assert parked is True
        # Before any swipe is read, rather than merely somewhere in the call: a
        # pinch after the walk settles the scale for the next caller and leaves
        # this one's own readings taken at whatever zoom it was handed.
        #
        # Every argument pinned, because each one is load-bearing and none of
        # them is asserted anywhere else: one pinch covers two thirds of the
        # range rather than all of it, and a gesture with no display named goes
        # to every touch node, where MuMu's launcher takes two fingers as a
        # switch away from the game.
        display = DisplayTarget(logical_id="1", physical_id="2")
        first_swipe = next(i for i, c in enumerate(adb.mock_calls) if c[0] == "swipe")
        assert [c for c in adb.mock_calls[:first_swipe] if c[0] == "zoom"] == [
            call.zoom("out", world_ui.ZOOM_PINCHES, world_ui.COC_PACKAGE, display),
            call.zoom("in", 1, world_ui.COC_PACKAGE, display),
            call.zoom("out", world_ui.ZOOM_PINCHES, world_ui.COC_PACKAGE, display),
        ]

    def test_a_pinch_the_game_read_as_a_drag_is_sent_again(self) -> None:
        """It moves the camera at the scale it was, and the walk then clamps there all the same.

        Measured 2026-11-17 (#667): both pinches two seconds after a battle slid
        the builder base 828 px right, the park reported parked zoomed in, and
        the cart's first spot sailed the boat to the home village.
        """
        adb, parked = self._park([(0, 0), (0, 0)], world="night", markers=(), zooms=[False, True])
        assert parked is True
        assert [c.args[0] for c in adb.zoom.call_args_list] == ["out", "in", *self.OUT]

    def test_the_games_activity_is_started_again_before_a_slid_pinch_is_repeated(self) -> None:
        """Pinching again alone left the one-finger state once; the start did 5 times of 5.

        Measured 2026-11-18 on the builder base: the state held through a second
        test and a 20 s wait, and the first pinch after the start zoomed.
        """
        adb, parked = self._park([(0, 0), (0, 0)], world="night", markers=(), zooms=[False, True])
        assert parked is True
        adb.launch_app.assert_called_once_with(world_ui.COC_PACKAGE)
        moves = [c for c in adb.mock_calls if c[0] in ("zoom", "launch_app")]
        assert [c[0] for c in moves[:4]] == ["zoom", "zoom", "launch_app", "zoom"]
        assert call(world_ui.FRONT_SETTLE) in self.slept.call_args_list

    def test_nothing_is_started_over_a_screen_that_is_no_village(self) -> None:
        """Another device's login sheet fails the pinch test too, and the launch would log back in."""
        self.village = False
        adb, parked = self._park([], world="night", markers=(), zooms=[False, True])
        assert parked is False
        adb.launch_app.assert_not_called()
        assert [c.args[0] for c in adb.zoom.call_args_list] == ["out", "in"]

    def test_a_pinch_that_zoomed_starts_nothing(self) -> None:
        adb, parked = self._park([(0, 0), (0, 0)], world="night", markers=())
        assert parked is True
        adb.launch_app.assert_not_called()

    def test_a_park_whose_pinches_keep_sliding_is_not_parked(self) -> None:
        """Every coordinate after it would be tapped at a scale nobody read."""
        tries = world_ui.PINCH_TRIES
        adb, parked = self._park([], world="night", markers=(), zooms=[False] * tries)
        assert parked is False
        assert [c.args[0] for c in adb.zoom.call_args_list] == ["out", "in"] * tries
        assert adb.launch_app.call_count == tries - 1
        adb.swipe.assert_not_called()

    def test_a_walk_full_of_spoilt_readings_still_has_room_to_finish(self) -> None:
        """What `PARK_SWIPES`' slack is for, and nothing else was pinning it.

        The real walk is one swipe and two confirmations, so three would cover
        both villages — but a camera that has already stopped still reads
        non-zero sometimes (`view_shift` answers in steps of 65 px and the
        builder base animates; measured live, a parked home village spent three
        swipes where two would have done), and each of those resets the count.
        A ceiling sized to the measured walk turns that into a False, which
        `GameRunner._home` reads as there being no village to work on.
        """
        adb, parked = self._park([(65, -33)] * 7 + [(0, 0), (0, 0)], corner=True)
        assert parked is True
        assert adb.swipe.call_count == 9

    def test_a_camera_that_never_settles_is_reported_rather_than_trusted(self) -> None:
        """False is what the callers act on; pressing past it taps water for four minutes."""
        adb, parked = self._park([(65, -33)] * world_ui.PARK_SWIPES)
        assert parked is False
        assert adb.swipe.call_count == world_ui.PARK_SWIPES

    def test_each_village_is_pushed_into_its_own_corner(self) -> None:
        """The two maps clamp in opposite corners, so one push cannot serve both."""
        for world, other in (("day", "night"), ("night", "day")):
            adb, _ = self._park([(0, 0), (0, 0)], world, corner=True)
            crossing = world_ui.CROSSINGS[other]
            landing = (
                crossing.start[0] + crossing.drift[0],
                crossing.start[1] + crossing.drift[1],
            )
            assert [call.args[:2] for call in adb.swipe.call_args_list] == [
                (crossing.start, landing)
            ] * world_ui.PARK_STILL, world


class CrossingTests(unittest.TestCase):
    """Sailing between the two villages, which is a tap the boat may or may not take."""

    def _cross(
        self,
        seen: list[str | None],
        want: str = "day",
        battle: bool = False,
        loading: bool = False,
        parked: bool = True,
    ) -> tuple[MagicMock, str | None]:
        adb = MagicMock()
        with (
            patch.object(world_ui.time, "sleep"),
            patch.object(world_ui, "current_world", side_effect=seen),
            patch.object(world_ui, "card_groups", return_value=[[1]] if battle else []),
            patch.object(world_ui, "in_battle", return_value=battle),
            patch.object(world_ui, "battle_over", return_value=False),
            patch.object(world_ui, "topup_ad", return_value=False),
            patch.object(world_ui, "event_ended", return_value=False),
            patch.object(world_ui, "loading_screen", return_value=loading),
            # A still frame is how the park knows it arrived; without this the
            # crossing never gets as far as its candidate spots. A camera that
            # keeps moving is the other half of that, and the boat is not where
            # it is remembered then.
            patch.object(world_ui, "view_shift", return_value=(0, 0) if parked else (65, -33)),
            patch.object(world_ui, "pinch_zoomed", return_value=True),
            patch.object(world_ui, "build_panel_open", return_value=False),
            patch.object(world_ui, "reward_chest", return_value=0),
            patch.object(world_ui, "star_claim", return_value=False),
            patch.object(world_ui, "home_search", return_value=False),
            patch.object(world_ui, "boat_marker", side_effect=self.markers) as self.looked,
        ):
            sailing = world_ui.cross(adb, DisplayTarget(logical_id="1", physical_id="2"), want)
        self.ignored = sailing.ignored
        return adb, sailing.world

    # What `boat_marker` answers on each look: the centred park's own, then the
    # crossing's; with none, the corner park's (a second one after its pinch,
    # when the first found none), then the crossing's again.
    markers: tuple[tuple[int, int] | None, ...] = (None, None, None)
    looked: MagicMock
    # Whether the last crossing answered that the boat ignored its marker's tap.
    ignored: bool

    def _leaving_home(self, *markers: tuple[int, int] | None) -> MagicMock:
        self.markers = markers
        adb, landed = self._cross(["day", "night"], want="night")
        assert landed == "night"
        return adb

    def test_the_marker_over_the_boat_is_tapped_rather_than_a_remembered_spot(self) -> None:
        """A scenery moors the boat where it likes, and the marker over it is drawn on all of them.

        Measured live: a bought scenery moved the boat from (400, 625) to about
        (640, 478) on the same parked view, and every measured spot tapped the
        scenery instead.
        """
        adb = self._leaving_home((442, 542), (442, 542))
        adb.tap.assert_called_once_with(442, 542, ANY)

    def test_a_marker_tapped_with_the_village_still_up_is_an_ignored_boat(self) -> None:
        """Seven crossings on 2026-11-17 and 18: the HUD flickered and the home village stayed (#665).

        Only once the tap from one step closer is ignored too.
        """
        self.markers = ((442, 542), (442, 542), (426, 556))
        stayed = ["day"] * (world_ui.SAIL_POLLS + 1)
        adb, landed = self._cross(["day", *stayed, *stayed], want="night")
        assert adb.tap.call_args_list == [call(442, 542, ANY), call(426, 556, ANY)]
        assert (landed, self.ignored) == ("day", True)

    def test_an_ignored_marker_tap_is_tried_again_one_step_closer(self) -> None:
        """Twice on 2026-11-20 the boat ignored its marker and sailed once pinched one step in."""
        self.markers = ((442, 542), (442, 542), (426, 556))
        stayed = ["day"] * (world_ui.SAIL_POLLS + 1)
        adb, landed = self._cross(["day", *stayed, "night"], want="night")
        assert adb.mock_calls.count(call.zoom("in", 1, ANY, ANY, world_ui.CLOSER_PINCH)) == 1
        assert adb.tap.call_args_list == [call(442, 542, ANY), call(426, 556, ANY)]
        assert (landed, self.ignored) == ("night", False)

    def test_a_crossing_that_landed_ignored_nothing(self) -> None:
        self._leaving_home((442, 542), (442, 542))
        assert not self.ignored

    def test_a_marker_tap_that_sailed_under_a_cover_is_not_an_ignored_boat(self) -> None:
        """The village asked for came up once the cover was pressed away: nothing to restart for."""
        self.markers = ((442, 542), (442, 542))
        adb, landed = self._cross(
            ["day", *[None] * world_ui.SAIL_POLLS, None, "night"], want="night"
        )
        assert adb.tap.call_count == 1
        assert (landed, self.ignored) == ("night", False)

    def test_measured_spots_that_all_missed_are_not_an_ignored_boat(self) -> None:
        """Nothing says a measured spot was on the boat, on either village."""
        polls = ["night"] * (world_ui.SAIL_POLLS + 1)
        spots = len(world_ui.CROSSINGS["day"].spots)
        adb, landed = self._cross(["night", *polls * spots])
        assert adb.tap.call_count == spots
        assert (landed, self.ignored) == ("night", False)
        self.markers = (None,) * 5
        polls = ["day"] * (world_ui.SAIL_POLLS + 1)
        adb, landed = self._cross(
            ["day", *polls * len(world_ui.CROSSINGS["night"].spots)], want="night"
        )
        assert (landed, self.ignored) == ("day", False)

    def test_a_camera_that_never_parked_is_not_an_ignored_boat(self) -> None:
        adb, landed = self._cross(["day"], want="night", parked=False)
        adb.tap.assert_not_called()
        assert (landed, self.ignored) == ("day", False)

    def test_a_bought_scenery_finds_its_marker_once_the_park_brought_it_back(self) -> None:
        """The park's own pinch is what makes the marker drawn; the crossing only reads it."""
        adb = self._leaving_home(None, (467, 536), (467, 536))
        assert call.zoom("in", 1, ANY, ANY, world_ui.CENTRED_PINCH) in adb.mock_calls
        adb.tap.assert_called_once_with(467, 536, ANY)

    def test_a_marker_the_centred_view_hides_is_looked_for_in_the_corner(self) -> None:
        """Centred, the boat sits by the bottom-left buttons, which covered its marker live."""
        adb = self._leaving_home(None, None, None, (494, 517), (494, 517))
        assert call.zoom("in", 1, ANY, ANY, world_ui.CENTRED_PINCH) in adb.mock_calls
        adb.tap.assert_called_once_with(494, 517, ANY)

    def test_no_marker_at_all_taps_the_measured_spots_from_the_far_park(self) -> None:
        """They mean something only on the clamp, so the park's undone pinch is what makes them worth tapping."""
        adb = self._leaving_home(None, None, None, None, None)
        out = ParkCameraTests.OUT
        assert [c.args[0] for c in adb.zoom.call_args_list] == [*out, "in", *out, "in", *out]
        assert adb.swipe.call_count == 3 * world_ui.PARK_STILL + 1
        adb.tap.assert_called_once_with(*world_ui.CROSSINGS["night"].spots[0], ANY)

    def test_the_builder_base_boat_is_tapped_where_it_was_measured(self) -> None:
        """Its marker sits under the button column, and that village has no scenery to move it."""
        adb, landed = self._cross(["night", "day"])
        assert landed == "day"
        self.looked.assert_not_called()
        adb.tap.assert_called_once_with(*world_ui.CROSSINGS["day"].spots[0], ANY)

    def test_being_there_already_costs_one_capture_and_nothing_else(self) -> None:
        """Which is what lets a caller ask on every run instead of working out whether to."""
        adb, landed = self._cross(["day"])
        assert landed == "day"
        assert adb.swipe.call_count == 0
        assert adb.tap.call_count == 0

    def test_the_first_spot_that_sails_ends_it(self) -> None:
        adb, landed = self._cross(["night", "day"])
        assert landed == "day"
        assert adb.swipe.call_count == world_ui.PARK_STILL
        adb.tap.assert_called_once_with(*world_ui.CROSSINGS["day"].spots[0], ANY)

    def test_a_tap_that_missed_the_boat_tries_the_next_spot(self) -> None:
        """Nothing recognises the boat, so a miss looks exactly like a world that did not change."""
        # The village still reading between the two spots is the miss that hit
        # water rather than a building; nothing has to be cleared.
        adb, landed = self._cross(["night", *["night"] * world_ui.SAIL_POLLS, "night", "day"])
        assert landed == "day"
        assert adb.back.call_count == 0
        assert [call.args[:2] for call in adb.tap.call_args_list] == list(
            world_ui.CROSSINGS["day"].spots[:2]
        )

    def test_a_spot_that_opened_a_building_is_cleared_before_the_next_one(self) -> None:
        """A panel swallows every tap after it, so one missed spot used to cost the rest.

        Measured live: a `collect` run left an 8級聖水收集器 panel up and two
        `world --night` runs in a row reported 畫面還停在不明的畫面 without
        moving anything.
        """
        adb, landed = self._cross([
            "night",
            *["night"] * world_ui.SAIL_POLLS,
            None,  # the first spot opened a building rather than the boat
            "night",  # and `back` got the village back
            "day",  # so the second spot could be tried at all
        ])
        assert landed == "day"
        assert adb.back.call_count == 1
        assert [call.args[:2] for call in adb.tap.call_args_list] == list(
            world_ui.CROSSINGS["day"].spots[:2]
        )

    def test_a_boat_that_sailed_under_a_cover_is_not_tapped_after(self) -> None:
        """Pressed away, the cover leaves the village sailed to, where a next spot is a stray tap (#493)."""
        adb, landed = self._cross([
            "night",
            *[None] * world_ui.SAIL_POLLS,  # the boat sailed, under an event's end notice
            None,
            "day",  # and `back` got the home village up
        ])
        assert landed == "day"
        assert adb.back.call_count == 1
        assert adb.tap.call_count == 1

    def test_a_covered_village_is_uncovered_rather_than_given_up_on(self) -> None:
        adb, landed = self._cross([None, "night", "day"])
        assert landed == "day"
        assert adb.back.call_count == 1
        assert adb.swipe.call_count == world_ui.PARK_STILL

    def test_no_village_is_not_a_failed_crossing(self) -> None:
        """A loading screen has no boat on it and nothing to sail from; the caller waits.

        `back` cannot hurry a game that is loading, which is what bounds the
        pressing rather than any risk in it.
        """
        adb, landed = self._cross([None] * (world_ui.UNCOVER_TRIES + 1))
        assert landed is None
        assert adb.swipe.call_count == 0
        assert adb.back.call_count == world_ui.UNCOVER_TRIES

    def test_the_raid_report_is_pressed_away(self) -> None:
        """Its 確定 sits where 回營 does, and a result screen is never pressed at."""
        adb = MagicMock()
        adb.screenshot.side_effect = [
            (FRAMES / name).read_bytes() for name in ("welcome_back.png", "hud_night.png")
        ]
        with patch.object(world_ui.time, "sleep"):
            here = world_ui.uncovered(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert here == "night"
        assert adb.back.call_count == 1

    def test_pressing_stops_once_the_game_has_left_the_screen(self) -> None:
        """On 2026-12-09 six presses ended on LDPlayer's launcher, where each further one landed."""
        adb = MagicMock()
        adb.in_front.side_effect = [True, *[False] * world_ui.UNCOVER_TRIES]
        adb.screenshot.return_value = (FRAMES / "welcome_back.png").read_bytes()
        with patch.object(world_ui.time, "sleep"):
            here = world_ui.uncovered(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert here is None
        assert adb.back.call_count == 1
        assert adb.screenshot.call_count == 1

    def test_a_game_already_off_the_screen_is_neither_read_nor_pressed_at(self) -> None:
        """The launcher in its place is another app's screen, and its icons sit where covers' buttons do."""
        adb = MagicMock()
        adb.in_front.return_value = False
        adb.screenshot.return_value = (FRAMES / "ldplayer_launcher.png").read_bytes()
        with patch.object(world_ui.time, "sleep"):
            here = world_ui.uncovered(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert here is None
        adb.screenshot.assert_not_called()
        adb.back.assert_not_called()
        adb.tap.assert_not_called()

    def test_the_shield_sheet_is_pressed_away(self) -> None:
        """Its 繼續 sits where 回營 does, and a result screen is never pressed at."""
        adb = MagicMock()
        adb.screenshot.side_effect = [
            (FRAMES / name).read_bytes() for name in ("shield_sheet.png", "hud_day.png")
        ]
        with patch.object(world_ui.time, "sleep"):
            here = world_ui.uncovered(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert here == "day"
        assert adb.back.call_count == 1

    def test_the_search_screen_is_left_by_its_return_plate(self) -> None:
        """`back` does nothing there; its 回營 took the game home live (2026-11-28)."""
        adb = MagicMock()
        adb.screenshot.side_effect = [
            (FRAMES / name).read_bytes() for name in ("search_failed.png", "hud_day.png")
        ]
        with patch.object(world_ui.time, "sleep"):
            here = world_ui.uncovered(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert here == "day"
        adb.back.assert_not_called()
        adb.tap.assert_called_once_with(*SEARCH_HOME, ANY)

    def test_the_star_bonus_sheet_is_pressed_away(self) -> None:
        """Its 確定 sits where 回營 does; `back` closed it live."""
        adb = MagicMock()
        adb.screenshot.side_effect = [
            (FRAMES / name).read_bytes() for name in ("star_bonus.png", "hud_day.png")
        ]
        with patch.object(world_ui.time, "sleep"):
            here = world_ui.uncovered(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert here == "day"
        assert adb.back.call_count == 1

    def test_the_star_bonus_is_claimed_and_its_box_opened_past_the_village_between(self) -> None:
        """The village read for a moment before the box, and the storages were tapped into it on 2026-12-27."""
        adb = MagicMock()
        adb.screenshot.side_effect = [
            (FRAMES / name).read_bytes()
            for name in (
                "star_claim.png",
                "hud_day.png",
                "reward_chest_pins_tapped.png",
                "reward_chest_pins_tapped.png",
                "reward_chest_pins_prize.png",
                "reward_chest_pins_prize.png",
                "hud_day.png",
                "hud_day.png",
            )
        ]
        with patch.object(world_ui.time, "sleep"):
            here = world_ui.uncovered(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert here == "day"
        adb.back.assert_not_called()
        taps = [c.args[:2] for c in adb.tap.call_args_list]
        assert taps == [STAR_CLAIM, world_ui.CHEST_SPOT, (784, 770)]

    def test_a_star_bonus_with_no_box_after_it_is_let_go(self) -> None:
        adb = MagicMock()
        adb.screenshot.return_value = (FRAMES / "hud_day.png").read_bytes()
        with patch.object(world_ui.time, "sleep"):
            world_ui.claim_star_bonus(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert adb.tap.call_count == 1
        assert adb.screenshot.call_count == world_ui.BONUS_BOX_LOOKS

    def test_a_chest_straight_after_a_reward_goes_back_to_the_caller(self) -> None:
        """The star bonus's box stood up so on 2026-12-27, and ten looks passed it by."""
        adb = MagicMock()
        adb.screenshot.side_effect = [
            (FRAMES / name).read_bytes()
            for name in (
                "reward_chest_prize.png",
                "reward_chest_prize.png",
                "reward_chest_pins_tapped.png",
            )
        ]
        with patch.object(world_ui.time, "sleep"):
            world_ui.open_chest(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert [c.args[:2] for c in adb.tap.call_args_list] == [(812, 813)]

    def test_an_events_end_notice_is_tapped_away_at_either_height(self) -> None:
        """Its 確認 sits where 回營 does, and a result screen is never pressed at (#493).

        A tap on the map outside its sheet closed it live; `back` was never tried.
        """
        display = DisplayTarget(logical_id="1", physical_id="2")
        for notice in ("event_ended.png", "event_ended_higher.png"):
            adb = MagicMock()
            adb.screenshot.side_effect = [
                (FRAMES / name).read_bytes() for name in (notice, "hud_day.png")
            ]
            with patch.object(world_ui.time, "sleep"):
                here = world_ui.uncovered(adb, display)
            assert here == "day", notice
            adb.tap.assert_called_once_with(*EVENT_NOTICE_CLOSE, display)
            adb.back.assert_not_called()

    def test_ldplayers_topup_promotion_is_closed_by_its_x(self) -> None:
        """Nothing on it but the X is pressed, and `back` at it was never tried."""
        display = DisplayTarget(logical_id="1", physical_id="2")
        adb = MagicMock()
        adb.screenshot.side_effect = [
            (FRAMES / name).read_bytes() for name in ("ldplayer_topup.png", "hud_day.png")
        ]
        with patch.object(world_ui.time, "sleep"):
            here = world_ui.uncovered(adb, display)
        assert here == "day"
        adb.tap.assert_called_once_with(*TOPUP_CLOSE, display)
        adb.back.assert_not_called()

    def test_a_reward_chest_is_tapped_open_and_its_reward_continued(self) -> None:
        """`back` does nothing to it; each tap on the chest spends a hammer."""
        adb = MagicMock()
        adb.screenshot.side_effect = [
            (FRAMES / name).read_bytes()
            for name in (
                "reward_chest_four.png",
                "reward_chest_four.png",
                "reward_chest_one.png",
                "reward_chest_prize.png",
                "reward_chest_prize.png",
                "hud_day.png",
                "hud_day.png",
            )
        ]
        with patch.object(world_ui.time, "sleep"):
            here = world_ui.uncovered(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert here == "day"
        adb.back.assert_not_called()
        taps = [c.args[:2] for c in adb.tap.call_args_list]
        assert taps == [world_ui.CHEST_SPOT, world_ui.CHEST_SPOT, (812, 813)]

    def test_a_chest_of_rolling_pins_is_tapped_until_the_screen_changes(self) -> None:
        adb = MagicMock()
        adb.screenshot.side_effect = [
            (FRAMES / name).read_bytes()
            for name in (
                "reward_chest_pins.png",
                "reward_chest_pins.png",
                "reward_chest_pins_tapped.png",
                "reward_chest_pins_tapped.png",
                "reward_chest_pins_tapped.png",
                "reward_chest_pins_prize.png",
                "reward_chest_pins_prize.png",
                "hud_day.png",
                "hud_day.png",
            )
        ]
        with patch.object(world_ui.time, "sleep"):
            here = world_ui.uncovered(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert here == "day"
        taps = [c.args[:2] for c in adb.tap.call_args_list]
        assert taps == [*[world_ui.CHEST_SPOT] * 4, (784, 770)]

    def test_a_reward_already_standing_is_continued_and_not_tapped(self) -> None:
        """A reward carries 跳過 too, and the chest's spot is the reward itself by then."""
        adb = MagicMock()
        adb.screenshot.side_effect = [
            (FRAMES / name).read_bytes()
            for name in (
                "reward_chest_pins_prize_skip.png",
                "reward_chest_pins_prize_skip.png",
                "hud_day.png",
            )
        ]
        with patch.object(world_ui.time, "sleep"):
            world_ui.open_chest(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert [c.args[:2] for c in adb.tap.call_args_list] == [(784, 770)]

    def test_a_green_button_off_the_rewards_place_is_not_pressed(self) -> None:
        """立即完成 and the gem offers are green too."""
        adb = MagicMock()
        adb.screenshot.side_effect = [
            (FRAMES / name).read_bytes()
            for name in (
                "reward_chest_one.png",
                "reward_chest_prize.png",
                "sheet_running_gems.png",
                "hud_day.png",
            )
        ]
        with patch.object(world_ui.time, "sleep"):
            world_ui.open_chest(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert [c.args[:2] for c in adb.tap.call_args_list] == [world_ui.CHEST_SPOT]

    def test_a_reward_still_sliding_in_is_waited_on(self) -> None:
        """A frame with no 繼續 that is no village either is looked at again."""
        adb = MagicMock()
        adb.screenshot.side_effect = [
            (FRAMES / name).read_bytes()
            for name in (
                "reward_chest_one.png",
                "reward_chest_prize.png",
                "loading_screen.png",
                "reward_chest_prize.png",
                "hud_day.png",
            )
        ]
        with patch.object(world_ui.time, "sleep"):
            world_ui.open_chest(adb, DisplayTarget(logical_id="1", physical_id="2"))
        taps = [c.args[:2] for c in adb.tap.call_args_list]
        assert taps == [world_ui.CHEST_SPOT, (812, 813)]

    def test_a_loading_screen_is_never_pressed_at(self) -> None:
        """Nothing on it answers a press, and the presses were noise in the one log that matters."""
        adb, landed = self._cross([None], loading=True)
        assert landed is None
        assert adb.back.call_count == 0
        assert adb.screenshot.call_count == 1

    def test_the_cart_is_judged_on_the_builder_bases_own_two_rows(self) -> None:
        """`read_stock` wants a third row that village does not have.

        What sits at that y is its gems bar, which comes back as the gem count
        read as dark elixir — and it has to resolve at all
        for `read_stock` to answer anything, so a gems row that will not read
        would lose the whole trip. The numbers are one real trip's own.
        """
        adb, report, read = self._cart([
            VillageStock(gold=1584654, elixir=726429, dark=0),
            VillageStock(gold=1584654, elixir=842429, dark=0),
        ])
        assert report == CartReport(outcome="collected", elixir=116_000)
        assert read.call_count == 2
        # The park's own, and the only scale this trip gets: a pinch used to sit
        # in a `finally` after every tap, which is far too late to help the
        # coordinates those taps were aimed at.
        assert adb.zoom.call_count == len(ParkCameraTests.OUT)

    def _cart(
        self,
        stocks: list[VillageStock] | None,
        *,
        opens: bool = True,
        ready: bool = True,
        parked: bool = True,
        held: tuple[int, int] | None = None,
    ) -> tuple[MagicMock, object, MagicMock]:
        adb = MagicMock()
        with (
            patch.object(world_ui.time, "sleep"),
            patch.object(world_ui, "current_world", return_value="night"),
            patch.object(world_ui, "view_shift", return_value=(0, 0) if parked else (65, -33)),
            patch.object(world_ui, "pinch_zoomed", return_value=True),
            patch.object(world_ui, "build_panel_open", return_value=False),
            patch.object(world_ui, "loot_cart_open", return_value=opens),
            patch.object(world_ui, "loot_cart_ready", return_value=ready),
            patch.object(world_ui, "loot_cart_load", return_value=held),
            patch.object(world_ui, "cart_marker", return_value=None),
            patch.object(
                world_ui, "read_builder_stock", side_effect=stocks, return_value=None
            ) as read,
        ):
            report = world_ui.collect_cart(adb, DisplayTarget(logical_id="1", physical_id="2"))
        return adb, report, read

    def test_the_cart_is_tapped_below_its_marker_before_any_spot(self) -> None:
        """The spots sat on the cart's top edge or off it as the park moved."""
        adb = MagicMock()
        with (
            patch.object(world_ui.time, "sleep"),
            patch.object(world_ui, "current_world", return_value="night"),
            patch.object(world_ui, "park_camera", return_value=True),
            patch.object(world_ui, "read_builder_stock", return_value=None),
            patch.object(world_ui, "cart_marker", return_value=(1077, 120)),
            patch.object(world_ui, "loot_cart_open", return_value=True),
            patch.object(world_ui, "loot_cart_ready", return_value=False),
            patch.object(world_ui, "loot_cart_load", return_value=(10, 1_600_000)),
        ):
            world_ui.collect_cart(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert adb.tap.call_args_list[0].args[:2] == (1077, 120 + world_ui.CART_BELOW_MARKER)

    def test_the_cart_marker_is_its_plate_under_either_icon(self) -> None:
        """The icon on it turns from a drop to crossed axes under a still camera (#415)."""
        assert cart_marker((FRAMES / "night_cart_marker.png").read_bytes()) == (1076, 147)
        axes = (FRAMES / "night_stock_leading_three.png").read_bytes()
        assert cart_marker(axes) == (1097, 97)
        assert cart_marker((FRAMES / "night_cart_no_marker.png").read_bytes()) is None

    def test_a_full_carts_orange_plate_is_found_by_its_drop(self) -> None:
        assert cart_marker((FRAMES / "night_cart_full.png").read_bytes()) == (1096, 135)

    def test_the_carts_bottles_are_not_its_drop(self) -> None:
        """The marker painted out, what is left in the drop's colour is the
        cart's own bottles, the nearest 17x8, which only the drop's height keeps out.
        """
        image = Image.open(FRAMES / "night_cart_marker.png").convert("RGB")
        image.paste((60, 107, 54), (1054, 100, 1100, 148))
        out = io.BytesIO()
        image.save(out, format="PNG")
        assert cart_marker(out.getvalue()) is None

    def test_a_plate_the_axes_cut_in_two_still_points_at_the_cart(self) -> None:
        """Cut 10 rows down, the part above is 39x10 at 0.48 fill, which only its
        height keeps from being taken for the plate and tapped 33 px too high.
        """
        image = Image.open(FRAMES / "night_stock_leading_three.png").convert("RGB")
        image.paste((90, 95, 112), (1070, 65, 1125, 66))
        out = io.BytesIO()
        image.save(out, format="PNG")
        assert cart_marker(out.getvalue()) == (1097, 97)

    def test_nothing_else_in_the_plates_colour_is_taken_for_it(self) -> None:
        """Each is turned away by a different one of the plate's limits."""
        for name in (
            "night_cart_holding.png",  # the open sheet's plank, 220 across
            "hud_night_build_panel.png",  # the gold bar's coin, 22 across
            "home_marker_over_bars.png",  # a storage plate at 0.38 fill
        ):
            with self.subTest(name):
                assert cart_marker((FRAMES / name).read_bytes()) is None

    def test_a_cart_that_never_opened_pays_nothing(self) -> None:
        """A tap the game swallowed leaves the cart looking exactly like an emptied one."""
        adb, report, read = self._cart(None, opens=False)
        assert report == CartReport(outcome="not_found")
        # The one before the taps, and none after: it gave up before collecting.
        assert read.call_count == 1
        # And nothing was pressed at, because nothing came up to press.
        assert world_ui.CART_CLOSE not in [call.args[:2] for call in adb.tap.call_args_list]

    def test_a_cart_the_game_has_locked_is_not_an_empty_one(self) -> None:
        """**The state that was reported as 推車裡沒有東西可以收 for a full cart.**

        Measured live with both builder base storages exactly at capacity, the
        game draws 收集 a flat (178, 178, 178) over 135 843 elixir — and the
        sheet used to be recognised by that button's green, so the whole trip
        answered that none of its three spots had found a cart.
        """
        adb, report, read = self._cart(None, ready=False, held=(135_843, 1_600_000))
        assert report == CartReport(outcome="locked_holding", held=135_843, capacity=1_600_000)
        # Nothing was collected, so nothing is read afterwards either.
        assert read.call_count == 1
        assert world_ui.CART_COLLECT not in [call.args[:2] for call in adb.tap.call_args_list]

    def test_a_sheet_that_opened_is_shut_again_even_when_nothing_could_be_taken(self) -> None:
        """It covers the middle of the village, and the next command taps there.

        The run that found the locked button left the sheet standing, which is
        the half of that failure the report said nothing about.
        """
        for ready in (True, False):
            adb, _, _ = self._cart(None, ready=ready)
            assert world_ui.CART_CLOSE in [call.args[:2] for call in adb.tap.call_args_list], ready

    def test_a_cart_collected_against_unreadable_bars_says_so(self) -> None:
        """Different news from an empty cart: the elixir went somewhere unread."""
        _, report, _ = self._cart(None)
        assert report == CartReport(outcome="unreadable")

    def test_a_storage_that_did_not_move_is_an_empty_cart(self) -> None:
        held = VillageStock(gold=215901, elixir=7741, dark=0)
        _, report, _ = self._cart([held, held])
        assert report == CartReport(outcome="empty")

    def test_a_storage_that_went_down_is_not_a_collection(self) -> None:
        """**The builder base loses loot when somebody raids it**, so this happens.

        Reported as a collection it prints 收到聖水 -100000 and counts a marker
        for it, which is a number a caller adds to a night's total.
        """
        _, report, _ = self._cart([
            VillageStock(gold=215901, elixir=500_000, dark=0),
            VillageStock(gold=215901, elixir=400_000, dark=0),
        ])
        assert report == CartReport(outcome="empty", elixir=-100_000)

    def test_a_village_that_is_not_the_builder_base_taps_nothing(self) -> None:
        """Its own outcome: the sentence for `not_found` says three spots were tapped."""
        adb = MagicMock()
        with (
            patch.object(world_ui.time, "sleep"),
            patch.object(world_ui, "current_world", return_value="day"),
        ):
            report = world_ui.collect_cart(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert report == CartReport(outcome="not_night")
        adb.tap.assert_not_called()
        adb.swipe.assert_not_called()

    def test_a_missed_tap_that_opened_a_building_is_pressed_away(self) -> None:
        """Every candidate spot is a place on the map, so a miss opens something.

        A full-screen panel left over the village is how the next `collect`
        reads no village at all and sails a builder base run home.
        """
        adb = MagicMock()
        with (
            patch.object(world_ui.time, "sleep"),
            patch.object(world_ui, "current_world", return_value="night"),
            patch.object(world_ui, "view_shift", return_value=(0, 0)),
            patch.object(world_ui, "pinch_zoomed", return_value=True),
            patch.object(world_ui, "build_panel_open", return_value=False),
            patch.object(world_ui, "loot_cart_open", return_value=False),
            patch.object(world_ui, "read_builder_stock", return_value=None),
            patch.object(world_ui, "cart_marker", return_value=None),
            patch.object(world_ui, "uncovered") as pressed,
        ):
            report = world_ui.collect_cart(adb, DisplayTarget(logical_id="1", physical_id="2"))
        assert report == CartReport(outcome="not_found")
        pressed.assert_called_once()

    def test_the_sheet_is_read_once_its_opening_animation_is_over(self) -> None:
        """Every trip comes straight after a battle, which is when the sheet animates.

        Read at `CART_SETTLE`, elixir drops covered the plank and a sheet that
        was open read as a miss; the next spots then landed on its 重播 buttons.
        """
        adb = MagicMock()
        seen: list[str] = []
        adb.tap.side_effect = lambda x, y, _display: seen.append(f"tap {x},{y}")
        adb.screenshot.side_effect = lambda _display, _label: seen.append("shot") or b""
        with (
            patch.object(
                world_ui.time, "sleep", side_effect=lambda seconds: seen.append(f"sleep {seconds}")
            ),
            patch.object(world_ui, "current_world", return_value="night"),
            patch.object(world_ui, "park_camera", return_value=True),
            patch.object(world_ui, "read_builder_stock", return_value=None),
            patch.object(world_ui, "cart_marker", return_value=None),
            patch.object(world_ui, "loot_cart_open", return_value=True),
            patch.object(world_ui, "loot_cart_ready", return_value=False),
            patch.object(world_ui, "loot_cart_load", return_value=(10, 1_600_000)),
        ):
            world_ui.collect_cart(adb, DisplayTarget(logical_id="1", physical_id="2"))
        first = seen.index("tap {},{}".format(*world_ui.CART_SPOTS[0]))
        assert seen[first + 1 : first + 3] == [f"sleep {world_ui.CART_OPENING}", "shot"]
        # Measured, the held number holds still from 2.4 s after the tap.
        assert world_ui.CART_OPENING > 2.4

    def test_the_opening_animation_leaves_the_held_line_unread_rather_than_misread(self) -> None:
        """Captured 1.9 s after the tap, with the drops over the line and the plank."""
        png = (FRAMES / "night_cart_animating.png").read_bytes()
        assert loot_cart_open(png) is True
        assert loot_cart_load(png) is None

    def test_a_cart_whose_camera_never_parked_is_not_tapped_at(self) -> None:
        """The cart is found from the parked view, so an unparked one is grass.

        It shares the crossing's own push, which is why both broke together and
        why both give up on the same reading.
        """
        adb, report, read = self._cart(None, parked=False)
        # Its own outcome rather than an empty cart: a cart nobody went looking
        # for is not one that was found holding nothing.
        assert report == CartReport(outcome="not_parked")
        assert adb.tap.call_count == 0
        read.assert_not_called()

    def test_a_camera_that_never_parked_does_not_spend_the_candidate_spots(self) -> None:
        """Three spots, about three minutes between them, and none of them is the boat.

        Measured live, a home village 130 px short of its clamp put all three
        candidates above the boat; the crossing tapped water three times and then
        reported that there was no boat, which is the wrong thing to go looking
        for next.
        """
        adb, landed = self._cross(["night"], parked=False)
        assert landed == "night"
        assert adb.tap.call_count == 0
        assert adb.swipe.call_count == world_ui.PARK_SWIPES

    def test_a_battle_on_screen_is_never_pressed_at(self) -> None:
        """`back` there is aimed at 放棄, and a killed run leaves exactly this state.

        The callers hand this whatever is on screen — `world --day` / `--night` and a run that
        named a village both go straight into the crossing on a frame nothing
        could read — so the filter lives here rather than in a docstring asking
        them not to.
        """
        adb, landed = self._cross([None], battle=True)
        assert landed is None
        assert adb.back.call_count == 0
        assert adb.swipe.call_count == 0

    def test_a_panel_with_a_card_row_on_it_is_pressed_away(self) -> None:
        """A card row alone is not a battle, and taking it for one was a deadlock.

        `card_groups` answers wherever the bottom of the frame holds card-shaped
        patches, which the game's own panels have as readily as a battle does:
        the 探礦者 sheet reads three cards off its builder portraits and the
        shop's 外觀 page reads a row off the skins on sale. Both were reported as
        battles, so `back` was never pressed and nothing else clears them —
        measured live, ten rounds on the first and twenty frames inside the shop
        on the second. Nothing here is patched: these are the frames the loop
        actually sat on.
        """
        for name in ("miner_panel.png", "shop_skins.png"):
            png = (FRAMES / name).read_bytes()
            assert card_groups(png), name
            assert not in_battle(png), name
        adb = MagicMock()
        adb.screenshot.return_value = (FRAMES / "miner_panel.png").read_bytes()
        with (
            patch.object(world_ui.time, "sleep"),
            patch.object(world_ui, "current_world", return_value=None),
        ):
            assert world_ui.uncovered(adb, DisplayTarget(logical_id="1", physical_id="2")) is None
        assert adb.back.call_count == world_ui.UNCOVER_TRIES

    def test_a_real_battle_still_stops_the_press(self) -> None:
        """The other half of the pair, off a frame of a battle actually being fought."""
        png = (FRAMES / "battle_in_progress.png").read_bytes()
        assert card_groups(png)
        assert in_battle(png)
        adb = MagicMock()
        adb.screenshot.return_value = png
        with (
            patch.object(world_ui.time, "sleep"),
            patch.object(world_ui, "current_world", return_value=None),
        ):
            assert world_ui.uncovered(adb, DisplayTarget(logical_id="1", physical_id="2")) is None
        assert adb.back.call_count == 0

    def test_the_crossing_pinches_once_and_it_is_the_parks_own(self) -> None:
        """The park's pinches, for the village being sailed *from*, and none on landing.

        A second used to sit in a `finally` for the village the boat arrives on.
        Nothing needs it: every caller that goes on to tap the map pinches again
        first, and `GameRunner._home` — which looks like the counter-example —
        only ever sets `_settled` after the branch that sails, so it comes back
        into this crossing's caller with the pinch still owed and makes it.
        """
        # The long one is every spot missing: one read to start, then each spot's
        # polls plus the read that checks it opened nothing, then the final one.
        for seen in (["night", "day"], ["night"] * (world_ui.SAIL_POLLS * 3 + 5)):
            adb, _ = self._cross(seen)
            assert adb.zoom.call_count == len(ParkCameraTests.OUT)


class ScoutTests(unittest.TestCase):
    """Frames captured from a live scout screen, masked down to the panels read here."""

    def setUp(self) -> None:
        # Every frame here is from before the 2026-10 overhaul.
        _at_legacy_geometry(self)

    def test_loot_is_read_over_grass(self) -> None:
        view = read_scout((FRAMES / "scout_grass.png").read_bytes())
        assert view is not None
        assert (view.loot.gold, view.loot.elixir, view.loot.dark) == (625427, 631851, 7365)
        assert view.can_skip

    def test_the_corner_plate_answers_in_both_villages(self) -> None:
        """One box, because the two villages draw the button at different heights.

        The home village's 放棄 sits at about y 645-690 and the builder base's
        結束戰鬥 at about y 600-655, so a box cut to either one alone reads the
        other at 0.2690 — and `uncovered` asks this in both worlds, so a line
        drawn above that would press `back` at a builder base battle.
        """
        assert in_battle((FRAMES / "battle_in_progress.png").read_bytes())
        assert in_battle((FRAMES / "night_battle.png").read_bytes())
        assert in_battle((FRAMES / "night_stage2_cards.png").read_bytes())

    def test_the_builder_base_countdown_carries_no_plate_yet(self) -> None:
        """One of the two windows this reads False over a live battle, pinned so it
        stays known — the other is a popup dimming the whole screen, which takes the
        plate with it exactly as it takes the loot digits.

        The builder base draws nothing in that corner until 離戰鬥開始剩下 runs
        out — measured across a recorded round, 40 s of it at 0.0000 with a full
        card row, then 0.7539 to 0.7715 on every frame of the fighting. What that
        costs was measured on the live game rather than reasoned about: `back`
        pressed in that window raises 確認退出遊戲, the same dialog a clear
        village raises rather than a surrender, and the countdown carried on
        underneath. `uncovered` only ever presses `back`, so the window costs the
        None it was already returning.
        """
        assert not in_battle((FRAMES / "night_countdown.png").read_bytes())
        assert card_groups((FRAMES / "night_countdown.png").read_bytes())

    def test_a_screen_that_is_not_a_battle_carries_no_plate(self) -> None:
        """Only frames that still carry their own pixels where this reader looks.

        Most fixtures here are masked down to the box the parser they were
        committed for reads, and five of the obvious negatives — the plain
        result screen, the event reward page, both village frames and the
        loading screen — are blacked out over `ABANDON_BOX` entirely. Asserting
        on those cannot fail whatever the threshold or the box later becomes,
        which reads as coverage without being any. What is left is measured: the
        two panels this change fixes, the lit result screen, the army screen and
        the attack menu all keep real content there, and so does LDPlayer's
        launcher, which a home battle on 2026-11-27 dropped to two seconds in.
        """
        for name in (
            "miner_panel.png",
            "shop_skins.png",
            "battle_result_lit.png",
            "attack_menu.png",
            "army_screen.png",
            "ldplayer_launcher.png",
        ):
            assert not in_battle((FRAMES / name).read_bytes()), name

    def test_loot_is_read_over_stone(self) -> None:
        """Grey paving behind the digits is what a plain brightness threshold gets wrong."""
        view = read_scout((FRAMES / "scout_stone.png").read_bytes())
        assert view is not None
        assert (view.loot.gold, view.loot.elixir, view.loot.dark) == (767905, 814967, 12891)

    def test_seven_figure_loot_is_not_cut_short(self) -> None:
        """The panel box has to clear x 207; a village this rich is what pays for it."""
        view = read_scout((FRAMES / "scout_seven_digits.png").read_bytes())
        assert view is not None
        assert (view.loot.gold, view.loot.elixir, view.loot.dark) == (1746707, 1705910, 16361)

    def test_the_dark_row_is_read_where_it_is_dimmest(self) -> None:
        """It peaks at 206, so the shared ink floor of 200 left the row unreadable."""
        view = read_scout((FRAMES / "scout_dim_dark.png").read_bytes())
        assert view is not None
        assert (view.loot.gold, view.loot.elixir, view.loot.dark) == (185482, 133614, 2780)

    def test_village_showing_through_the_panel_is_not_read_as_digits(self) -> None:
        """Bright paving behind the panel used to add a digit to the end of every row.

        Two of those blobs are wider than any digit, so this is also what holds
        the line on splitting one: cut, they come apart at 52/63 and 30/52 bits
        against real digits' 12 and 4, and believing either cut would put an
        invented digit on the end of a row rather than a rejected one.
        """
        view = read_scout((FRAMES / "scout_bright_backdrop.png").read_bytes())
        assert view is not None
        assert (view.loot.gold, view.loot.elixir, view.loot.dark) == (180728, 24752, 505)

    def test_two_digits_with_no_gap_between_them_are_cut_apart(self) -> None:
        """Nothing guarantees a gap between digits, and this opponent's 7 and 4 left none.

        The 74 of 741 829 arrives as a single 30 px span — 7 is 13 px wide, 4 is
        17, and they touch — which matches "3" at 47 bits. Dropping that glyph
        read the row as 1 829, so an opponent holding 741k was passed over for
        being poor. Failing the row instead is no better here: every one of the
        seventeen frames of that scout screen read the same way, so the round was
        spent polling a panel that was never going to resolve, and ended with
        等不到對手畫面 after the search had already been paid for.

        Only the two boxes `read_scout` reads are the live capture; the rest of
        the frame is filled flat, because the village it came with is 2.9 MB.
        """
        view = read_scout((FRAMES / "scout_touching_digits.png").read_bytes())
        assert view is not None
        assert (view.loot.gold, view.loot.elixir, view.loot.dark) == (741829, 713776, 6328)

    def test_three_touching_digits_fail_rather_than_read_as_two(self) -> None:
        """A cut hands back two digits, so a run of three has to fail instead.

        This one is 164, and cut anywhere it comes apart into a 6 at 24 bits and
        a 4 at 14 — both comfortably inside the tolerance, so nothing downstream
        objects to a row that has quietly become 64. That is the silent kind of
        wrong this reader exists to avoid, and it is the kind splitting can
        introduce: before splitting existed the whole span failed and the caller
        re-read the next frame.

        Bounding each half to a digit's own width is what keeps that: no cut
        through a 39 px run leaves both halves small enough to be digits, so
        none is believed. Eleven other runs built from this fixture's digits
        behave the same way.

        Built by butting three of the fixture's own digits together, since the
        recorded frames only ever caught two touching.
        """
        image = Image.open(io.BytesIO((FRAMES / "scout_seven_digits.png").read_bytes())).convert(
            "RGB"
        )
        top, bottom = scout_parser.ROW_BOUNDS[0]
        # The 1, 6 and 4 of 1 746 707, each measured off this frame's gold row.
        digits = [
            image.crop((scout_parser.PANEL_LEFT + a, top, scout_parser.PANEL_LEFT + b, bottom))
            for a, b in ((10, 17), (59, 74), (41, 58))
        ]
        ImageDraw.Draw(image).rectangle(
            (scout_parser.PANEL_LEFT, top, scout_parser.PANEL_RIGHT, bottom), fill=(18, 20, 16)
        )
        offset = 10
        for digit in digits:
            image.paste(digit, (scout_parser.PANEL_LEFT + offset, top))
            offset += digit.width
        frame = io.BytesIO()
        image.save(frame, "PNG")
        assert read_scout(frame.getvalue()) is None

    def test_a_digit_the_frame_cannot_read_fails_its_whole_row(self) -> None:
        """Skipping it instead divides the number by ten, which reads as a poor village.

        Live, the second 7 of an opponent's 1 047 758 swung between 14 and 42
        bits off its template from one frame to the next, so four readings in ten
        came back as 104 758 — under the 500k threshold that had just accepted
        it. The fixture reproduces that on the 0 of 1 746 707, five digits into
        seven: skipped, the row reads 174 677. A row the caller can re-read on
        the next frame is worth more than one that is quietly wrong.

        **This frame's own smudge no longer defeats the reader.** `_lit_floor`
        raises its floor past the speckle that broke that 0, so the row now
        reads correctly and the frame cannot exercise the guard on its own —
        which is asserted below it. The guard is therefore run at the fixed
        floor this frame was captured against.
        """
        smudged = (FRAMES / "scout_smudged_digit.png").read_bytes()
        with patch.object(scout_parser, "_lit_floor", return_value=LOOT_INK_BRIGHTNESS):
            assert read_scout(smudged) is None
        view = read_scout(smudged)
        assert view is not None
        assert view.loot == LootOffer(gold=1746707, elixir=1705910, dark=16361)

    def test_speckle_beside_a_digit_does_not_fail_the_row(self) -> None:
        """Two lit pixels under the 9 of 297 906 cost a whole battle its loot reading.

        Live, this village read as nothing on all four of the polls its battle
        got, so the run reported an attack that took 875k gold as one where
        nothing had been deployed. The panel is kept and the rest of the frame
        flattened; whole, it is 3 MB.
        """
        view = read_scout((FRAMES / "scout_speckled_panel.png").read_bytes())
        assert view is not None
        assert view.loot == LootOffer(gold=297906, elixir=94145, dark=0)

    def test_the_resource_icon_bleeding_into_the_box_costs_nothing(self) -> None:
        """The dark drop's glow reached the column beside the 1 of 10 428.

        The two never touched, but they shared a column, so they came out as one
        glyph matching 3 and the row failed — and one unreadable row is an
        opponent nobody read at all. Live, that round never deployed, the
        countdown started the battle anyway, and the army went with it, along
        with the two rounds spent tapping at a battle nothing recognised.
        """
        view = read_scout((FRAMES / "scout_icon_bleed.png").read_bytes())
        assert view is not None
        assert view.loot == LootOffer(gold=742073, elixir=778243, dark=10428)
        assert view.can_skip

    def test_a_started_battle_is_no_longer_skippable(self) -> None:
        """The loot panel stays on screen once the countdown expires; 下一個 does not."""
        view = read_scout((FRAMES / "scout_in_battle.png").read_bytes())
        assert view is not None
        assert not view.can_skip

    def test_the_search_transition_reads_as_no_opponent(self) -> None:
        assert read_scout((FRAMES / "searching.png").read_bytes()) is None

    def test_a_panel_the_game_dimmed_behind_a_popup_still_reads(self) -> None:
        """The event's 選擇一項獎勵 cards dim the whole screen while they wait.

        Measured on this frame: the digits peak at 128 where they read 255 a few
        seconds later, so the fixed ink floor of 190 left nothing standing and
        the panel read as no opponent — for the whole battle, since the cards
        stay up until somebody answers them. That is the round the loop reports
        as 整場都讀不到戰利品面板, unable to say whether the army landed.
        """
        view = read_scout((FRAMES / "battle_dimmed_by_popup.png").read_bytes())
        assert view is not None
        assert (view.loot.gold, view.loot.elixir, view.loot.dark) == (289806, 363829, 2437)

    def test_the_dim_retry_stays_out_of_the_way_of_an_ordinary_frame(self) -> None:
        """It runs only on a row that never reached the fixed floor.

        Scaling the floor on every row instead lowers it slightly on ordinary
        frames too — a row peaking at 220 lands at 187 rather than 190 — and
        that is enough village speckle to turn an honest failure into a short
        number. Swept over every frame on this machine, that read one scout
        panel's gold as 1 and another's elixir as 2, which a loop believes and
        skips an opponent holding half a million for.
        """
        for name, dimmed in (("battle_dimmed_by_popup.png", True), ("scout_grass.png", False)):
            image = open_frame((FRAMES / name).read_bytes())
            floors = [
                _dimmed_floor(
                    image.crop((scout_parser.PANEL_LEFT, top, scout_parser.PANEL_RIGHT, bottom))
                )
                for top, bottom in scout_parser.ROW_BOUNDS
            ]
            if dimmed:
                assert all(floor is not None and floor < LOOT_INK_BRIGHTNESS for floor in floors)
            else:
                assert floors == [None, None, None], name

    def test_a_bright_village_theme_does_not_bleed_into_the_panel(self) -> None:
        """A football-stadium opponent filled the gaps between the digits.

        Its gold row's thousands space came through inked, so `02 9` segmented
        as one 58 px span that no cut leaves two digits of, and its elixir row
        picked up an extra glyph at the *left* end, which nothing trims. The
        whole panel read as no opponent for a battle the loop then could not
        judge — measured live, 1 round in 23 that day.

        **Cut from a frame taken mid-battle, not off the scout screen**, which
        is where the bleed is worst: the same opponent's scout frames read at
        the fixed floor. Everything outside the panel is blacked out; the
        stadium village behind it is megabytes of PNG on its own. **That takes
        the 下一個 button with it**, so this frame answers `can_skip=False` —
        assert the button on `scout_faint_panel`, which keeps it, not here.
        """
        view = read_scout((FRAMES / "battle_bright_theme.png").read_bytes())
        assert view is not None
        assert (view.loot.gold, view.loot.elixir, view.loot.dark) == (602913, 196820, 0)

    def test_the_lit_floor_only_ever_raises(self) -> None:
        """The half of this that keeps every dim frame reading as it did.

        Scaling in both directions reads a transition frame's half-drawn gold
        row as 1289 where the number is 1 289 828. Raising only, a row that
        never reaches the fixed floor is handed exactly that floor, so the
        popup-dimmed panel below still falls through to `_dimmed_floor`.
        """
        for name, raised in (
            ("battle_bright_theme.png", True),
            ("battle_dimmed_by_popup.png", False),
        ):
            image = open_frame((FRAMES / name).read_bytes())
            floors = [
                _lit_floor(
                    image.crop((scout_parser.PANEL_LEFT, top, scout_parser.PANEL_RIGHT, bottom))
                )
                for top, bottom in scout_parser.ROW_BOUNDS
            ]
            assert all(floor >= LOOT_INK_BRIGHTNESS for floor in floors), name
            assert any(floor > LOOT_INK_BRIGHTNESS for floor in floors) is raised, name

    def test_the_attack_menu_is_recognised_before_the_run_commits(self) -> None:
        assert attack_menu_open((FRAMES / "attack_menu.png").read_bytes())
        assert not attack_menu_open((FRAMES / "scout_grass.png").read_bytes())

    def test_the_result_screen_is_recognised_so_the_next_run_can_start(self) -> None:
        """One 回營 tap was not enough, and four runs in a row then stood down.

        **The game draws this button two ways and only one of them was here.**
        `battle_result.png` is the plain green plate that measured 0.3283 and
        set the old 0.25 line; the live game also draws it lit, with a white
        border and a washed-out fill, and that reads 0.2488. Swept over a day of
        recorded farming, 20 of 21 result screens were the lit kind and not one
        of them cleared the line — so `battle_over` was False on the real
        thing every round while this test went on passing.
        """
        assert battle_over((FRAMES / "battle_result.png").read_bytes())
        assert battle_over((FRAMES / "battle_result_lit.png").read_bytes())
        assert not battle_over((FRAMES / "attack_menu.png").read_bytes())
        assert not battle_over((FRAMES / "scout_in_battle.png").read_bytes())

    def test_the_stars_are_read_off_the_result_screen_and_only_there(self) -> None:
        """A star won is silver, one not won dark, and they land left to right.

        `battle_result_landing.png` is the 100% battle's result a second before
        `battle_result_three_stars.png`, with its first star in; the black
        `battle_result.png` is caught before any star is drawn.
        """
        for name, stars in (
            ("battle_result_three_stars", 3),
            ("battle_result_two_stars", 2),
            ("battle_result_one_star", 1),
            ("battle_result_landing", 1),
            ("battle_result_lit", 0),
            ("battle_result", None),
        ):
            assert battle_stars((FRAMES / f"{name}.png").read_bytes()) == stars, name
        # Each of these passes `battle_over`, and none is a result screen.
        for name in ("helper_dialog", "prospector_convert_dialog", "night_menu_finishing"):
            png = (FRAMES / f"{name}.png").read_bytes()
            assert battle_over(png), name
            assert battle_stars(png) is None, name

    def test_the_loading_screen_is_read_off_its_bar_and_nothing_else_is(self) -> None:
        """正在載入, which is where a game sits while the server will not answer.

        The bar is UI over a splash that changes with the season, and every
        other reader answers None on it, so without this a game waiting on the
        server read as a game on the wrong screen. The fixture is the bar alone;
        the frames it is held against are the ones a grey strip alone would
        match — a result screen reads 1.000 on the plate — which is why the
        purple fill at the bar's left end is required as well.
        """
        png = (FRAMES / "loading_screen.png").read_bytes()
        assert loading_screen(png)
        # The fixture keeps the dialog box too, because both `_home` and
        # `_open_attack_menu` ask `idle_disconnected` first: a splash that read
        # as the dialog would be restarted out of rather than waited on.
        assert not idle_disconnected(png)
        for name in ("battle_result", "event_reward", "searching", "world_day", "attack_menu"):
            assert not loading_screen((FRAMES / f"{name}.png").read_bytes()), name

    def test_the_black_start_up_frame_is_not_a_dropped_session(self) -> None:
        """The game paints black on every start, and a tap at the button's place landed on an ad."""
        buffer = io.BytesIO()
        Image.new("RGB", (1600, 900)).save(buffer, format="PNG")
        assert not idle_disconnected(buffer.getvalue())
        for name in ("idle_dialog", "connection_lost", "session_taken_battle"):
            assert idle_disconnected((FRAMES / f"{name}.png").read_bytes()), name

    def test_the_lost_connection_dialog_reads_as_a_dropped_session(self) -> None:
        """連線已中斷 is the idle dialog's sheet with 再試一次 where the button was.

        Nothing tells the two apart and nothing needs to: a restart logs in
        again exactly as either button would. What this holds is that the one
        reader keeps covering both, and that the sheet is not the loading
        screen, which is waited on rather than restarted out of.
        """
        png = (FRAMES / "connection_lost.png").read_bytes()
        assert idle_disconnected(png)
        assert not loading_screen(png)

    def test_another_device_logging_in_is_told_apart_from_a_dropped_session(self) -> None:
        """與伺服器連線中斷 / 另一部裝置正在連接到這座村莊 is the same sheet again.

        Captured live on 2026-10-09, mid-battle, by opening the game on MuMu
        under LDPlayer. Its title is the long one, and every other fixture that
        reads as the sheet, the two dialogs a restart answers included, is not
        this.
        """
        taken = (FRAMES / "session_taken_battle.png").read_bytes()
        assert idle_disconnected(taken)
        assert session_taken(taken)
        for path in FRAMES.glob("*.png"):
            if path.name != "session_taken_battle.png":
                assert not session_taken(path.read_bytes()), path.name
        assert idle_disconnected((FRAMES / "idle_dialog.png").read_bytes())

    def test_an_event_reward_page_is_not_a_result_screen(self) -> None:
        """A page of green tick marks, one of which lands in the 回營 box.

        Measured 0.2009 of that box against the real button's 0.3283, which is
        what put the threshold between them rather than at the old 0.15. What it
        cost first: the screen closes on a red X in its own corner and answers
        nothing where 回營 sits, so a run read it as a result screen and tapped
        an empty patch for 40 minutes — 18 rounds, each reporting
        畫面不在建築大師基地, while a battle it had already matched into ran out
        underneath it.
        """
        png = (FRAMES / "event_reward.png").read_bytes()
        assert not battle_over(png)
        # And not a village either, so nothing downstream mistakes it for one.
        assert current_world(png) is None

    def test_the_raid_report_is_not_a_result_screen(self) -> None:
        """首領，歡迎回來, whose one green 確定 sits where 回營 does.

        Read as a result screen, `uncovered` refused to press `back` at it and
        `launch` waited out its whole patience beneath it.
        """
        png = (FRAMES / "welcome_back.png").read_bytes()
        assert welcome_back(png)
        assert not battle_over(png)
        for path in FRAMES.glob("*.png"):
            if path.name != "welcome_back.png":
                assert not welcome_back(path.read_bytes()), path.name

    def test_the_shield_sheet_is_not_a_result_screen(self) -> None:
        """魔法護盾, whose green 繼續 sits where 回營 does.

        Read as a result screen, `uncovered` refused to press `back` at it and
        `ai_coc stock` read nothing beneath it.
        """
        png = (FRAMES / "shield_sheet.png").read_bytes()
        assert shield_sheet(png)
        assert not battle_over(png)
        for path in FRAMES.glob("*.png"):
            if path.name != "shield_sheet.png":
                assert not shield_sheet(path.read_bytes()), path.name

    def test_the_star_bonus_sheet_is_not_a_result_screen(self) -> None:
        """已收到勝利之星獎勵, whose green 確定 sits where 回營 does.

        Read as a result screen, `uncovered` refused to press `back` at it, an
        attack series ended on `no_attack_menu` beneath it, and `status` gave up.
        """
        png = (FRAMES / "star_bonus.png").read_bytes()
        assert star_bonus(png)
        assert not battle_over(png)
        for name in ("battle_result.png", "battle_result_lit.png"):
            assert battle_over((FRAMES / name).read_bytes()), name
        for path in FRAMES.glob("*.png"):
            if path.name != "star_bonus.png":
                assert not star_bonus(path.read_bytes()), path.name

    def test_the_star_bonus_sheet_with_its_claim_button_reads_and_nothing_else_does(self) -> None:
        for path in sorted(FRAMES.glob("*.png")):
            try:
                found = star_claim(path.read_bytes())
            except ValueError:
                continue  # a fixture masked to another size, not a screen
            assert found == (path.name == "star_claim.png"), path.name

    def test_a_chests_reward_is_not_a_result_screen(self) -> None:
        """Its 繼續 sits where 回營 does."""
        rewards = {
            "reward_chest_prize.png",
            "reward_chest_pins_prize.png",
            "reward_chest_pins_prize_skip.png",
            "reward_chest_swords_prize.png",
        }
        for path in sorted(FRAMES.glob("*.png")):
            try:
                found = chest_reward(path.read_bytes())
            except ValueError:
                continue  # a fixture masked to another size, not a screen
            assert found == (path.name in rewards), path.name
            assert not (found and battle_over(path.read_bytes())), path.name

    def test_an_events_end_notice_is_not_a_result_screen(self) -> None:
        """活動已結束, whose one green 確認 sits where 回營 does.

        Read as a result screen, `uncovered` refused to press `back` at it and a
        crossing gave up beneath it (#493). The sheet on 2026-11-19 stood 28 px
        higher, and held the village for eight minutes read as one.
        """
        notices = ("event_ended.png", "event_ended_higher.png")
        for name in notices:
            png = (FRAMES / name).read_bytes()
            assert event_ended(png), name
            assert not battle_over(png), name
        for path in FRAMES.glob("*.png"):
            if path.name not in notices:
                assert not event_ended(path.read_bytes()), path.name

    def test_ldplayers_topup_promotion_is_read_and_its_x_is_where_it_is_closed(self) -> None:
        """It sells for real money, so its X is the one thing ever pressed on it.

        A wait for the village ran out beneath it on 2026-11-20, with nothing
        the game draws reading through it.
        """
        png = (FRAMES / "ldplayer_topup.png").read_bytes()
        assert topup_ad(png)
        image = open_frame(png)
        x, y = TOPUP_CLOSE
        # The grey stroke of the X, against the pale header a few pixels off it.
        assert sum(image.getpixel((x, y))) < sum(image.getpixel((x - 16, y))) - 200
        for path in FRAMES.glob("*.png"):
            if path.name != "ldplayer_topup.png":
                assert not topup_ad(path.read_bytes()), path.name

    def test_the_speed_button_is_read_by_its_label(self) -> None:
        """It toggles between 1x and 4x, so which one it says decides whether to tap."""
        assert battle_speed((FRAMES / "battle_speed_1x.png").read_bytes()) == 1
        assert battle_speed((FRAMES / "battle_speed_4x.png").read_bytes()) == 4
        assert battle_speed((FRAMES / "battle_speed_night_1x.png").read_bytes()) == 1
        for path in FRAMES.glob("*.png"):
            if not path.name.startswith("battle_speed_"):
                assert battle_speed(path.read_bytes()) is None, path.name

    def test_grass_under_the_speed_button_is_not_one(self) -> None:
        """Grass passes the plate's green test; the label's ink is what keeps it out."""
        image = open_frame((FRAMES / "battle_in_progress.png").read_bytes())
        x0, y0, x1, y1 = SPEED_BOX
        image.paste(image.crop((x0 - 190, y0, x1 - 190, y1)), (x0, y0))
        assert _button_ratio(image, SPEED_BOX, "green") >= SPEED_GREEN
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        assert battle_speed(buffer.getvalue()) is None

    def test_only_the_card_that_lost_one_shows_it(self) -> None:
        """A drop is judged on the card's own corner, which repaints when it loses one.

        The corner is read rather than the number: the giant's illustration
        swallows its count entirely, and this still separates the card that
        deployed from the nine that did not.
        """
        before = (FRAMES / "pass_before.png").read_bytes()
        after = (FRAMES / "pass_after.png").read_bytes()
        slots = [171, 293, 413, 557, 694, 804, 925, 1046, 1181, 1302]
        assert card_drained(before, after, slots) == [171]
        assert card_drained(before, before, slots) == []

    def test_a_hero_on_the_field_is_read_off_its_health_bar(self) -> None:
        """Three of the four went down; the run that recorded this reported four."""
        frame = (FRAMES / "heroes_down.png").read_bytes()
        assert field_units(frame, [557, 694, 804, 925, 1046]) == [694, 804, 925]

    def test_a_hero_still_in_its_card_carries_no_bar(self) -> None:
        """A hero keeps its card once it lands, so nothing else separates the two."""
        assert field_units((FRAMES / "cards_full.png").read_bytes(), [815, 925, 1046, 1167]) == []

    def test_the_grass_above_the_card_row_is_not_a_health_bar(self) -> None:
        """The strip sits above the cards, so the battlefield shows through it.

        A live battle over a bright village read every hero card as landed while
        all four were still in their cards, which is the whole failure this
        reader exists to catch. The two measured colours are what tells them
        apart: the bar has almost no blue in it and grass keeps a third of a
        channel, so the fill ratio alone cannot separate them.
        """

        def strip(colour: tuple[int, int, int]) -> bytes:
            frame = Image.new("RGB", (1600, 900), (20, 20, 20))
            frame.paste(Image.new("RGB", (120, 30), colour), (640, 712))
            buffer = io.BytesIO()
            frame.save(buffer, format="PNG")
            return buffer.getvalue()

        assert field_units(strip((131, 184, 53)), [694]) == []
        assert field_units(strip((101, 231, 9)), [694]) == [694]

    def test_army_strength_splits_on_the_glyphs_that_are_not_digits(self) -> None:
        """The troop icon and the slash are found by matching no digit well."""
        assert army_strength((FRAMES / "army_full.png").read_bytes()) == (305, 305)

    def test_army_strength_is_none_away_from_the_army_screen(self) -> None:
        assert army_strength((FRAMES / "scout_grass.png").read_bytes()) is None

    def test_the_village_storages_are_read_off_the_home_screen(self) -> None:
        """The bars carry their own fill highlight behind the digits."""
        assert read_stock((FRAMES / "home_storages.png").read_bytes()) == VillageStock(
            gold=1053405, elixir=375386, dark=143079
        )

    def test_a_bar_gloss_between_two_digits_does_not_fail_the_row(self) -> None:
        """The dark bar's gloss bridged the 1 and the 3, and took the whole row down.

        The frame is a live one with everything outside the bars flattened: whole,
        this village comes to 3 MB and no colour reduction gets it under the
        repo's file-size limit without also flattening away the gloss itself.
        """
        assert read_stock((FRAMES / "home_storage_gloss.png").read_bytes()) == VillageStock(
            gold=447824, elixir=5141375, dark=130480
        )

    def test_the_village_behind_a_bar_does_not_fail_its_row(self) -> None:
        """A collector's marker sat behind the dark bar, past that row's own edge.

        The bar's unfilled track is translucent, so the camera decides what is
        behind it — and the camera is parked in one corner on purpose now, which
        turned this from a frame that happened to fail into every frame failing.
        `read_stock` failing is how `_home` decides it is not on the home
        village, so `collect` walked a village plainly on screen and reported it
        could never get back to one.

        The marker lays 32 px of ink from x 1374, which is inside the digits'
        own range and so past anything `scout_parser.STOCK_DARK_LEFT` can exclude.
        """
        assert read_stock(
            (FRAMES / "home_marker_past_dark_edge.png").read_bytes()
        ) == VillageStock(gold=2724174, elixir=3172112, dark=291992)

    def test_a_map_corner_reads_what_the_same_village_reads_off_it(self) -> None:
        """The pair is the evidence: one village, two cameras, one reading.

        `world_day_corner.png` leads its dark row with a glyph 66 off its
        template, which is the village showing through the bar rather than a
        digit — and the only way to know that from a still frame is another
        frame of the same village that does not have it.
        """
        corner = read_stock((FRAMES / "world_day_corner.png").read_bytes())
        assert corner == read_stock((FRAMES / "world_day.png").read_bytes())
        assert corner == VillageStock(gold=118475, elixir=1710564, dark=311298)

    def test_a_bubble_left_of_a_bar_is_not_a_leading_digit(self) -> None:
        """A collector's bubble behind the elixir bar matched `1` at 28, inside
        `STOCK_DIGIT_TOLERANCE`; the screen said 11 778 462 and this read
        111 778 462, an elixir storage at 413% of its ceiling.
        """
        assert read_stock(
            (FRAMES / "stock_bubbles_left_of_elixir.png").read_bytes()
        ) == VillageStock(gold=10767091, elixir=11778462, dark=440000)

    def test_a_bubble_trimmed_off_leaves_a_poor_nine_standing(self) -> None:
        """A real `9` on these bars reads 27, measured on the same run's frames.
        Holding what survives a bubble's trim to `STOCK_TRIMMED_TOLERANCE` would
        fail the whole row on it, and a storage that will not read takes every
        loop's village test down with it.
        """
        bubble_then_digits = [
            ("1", 28), ("1", 1), ("1", 1), ("7", 15), ("7", 14),
            ("8", 12), ("4", 6), ("9", 27), ("2", 8),
        ]  # fmt: skip
        image = Image.new("RGB", (1600, 900))
        with patch.object(scout_parser, "row_glyphs", return_value=iter(bubble_then_digits)):
            assert _read_row(image, (0, 0, 10, 10), STOCK_DIGIT_TOLERANCE) == 11778492

    def test_a_real_leading_digit_is_kept_on_every_village_that_reads(self) -> None:
        """The line sits above the worst real leading digit measured, a 3 at 24."""
        assert read_builder_stock(
            (FRAMES / "night_builder_panel.png").read_bytes()
        ) == VillageStock(gold=5500000, elixir=5100000, dark=0)

    def test_a_screens_own_text_is_not_trimmed_into_a_reading(self) -> None:
        """The trim drops the rule that kept these rows honest, so it has to pay it back.

        A battle screen writes the attacker's name where a storage bar would be,
        and its wide first letter trims as village: `Mai` left `ai`, which
        matches `80` at 28 and 30 — both inside `STOCK_DIGIT_TOLERANCE`. What
        used to stop that is the rule the trim removes, that one poor glyph
        fails the whole row. `STOCK_TRIMMED_TOLERANCE` is what takes the job
        back, and these are the five rows that measured it.

        None of them reaches a caller on its own, since `read_stock` wants three
        rows and `read_builder_stock` two, and only one row of each frame trims.
        They are pinned at the row because that is the level the guard is at.
        """
        for frame, row in (
            ("night_battle.png", 0),
            ("night_countdown.png", 0),
            ("world_night_battle.png", 0),
            ("night_stage2_cards.png", 0),
            ("clan_donate_high.png", 2),
        ):
            with self.subTest(frame=frame, row=row):
                image = open_frame((FRAMES / frame).read_bytes())
                left = scout_parser.STOCK_DARK_LEFT if row == 2 else scout_parser.STOCK_LEFT
                top, bottom = scout_parser.STOCK_ROW_BOUNDS[row]
                box = (left, top, scout_parser.STOCK_RIGHT, bottom)
                assert _read_row(image, box, STOCK_DIGIT_TOLERANCE) is None

    def test_storages_are_none_away_from_the_home_screen(self) -> None:
        """Three readable rows is what says the home village is up; nothing else does."""
        assert read_stock((FRAMES / "scout_grass.png").read_bytes()) is None
        assert read_stock((FRAMES / "attack_menu.png").read_bytes()) is None

    def test_a_frame_of_another_resolution_is_rejected(self) -> None:
        buffer = io.BytesIO()
        Image.new("RGB", (800, 450)).save(buffer, "PNG")
        with pytest.raises(ValueError, match="1600x900"):
            read_scout(buffer.getvalue())


class DoubleLootTests(unittest.TestCase):
    """The double-loot event's panel: yellow digits, lower rows, a cupcake after each number.

    Only the panel and the 下一個 button are the live capture; the rest, the
    opponent's name and clan with it, is filled flat.
    """

    def test_the_event_panel_reads_with_its_dark_row_whole(self) -> None:
        """At the ordinary rows the dark row's bottom is cut, and its 5 reads as 9."""
        view = read_scout((FRAMES / "scout_double_loot.png").read_bytes())
        assert view is not None
        assert view.loot == LootOffer(gold=1232608, elixir=889944, dark=15824)
        assert view.can_skip

    def test_yellow_scenery_behind_the_event_panel_is_not_read_as_digits(self) -> None:
        """Bright yellow ground fused with 984, and the trim cut 880 984 down to 880."""
        view = read_scout((FRAMES / "scout_double_loot_bright.png").read_bytes())
        assert view is not None
        assert view.loot == LootOffer(gold=1650090, elixir=880984, dark=18410)


class CeilingReadTests(unittest.TestCase):
    """Turning the tooltips into this village's ceilings, once a run."""

    def _runner(self, world: str = "day", stop_at: int = 90) -> AttackRunner:
        return AttackRunner(
            adb=AdbController(endpoint=AdbEndpoint(port=16384)),
            display=DisplayTarget(logical_id="1", physical_id="2"),
            world=world,
            thresholds=LootThresholds(),
            stop_at=stop_at,
        )

    def _read(self, runner: AttackRunner, answers: list[int | None]) -> list[tuple[int, int]]:
        """Run one `_settle_ceilings` against canned tooltip readings, keeping the taps."""
        taps: list[tuple[int, int]] = []
        with (
            patch.object(AttackRunner, "_tap", lambda _, point: taps.append(point)),
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(shared, "storage_capacity", side_effect=answers),
            patch.object(shared, "open_tooltip", return_value=self.after),
            patch.object(shared.time, "sleep"),
        ):
            runner._settle_ceilings(runner.world or "day")
        return taps

    # The row whose tooltip is still open once a read has failed, if any.
    after: int | None = None

    def test_a_village_that_reads_every_row_is_asked_once_for_the_whole_run(self) -> None:
        runner = self._runner()
        self._read(runner, [24_000_000, 24_000_000, 370_000])
        assert runner._ceiling == StorageCapacity(gold=24_000_000, elixir=24_000_000, dark=370_000)
        # Nothing left to ask, so a second round spends no taps at all.
        assert self._read(runner, []) == []

    def test_a_partial_read_is_thrown_away_rather_than_kept(self) -> None:
        """Kept, it would stand the run down on dark alone with the big storages empty.

        And an empty one is the other half of the same bug: it watches nothing,
        so an overnight run farms straight past full storages. Either way the
        next round simply asks again.
        """
        runner = self._runner()
        # Gold and elixir fail both tries; dark answers.
        self._read(runner, [None, None, None, None, 370_000])
        assert runner._capacity is None
        assert runner._ceiling.full(VillageStock(gold=0, elixir=0, dark=370_000), 90) is None

    def test_a_tooltip_a_failed_read_left_open_is_shut(self) -> None:
        """It can hide the + buttons, so the next village test would read nothing.

        Only then: with none open, the taps already left the village clear. The
        home village's is shut by a tap on its panel, the builder base's by one
        on its own bar.
        """
        failed = [None, None, None, None, None, None]
        assert len(self._read(self._runner(), failed)) == 6
        self.after = 1
        taps = self._read(self._runner(), failed)
        assert taps[6:] == [(shared.STOCK_BAR_X, shared.STOCK_BAR_Y[1] + shared.TOOLTIP_DROP)]
        self.after = 0
        taps = self._read(self._runner(world="night"), failed[:4])
        assert taps[4:] == [(shared.STOCK_BAR_X, shared.STOCK_BAR_Y[0])]

    def test_a_run_that_can_never_stand_down_does_not_tap_the_bars(self) -> None:
        """`probe` and `bounds` take the default 0, and so does `--stop-at 0`."""
        assert self._read(self._runner(stop_at=0), []) == []

    def test_the_builder_base_leaves_its_gems_row_alone(self) -> None:
        """Tapping it opens the shop, and there is no dark elixir there to read."""
        runner = self._runner(world="night")
        taps = self._read(runner, [2_050_000, 2_550_000])
        assert runner._ceiling == StorageCapacity(gold=2_050_000, elixir=2_550_000)
        assert {y for _, y in taps} == {shared.STOCK_BAR_Y[0], shared.STOCK_BAR_Y[1]}

    def test_a_row_that_reads_is_tapped_shut_behind_itself(self) -> None:
        """An open tooltip covers the rows under it, so it does not outlive the read."""
        taps = self._read(self._runner(), [24_000_000, 24_000_000, 370_000])
        assert taps == [
            (shared.STOCK_BAR_X, y + drop)
            for y in shared.STOCK_BAR_Y
            for drop in (0, shared.TOOLTIP_DROP)
        ]
        # The builder base's is a toggle, shut by its own bar.
        taps = self._read(self._runner(world="night"), [2_050_000, 2_550_000])
        assert taps == [(shared.STOCK_BAR_X, y) for y in shared.STOCK_BAR_Y[:2] for _ in range(2)]


def _legacy_capacity(png: bytes, row: int) -> int | None:
    """`storage_capacity` at the tooltip's place before the overhaul, its edge taken as found.

    The frames from then still pin `CAPACITY_TOLERANCE` from both sides; their
    tooltip had no edge at today's rows to confirm it by.
    """
    with (
        patch.object(scout_parser, "CAPACITY_ROWS", ((103, 132), (187, 216), (271, 300))),
        patch.object(scout_parser, "CAPACITY_X", (1340, 1585)),
        patch.object(scout_parser, "_tooltip_edge", return_value=True),
    ):
        return storage_capacity(png, row)


class StorageTipTests(unittest.TestCase):
    """最大儲存量, off the tooltip a tapped storage bar drops open.

    This is the one place the game writes down how much a storage holds, and
    reading it is what lets both villages share one 90% rather than six typed-in
    amounts that go stale as the storages grow.
    """

    def test_every_row_of_both_villages_reads_its_own_ceiling(self) -> None:
        """Each row of each village, each from its own box.

        The tooltip hangs under the bar that opened it, its first line 59 to 65
        px below that bar's digits, and right over the next bar's: the gold
        line over 28 000 000 of elixir, the elixir line over 334 555 of dark,
        the dark line over the gem count. What makes the label harmless is that
        最大儲存量 is not a number, so it is cut away wherever it falls.
        """
        assert [
            storage_capacity((FRAMES / f"hud_tip_{name}.png").read_bytes(), row)
            for name, row in (
                ("day_gold", 0),
                ("day_elixir", 1),
                ("day_dark", 2),
                ("night_gold", 0),
                ("night_elixir", 1),
            )
        ] == [28_000_000, 28_000_000, 470_000, 6_000_000, 5_600_000]

    def test_the_home_villages_pale_tooltip_reads_on_its_own_row_alone(self) -> None:
        """19.32.4's opaque panel: its lines cover the rows below, which are not theirs to read."""
        for name, row, ceiling in (
            ("gold", 0, 29_000_000),
            ("elixir", 1, 29_000_000),
            ("dark", 2, 470_000),
        ):
            png = (FRAMES / f"hud_tip_day_{name}_pale.png").read_bytes()
            read = [storage_capacity(png, other) for other in range(3)]
            assert read == [ceiling if other == row else None for other in range(3)], name
            assert open_tooltip(png) == row, name

    def test_which_tooltip_is_open_is_read_off_either_look(self) -> None:
        for name, row in (("hud_tip_day_elixir", 1), ("hud_tip_night_gold", 0), ("hud_day", None)):
            assert open_tooltip((FRAMES / f"{name}.png").read_bytes()) == row, name

    def test_a_tooltip_is_read_only_on_its_own_row(self) -> None:
        """Every other row's box holds the next bar's number, which is no ceiling."""
        for name, row in (("day_gold", 0), ("day_elixir", 1), ("day_dark", 2)):
            png = (FRAMES / f"hud_tip_{name}.png").read_bytes()
            assert [storage_capacity(png, other) for other in range(3) if other != row] == [
                None,
                None,
            ], name

    def test_a_frame_with_no_tooltip_open_reads_nothing(self) -> None:
        """The gold box holds the elixir bar's digits, which read as a number on their own.

        The tooltip's thin white top edge is what says one is open, and without
        it the elixir held would come back as the gold ceiling.
        """
        for world in ("hud_day", "hud_night"):
            png = (FRAMES / f"{world}.png").read_bytes()
            assert [storage_capacity(png, row) for row in range(3)] == [None, None, None]

    def test_the_builder_base_elixir_is_not_read_ten_times_over(self) -> None:
        """2 450 000, not 24 500 000, which is what a loose tolerance reads here.

        A scrap at the right end of the box comes back as one more 0 at 30 bits,
        and that ceiling is ten times the real one — a village that could never
        fill it and a run that would never stand down. This is the ceiling of
        `CAPACITY_TOLERANCE`; the next test is its floor. From before the
        overhaul.
        """
        capacity = _legacy_capacity((FRAMES / "stock_tip_night_elixir.png").read_bytes(), 1)
        assert capacity == 2_450_000

    def test_a_digit_the_bar_behind_shows_through_is_still_read(self) -> None:
        """27 000 000, not 0, with the dark bar's digits behind the translucent panel.

        They pushed the 7 to 16 bits, so the line was cut into 2 and 000000 and
        the elixir ceiling read 0, which leaves elixir out of `full` altogether.
        From before the overhaul, blacked out outside the storage corner.
        """
        png = (FRAMES / "stock_tip_day_elixir_ghost.png").read_bytes()
        assert _legacy_capacity(png, 1) == 27_000_000


class SurveyTests(unittest.TestCase):
    """The survey exists to catch the boundary reader disagreeing with the game."""

    def _ray(self, inside: bool, outside: bool) -> ProbeRay:
        return ProbeRay(degrees=30, predicted=400, inside_refused=inside, outside_refused=outside)

    def test_a_ray_agrees_only_when_the_line_sits_between_the_two_drops(self) -> None:
        assert self._ray(inside=True, outside=False).agrees
        # Accepted inside the predicted line: the reader put it too far out.
        assert not self._ray(inside=False, outside=False).agrees
        # Refused outside it: too far in, which is the one that loses troops.
        assert not self._ray(inside=True, outside=True).agrees

    def test_the_summary_counts_the_rays_that_could_not_be_read(self) -> None:
        survey = BoundarySurvey(
            rays=[self._ray(inside=True, outside=False), self._ray(inside=True, outside=True)],
            unread=[90.0, 270.0],
            outcome="surveyed",
        )
        assert survey.agreement == "1/2 rays agreed, 2 unread"


class PlanTests(unittest.TestCase):
    """A tactic written down, so it can be replayed, edited, or swapped for the AI's."""

    def test_the_flat_plan_loads_and_carries_a_full_tactic(self) -> None:
        """Every act the loop can play, in an order that reads as an attack."""
        plan = plans.default_day()
        assert plan.deploy_start is not None
        assert plan.deploy_end is not None
        played = [step.act for step in plan.steps]
        assert set(played) == {"siege", "troops", "hero", "ability", "rage", "freeze", "wait"}
        # The first hero opens with its ability, the troops and the other heroes
        # follow, the machine goes down after every one of them, and no spell
        # goes down before there are troops for it to cover.
        assert played[:2] == ["hero", "ability"]
        units = [i for i, act in enumerate(played) if act in ("troops", "hero")]
        assert units[-1] < played.index("siege") < played.index("rage")
        assert played.index("rage") < played.index("freeze") < len(played) - 1
        # As many bottles as an unreadable rage card is assumed to hold, so the
        # fallback tactic can place everything the loop asks it to.
        assert sum(len(step.at) for step in plan.acts("rage")) == attack.RAGE_BOTTLES
        # A tactic with no pause in it is one where every clock is zero. How long
        # each pause is stays the player's tuning, so it is not pinned here.
        waits = [step.seconds for step in plan.acts("wait")]
        assert waits
        assert all(seconds > 0 for seconds in waits)

    def test_the_flat_plan_packs_the_army_at_the_left_corner_end_of_its_flank(self) -> None:
        """The user's drawing: a shorter line by the corner, so the army walks in together."""
        plan = plans.default_day()
        line = planned_line(plan)
        assert line is not None
        top, corner = DEPLOY_LINES["top_left"]
        assert line[1] == corner
        assert math.dist(*line) < math.dist(top, corner) * 0.7
        # Still the same flank: the near end sits on the preset line, not beside it.
        assert attack._gap(line[0], top, corner) < 2
        poured = deploy_line(LINE_POINTS, *line)
        # Every hero lands in the middle of the troops.
        middle = ((line[0][0] + line[1][0]) // 2, (line[0][1] + line[1][1]) // 2)
        heroes = plan.acts("hero")
        assert len(heroes) == 2
        for step in heroes:
            spot = attack.onto_line(step.at[0].pixels(), poured, attack.SCREEN_CENTRE)
            assert math.dist(spot, middle) < 2
        # The machine lands outside the corner, past the line's end, where
        # `onto_line` leaves it rather than pulling it back onto the troops.
        aimed = plan.acts("siege")[0].at[0].pixels()
        assert attack.onto_line(aimed, poured, attack.SCREEN_CENTRE) == aimed
        assert aimed[0] < corner[0]
        assert attack._share(aimed, *line) > 1

    def test_a_plan_survives_being_written_out_and_read_back(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "plan.json"
            path.write_text(plans.default_day().model_dump_json(indent=2), encoding="utf-8")
            assert plans.load(path) == plans.default_day()

    def test_every_timing_on_an_attack_is_asked_for(self) -> None:
        """The planner answers all of them, and there is nowhere else to look.

        They used to be a table of constants in the settings file, chosen without
        a village on screen — which is the same guess the planner makes, minus
        the village. A field with a default is optional in the JSON schema, so
        anything a tactic cannot be played without carries none.
        """
        assert set(AttackPlan.model_json_schema()["required"]) == {"steps"}
        assert set(AttackStep.model_json_schema()["required"]) == {"act", "who", "at", "seconds"}

    def test_the_planner_is_asked_with_a_deadline_and_falls_back_without_one(self) -> None:
        """One call took 180.7 s and the three-minute battle it planned was over.

        The fallback plan is right there and costs nothing, so a planner that will
        not answer inside the scout countdown is simply not waited for.
        """
        runner = AttackRunner(
            adb=AdbController(endpoint=AdbEndpoint(port=16384)),
            display=DisplayTarget(logical_id="1", physical_id="2"),
            thresholds=LootThresholds(),
            ai=GeminiClient(api_key="not-a-real-key", settings=GeminiSetting()),
        )
        with patch.object(
            GeminiClient, "generate_structured", side_effect=TimeoutError("Request timed out")
        ) as asked:
            assert runner._plan(b"", 5, 1) == plans.default_day()
        assert asked.call_args.args[3] == PLAN_TIMEOUT

    def test_a_failed_planner_falls_back_to_the_villages_configured_plan(self) -> None:
        valkyrie = plans.resolve("valkyrie_haste_top_right")
        runner = AttackRunner(
            adb=AdbController(endpoint=AdbEndpoint(port=16384)),
            display=DisplayTarget(logical_id="1", physical_id="2"),
            thresholds=LootThresholds(),
            ai=GeminiClient(api_key="not-a-real-key", settings=GeminiSetting()),
            fallbacks={"day": valkyrie, "night": plans.default_night()},
        )
        with patch.object(GeminiClient, "generate_structured", side_effect=TimeoutError("slow")):
            assert runner._plan(b"", 5, 1) == valkyrie
        runner.ai = None
        assert runner._plan(b"", 5, 1) == valkyrie


class ConfigTests(unittest.TestCase):
    """The one settings file every command reads."""

    def test_a_missing_file_reads_as_the_defaults_to_farm_with(self) -> None:
        """Not the field defaults underneath: those are attack anything, stop at nothing."""
        with tempfile.TemporaryDirectory() as td:
            config = ConfigStore(path=Path(td) / "config.json").load()
        assert config.thresholds != LootThresholds()
        # 0 is "never stand down", which is the wrong thing to farm with — the
        # same trap as thresholds of zero, one field further along.
        assert config.stop_at

    def test_a_file_without_plans_farms_with_the_shipped_defaults_and_gains_the_section(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            path.write_text(json.dumps({"adb_serial": "127.0.0.1:5555"}), encoding="utf-8")
            config = ConfigStore(path=path).load()
            written = json.loads(path.read_text(encoding="utf-8"))
        assert (config.plans.day, config.plans.night) == ("day_flat.json", "night_flat.json")
        assert written["plans"] == {"day": "day_flat.json", "night": "night_flat.json"}

    def test_a_read_without_rewrite_leaves_the_file_as_it_was(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            path.write_text(json.dumps({"adb_serial": "127.0.0.1:5555"}), encoding="utf-8")
            config = ConfigStore(path=path).load(rewrite=False)
            assert json.loads(path.read_text(encoding="utf-8")) == {"adb_serial": "127.0.0.1:5555"}
        assert config.plans.day == "day_flat.json"

    def test_settings_survive_being_written_out_and_read_back(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = ConfigStore(path=Path(td) / "config.json")
            saved = AppConfig(
                thresholds=LootThresholds(min_gold=1, min_elixir=2, min_dark=3),
                gemini=GeminiSettings(main=GeminiSetting(model="gemini-not-the-default")),
            )
            store.save(saved)
            assert store.load() == saved

    def test_the_settings_scratch_file_belongs_to_one_process(self) -> None:
        """Every command reads this file, and `load` raises on a short read by
        design — so a truncating write ends the run that was reading. The same
        answer as `state.json`, and pid-scoped for the same reason: `load`
        itself rewrites a file whose keys have moved, so two commands started
        together are two writers.
        """
        with tempfile.TemporaryDirectory() as td:
            with patch("ai_coc.adapters.config.os.replace"):
                ConfigStore(path=Path(td) / "config.json").save(AppConfig())
            assert [path.name for path in Path(td).iterdir()] == [f"config.json.{os.getpid()}.tmp"]

    def test_a_setting_nothing_reads_any_more_is_dropped_from_the_file(self) -> None:
        """A key left behind reads as one still being honoured, and is not.

        `timings` stayed in every existing file for a release after every clock
        moved onto the plan, so someone editing 大守護者's thirty seconds there
        would have been editing nothing at all. `keepalive_seconds` is the next
        one out, now that holding the session open has been dropped, and `ui`
        went with the desktop window. Pydantic ignoring the key is
        what keeps the upgrade from failing; rewriting the file is what stops it
        lying about what the run will do.
        """
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            path.write_text(
                json.dumps({
                    "adb_serial": "127.0.0.1:5555",
                    "restart_every": 50,
                    "timings": {"queen": 1, "warden": 30},
                    "keepalive_seconds": 120.0,
                    "ui": {"jobs": {"walls": True, "attack": True}},
                }),
                encoding="utf-8",
            )
            config = ConfigStore(path=path).load()
            written = json.loads(path.read_text(encoding="utf-8"))
        assert config.adb_serial == "127.0.0.1:5555"
        assert "restart_every" not in written
        assert "timings" not in written
        assert "keepalive_seconds" not in written
        assert "ui" not in written
        # What it parsed is what it wrote. Rewriting `AppConfig()` instead would
        # pass every other assertion here while wiping the user's settings, and
        # this call is the first thing that runs after an upgrade.
        assert written["adb_serial"] == "127.0.0.1:5555"
        # And a key the file never had is filled in, so it reads as what this run
        # will actually do rather than as what happened to be saved once.
        assert written["stop_at"] == AppConfig().stop_at

    def test_a_file_already_matching_the_model_is_left_alone(self) -> None:
        """Rewriting on every load would touch the file a run only ever reads.

        Spying on `save` rather than watching the mtime: Windows advances a
        file's last-write time on the ~15.6 ms system tick rather than per
        write, so a timestamp comparison is asking the clock a question about
        the code, and this suite runs on Windows alone.
        """
        with tempfile.TemporaryDirectory() as td:
            store = ConfigStore(path=Path(td) / "config.json")
            store.save(AppConfig(adb_serial="127.0.0.1:5555"))
            with patch.object(ConfigStore, "save") as saved:
                assert store.load().adb_serial == "127.0.0.1:5555"
            saved.assert_not_called()

    def test_a_file_that_will_not_parse_raises_rather_than_farming_on_defaults(self) -> None:
        """Silently defaulting is the failure this file was added to close."""
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            path.write_text("{ not json at all", encoding="utf-8")
            with pytest.raises(ValidationError):
                ConfigStore(path=path).load()

    def test_an_omitted_minimum_leaves_the_configured_one_alone(self) -> None:
        base = LootThresholds(min_gold=500_000, min_elixir=400_000, min_dark=5_000)
        assert LootOverrides(min_gold=10).over(base) == LootThresholds(
            min_gold=10, min_elixir=400_000, min_dark=5_000
        )

    def test_a_minimum_passed_as_zero_really_takes_that_threshold_out(self) -> None:
        """Zero is the interesting value: it is how a run being studied attacks anything."""
        base = LootThresholds(min_gold=500_000, min_elixir=400_000, min_dark=5_000)
        assert LootOverrides(min_gold=0, min_elixir=0, min_dark=0).over(base) == LootThresholds()


class PromptTests(unittest.TestCase):
    """Prompts live as Markdown so a change to what the model is told is a readable diff."""

    def test_every_prompt_the_code_asks_for_exists_and_none_is_left_behind(self) -> None:
        """Both directions: a missing file is a `KeyError` at the first call, and a
        file nothing asks for is a prompt somebody will keep rewording for nothing.
        """
        assert set(PROMPTS) == {"attack_plan", "night_plan"}

    def test_a_prompt_fills_in_its_placeholders(self) -> None:
        filled = PROMPTS["attack_plan"].format(rage_count=4, freeze_count=2)
        assert "剛好 4 個" in filled
        assert "{" not in filled

    def test_the_attack_prompt_still_takes_its_spell_counts(self) -> None:
        """`_plan` formats these in; losing them would ask for the wrong spell count."""
        assert "{rage_count}" in PROMPTS["attack_plan"]
        assert "{freeze_count}" in PROMPTS["attack_plan"]

    def test_every_prompt_asks_for_exactly_what_its_caller_fills(self) -> None:
        """A stray brace or an unfilled `{name}` breaks `str.format`, and the callers
        catch that and carry on without the model (`_plan` falls back to the flat
        plan every battle), so it has to fail here instead.
        """
        filled = {"attack_plan": {"rage_count", "freeze_count"}}
        for name, text in PROMPTS.items():
            fields = {field for _, field, _, _ in string.Formatter().parse(text) if field}
            assert fields == filled.get(name, set()), name

    def test_a_prompt_file_is_shipped_beside_the_module(self) -> None:
        """PyInstaller lays the bundle out this way, so the loader looks here."""
        assert (PROMPT_DIR / "attack_plan.md").is_file()


class MapFrameTests(unittest.TestCase):
    """The battle map is a diamond, and a rectangle's corners are not on it."""

    def test_a_preset_flank_is_on_the_map_and_a_pushed_corner_is_not(self) -> None:
        """Both points are live evidence: one deploys troops, the other lost a hero."""
        assert DEPLOY_BOUND.contains((600, 110))
        assert not DEPLOY_BOUND.contains((30, 175))

    def test_every_drop_the_survey_measured_is_inside_the_bound(self) -> None:
        """`ai_coc bounds` had all six rays taken at the screen edge, so it clamps none."""
        for point in ((1570, 400), (30, 400), (1100, 700), (500, 700), (505, 105), (1095, 105)):
            assert DEPLOY_BOUND.contains(point), point

    def test_clamping_pulls_a_point_back_onto_the_map(self) -> None:
        pulled = DEPLOY_BOUND.clamp((30, 175))
        assert DEPLOY_BOUND.contains(pulled)
        # Back along the line from the middle, so it keeps the direction it was pushed.
        assert pulled[0] < DEPLOY_BOUND.centre[0]
        assert pulled[1] < DEPLOY_BOUND.centre[1]

    def test_a_point_already_on_the_map_is_left_alone(self) -> None:
        assert DEPLOY_BOUND.clamp((600, 110)) == (600, 110)


class BoundaryTests(unittest.TestCase):
    """The red stroke the game draws around a village it will not accept drops inside, as `village_box` reads it.

    The two frames are live battles masked down to the stroke, one per village
    theme, because the theme changes the ground under the stroke.
    """

    def test_a_bent_line_walks_through_every_anchor(self) -> None:
        """A chord across a diamond cuts back inside it, so the middle gets its own anchor."""
        bent = deploy_line(5, (400, 300), (700, 300), (700, 550))
        assert bent[0] == (400, 300)
        assert bent[-1] == (700, 550)
        # The corner is an anchor, so a point lands on it rather than cutting it off.
        assert (700, 300) in bent

    def test_the_village_is_found_in_the_middle_of_the_screen(self) -> None:
        """Both themes, so nothing downstream has to take the camera on trust."""
        for name in ("battle_boundary_grass", "battle_boundary_ice"):
            box = village_box((FRAMES / f"{name}.png").read_bytes())
            assert box is not None, name
            middle = ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
            assert math.hypot(middle[0] - 800, middle[1] - 400) < 60, (name, middle)

    def test_a_screen_with_no_boundary_on_it_has_no_village_box(self) -> None:
        assert village_box((FRAMES / "attack_menu.png").read_bytes()) is None


class FieldTests(unittest.TestCase):
    """Reading how far the camera moved by sliding one frame over the other."""

    def _village(self, drop: int) -> bytes:
        """Something with enough texture to line up, drawn `drop` px further down."""
        image = Image.new("RGB", (1600, 900), (60, 120, 40))
        painter = ImageDraw.Draw(image)
        for row in range(6):
            for column in range(9):
                left, top = 420 + column * 80, 180 + row * 70 + drop
                painter.rectangle(
                    (left, top, left + 40 + column * 2, top + 30 + row * 3),
                    fill=(40 + column * 20, 80, 200 - row * 25),
                )
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    def test_the_drag_the_game_took_is_read_off_the_two_frames(self) -> None:
        """`village_box` said 23 px of a 98 px drag the game had taken in full."""
        shift = view_shift(self._village(0), self._village(98), (0, 98))
        # The search is in steps, so the answer is to within one of them.
        assert shift[0] == 0
        assert abs(shift[1] - 98) <= 10

    def test_a_drag_the_game_never_took_reads_as_none_of_it(self) -> None:
        assert view_shift(self._village(0), self._village(0), (0, 98)) == (0, 0)

    def test_a_pinch_read_as_one_finger_is_no_zoom(self) -> None:
        """Recorded 2026-11-17 (#667), each a few seconds after a builder base battle.

        The first a pinch whose drag ran along the map's edge, (264, 192); the
        second a pinch in whose drag met a corner after 56 px, which a floor of
        100 px on the shifts searched once took for a zoom; and the last a pinch
        that changed nothing at all.
        """
        for before, after in (
            ("night_pinch_edge_before.png", "night_pinch_edge_after.png"),
            ("night_pinch_corner_before.png", "night_pinch_corner_after.png"),
            ("night_pinch_edge_after.png", "night_pinch_edge_after.png"),
        ):
            pair = ((FRAMES / before).read_bytes(), (FRAMES / after).read_bytes())
            assert not pinch_zoomed(*pair), (before, after)

    def test_a_pinch_in_from_the_far_zoom_reads_as_a_zoom(self) -> None:
        """The test `_zoom_out` makes, recorded live, and zooms cut about the pinch's centre."""
        pair = (
            (FRAMES / "night_pinch_in_before.png").read_bytes(),
            (FRAMES / "night_pinch_in_after.png").read_bytes(),
        )
        assert pinch_zoomed(*pair)
        for name in ("night_pinch_in_before.png", "hud_day.png", "hud_night.png"):
            png = (FRAMES / name).read_bytes()
            image = open_frame(png)
            for scale in (1.3, 1.6, 2.0, 2.5):
                width, height = 1600 / scale, 900 / scale
                closer = image.crop((
                    800 - width / 2,
                    450 - height / 2,
                    800 + width / 2,
                    450 + height / 2,
                )).resize((1600, 900))
                buffer = io.BytesIO()
                closer.save(buffer, format="PNG")
                assert pinch_zoomed(png, buffer.getvalue()), (name, scale)
        assert not pinch_zoomed(self._flat(0), self._flat(0))

    def _flat(self, shade: int) -> bytes:
        """A frame with nothing in the comparison box to line up."""
        buffer = io.BytesIO()
        Image.new("RGB", (1600, 900), (shade, shade, shade)).save(buffer, format="PNG")
        return buffer.getvalue()

    def test_an_empty_box_is_unread_rather_than_answered_either_way(self) -> None:
        """**This is what the park's pinch is really for, and it used to be a trap.**

        With nothing in the box to compare, every offset scores the same. The
        tie-break settled that by `min` on the offset, so the pick came off the
        sign of the drag — and the two villages hand mirrored drags in. The same
        nothing therefore read as (0, 0) on the home village, which means
        clamped, and as a long step on the builder base, which means never
        stops. Measured on this pair: (0, 0) and (-392, 196), and on a flat
        black box the far end instead, (-980, 490), since there the padding
        matches what is being compared.

        **Both directions are asserted, because either alone lets the other
        through**: reverting the tie test leaves one of them reading correctly
        by luck.

        What empties the box is the camera leaving the village, which is what a
        zoomed-in one does: measured live two pinches in, a real 221 px move read
        (0, 0) with the view out on the map's dark border. The far zoom keeps the
        box over the village, where there is something to compare.
        """
        empty = (self._flat(30), self._flat(30))
        assert view_shift(*empty, world_ui.CROSSINGS["night"].drift) is None
        assert view_shift(*empty, world_ui.CROSSINGS["day"].drift) is None

    def test_a_village_that_really_has_not_moved_still_reads_as_arrived(self) -> None:
        """The other half: None must not swallow a genuine clamp.

        This is the reading the park stops on, so a reader too eager to answer
        None would walk the full `PARK_SWIPES` on a camera already against the
        map edge and then report that it never arrived — which `cross` reads as
        there being no village, ending a whole run. Both villages, because the
        builder base's clamp is the one that reads this way from the start.
        """
        for frame in ("home_builders_busy.png", "night_builder_panel.png"):
            png = (FRAMES / frame).read_bytes()
            for world in ("day", "night"):
                drift = world_ui.CROSSINGS[world].drift
                assert view_shift(png, png, drift) == (0, 0), (frame, world)

    def test_a_drag_smaller_than_one_search_step_is_still_a_number(self) -> None:
        """Offsets are scored once each, not once per step.

        A drift of 5 rounds sixteen steps onto eight offsets, so the winner is
        reached twice. Keyed by offset that collapses; collected as a list of
        `(score, offset)` pairs the tie test would see the winner twice and call
        a perfectly good reading unreadable. Measured against that shape, 1, 3
        and 5 px answered None while 8 and 11 came back correctly, which is why
        this sits at 5: a test any higher would pass against it.

        `_clear_flank` really does ask for drags this small — its `wanted` is
        `min(0, PLAYFIELD[3] - box[3] - FLANK_ROOM)`, and only exactly 0 is
        skipped.
        """
        assert view_shift(self._village(0), self._village(5), (0, 5)) == (0, 5)

    def _panned(self, across: int, down: int) -> bytes:
        """The same texture moved both ways, which is how a park's drag moves it."""
        image = Image.new("RGB", (1600, 900), (60, 120, 40))
        painter = ImageDraw.Draw(image)
        for row in range(9):
            for column in range(14):
                left, top = 120 + column * 110 + across, 100 + row * 80 + down
                painter.rectangle(
                    (left, top, left + 50 + column * 2, top + 34 + row * 3),
                    fill=(40 + column * 14, 80 + row * 8, 200 - row * 18),
                )
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    def test_a_move_the_size_of_one_swipe_is_bigger_than_this_can_see(self) -> None:
        """**This is why the park pinches out first, and nothing else pins it.**

        `view_shift` slides a 700 px box that starts 450 px from either screen
        edge, so past about that the window runs off the frame and the true
        offset can never win. What comes back instead is not the truth, and
        which way it is wrong decides the cost: over this synthetic pan it
        saturates at a wrong non-zero, which only buys another swipe, while
        measured live at a zoomed-in camera a real 221 px move came back
        `(0, 0)` — the answer that means clamped. Whether a swipe can out-run it
        at all is a question about how far the map can travel, which is a
        question about the zoom: measured at the far limit the home village's
        whole range is 352 px, while two pinches in the camera was still walking
        after fourteen swipes. So `park_camera` establishes the scale rather than
        assuming it, and every reading it takes afterwards is inside this window.
        """
        drift = world_ui.CROSSINGS["day"].drift
        still = self._panned(0, 0)
        # The worst a park at the far zoom can be asked for: the home village's
        # whole range along this drift, which the first swipe crosses.
        near = view_shift(still, self._panned(-352, 176), drift)
        assert near != (0, 0)
        assert abs(near[0]) >= 200
        # One swipe's full travel. The answer is not the truth, and on some
        # frames it is exactly the answer that means "arrived".
        far = view_shift(still, self._panned(*drift), drift)
        assert abs(far[0]) <= abs(drift[0]) - 200


class LootCartTests(unittest.TestCase):
    """The builder base's 聖水車 sheet, which had no committed frame at all until now."""

    def test_the_line_beside_the_button_says_what_the_cart_is_holding(self) -> None:
        """Which is what tells a cart the loop emptied from one behind a full storage.

        The button cannot: it is grey either way. The two are opposite
        instructions — nothing to act on, against a village that has stopped
        earning until something spends the elixir.
        """
        assert loot_cart_load((FRAMES / "night_cart_locked.png").read_bytes()) == (
            135_843,
            1_600_000,
        )

    def test_a_cart_part_full_reads_as_what_it_is_holding(self) -> None:
        """**The line that ended a builder base run with the cart three-quarters empty.**

        Two of its 1s sit 29 and 31 from their template, past the 30 the `/`
        reads on `night_cart_locked.png`. Cut wherever a glyph matched badly,
        the line came apart into three numbers, three looks at the cart would
        not read, and the full storages ended the run on their own.
        """
        assert loot_cart_load((FRAMES / "night_cart_holding.png").read_bytes()) == (
            1_229_712,
            1_600_000,
        )

    @staticmethod
    def _held_glyphs(frame: str) -> list[tuple[int, int, int]]:
        """Each glyph on the held line as its span and how far it lands from its template."""
        mask = ink_mask(
            open_frame((FRAMES / frame).read_bytes()).crop(scout_parser.CART_HELD_BOX),
            saturation=scout_parser.STOCK_INK_SATURATION,
        )
        glyphs = []
        for left, right in glyph_columns(mask):
            pattern = signature(mask, left, right)
            if pattern is not None:
                glyphs.append((left, right, nearest(pattern)[1]))
        return glyphs

    def test_the_slash_is_found_by_its_spaces_and_a_1_by_its_width(self) -> None:
        """Because neither is found by how badly it matches, and both have room.

        The `/` stands 10 px or more clear of both neighbours where digits sit
        3 or closer; a 1 spans 7 px or less where any other digit spans 12 or
        more, and those others land within 19 of their templates.
        """
        for frame in ("night_cart_locked.png", "night_cart_empty.png", "night_cart_holding.png"):
            glyphs = self._held_glyphs(frame)
            gaps = [after[0] - before[1] for before, after in itertools.pairwise(glyphs)]
            spaces = [i for i, gap in enumerate(gaps) if gap > scout_parser.CART_SPACE]
            assert len(spaces) == 2, frame
            assert spaces[1] == spaces[0] + 1, frame
            assert min(gaps[i] for i in spaces) >= 10, frame
            assert max(gap for i, gap in enumerate(gaps) if i not in spaces) <= 3, frame
            digits = glyphs[: spaces[1]] + glyphs[spaces[1] + 1 :]
            narrow = scout_parser.CART_ONE_WIDTH
            ones = [right - left for left, right, _ in digits if right - left <= narrow]
            others = [(right - left, off) for left, right, off in digits if right - left > narrow]
            assert ones, frame
            assert max(ones) <= 7, frame
            assert min(width for width, _ in others) >= 12, frame
            assert max(off for _, off in others) <= 19 < scout_parser.CART_HELD_TOLERANCE, frame

    def test_the_card_row_is_why_the_held_line_is_gated_on_the_sheet(self) -> None:
        """No box can separate them, so the gate is the whole of what does.

        The builder base writes its cards' `xN` corners at y 742-760 where these
        digits sit at y 747-767. Ungated, this box answers on 315 of the 4 304
        frames recorded here — and two of those read **0**, which is exactly the
        answer a caller would believe as an empty cart.
        """
        for frame in ("night_cards.png", "night_battle.png", "night_stage2_cards.png"):
            png = (FRAMES / frame).read_bytes()
            assert loot_cart_open(png) is False, frame
            assert loot_cart_load(png) is None, frame

    def test_an_empty_cart_reads_as_zero_of_its_ceiling(self) -> None:
        """The game greys 收集 over an empty cart too, whatever the storages hold.

        Captured with the builder base's elixir at 3%, so the grey there is the
        cart having nothing in it rather than a storage with no room.
        """
        png = (FRAMES / "night_cart_empty.png").read_bytes()
        assert loot_cart_open(png) is True
        assert loot_cart_ready(png) is False
        assert loot_cart_load(png) == (0, 1_600_000)

    def test_touching_digits_are_split_on_cart_line(self) -> None:
        """Two digits that touch come through as one span, and are cut apart.

        The 9 of 1 229 712 is laid back 3 px over the gap's own backdrop, ink
        over ink, so it runs into the 2 before it; left whole, that span reads
        as nothing and the line goes unread.
        """
        scene = Image.open(FRAMES / "night_cart_holding.png").convert("RGB")
        nine = scene.crop((685, 740, 701, 775))
        scene.paste(scene.crop((738, 740, 748, 775)).resize((16, 35)), (685, 740))
        moved = Image.new("RGB", scene.size)
        moved.paste(nine, (682, 740))
        raw = io.BytesIO()
        ImageChops.lighter(scene, moved).save(raw, format="PNG")
        assert loot_cart_load(raw.getvalue()) == (1_229_712, 1_600_000)

    def test_a_scrap_too_short_to_read_does_not_open_a_word(self) -> None:
        """Ink under a digit's height is skipped before it can move the spacing."""
        scene = Image.open(FRAMES / "night_cart_holding.png").convert("RGB")
        ImageDraw.Draw(scene).rectangle((1000, 755, 1003, 764), fill=(255, 255, 255))
        raw = io.BytesIO()
        scene.save(raw, format="PNG")
        assert loot_cart_load(raw.getvalue()) == (1_229_712, 1_600_000)

    def test_a_cart_holding_more_than_it_takes_is_unread(self) -> None:
        """A ceiling missing its last glyph is a tenth of the real one.

        Believed, a cart holding 150 000 would read as full and end the run with
        nearly all of it empty. Past the misread ceiling the pair cannot be
        true, and that much is caught.
        """
        scene = Image.open(FRAMES / "night_cart_holding.png").convert("RGB")
        # The last 0 of 1 600 000, which spans x 872-889, under the bar beside it.
        scene.paste(scene.crop((935, 740, 955, 775)), (871, 740))
        raw = io.BytesIO()
        scene.save(raw, format="PNG")
        assert loot_cart_load(raw.getvalue()) is None

    def test_a_line_that_came_apart_is_unread_rather_than_truncated(self) -> None:
        """Two numbers or nothing, because the wrong count is the dangerous kind.

        Two digits gone from the middle leave a space that cuts the line into
        four, and reported at face value the leading piece of 135 843 is 13 — a
        positive number, so the caller believes the cart is holding something
        and cannot tell it is off by four orders of magnitude. Blanked here in
        the middle for that reason; a glyph lost off either **end** still leaves
        two and is the case the reader's docstring accepts.
        """
        png = (FRAMES / "night_cart_locked.png").read_bytes()
        scene = Image.open(io.BytesIO(png)).convert("RGB")
        # The third and fourth digits of 135 843, which span x 671-702.
        scene.paste(scene.crop((900, 740, 940, 775)), (669, 740))
        raw = io.BytesIO()
        scene.save(raw, format="PNG")
        assert loot_cart_load(raw.getvalue()) is None

    def test_a_smudged_digit_leaves_the_line_unread_rather_than_misread(self) -> None:
        """What `CART_HELD_TOLERANCE` is for, now that it no longer finds the `/`.

        Three rows struck out of the first 0 of 1 600 000 keep it one span in
        its place, so no space gives it away, and it lands 36 from its template.
        Without the tolerance it would still come back as a 0 here, and a smudge
        that happened to sit nearer another digit would come back as that one.
        """
        scene = Image.open(FRAMES / "night_cart_holding.png").convert("RGB")
        scene.paste(scene.crop((935, 755, 953, 758)), (797, 755))
        raw = io.BytesIO()
        scene.save(raw, format="PNG")
        assert loot_cart_load(raw.getvalue()) is None

    def test_a_sheet_whose_button_the_game_locked_is_still_a_sheet(self) -> None:
        """**The reading that reported a full cart as no cart.**

        The sheet used to be recognised by its 收集 button's green, and the game
        greys that button: measured live with both builder base storages exactly
        at capacity, it comes back a flat (178, 178, 178) with 0.0000 of button
        green over a cart holding 135 843 elixir. So the trip answered that none
        of its three candidate spots had found a cart, on a frame where the
        sheet was plainly open — and left it standing over the village.
        """
        png = (FRAMES / "night_cart_locked.png").read_bytes()
        assert loot_cart_open(png) is True
        assert loot_cart_ready(png) is False

    def test_a_live_button_on_the_same_sheet_still_reads_as_collectable(self) -> None:
        """**The half no recorded frame can pin**, because every one was locked.

        Swept over 4 182 recordings, nothing puts more than 0.0354 of button
        green in that box — a live cart has never been captured, and one cannot
        be made while the storages are at capacity. So the button's own colour
        is painted into the committed frame instead, the way `view_shift` is
        measured against synthetic pans: without this, `loot_cart_ready`
        answering False for everything passes the whole suite, and the run would
        report a locked cart for the rest of the account's life.
        """
        image = open_frame((FRAMES / "night_cart_locked.png").read_bytes())
        ImageDraw.Draw(image).rectangle(CART_COLLECT_BOX, fill=(60, 200, 60))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        lit = buffer.getvalue()
        assert loot_cart_ready(lit) is True
        # And the sheet is still the sheet: the plank is what says so.
        assert loot_cart_open(lit) is True

    def test_the_plank_boxes_keep_clear_of_the_button_the_game_redraws(self) -> None:
        """**The clearance, and the reason for it is written in this repo already.**

        The game draws a lit button taller and bordered: 回營 reads 0.2488 lit
        against 0.3283 plain, and 20 of 21 result screens went unrecognised with
        the tests green because the only committed frame was the plain kind. The
        only frame of this sheet is the greyed kind, and the box above the button
        was flush against its plate — so a lit button any taller would answer
        "no sheet" on the one state with elixir in it, which is the bug this
        reader exists to fix.

        **How much taller is not measured**, so what is pinned is the margin
        rather than a guess at the button: where the plate starts is found off
        the frame, and the box has to stop short of it.
        """
        image = open_frame((FRAMES / "night_cart_locked.png").read_bytes())
        rows = range(CART_PLANK_ABOVE[1], CART_COLLECT_BOX[3])
        plate = next(y for y in rows if _plank_ratio(image, (1075, y, 1290, y + 1)) < CART_PLANK)
        # The dark border of the 收集 plate, and the white edge two rows under it.
        assert plate == 718
        assert CART_PLANK_ABOVE[3] <= plate - 5
        # The other box has the same margin at its own edge, where the sheet's
        # grey body ends and the plank begins.
        assert CART_PLANK_BESIDE[1] >= 685

    def test_no_other_recorded_screen_reads_as_the_cart(self) -> None:
        """Two boxes rather than one, because a village is not short of brown.

        Swept over 4 181 recorded frames the sheet reads 1.0000 in both while
        the highest anything else reaches on the weaker of them is 0.1502 — and
        one home battle reads 0.4141 on the box above the button against 0.1453
        on the one beside the bar, which is what the second box is for.
        """
        for frame in sorted(FRAMES.glob("*.png")):
            if frame.name.startswith("night_cart_"):
                continue
            assert loot_cart_open(frame.read_bytes()) is False, frame.name


class AttackTests(unittest.TestCase):
    def test_every_threshold_has_to_be_met(self) -> None:
        offer = LootOffer(gold=700000, elixir=500000, dark=2000)
        assert LootThresholds(min_gold=500000, min_elixir=500000).accepts(offer)
        assert not LootThresholds(min_gold=500000, min_dark=5000).accepts(offer)

    def test_a_threshold_left_at_zero_ignores_that_resource(self) -> None:
        assert LootThresholds().accepts(LootOffer(gold=0, elixir=0, dark=0))

    def test_only_a_storage_past_its_ceiling_loses_its_minimum(self) -> None:
        minimums = LootThresholds(min_gold=500_000, min_elixir=500_000, min_dark=5_000)
        capacity = StorageCapacity(gold=10_000_000, elixir=10_000_000)
        stock = VillageStock(gold=9_500_000, elixir=1_000_000, dark=0)
        assert minimums.without_full(capacity, stock, 90) == LootThresholds(
            min_elixir=500_000, min_dark=5_000
        )
        assert minimums.without_full(capacity, stock, 0) == minimums
        assert minimums.without_full(capacity, None, 90) == minimums

    def test_one_full_storage_is_not_a_reason_to_stop(self) -> None:
        """A battle brings home three resources, so one ceiling earns the fee out.

        This stopped on the first storage to fill until a live village showed
        what that costs: its elixir cap had grown past the configured limit, so
        every check stood the run down with five million of gold room unused,
        and no amount of farming could ever fill it.
        """
        capacity = StorageCapacity(gold=24_000_000, elixir=24_000_000)
        assert capacity.full(VillageStock(gold=24_000_000, elixir=400_000, dark=1000), 90) is None

    def test_farming_stops_once_every_watched_storage_is_full(self) -> None:
        capacity = StorageCapacity(gold=24_000_000, elixir=24_000_000)
        full = capacity.full(VillageStock(gold=22_000_000, elixir=23_400_000, dark=1000), 90)
        # Dark has no ceiling here, so it neither stops the run nor holds it open —
        # which is what the builder base's gems row relies on.
        assert full == ["金幣", "聖水"]

    def test_a_storage_short_of_the_share_holds_the_run_open(self) -> None:
        """21 599 999 of 24 000 000 is 89.99%, and the run keeps farming on it."""
        capacity = StorageCapacity(gold=24_000_000)
        assert capacity.full(VillageStock(gold=21_599_999, elixir=0, dark=0), 90) is None
        assert capacity.full(VillageStock(gold=21_600_000, elixir=0, dark=0), 90) == ["金幣"]

    def test_a_share_of_zero_watches_nothing(self) -> None:
        capacity = StorageCapacity(gold=24_000_000, elixir=24_000_000, dark=370_000)
        assert capacity.full(VillageStock(gold=99999999, elixir=99999999, dark=99999), 0) is None

    def test_a_village_whose_ceilings_never_read_never_stands_a_run_down(self) -> None:
        assert StorageCapacity().full(VillageStock(gold=99999999, elixir=1, dark=1), 90) is None

    def test_deploy_line_runs_the_whole_flank(self) -> None:
        points = deploy_line(8)
        assert len(points) == 8
        assert points[0] == DEPLOY_START
        assert points[-1] == DEPLOY_END

    def test_a_hero_step_names_the_hero_rather_than_the_slot(self) -> None:
        """An upgrading hero has no card at all, so every slot after it shifts.

        Naming the hero on its own step is what survives that: the loop matches
        `hero` steps to cards left to right, so a row one card shorter costs the
        missing hero and nothing else. The name is what makes a bad battle
        legible afterwards — the journal's plan says which hero went where.
        """
        steps = [_step("hero", (20, 40), who="queen"), _step("hero", (45, 35), who="warden")]
        assert [step.who for step in steps] == ["queen", "warden"]
        assert steps[0].at[0].pixels() == (320, 360)

    def test_pushing_a_drop_out_moves_it_off_the_middle_and_stays_on_screen(self) -> None:
        point = DEPLOY_START
        assert push_out(point, 0) == point
        pushed = push_out(point, 4)
        # DEPLOY_START sits up and left of centre, so pushing goes further that way.
        assert pushed[0] < point[0]
        assert pushed[1] < point[1]
        assert DROP_FIELD[0] <= pushed[0] <= DROP_FIELD[2]
        assert DROP_FIELD[1] <= pushed[1] <= DROP_FIELD[3]

    def test_a_pushed_drop_never_lands_on_the_abandon_button(self) -> None:
        """One that did opened 結束戰鬥？, which then read as the battle being over."""
        grid = [
            (x, y)
            for x in range(PLAYFIELD[0], PLAYFIELD[2] + 1, 70)
            for y in range(PLAYFIELD[1], PLAYFIELD[3] + 1, 70)
        ]
        drops = [push_out(point, steps) for point in grid for steps in range(DEPLOY_ATTEMPTS)]
        assert not any(x < ABANDON_BUTTON[0] and y > ABANDON_BUTTON[1] for x, y in drops)

    def test_a_drawn_line_never_crosses_the_abandon_button(self) -> None:
        """Both ends can clear that corner while the span between them cuts across it."""
        points = deploy_line(LINE_POINTS, (30, 700), (600, 700))
        assert not any(x < ABANDON_BUTTON[0] and y > ABANDON_BUTTON[1] for x, y in points)

    def test_no_drop_lands_on_the_scout_screens_next_button(self) -> None:
        """The tactic goes in during the countdown, while 下一個 is still up, and a
        drop on it pays the search fee and moves to an opponent nobody weighed.
        """
        grid = [
            (x, y)
            for x in range(PLAYFIELD[0], PLAYFIELD[2] + 1, 70)
            for y in range(PLAYFIELD[1], PLAYFIELD[3] + 1, 70)
        ]
        drops = [push_out(point, steps) for point in grid for steps in range(DEPLOY_ATTEMPTS)]
        drops += deploy_line(LINE_POINTS, (1376, 432), (1570, 700))
        assert not any(x > NEXT_BUTTON[0] and y > NEXT_BUTTON[1] for x, y in drops)

    def test_a_line_the_planner_drew_under_the_card_row_is_pulled_back_up(self) -> None:
        """Gemini answered y_pct 80, which is y 720 — the army bar, not the ground."""
        under = deploy_line(LINE_POINTS, (320, 522), (672, 720))
        assert all(PLAYFIELD[1] <= y <= PLAYFIELD[3] for _, y in under)
        assert all(PLAYFIELD[0] <= x <= PLAYFIELD[2] for x, _ in under)

    def test_the_lower_flanks_still_push_past_a_wide_village(self) -> None:
        """Trimming the whole bottom edge to dodge that button left them nowhere to go.

        Only the scout screen's boost buttons hold a drop above them, which
        the game keeps as 軍隊已強化 plates through the battle.
        """
        _, end = DEPLOY_LINES["bottom_right"]
        assert push_out(end, DEPLOY_ATTEMPTS - 1)[1] > end[1]
        _, end = DEPLOY_LINES["bottom_left"]
        assert push_out(end, DEPLOY_ATTEMPTS - 1)[1] == BOOST_BUTTONS[2]

    def test_each_pass_spreads_its_drops_and_shifts(self) -> None:
        """A card holding one troop must not drop it where every other card started."""
        line = deploy_line(LINE_POINTS)
        first, second = drop_points(line, 0), drop_points(line, 1)
        # The first circuit is every point on the line and nothing else; the
        # ones after it land between those, which the next test covers.
        assert set(first[:LINE_POINTS]) == set(line)
        assert first[0] != second[0]

    def test_a_pass_outlasts_the_biggest_card_this_village_fields(self) -> None:
        """One pass has to empty the card, or the tail of it lands on its own.

        Measured on a live row of x9 dragons and x16 balloons at one circuit: the
        first pass left four balloons, and they went down 1.4 seconds later —
        behind the push, and balloons are slow.
        """
        assert DROPS_PER_PASS >= 16

    def test_a_counted_card_is_tapped_as_many_times_as_it_holds(self) -> None:
        """Plus one for slack, the way a spell card already is.

        A fixed pass spends whatever is left of its circuits on ground with
        nothing selected: measured on a live row of x9, x3 and x2 against a
        24-tap pass, that is 55 taps of nothing — about 3.4 s of a ten-second
        deployment.
        """
        line = deploy_line(LINE_POINTS)
        assert len(drop_points(line, 0, 4)) == 4
        # And an unreadable corner still gets the whole pass, which is what the
        # fixed count was always for.
        assert len(drop_points(line, 0)) == DROPS_PER_PASS

    def _burst(self, counts: dict[int, int | None]) -> list[list[tuple[int, int]]]:
        """The taps `_spread_troops` sends, given what each card's corner reads."""
        runner = self._runner()
        sent: list[list[tuple[int, int]]] = []

        def tapped(
            _self: object, points: list[tuple[int, int]], display: object, **_: object
        ) -> None:
            sent.append(points)

        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack, "card_count", side_effect=lambda _png, slot: counts[slot]),
            patch.object(attack, "card_drained", return_value=True),
            patch.object(attack, "live_cards", return_value=[]),
            patch.object(AdbController, "tap_many", autospec=True, side_effect=tapped),
            patch.object(attack.time, "sleep"),
        ):
            runner._spread_troops(list(counts), DEPLOY_LINES["top_left"], 0)
        return sent

    def test_a_card_that_reads_high_is_still_held_to_the_ceiling(self) -> None:
        """This reader has failed high, so `CARD_TAPS` still caps what a count asks for.

        A four-pixel sliver of card art past the last digit matched a `1` inside
        tolerance: on `cards_dark_hero.png` an x12 read 121 until `COUNT_END`
        left the sliver out. Taken at face value that is 122 drops in one
        burst, about 7.6 s, with every hero waiting behind it.
        """
        assert card_count((FRAMES / "cards_dark_hero.png").read_bytes(), 171) == 12
        [burst] = self._burst({171: 121})
        # One card-select tap, then no more drops than a counted card may ask for.
        assert len(burst) - 1 == CARD_TAPS

    def test_a_card_that_reads_gets_its_own_taps_and_one_spare(self) -> None:
        """And a corner the artwork swallowed still gets the whole pass."""
        counted, swallowed = self._burst({293: 3, 171: None})
        assert len(counted) - 1 == 4
        assert len(swallowed) - 1 == DROPS_PER_PASS

    def test_a_card_bigger_than_the_line_does_not_stack_its_tail_on_its_head(self) -> None:
        """The stride orders one circuit; the second walks the same points again.

        So a card of sixteen would put its last four on the exact pixels its
        first four went to — the thing `DROP_STRIDE` exists to prevent, applied
        to a card big enough to come round. The later circuits land between the
        first one's points instead.
        """
        line = deploy_line(LINE_POINTS, *DEPLOY_LINES["top_left"])
        spots = drop_points(line, 0)
        head, tail = spots[:LINE_POINTS], spots[LINE_POINTS:]
        assert not set(head) & set(tail)
        # Between, not merely elsewhere: each one sits inside the gap it came from.
        gap = math.dist(line[0], line[1])
        for index, spot in enumerate(tail):
            assert 0 < math.dist(spot, head[index]) < gap

    def test_the_stride_still_covers_the_whole_line(self) -> None:
        """Coprime with the line, or a pass walks a few points over and over."""
        assert math.gcd(DROP_STRIDE, LINE_POINTS) == 1

    def test_a_part_filled_card_lands_its_troops_well_apart(self) -> None:
        """Three baby dragons 41 px apart are inside each other's 84 px rage radius."""
        line = deploy_line(LINE_POINTS, *DEPLOY_LINES["top_left"])
        held = drop_points(line, 1)[:3]
        for index, (x, y) in enumerate(held):
            assert all(math.hypot(x - a, y - b) > 150 for a, b in held[index + 1 :])

    def test_a_planned_line_along_the_village_edge_is_used(self) -> None:
        """The percentages of the top-left flank, which is a line the loop can push out."""
        plan = AttackPlan(steps=[_step("troops", *_LINE_ENDS)])
        assert planned_line(plan) == DEPLOY_LINES["top_left"]

    def test_a_planned_line_across_the_village_falls_back_to_a_flank(self) -> None:
        """Its midpoint sits on the middle, where push_out has no direction to move it."""
        plan = AttackPlan(steps=[_step("troops", (25, 30), (75, 70))])
        assert planned_line(plan) is None

    def test_a_line_only_half_drawn_falls_back_too(self) -> None:
        """A `troops` step with one end is no line, and neither is no plan at all."""
        assert planned_line(AttackPlan(steps=[_step("troops", (37.5, 12.2))])) is None
        assert planned_line(None) is None

    def _runner(self) -> AttackRunner:
        return AttackRunner(
            adb=AdbController(endpoint=AdbEndpoint(port=16384)),
            display=DisplayTarget(logical_id="1", physical_id="2"),
            thresholds=LootThresholds(),
        )

    def _played(
        self, steps: list[AttackStep], row: BattleRow, landed: list[int] | None = None
    ) -> tuple[list[str], list[float]]:
        """Run a tactic; what it did in order, and how long each pause really held.

        Everything that would touch the emulator is stubbed, so what comes back
        is the sequence of decisions rather than any taps.
        """
        runner = self._runner()
        acts: list[str] = []
        pauses: list[float] = []
        plan = AttackPlan(steps=steps)

        def settle(*_: object) -> None:
            # The real one empties what it just read, which is what lets a later
            # drop get a reading of its own.
            acts.append("settle")
            runner._sending = {}

        def act(
            step: AttackStep, _row: BattleRow, _line: list[tuple[int, int]], **_: object
        ) -> None:
            acts.append(step.act)
            if step.act in ("siege", "hero"):
                runner._sending.update(
                    dict.fromkeys(_row.machine if step.act == "siege" else _row.heroes[:1], (0, 0))
                )

        with (
            patch.object(AttackRunner, "_act", side_effect=act),
            patch.object(AttackRunner, "_settle_drops", side_effect=settle),
            patch.object(AttackRunner, "_battle_ended", return_value=False),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack.time, "sleep", side_effect=pauses.append),
        ):
            runner._play_tactic(plan, DEPLOY_LINES["top_left"], row)
        return acts, pauses

    def _row(self, **kw: object) -> BattleRow:
        fields: dict[str, object] = {
            "troops": [100, 200],
            "machine": [400],
            "heroes": [500, 600],
            "rages": [900],
            "freezes": [1000],
            "rage_count": 4,
            "freeze_count": 3,
            "frame": b"",
        }
        fields.update(kw)
        return BattleRow(**fields)  # type: ignore[arg-type]

    def test_a_tactic_is_played_in_the_order_it_was_written(self) -> None:
        """The loop imposes none of its own, which is the whole of the change.

        It used to be siege, then troops, then heroes, and only once all of them
        were down did anything on a clock get a turn — so a rage waited out the
        heroes for no reason a rage recognises, since it covers the troops and
        they are already walking.
        """
        acts, _ = self._played(
            [
                _step("siege", (30, 30)),
                _step("troops", *_LINE_ENDS),
                _step("hero", (25, 25), who="queen"),
                _step("wait", seconds=3),
                _step("rage", (40, 40)),
                _step("hero", (28, 28), who="king"),
            ],
            self._row(),
        )
        # The trailing settle is the last hero getting read too: a tactic that
        # drops after its first pause used to go unchecked from there on.
        assert acts == ["siege", "troops", "hero", "settle", "rage", "hero", "settle"]

    def test_a_drop_after_the_reading_goes_on_the_line_the_troops_ended_up_on(self) -> None:
        """The reading can push the troops' line out, and what follows goes on that line.

        The next reading still starts from the flank the tactic opened on.
        """
        runner = self._runner()
        moved = deploy_line(LINE_POINTS, *DEPLOY_LINES["bottom_right"])
        lines: list[list[tuple[int, int]]] = []
        flanks: list[object] = []

        def settle(_troops: object, _line: object, anchors: object) -> None:
            flanks.append(anchors)
            runner._sending = {}
            runner._line = moved

        def act(
            step: AttackStep, row: BattleRow, line: list[tuple[int, int]], **_: object
        ) -> None:
            lines.append(line)
            runner._sending[row.heroes[0]] = (0, 0)

        plan = AttackPlan(
            steps=[_step("hero", (25, 25)), _step("wait", seconds=3), _step("hero", (28, 28))]
        )
        with (
            patch.object(AttackRunner, "_act", side_effect=act),
            patch.object(AttackRunner, "_settle_drops", side_effect=settle),
            patch.object(attack.time, "sleep"),
        ):
            runner._play_tactic(plan, DEPLOY_LINES["top_left"], self._row())
        assert lines[0] != moved
        assert lines[1] == moved
        assert flanks == [DEPLOY_LINES["top_left"], DEPLOY_LINES["top_left"]]

    def test_a_pause_is_counted_from_the_move_before_it_finishing(self) -> None:
        """Which is what makes the whole tactic immune to how slowly it got here.

        The clocks used to run from the loop's own idea of when the battle
        opened, and that moves with how long Gemini took to answer: measured
        over 23 recorded rounds the gap those numbers were really about, troops
        down to rage cast, ran from 3.0 to 10.8 seconds while the planner asked
        for the same 14 every time.
        """
        runner = self._runner()
        clock = [0.0]
        pauses: list[float] = []
        plan = AttackPlan(
            steps=[_step("troops", *_LINE_ENDS), _step("wait", seconds=6), _step("rage", (40, 40))]
        )

        def act(step: AttackStep, *_: object, **__: object) -> None:
            # Putting the army down is not free, and the pause after it is not
            # what should be paying for that.
            clock[0] += 5

        with (
            patch.object(AttackRunner, "_act", side_effect=act),
            patch.object(AttackRunner, "_settle_drops"),
            patch.object(AttackRunner, "_battle_ended", return_value=False),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(attack.time, "sleep", side_effect=pauses.append),
        ):
            runner._play_tactic(plan, DEPLOY_LINES["top_left"], self._row())
        # The whole six seconds, not six minus the five the deployment took.
        assert pauses == [6]

    def test_the_one_reading_of_the_burst_happens_inside_the_first_pause(self) -> None:
        """A pause is the only idle time in a battle, so the check is free there.

        Measured on one recorded round, putting the army down took 9.15 seconds
        of which about 1.5 was tapping: six captures at roughly 0.7 s each plus
        the settles that exist only so those captures have something to see.
        A refused drop costs nothing to find late, because the game does not
        consume the card it refused.
        """
        acts, _ = self._played(
            [
                _step("siege", (30, 30)),
                _step("wait", seconds=4),
                _step("rage", (40, 40)),
                _step("wait", seconds=4),
            ],
            self._row(),
        )
        # Once, in the first pause long enough to hide it, and never again.
        assert acts.count("settle") == 1
        assert acts == ["siege", "settle", "rage"]

    def test_a_pause_too_short_to_hide_a_capture_is_left_alone(self) -> None:
        """A check that overruns the pause it sits in is the lateness steps exist to remove."""
        acts, _ = self._played(
            [_step("siege", (30, 30)), _step("wait", seconds=1), _step("rage", (40, 40))],
            self._row(),
        )
        # Nothing is read during the short pause; the reading falls to the end.
        assert acts == ["siege", "rage", "settle"]

    def test_a_tactic_stops_once_the_battle_has_ended_under_it(self) -> None:
        """Some card slots sit exactly where the result screen draws 回營.

        The old schedule checked before every move it played, at a capture
        apiece. This checks inside the pauses instead, where the capture is free
        — but it still has to check, or a tactic outliving its battle taps its
        way out of the village.
        """
        runner = self._runner()
        acts: list[str] = []
        plan = AttackPlan(
            steps=[_step("troops", *_LINE_ENDS), _step("wait", seconds=4), _step("rage", (40, 40))]
        )
        with (
            patch.object(
                AttackRunner, "_act", side_effect=lambda step, *a, **k: acts.append(step.act)
            ),
            patch.object(AttackRunner, "_battle_ended", return_value=True),
            patch.object(attack.time, "sleep"),
        ):
            runner._play_tactic(plan, DEPLOY_LINES["top_left"], self._row())
        assert acts == ["troops"]

    def test_a_hero_step_takes_the_next_card_unless_it_names_nobody(self) -> None:
        """Nothing on the row says who is on which card, so order is the only handle.

        **`unknown` means every hero still in hand, not the next one.** A tactic
        written before any army was seen — `plans.default_day()` cannot know the row —
        has no way to name them one at a time, and taking a single card for each
        such step sent one hero and left the rest in their cards for the whole
        battle: measured live, `1 of 2 one-off card(s) never landed` on an army
        carrying a machine and three heroes.

        A step naming a hero the row does not carry, one upgrading so its card
        is simply gone, runs out of cards and sends nothing rather than shifting
        the rest along.
        """
        assert self._sent([_step("hero", (20, 20), who="queen")] * 3) == [[500], [600], []]
        assert self._sent([_step("hero", (20, 20))]) == [[500, 600]]

    def test_spell_steps_with_nothing_between_them_become_one_cast(self) -> None:
        """The prompt asks for one step per spell and the planner writes one per bottle.

        Measured on its first live reply: `rage → rage → rage → rage`, and each
        step selects the card again and reads it back, about 3.4 s apiece. Those
        four spread from 11 s to 21 s into the battle against a rage that lasts
        18, so the first had nearly expired before the last went down.
        """
        four = [_step("rage", (10 * n + 10, 20)) for n in range(4)]
        played = merged([*four, _step("wait", seconds=5), _step("freeze", (50, 50))])
        assert [step.act for step in played] == ["rage", "wait", "freeze"]
        assert len(played[0].at) == 4

    def test_two_casts_a_pause_apart_are_left_apart(self) -> None:
        """Rage now and rage again when the push reaches the next ring is a real tactic.

        Only neighbours with nothing between them are folded, because nothing
        separates those but the loop's own cost.
        """
        spread = [_step("rage", (20, 20)), _step("wait", seconds=6), _step("rage", (60, 40))]
        assert merged(spread) == spread

    def _sent(self, steps: list[AttackStep]) -> list[list[int]]:
        """Which cards each `hero` step put on the field, in order."""
        runner = self._runner()
        sent: list[list[int]] = []
        with (
            patch.object(
                AttackRunner, "_drop_at", side_effect=lambda cards, spot: sent.append(list(cards))
            ),
            patch.object(AttackRunner, "_settle_drops"),
            patch.object(attack.time, "sleep"),
        ):
            runner._play_tactic(
                AttackPlan(steps=steps), DEPLOY_LINES["top_left"], self._row(heroes=[500, 600])
            )
        return sent

    def test_an_ability_reaches_the_heroes_the_tactic_sent_and_no_others(self) -> None:
        """A tap on a card whose hero never landed deploys it instead of firing.

        And it has to survive a reading: those empty what they just checked, so
        an `ability` step after one used to reach nobody at all. Which heroes are
        out is remembered separately from which drops are still waiting to be
        read, because the two questions have different lifetimes.
        """
        sent = _step("hero", (20, 20), who="queen")
        assert self._fired([sent, _step("ability")]) == [(500, CARD_ROW_Y)]
        # The same thing with a reading in between, which is where it broke.
        after_reading = [sent, _step("wait", seconds=4), _step("ability")]
        assert self._fired(after_reading) == [(500, CARD_ROW_Y)]

    def test_an_ability_fires_the_hero_it_names_and_not_the_others(self) -> None:
        """Firing them all spends abilities the plan meant to hold.

        On `hero queen → hero king → ability queen → wait 20s → ability king`
        the king's went at 2 s instead of 22. Live it showed as
        你已經用過這項英雄技能了 on the later step — the game refusing a hero
        the earlier one had already spent.
        """
        early = [
            _step("hero", (20, 20), who="queen"),
            _step("hero", (30, 30), who="king"),
            _step("ability", who="queen"),
        ]
        assert self._fired(early) == [(500, CARD_ROW_Y)]
        # And the other one when its own step comes round.
        assert self._fired([*early, _step("ability", who="king")]) == [(600, CARD_ROW_Y)]

    def test_a_hero_the_retry_lands_after_its_ability_step_fires_it_on_landing(self) -> None:
        """The step's tap only selected the refused card, so nothing else ever fires it.

        On 2026-12-04 at 15:35 all four heroes were refused, the retry landed
        them 14 s in, and they fought the whole battle without an ability. The
        siege machine landed by the same retry is not tapped: its card is no
        ability, and no step asked for one.
        """
        steps = [
            _step("siege", (30, 30)),
            _step("hero", (20, 20), who="queen"),
            _step("ability", who="queen"),
            _step("wait", seconds=4),
        ]
        # The two drops, the step's tap, then the one on landing.
        fired = [[(500, CARD_ROW_Y)]] * 2
        assert self._retried(steps, landed=[])[2:] == fired
        # A hero the burst landed had its ability from the step's own tap, and
        # so did one the retry found grey, its bar missed by the reading.
        assert self._retried(steps, landed=[400, 500])[2:] == fired[:1]
        assert self._retried(steps, landed=[], grey=True)[2:] == fired[:1]

    def test_a_hero_the_retry_lands_before_its_ability_step_fires_at_the_plans_moment(
        self,
    ) -> None:
        """The retry runs inside the pause, and the step after it is the plan's moment."""
        steps = [
            _step("hero", (20, 20), who="queen"),
            _step("wait", seconds=4),
            _step("ability", who="queen"),
        ]
        # The drop, then the step's tap and no other.
        assert self._retried(steps, landed=[])[1:] == [[(500, CARD_ROW_Y)]]

    def _retried(
        self, steps: list[AttackStep], landed: list[int], grey: bool = False
    ) -> list[list[tuple[int, int]]]:
        """Every burst a tactic tapped, its burst landing `landed` and the retry the rest.

        `grey` has the retry find the rest already spent, sending nothing and
        reading no bar over them.
        """
        runner = self._runner()
        tapped: list[list[tuple[int, int]]] = []
        with (
            patch.object(AttackRunner, "_battle_frame", return_value=b""),
            patch.object(attack, "field_units", return_value=landed),
            patch.object(attack, "live_cards", return_value=[]),
            patch.object(
                AttackRunner,
                "_drop_singles",
                side_effect=lambda cards, *a, **k: (cards, [] if grey else cards),
            ),
            patch.object(
                type(runner.adb),
                "tap_many",
                side_effect=lambda points, *a, **k: tapped.append(list(points)),
            ),
            patch.object(attack.time, "sleep"),
        ):
            runner._play_tactic(
                AttackPlan(steps=steps), DEPLOY_LINES["top_left"], self._row(heroes=[500, 600])
            )
        return tapped

    def test_a_card_the_row_grew_mid_battle_is_emptied_rather_than_carried_home(self) -> None:
        """Measured live: a ninth card in colour at 62%, holding 23, that the plan never saw.

        An event handed out troops after the army was down, so no step named
        them. Whatever put it there does not matter — the question is only
        whether anything is still deployable, and the battle poll was taking
        that frame anyway. It is the same guard against a plan that simply left
        a card out.
        """
        runner = self._runner()
        runner._line = deploy_line(LINE_POINTS, *DEPLOY_LINES["top_left"])
        poured: list[list[int]] = []
        with (
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack, "card_groups", return_value=[[171], [900], [939]]),
            # The `xN` corner: the newcomer and the spell carry one, the hero does not.
            patch.object(attack, "counted_cards", return_value=[171, 939]),
            patch.object(
                AttackRunner, "_cast", side_effect=lambda cards, *a: poured.append(cards)
            ),
        ):
            runner._dump_leftovers()
        # Both cards carrying an `xN`, and not the hero standing on the field.
        # The spell goes out too: one nobody cast is one carried home, and
        # excluding it by the x it sat at when the row was read is exactly what
        # a row that has since grown a card makes wrong.
        assert poured == [[171, 939]]

    def test_a_split_spell_left_holding_is_still_emptied_after_the_tactic(self) -> None:
        """The live frame already shows what the early cast took, so it is not taken off again."""
        runner = self._runner()
        runner._line = deploy_line(LINE_POINTS, *DEPLOY_LINES["top_left"])
        runner._spent = {939: 2}
        with (
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack, "card_groups", return_value=[[939]]),
            patch.object(attack, "counted_cards", return_value=[939]),
            patch.object(attack, "card_count", return_value=1),
            patch.object(attack, "live_cards", return_value=()),
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack.time, "sleep"),
            patch.object(AttackRunner, "_tap") as tapped,
            patch.object(AdbController, "tap_many"),
        ):
            runner._dump_leftovers()
        assert tapped.call_args.args[0] == (939, CARD_ROW_Y)

    def test_nothing_left_in_a_card_is_left_alone(self) -> None:
        """The ordinary case, and it must not tap anything at all."""
        runner = self._runner()
        runner._line = deploy_line(LINE_POINTS, *DEPLOY_LINES["top_left"])
        with (
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack, "card_groups", return_value=[[900]]),
            patch.object(attack, "counted_cards", return_value=[]),
            patch.object(AttackRunner, "_cast") as poured,
        ):
            runner._dump_leftovers()
        poured.assert_not_called()

    def test_a_screen_that_is_not_a_battle_is_not_emptied_into(self) -> None:
        """The 探礦者 sheet, which reaches `_cast` on every reader below this one.

        A battle that had already ended left the sheet on screen, and
        `card_groups` read its row of builder portraits as three cards; one of
        them carries something in the corner, so `counted_cards` agrees it is a
        card still holding, and `battle_over` is False for every panel the game
        puts up. Nothing under this stops it: with the guard bypassed `_cast` is
        called and pours that card over twelve points along the drop line, which
        on the shop page is what walked it from tab to tab.

        The shop frame is the wrong one to assert on even though it is the more
        vivid incident — `counted_cards` comes back empty on the page that was
        captured, so `_dump_leftovers` already returned before the guard and the
        test would pass with the guard deleted.
        """
        runner = self._runner()
        runner._line = deploy_line(LINE_POINTS, *DEPLOY_LINES["top_left"])
        runner._last = (FRAMES / "miner_panel.png").read_bytes()
        # The reading the guard has to beat: this is a row, and it is counted.
        # 999 reads 0.1442 and no longer clears `COUNT_WHITE_RATIO`; 656 is
        # 0.2917 and does, which is all this needs to reach `_cast`.
        assert counted_cards(runner._last, [656, 999]) == [656]
        with patch.object(AttackRunner, "_cast") as poured:
            runner._dump_leftovers()
        poured.assert_not_called()

    def _fired(self, steps: list[AttackStep]) -> list[tuple[int, int]]:
        """Which cards the tactic's last tap went to."""
        runner = self._runner()
        tapped: list[list[tuple[int, int]]] = []

        def settle(*_: object) -> None:
            runner._onfield += list(runner._sending)
            runner._sending = {}

        with (
            patch.object(AttackRunner, "_settle_drops", side_effect=settle),
            patch.object(AttackRunner, "_battle_ended", return_value=False),
            patch.object(
                type(runner.adb),
                "tap_many",
                side_effect=lambda points, *a, **k: tapped.append(list(points)),
            ),
            patch.object(attack.time, "sleep"),
        ):
            runner._play_tactic(
                AttackPlan(steps=steps), DEPLOY_LINES["top_left"], self._row(heroes=[500, 600])
            )
        return tapped[-1]

    def _scouted(self, readings: list[ScoutView | None], offered: list[bool]) -> int:
        """Poll the scout screen over canned readings; how many times 下一個 was tapped."""
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap") as tapped,
            patch.object(attack, "read_scout", side_effect=readings),
            patch.object(attack, "skip_offered", side_effect=offered),
            # Drawn all the way through: these cases are about the swap, and
            # the fade has its own below.
            patch.object(attack, "panel_peak", return_value=247),
            patch.object(attack.time, "sleep"),
        ):
            runner._scout(timeout=60)
        return tapped.call_count

    def test_a_search_still_running_is_waited_out(self) -> None:
        """正在搜尋對手 has no 下一個 on it, and nothing is owed to a search but patience."""
        found = ScoutView(loot=LootOffer(gold=1, elixir=1, dark=1), can_skip=True)
        assert self._scouted([None] * 8 + [found], [False] * 8 + [True]) == 0

    def test_an_opponent_whose_loot_will_not_read_is_swapped_for_another(self) -> None:
        """Standing on one is what lets the countdown start the battle with the army in hand.

        Measured over 72 groups of consecutive scout frames, every opponent that
        eventually read did so within 2 consecutive misses and the two that never
        read ran to 17 — so a run this long is a panel, not a slow frame.
        """
        found = ScoutView(loot=LootOffer(gold=1, elixir=1, dark=1), can_skip=True)
        assert self._scouted([None] * UNREADABLE_SKIPS + [found], [True] * UNREADABLE_SKIPS) == 1

    def _day(self, runner: AttackRunner, offered: Iterator[bool]) -> tuple[AttackReport, int]:
        """One home village round whose loot never reads; the report and how many times 下一個 was tapped.

        `offered` says, frame by frame, whether 下一個 is on screen; once it runs
        out the search is still running, until `SEARCH_PATIENCE` on a clock that
        only the loop's own sleeps move.
        """
        clock = [0.0]

        def sleep(seconds: float) -> None:
            clock[0] += seconds

        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b"home"),
            patch.object(AttackRunner, "_stood_down", return_value=None),
            patch.object(AttackRunner, "_army_short", return_value=False),
            patch.object(AttackRunner, "_frame", return_value=b"scout"),
            patch.object(AttackRunner, "_tap") as tapped,
            patch.object(AttackRunner, "_deploy") as deployed,
            patch.object(AttackRunner, "_wait_out_battle", return_value=False) as waited,
            patch.object(AttackRunner, "_outcome", return_value="loot_unread"),
            patch.object(attack, "read_scout", return_value=None),
            patch.object(attack, "skip_offered", side_effect=lambda _: next(offered, False)),
            patch.object(attack.time, "sleep", side_effect=sleep),
            patch.object(attack.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(attack, "uncovered", return_value="day"),
        ):
            report = runner._run_day()
        if report.attacked is not None:
            deployed.assert_called_once_with(b"scout")
            # No opening loot, so the battle is judged on its own readings.
            waited.assert_called_once_with(None)
        nexts = sum(c.args == (attack.NEXT_TARGET,) for c in tapped.call_args_list)
        return report, nexts

    def test_a_reader_that_stays_broken_attacks_blind_rather_than_skip_forever(self) -> None:
        """The count runs across the series, so a search window running out does not reset it.

        The user's rule (2026-11-21), after an event repainted the panel and
        every round skipped every opponent: three unreadable opponents end one
        search, two more start the next, and the sixth is attacked without the
        thresholds, its loot unknown.
        """
        runner = self._runner()
        skips = attack.UNREADABLE_OPPONENTS
        first, nexts = self._day(runner, iter([True] * UNREADABLE_SKIPS * 3))
        assert (first.outcome, first.attacked, nexts) == ("no_opponent", None, 3)
        second, nexts = self._day(runner, iter([True] * UNREADABLE_SKIPS * (skips - 3 + 1)))
        assert nexts == skips - 3
        assert second.waived == "unreadable"
        assert second.attacked == LootOffer(gold=0, elixir=0, dark=0)
        assert (second.outcome, second.skipped) == ("loot_unread", skips - 3)
        # And the battle starts the count over.
        third, nexts = self._day(runner, iter([True] * UNREADABLE_SKIPS * 2))
        assert (third.outcome, nexts) == ("no_opponent", 2)

    def test_an_opponent_that_reads_starts_the_unreadable_count_over(self) -> None:
        runner = self._runner()
        runner._unread_row = attack.UNREADABLE_OPPONENTS - 1
        runner._poor_row = 7
        found = ScoutView(loot=LootOffer(gold=1, elixir=1, dark=1), can_skip=True)
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap"),
            patch.object(attack, "read_scout", side_effect=[None] * UNREADABLE_SKIPS + [found]),
            patch.object(attack, "skip_offered", return_value=True),
            patch.object(attack, "panel_peak", return_value=247),
            patch.object(attack.time, "sleep"),
        ):
            assert runner._scout(timeout=60) == (found, b"")
        # The unreadable one swapped first broke the poor row; the one that read, the other.
        assert (runner._unread_row, runner._poor_row) == (0, 0)

    def _poor_day(self, readings: list[ScoutView]) -> tuple[AttackReport, MagicMock]:
        """One home village round over canned opponents under a 500k gold threshold."""
        runner = AttackRunner(
            adb=AdbController(endpoint=AdbEndpoint(port=16384)),
            display=DisplayTarget(logical_id="1", physical_id="2"),
            thresholds=LootThresholds(min_gold=500_000),
        )
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b"home"),
            patch.object(AttackRunner, "_stood_down", return_value=None),
            patch.object(AttackRunner, "_army_short", return_value=False),
            patch.object(AttackRunner, "_tap"),
            patch.object(
                AttackRunner, "_scout", side_effect=[(view, b"") for view in readings]
            ) as scouted,
            patch.object(AttackRunner, "_deploy"),
            patch.object(AttackRunner, "_wait_out_battle", return_value=True),
            patch.object(AttackRunner, "_outcome", return_value="took_loot"),
            patch.object(attack.time, "sleep"),
        ):
            report = runner._run_day()
        return report, scouted

    def test_a_search_too_poor_for_the_thresholds_attacks_anyway(self) -> None:
        """The user's rule (2026-11-21): troops are free and every skip costs a fee."""
        poor = [
            ScoutView(loot=LootOffer(gold=100_000 + n, elixir=1, dark=1), can_skip=True)
            for n in range(attack.POOR_SKIPS + 1)
        ]
        report, scouted = self._poor_day(poor)
        assert scouted.call_count == attack.POOR_SKIPS + 1
        assert (report.waived, report.attacked) == ("poor", poor[-1].loot)
        assert report.skipped == attack.POOR_SKIPS

    def test_one_short_of_the_poor_row_the_thresholds_still_decide(self) -> None:
        poor = ScoutView(loot=LootOffer(gold=100_000, elixir=1, dark=1), can_skip=True)
        rich = ScoutView(loot=LootOffer(gold=900_000, elixir=1, dark=1), can_skip=True)
        report, _ = self._poor_day([poor] * (attack.POOR_SKIPS - 1) + [rich])
        assert (report.waived, report.attacked) == (None, rich.loot)

    def test_the_button_separates_the_two_screens_read_scout_cannot(self) -> None:
        """The premise the swap rests on, on the two frames that actually differ.

        `read_scout` answers None for both of these, so nothing else on either
        screen can say which one a run is looking at.

        The second is a scout screen caught while its panel was still painting
        in — its rows peak at 196 to 205 where a finished one reaches 235 — so
        `_lit_floor` hands it the fixed floor unchanged and it still fails,
        which is the half of that mechanism that keeps dim frames as they were.
        """
        assert skip_offered((FRAMES / "searching.png").read_bytes()) is False
        faint = (FRAMES / "scout_faint_panel.png").read_bytes()
        assert read_scout(faint) is None
        assert skip_offered(faint) is True

    def test_a_panel_still_fading_in_answers_and_what_it_answers_is_wrong(self) -> None:
        """Why the search loop asks whether the screen is drawn before it believes a reading.

        The game fades the whole screen up around a new opponent. On this frame
        the eye reads 481 212 / 262 884 / 7 962 with a 30 second countdown and
        下一個 plainly drawn, and the same opponent read exactly that seconds
        later — but the panel is at partial opacity, so the dimmed-floor retry
        scales to a half-drawn row and rescues it into a number rather than
        failing. `can_skip` goes the same way: an unpainted button is an absent
        one, which is how a countdown that has expired is recognised.
        """
        _at_legacy_geometry(self)
        fading = (FRAMES / "scout_fading_in.png").read_bytes()
        assert panel_drawn(fading) is False
        view = read_scout(fading)
        assert view is not None
        assert (view.loot.elixir, view.loot.dark, view.can_skip) == (4, 62, False)

    def test_the_line_sits_between_the_dimmest_drawn_panel_and_the_brightest_fading_one(
        self,
    ) -> None:
        """Both edges pinned, because a first pass put the line 7 off one of them.

        That pass read the drawn frames as 246 to 247 and claimed 26 of margin.
        `scout_dim_dark` is a dark-themed village whose panel peaks at 227 and
        whose three rows all read, so it is the floor rather than one of them —
        the same shape of mistake `card_count` records, a margin a third of what
        the prose claimed with the guard test watching the wrong frame.

        Both fading fixtures are asserted, because the one the change was built
        from is not the brightest: `scout_fading_in` peaks at 173 and
        `scout_faint_panel` at 200, which is the edge the line actually has to
        clear. That second one costs nothing either way — `read_scout` resolves
        it to None, and the population this separates is the frames that answer.
        """
        _at_legacy_geometry(self)
        assert panel_drawn((FRAMES / "scout_dim_dark.png").read_bytes()) is True
        assert panel_drawn((FRAMES / "scout_fading_in.png").read_bytes()) is False
        assert panel_drawn((FRAMES / "scout_faint_panel.png").read_bytes()) is False

    def test_a_settled_panel_that_cannot_be_skipped_is_left_alone(self) -> None:
        """The reading the fade check must not catch: a countdown that really has expired.

        The panel stays on screen after the countdown and only the button goes,
        so this frame is the one whose `can_skip=False` a caller is meant to act
        on. None of the recorded frames from the evening this was measured held
        one, which is what the committed fixtures are for.
        """
        _at_legacy_geometry(self)
        expired = (FRAMES / "scout_bright_backdrop.png").read_bytes()
        assert panel_drawn(expired) is True
        view = read_scout(expired)
        assert view is not None
        assert view.can_skip is False

    def test_a_panel_a_popup_dimmed_is_read_rather_than_refused(self) -> None:
        """Which is why the fade check lives in the search loop and not in the reader.

        `_wait_out_battle` polls this same panel through `read_scout` while a
        battle runs, and an event popup dims the whole screen over numbers that
        are settled underneath — the case `DIM_INK_RATIO` exists for. It reads
        correctly here and is not drawn by the measure above, so a check inside
        the reader would have taken the battle poll with it.
        """
        _at_legacy_geometry(self)
        dimmed = (FRAMES / "battle_dimmed_by_popup.png").read_bytes()
        assert panel_drawn(dimmed) is False
        view = read_scout(dimmed)
        assert view is not None
        assert (view.loot.gold, view.loot.elixir, view.loot.dark) == (289806, 363829, 2437)

    def test_a_screen_still_fading_in_is_not_an_opponent_yet(self) -> None:
        """The first frame that answers is not the first frame with an opponent on it.

        The game fades the whole screen up around a new opponent, and a frame
        caught in that fade carries the panel and the button at partial
        opacity. `read_scout` answers on it anyway — the dimmed-floor retry
        scales to the row's own peak and rescues half-drawn digits into
        numbers — and the button not being painted reads as `can_skip=False`,
        which the caller answers by attacking whatever the loot says.

        Measured live: one such frame reported gold 481 212, elixir 4 and dark
        62 where the same opponent read 481 212 / 262 884 / 7 962 seconds
        later, and the round it committed took almost nothing.
        """
        runner = self._runner()
        fading = ScoutView(loot=LootOffer(gold=481212, elixir=4, dark=62), can_skip=False)
        settled = ScoutView(loot=LootOffer(gold=481212, elixir=262884, dark=7962), can_skip=True)
        canned = [(173, fading), (247, settled)]
        polls = {"n": 0}

        def frame(_self: AttackRunner, _label: str) -> bytes:
            polls["n"] += 1
            return b""

        with (
            patch.object(AttackRunner, "_frame", frame),
            patch.object(AttackRunner, "_tap"),
            patch.object(attack, "panel_peak", side_effect=lambda _png: canned[polls["n"] - 1][0]),
            patch.object(attack, "read_scout", side_effect=lambda _png: canned[polls["n"] - 1][1]),
            patch.object(attack, "skip_offered", return_value=False),
            patch.object(attack.time, "sleep"),
        ):
            scouted = runner._scout(timeout=60)
        assert scouted is not None
        assert scouted[0] == settled

    def _first_answer(self, readings: list[ScoutView]) -> ScoutView:
        """What `_scout` hands back over drawn frames carrying these readings."""
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap"),
            patch.object(attack, "read_scout", side_effect=readings),
            patch.object(attack, "skip_offered", return_value=True),
            patch.object(attack, "panel_peak", return_value=240),
            patch.object(attack.time, "sleep"),
        ):
            scouted = runner._scout(timeout=60)
        assert scouted is not None
        return scouted[0]

    def test_a_new_opponent_whose_button_has_not_painted_is_looked_at_again(self) -> None:
        """Measured live on 2026-09-26: a new opponent's first frame showed its
        countdown at 30 秒 through a haze, its panel drawn at 240 and its button
        too pale to read, and the loop attacked it as a countdown that had ended
        though its gold was under the threshold. The next frame has the button.
        """
        loot = LootOffer(gold=288501, elixir=656684, dark=6679)
        painted = ScoutView(loot=loot, can_skip=True)
        assert self._first_answer([ScoutView(loot=loot, can_skip=False), painted]) == painted

    def test_a_countdown_that_really_ended_is_believed_on_the_second_frame(self) -> None:
        loot = LootOffer(gold=288501, elixir=656684, dark=6679)
        ended = ScoutView(loot=loot, can_skip=False)
        assert self._first_answer([ended, ended]) == ended

    def test_a_search_that_ran_out_on_an_unconfirmed_frame_still_leaves_through_the_button(
        self,
    ) -> None:
        """The window can close while an absent button waits for its second
        frame, and a caller told nothing was on screen walks away from a live
        countdown, which then starts the battle with the army still in hand.
        """
        runner = self._runner()
        unpainted = ScoutView(
            loot=LootOffer(gold=288501, elixir=656684, dark=6679), can_skip=False
        )
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap"),
            patch.object(attack, "read_scout", side_effect=[None, unpainted]),
            patch.object(attack, "skip_offered", return_value=False),
            patch.object(attack, "panel_peak", return_value=240),
            patch.object(attack.time, "sleep"),
            patch.object(attack.time, "monotonic", side_effect=[0, 0, 0, 20, 40]),
        ):
            assert runner._scout() is None
        assert runner._offered is True

    def test_the_opponent_just_skipped_is_not_taken_for_the_next(self) -> None:
        """The game answers 下一個 a moment late, and the frame in between is the
        same panel. Measured live on 2026-09-26: with its button still up it was
        tapped a second time, and with the button already gone it read as an
        expired countdown, so the next opponent was attacked unseen and the round
        reported the skipped one's loot.
        """
        runner = self._runner()
        left = LootOffer(gold=646662, elixir=6869, dark=8176)
        lingering = ScoutView(loot=left, can_skip=False)
        following = ScoutView(
            loot=LootOffer(gold=803761, elixir=605441, dark=15001), can_skip=True
        )
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap") as tapped,
            patch.object(attack, "read_scout", side_effect=[lingering, lingering, following]),
            patch.object(attack, "skip_offered", return_value=True),
            patch.object(attack, "panel_peak", return_value=247),
            patch.object(attack.time, "sleep"),
        ):
            scouted = runner._scout(timeout=60, leaving=left)
        assert scouted is not None
        assert scouted[0] == following
        tapped.assert_not_called()

    def test_a_skip_that_never_landed_counts_once_it_has_had_its_moment(self) -> None:
        """Past `NEXT_SETTLE` the same opponent is the tap having missed, and its
        countdown is running, so it is handed back to be weighed again.
        """
        runner = self._runner()
        left = LootOffer(gold=646662, elixir=6869, dark=8176)
        still = ScoutView(loot=left, can_skip=True)
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap"),
            patch.object(attack, "read_scout", return_value=still),
            patch.object(attack, "skip_offered", return_value=True),
            patch.object(attack, "panel_peak", return_value=247),
            patch.object(attack.time, "sleep"),
            patch.object(attack.time, "monotonic", side_effect=range(0, 1000, 2)),
        ):
            scouted = runner._scout(timeout=60, leaving=left)
        assert scouted is not None
        assert scouted[0] == still

    def test_a_panel_misread_as_it_goes_is_still_the_opponent_just_skipped(self) -> None:
        """The panel going away reads a row or two differently, mostly the small dark one.

        Twice on 2026-11-30 a reading like this one, taken in the same second
        as 下一個, was taken for a new opponent: `dataset scout` kept the same
        village again and pressed 結束戰鬥 into the game's answer, which lost
        the press and left the next opponent's countdown running.
        """
        runner = self._runner()
        left = LootOffer(gold=858938, elixir=858723, dark=93)
        misread = ScoutView(loot=LootOffer(gold=858938, elixir=858723, dark=9384), can_skip=True)
        following = ScoutView(loot=LootOffer(gold=423617, elixir=574313, dark=9627), can_skip=True)
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap"),
            patch.object(attack, "read_scout", side_effect=[misread, following]),
            patch.object(attack, "skip_offered", return_value=True),
            patch.object(attack, "panel_peak", return_value=247),
            patch.object(attack.time, "sleep"),
        ):
            scouted = runner._scout(timeout=60, leaving=left)
        assert scouted is not None
        assert scouted[0] == following

    def test_a_figure_read_short_is_still_the_opponent_just_skipped(self) -> None:
        """On 2026-12-29 the opponent skipped was read before its figures were whole.

        The reading a second after 下一個 had them whole, was taken for a new
        opponent and attacked while the game was moving on: nothing was deployed.
        """
        runner = self._runner()
        left = LootOffer(gold=35591, elixir=72162, dark=6038)
        whole = ScoutView(loot=LootOffer(gold=355918, elixir=721627, dark=6038), can_skip=True)
        following = ScoutView(loot=LootOffer(gold=234708, elixir=238339, dark=2256), can_skip=True)
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap"),
            patch.object(attack, "read_scout", side_effect=[whole, following]),
            patch.object(attack, "skip_offered", return_value=True),
            patch.object(attack, "panel_peak", return_value=247),
            patch.object(attack.time, "sleep"),
        ):
            scouted = runner._scout(timeout=60, leaving=left)
        assert scouted is not None
        assert scouted[0] == following

    def test_only_four_leading_digits_or_more_make_a_cut_figure_the_same_opponent(self) -> None:
        """The panel going away is the commoner side to be read short, and three digits say nothing."""
        left = LootOffer(gold=398384, elixir=232560, dark=3612)
        assert attack._same_opponent(LootOffer(gold=3983, elixir=2, dark=12), left)
        assert not attack._same_opponent(LootOffer(gold=234708, elixir=232, dark=2256), left)

    def _left(
        self, frames: list[str], clock: list[float], uncovers: str | None = None
    ) -> tuple[bool, list[tuple[int, int]], MagicMock]:
        """`_end_search` over committed frames and a clock: whether it got home, its taps, and `uncovered`."""
        runner = self._runner()
        taps: list[tuple[int, int]] = []
        with (
            patch.object(AttackRunner, "_tap", side_effect=taps.append),
            patch.object(
                AttackRunner,
                "_frame",
                side_effect=[(FRAMES / name).read_bytes() for name in frames],
            ),
            patch.object(attack, "uncovered", return_value=uncovers) as uncovered,
            patch.object(attack.time, "sleep"),
            patch.object(attack.time, "monotonic", side_effect=clock),
        ):
            left = runner._end_search()
        return left, taps, uncovered

    def test_leaving_a_search_waits_for_the_village(self) -> None:
        left, taps, uncovered = self._left(["hud_day.png"], [0, 1])
        assert (left, taps) == (True, [END_BATTLE])
        uncovered.assert_not_called()

    def test_an_opponent_still_on_offer_after_the_press_gets_another(self) -> None:
        """A press lost to the game's answer to 下一個 leaves the next opponent's countdown running.

        The screen the press was made on can still be up for a moment, so it
        is pressed again only past `NEXT_SETTLE`.
        """
        left, taps, _ = self._left(
            ["hud_scout.png", "hud_scout.png", "hud_day.png"], [0, 1, 1, 4, 4, 5, 6]
        )
        assert (left, taps) == (True, [END_BATTLE, END_BATTLE])

    def test_an_opponent_whose_loot_will_not_read_gets_the_press_too(self) -> None:
        """Two of the ways out leave exactly such an opponent on screen; 下一個 is what says one is on offer."""
        with patch.object(attack, "read_scout", return_value=None):
            left, taps, _ = self._left(["hud_scout.png", "hud_day.png"], [0, 4, 4, 5, 6])
        assert (left, taps) == (True, [END_BATTLE, END_BATTLE])

    def test_a_battle_the_countdown_started_is_never_pressed(self) -> None:
        """Its loot panel reads like a scout screen's, and this spot is 放棄 there."""
        left, taps, uncovered = self._left(["hud_battle.png"], [0, 4, 4, 11])
        assert (left, taps) == (False, [END_BATTLE])
        uncovered.assert_called_once()

    def test_a_screen_that_is_neither_is_left_to_uncovered(self) -> None:
        """The search screen, a popup: nothing there is 結束戰鬥 to press again."""
        for uncovers, home in ((None, False), ("day", True)):
            left, taps, uncovered = self._left(["searching_home.png"], [0, 1, 1, 11], uncovers)
            assert (left, taps) == (home, [END_BATTLE])
            uncovered.assert_called_once()

    def test_a_skip_tells_the_next_search_which_opponent_it_left(self) -> None:
        runner = AttackRunner(
            adb=AdbController(endpoint=AdbEndpoint(port=16384)),
            display=DisplayTarget(logical_id="1", physical_id="2"),
            thresholds=LootThresholds(min_gold=500_000),
        )
        poor = ScoutView(loot=LootOffer(gold=1, elixir=1, dark=1), can_skip=True)
        rich = ScoutView(loot=LootOffer(gold=900_000, elixir=900_000, dark=1), can_skip=True)
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b"home"),
            patch.object(AttackRunner, "_stood_down", return_value=None),
            patch.object(AttackRunner, "_army_short", return_value=False),
            patch.object(AttackRunner, "_tap"),
            patch.object(
                AttackRunner, "_scout", side_effect=[(poor, b""), (rich, b"")]
            ) as scouted,
            patch.object(AttackRunner, "_deploy"),
            patch.object(AttackRunner, "_wait_out_battle", return_value=True),
            patch.object(AttackRunner, "_outcome", return_value="took_loot"),
            patch.object(attack.time, "sleep"),
        ):
            report = runner._run_day()
        assert [c.kwargs["leaving"] for c in scouted.call_args_list] == [None, poor.loot]
        assert report.attacked == rich.loot

    def test_full_storages_leave_only_the_short_one_to_choose_by(self) -> None:
        runner = AttackRunner(
            adb=AdbController(endpoint=AdbEndpoint(port=16384)),
            display=DisplayTarget(logical_id="1", physical_id="2"),
            thresholds=LootThresholds(min_gold=500_000, min_elixir=500_000, min_dark=5_000),
            stop_at=100,
        )
        runner._capacity = StorageCapacity(gold=10_000_000, elixir=10_000_000, dark=200_000)

        def stood_down(home: bytes) -> None:
            runner._holding = VillageStock(gold=10_000_000, elixir=10_000_000, dark=0)

        dark_only = ScoutView(loot=LootOffer(gold=1, elixir=1, dark=9_000), can_skip=True)
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b"home"),
            patch.object(AttackRunner, "_stood_down", side_effect=stood_down),
            patch.object(AttackRunner, "_army_short", return_value=False),
            patch.object(AttackRunner, "_tap"),
            patch.object(AttackRunner, "_scout", side_effect=[(dark_only, b"")]),
            patch.object(AttackRunner, "_deploy"),
            patch.object(AttackRunner, "_wait_out_battle", return_value=True),
            patch.object(AttackRunner, "_outcome", return_value="took_loot"),
            patch.object(attack.time, "sleep"),
        ):
            report = runner._run_day()
        assert report.attacked == dark_only.loot

    def test_a_battle_another_device_took_over_still_counts_as_fought(self) -> None:
        """`takeover` counts the rounds that fought by `attacked`."""
        runner = self._runner()
        rich = ScoutView(loot=LootOffer(gold=900_000, elixir=900_000, dark=1), can_skip=False)
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b"home"),
            patch.object(AttackRunner, "_stood_down", return_value=None),
            patch.object(AttackRunner, "_army_short", return_value=False),
            patch.object(AttackRunner, "_tap"),
            patch.object(AttackRunner, "_scout", return_value=(rich, b"")),
            patch.object(AttackRunner, "_deploy"),
            patch.object(AttackRunner, "_wait_out_battle", side_effect=SessionTakenError("taken")),
            patch.object(attack.time, "sleep"),
        ):
            report = runner._run_day()
        assert (report.outcome, report.attacked, report.forced) == (
            "session_taken",
            rich.loot,
            True,
        )

    def test_a_round_reports_its_own_stars_and_none_left_from_the_round_before(self) -> None:
        """A battle another device took over never reached its result screen."""
        runner = self._runner()
        rich = ScoutView(loot=LootOffer(gold=900_000, elixir=900_000, dark=1), can_skip=False)

        battles = iter(("won", "taken"))

        def waited(opening: LootOffer | None) -> bool:
            if next(battles) == "taken":
                raise SessionTakenError("taken")
            runner._stars = 2
            return True

        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b"home"),
            patch.object(AttackRunner, "_stood_down", return_value=None),
            patch.object(AttackRunner, "_army_short", return_value=False),
            patch.object(AttackRunner, "_tap"),
            patch.object(AttackRunner, "_scout", return_value=(rich, b"")),
            patch.object(AttackRunner, "_deploy"),
            patch.object(AttackRunner, "_wait_out_battle", side_effect=waited),
            patch.object(AttackRunner, "_outcome", return_value="took_loot"),
            patch.object(attack.time, "sleep"),
        ):
            first = runner._run_day()
            second = runner._run_day()
        assert (first.outcome, first.stars) == ("took_loot", 2)
        assert (second.outcome, second.stars) == ("session_taken", None)

    def test_a_battle_whose_game_left_the_screen_still_counts_and_says_so(self) -> None:
        """Left mid-tactic, it is not waited out: there is no battle on screen to wait on."""
        runner = self._runner()
        rich = ScoutView(loot=LootOffer(gold=900_000, elixir=900_000, dark=1), can_skip=True)
        with (
            patch.object(AttackRunner, "_open_attack_menu", return_value=b"home"),
            patch.object(AttackRunner, "_stood_down", return_value=None),
            patch.object(AttackRunner, "_army_short", return_value=False),
            patch.object(AttackRunner, "_tap"),
            patch.object(AttackRunner, "_scout", return_value=(rich, b"")),
            patch.object(AttackRunner, "_deploy", side_effect=GameLeftError),
            patch.object(AttackRunner, "_wait_out_battle") as waited,
            patch.object(attack.time, "sleep"),
        ):
            report = runner._run_day()
        assert (report.outcome, report.attacked) == ("game_left", rich.loot)
        waited.assert_not_called()

    def test_a_search_that_ran_out_on_a_fading_frame_still_leaves_through_the_button(self) -> None:
        """A frame refused for still fading is an opponent all the same.

        Reachable the ordinary way: `unread` reaches its limit late in the
        window, the loop taps for another opponent, and the next frame is that
        opponent fading in. Its button has not painted, so `skip_offered` says
        no on exactly the frames the fade check declines to act on — and a
        caller that believes that walks away from a live countdown, which then
        starts the battle with the army still in hand.
        """
        runner = self._runner()
        fading = ScoutView(loot=LootOffer(gold=481212, elixir=4, dark=62), can_skip=False)
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap"),
            patch.object(attack, "panel_peak", return_value=173),
            patch.object(attack, "read_scout", return_value=fading),
            patch.object(attack, "skip_offered", return_value=False),
            patch.object(attack.time, "sleep"),
            patch.object(attack.time, "monotonic", side_effect=[0, *range(0, 200, 7)]),
        ):
            assert runner._scout() is None
        assert runner._offered is True

    def test_a_search_given_up_on_is_left_through_the_button(self) -> None:
        """Walking away leaves a live countdown to start the battle without an army.

        That is what the timeout used to land on only after the countdown had
        expired; a swap can now put a seconds-old opponent on screen instead, so
        leaving has to be deliberate. 結束戰鬥 is only safe while 下一個 is up,
        which is exactly what the last frame `_scout` read answers.
        """
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap") as tapped,
            patch.object(AttackRunner, "_open_attack_menu", return_value=b""),
            patch.object(attack, "read_stock", return_value=None),
            patch.object(attack, "army_strength", return_value=None),
            patch.object(attack, "read_scout", return_value=None),
            patch.object(attack, "skip_offered", return_value=True),
            # An opponent that is on screen and drawn, whose loot will not read.
            patch.object(attack, "panel_peak", return_value=247),
            patch.object(attack, "current_world", return_value="day"),
            patch.object(attack.time, "sleep"),
            # The deadline as well as the sleeps, or the poll spins for a real
            # thirty seconds: the first reading sets it and the rest walk past it.
            patch.object(attack.time, "monotonic", side_effect=[0, *range(0, 200, 7)]),
        ):
            report = runner.run()
        assert report.outcome == "no_opponent"
        assert tapped.call_args_list[-1].args[0] == END_BATTLE

    def _verdict(self, opening: LootOffer | None, readings: list[ScoutView | None]) -> bool:
        return self._watched(opening, readings)[0]

    def test_a_blind_battle_is_judged_from_its_own_first_reading(self) -> None:
        """Its scout screen gave no loot, so a made-up opening would call any reading a win."""

        def panel(gold: int) -> ScoutView:
            return ScoutView(loot=LootOffer(gold=gold, elixir=1, dark=1), can_skip=False)

        assert self._verdict(None, [panel(500), panel(400), None]) is True
        assert self._verdict(None, [panel(500), panel(500), None]) is False
        assert self._verdict(None, [None, panel(500), panel(500), None]) is False

    def _watched(
        self, opening: LootOffer | None, readings: list[ScoutView | None]
    ) -> tuple[bool, AttackRunner]:
        """Run the battle wait against canned panel readings, with the clock removed.

        A reading of None here stands for the result screen, which is what ends
        the wait: a panel that merely will not read no longer does, since a
        battlefield showing through one is not a battle that has ended. The
        trailing Falses are for `_leave_result`, which polls the same button.
        """
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap"),
            patch.object(attack, "refuse_taken"),
            patch.object(attack, "read_scout", side_effect=readings),
            patch.object(
                attack,
                "battle_over",
                side_effect=[view is None for view in readings] + [False] * RESULT_ATTEMPTS,
            ),
            patch.object(attack, "battle_stars", return_value=0),
            patch.object(attack, "battle_speed", return_value=None),
            patch.object(attack.time, "sleep"),
        ):
            # Whatever the abilities saw counts too, which is the whole point.
            runner._battle_ended("ability")
            return runner._wait_out_battle(opening), runner

    def test_a_battle_another_device_took_over_is_left_at_once(self) -> None:
        """Measured 2026-10-09: waited out, it took 240 s and was reported as having taken loot."""
        runner = self._runner()
        panel = ScoutView(loot=LootOffer(gold=1, elixir=1, dark=1), can_skip=False)
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap") as tapped,
            patch.object(AttackRunner, "_leave_result") as left,
            patch.object(attack, "read_scout", return_value=panel),
            patch.object(attack, "battle_over", return_value=False),
            patch.object(attack, "refuse_taken", side_effect=[None, SessionTakenError("taken")]),
            patch.object(attack, "battle_speed", return_value=None),
            patch.object(attack.time, "sleep") as slept,
            pytest.raises(SessionTakenError),
        ):
            runner._wait_out_battle(panel.loot)
        assert slept.call_count == 2
        tapped.assert_not_called()
        left.assert_not_called()

    def test_the_stars_are_taken_once_two_looks_agree(self) -> None:
        """They land one at a time, so the first look can hold one of three."""
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack, "battle_stars", side_effect=[None, 1, 2, 3, 3, 0]) as read,
            patch.object(attack.time, "sleep"),
        ):
            assert runner._settled_stars() == 3
        assert read.call_count == 5
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack, "battle_stars", side_effect=[None, 1] * STAR_LOOKS),
            patch.object(attack.time, "sleep"),
        ):
            assert runner._settled_stars() is None

    def test_only_a_battle_that_reached_its_result_screen_reads_stars(self) -> None:
        opening = LootOffer(gold=1031321, elixir=420990, dark=2525)
        during = ScoutView(loot=LootOffer(gold=149101, elixir=19976, dark=120), can_skip=False)
        assert self._watched(opening, [during, None])[1]._stars == 0
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap"),
            patch.object(attack, "refuse_taken"),
            patch.object(attack, "read_scout", return_value=during),
            patch.object(attack, "battle_over", return_value=False),
            patch.object(attack, "battle_speed", return_value=None),
            patch.object(attack, "battle_stars") as read,
            patch.object(attack.time, "sleep"),
            patch.object(attack.time, "monotonic", side_effect=[0, 0, BATTLE_TIMEOUT + 1]),
        ):
            runner._wait_out_battle(opening)
        read.assert_not_called()
        assert runner._stars is None

    def test_the_last_minute_is_put_on_4x_once(self) -> None:
        """The button toggles, so a second tap would put the battle back on 1x."""
        runner = self._runner()
        panel = ScoutView(loot=LootOffer(gold=1, elixir=1, dark=1), can_skip=False)
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap") as tapped,
            patch.object(attack, "refuse_taken"),
            patch.object(attack, "read_scout", return_value=panel),
            # Four polls of the battle, the result screen, and it gone on the first tap.
            patch.object(attack, "battle_over", side_effect=[False] * 4 + [True, False]),
            patch.object(attack, "battle_stars", return_value=0),
            patch.object(attack, "battle_speed", side_effect=[None, 1, 4, 4]),
            patch.object(attack.time, "sleep"),
        ):
            runner._wait_out_battle(panel.loot)
        assert [c.args[0] for c in tapped.call_args_list].count(SPEED_UP) == 1

    def test_a_battle_won_before_the_first_poll_still_counts(self) -> None:
        """100% three stars, but over so fast that only the ability check saw the loot fall."""
        opening = LootOffer(gold=1031321, elixir=420990, dark=2525)
        during = ScoutView(loot=LootOffer(gold=149101, elixir=19976, dark=120), can_skip=False)
        assert self._verdict(opening, [during, None])

    def test_loot_that_never_moves_is_still_reported_as_a_failure(self) -> None:
        """The case this check exists for: an army that never reached the village."""
        opening = LootOffer(gold=1031321, elixir=420990, dark=2525)
        stuck = ScoutView(loot=opening, can_skip=False)
        assert not self._verdict(opening, [stuck, stuck, None])

    def test_a_battle_nobody_ever_read_is_not_called_a_success(self) -> None:
        assert not self._verdict(LootOffer(gold=1, elixir=1, dark=1), [None, None])

    def test_a_panel_nobody_could_read_is_told_apart_from_one_that_never_moved(self) -> None:
        """Both come back False, and only one of them is an army that never landed.

        Measured over one twelve-round run, two rounds polled a panel that would
        not resolve on any frame and had in fact taken 800k and 1.1M. `_seen` is
        what keeps the message for those off the deployment alarm.
        """
        opening = LootOffer(gold=1031321, elixir=420990, dark=2525)
        stuck = ScoutView(loot=opening, can_skip=False)
        assert self._watched(opening, [None, None])[1]._seen is None
        assert self._watched(opening, [stuck, None])[1]._seen == opening

    def test_an_army_that_landed_and_took_nothing_is_not_blamed_on_the_deployment(self) -> None:
        """Loot that never moved says the attack took nothing, not why.

        Measured on a live round, this reported 部隊可能沒有成功部署 for a
        battle whose result screen read 戰敗, 32%, 你獲得了 0 — every troop card
        had drained and three of three retried heroes had landed, and the army
        had gone in on the side with no storages on it. Which of the two it was
        decides who looks next: the loop, or the tactic.
        """
        runner = self._runner()
        runner._seen = LootOffer(gold=1031321, elixir=420990, dark=2525)
        runner._deployed = True
        assert runner._outcome(took=False) == "no_loot"
        runner._deployed = False
        assert runner._outcome(took=False) == "nothing_deployed"

    def test_a_panel_nobody_read_outranks_both_of_those(self) -> None:
        """A round nobody could judge is not a round that failed, however it deployed."""
        runner = self._runner()
        runner._deployed = True
        assert runner._outcome(took=False) == "loot_unread"
        assert runner._outcome(took=True) == "took_loot"

    def test_a_round_never_inherits_the_last_one_s_deployment(self) -> None:
        """One runner plays every round, and `_deploy` can end before the tactic.

        A battle row it cannot read at all returns before anything is placed, so
        clearing the flag with the tactic's own state would leave the round
        after a successful one reported as an army that went down.
        """
        runner = self._runner()
        runner._deployed = True
        with patch.object(AttackRunner, "_open_attack_menu", return_value=None):
            runner._run_day()
        assert runner._deployed is False

    def test_a_troop_row_that_poured_is_what_says_the_army_left(self) -> None:
        """The ordinary deployment, and the only place it is ever watched happening.

        `_spread_troops` only runs on what the burst left over, so a row that
        emptied cleanly never reaches it — and `_onfield` is the one-off cards
        alone. Without this an army of nothing but troops reads as one that
        never deployed.
        """
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(AttackRunner, "_spread_troops", return_value=[]),
            patch.object(attack, "field_units", return_value=[]),
            patch.object(attack, "live_cards", return_value=[105]),
        ):
            runner._settle_drops([105, 269], [(0, 0)], DEPLOY_LINES["top_left"])
        assert runner._deployed is True

        stuck = self._runner()
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(AttackRunner, "_spread_troops", return_value=[]),
            patch.object(attack, "field_units", return_value=[]),
            patch.object(attack, "live_cards", return_value=[105, 269]),
        ):
            stuck._settle_drops([105, 269], [(0, 0)], DEPLOY_LINES["top_left"])
        assert stuck._deployed is False

    def test_a_row_of_only_troops_still_gets_its_reading(self) -> None:
        """An army with no siege machine and every hero in the laboratory is all troops.

        `_settle_drops` used to be asked for only when a one-off card had been
        sent, so that row was poured and never looked at again — no reading of
        whether the army left, and nothing to hand `_spread_troops` a row that
        stayed in its cards.
        """
        row = BattleRow(
            troops=[105, 269],
            machine=[],
            heroes=[],
            rages=[],
            freezes=[],
            rage_count=0,
            freeze_count=0,
            frame=b"",
        )
        acts, _ = self._played([_step("troops", (20.0, 20.0), (30.0, 30.0))], row)
        assert "settle" in acts

    def _zoomed(
        self, box: tuple[int, int, int, int] | None, world: World = "day"
    ) -> tuple[MagicMock, list[str]]:
        """Run the pre-battle zoom against a village measured at `box`."""
        runner = self._runner()
        runner.world = world
        runner.adb = MagicMock()
        with (
            patch.object(attack, "village_box", return_value=box),
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack.logger, "warning") as warned,
        ):
            runner._settle_zoom(b"")
        return runner.adb, [str(call.args[0]) for call in warned.call_args_list]

    def test_the_camera_is_put_back_at_the_far_zoom_every_round(self) -> None:
        """Asked for rather than checked, because there is nothing to check against.

        The game reports no zoom level, and reading one off a frame was defeated
        twice — the deployment boundary shrinks as buildings fall, and the
        village ground gets covered by whatever panel the game opens. Zooming out
        past the limit does nothing, so the way to be there is to ask, and the
        pinch goes out whether or not the frame could be measured.
        """
        adb, warned = self._zoomed(None)
        # Aimed at the game's own display, or the same two fingers land on the
        # launcher MuMu keeps on the others and switch away from the game.
        adb.zoom.assert_called_once_with(
            "out", attack.ZOOM_PINCHES, attack.COC_PACKAGE, self._runner().display
        )
        assert not warned

    def test_a_village_too_short_to_fit_is_the_evidence_the_camera_drifted(self) -> None:
        """The safety net is also the only detector, and the height is the signal.

        A village grown too big for the screen is clipped top and bottom, so it
        reads short whatever the opponent's layout — while the width says
        nothing, because every round faces a different village. Swept over one
        live day the healthy rounds ran 500 to 572 tall and the single round
        that deployed nothing came back 411.
        """
        assert not self._zoomed((54, 114, 1562, 667))[1]
        clipped = self._zoomed((85, 135, 1566, 546))[1]
        assert any("far zoom" in line for line in clipped)

    def test_the_builder_base_is_never_measured_against_the_home_floor(self) -> None:
        """It is a smaller map, so it reads under that floor on every healthy frame.

        Swept over 47 recorded night rounds, 50 of 50 readings tripped it, at
        305 to 466 px, against one trip in 22 home rounds the same day. The two
        boxes here are the extremes of that night sweep. The pinch still goes
        out, since asking for the far zoom costs nothing wherever it is asked.
        """
        for box in ((85, 135, 1566, 440), (85, 135, 1566, 601)):
            with self.subTest(height=box[3] - box[1]):
                adb, warned = self._zoomed(box, "night")
                assert not warned
                adb.zoom.assert_called_once()

    def _settled(self, box: tuple[int, int, int, int]) -> list[tuple[int, int]]:
        """Every drag `_settle_camera` asks for, given a village measured at `box`."""
        return self._dragged(box, lambda runner: runner._settle_camera(b""))[0]

    def _dragged(
        self,
        box: tuple[int, int, int, int] | None,
        move: Callable[[AttackRunner], object],
        taken: float = 1.0,
    ) -> tuple[list[tuple[int, int]], AttackRunner]:
        """Every drag `move` asks for, with the game taking `taken` of each one."""
        runner = self._runner()
        swipes: list[tuple[int, int]] = []
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack, "village_box", return_value=box),
            patch.object(
                attack,
                "view_shift",
                lambda _before, _after, drift: (round(drift[0] * taken), round(drift[1] * taken)),
            ),
            patch.object(attack.time, "sleep"),
            patch.object(
                type(runner.adb),
                "swipe",
                lambda _self, start, end, _ms, _display: swipes.append((
                    end[0] - start[0],
                    end[1] - start[1],
                )),
            ),
        ):
            move(runner)
        return swipes, runner

    def test_a_camera_left_off_centre_is_dragged_back(self) -> None:
        """Measured live: knocked 96 px left, one drag put it back within 15."""
        # Middle (704, 400), so the village has to move 96 px to the right.
        assert self._settled((104, 100, 1304, 700))[0] == (96, 0)

    def test_a_camera_already_on_the_village_is_left_alone(self) -> None:
        """The game centres every attack itself; dragging a good camera can only hurt."""
        assert self._settled((200, 120, 1380, 680)) == []

    def test_a_frame_that_will_not_measure_leaves_the_camera_alone(self) -> None:
        assert self._settled(None) == []
        assert self._cleared(DEPLOY_LINES["bottom_left"], None)[0] == []

    def _cleared(
        self,
        preset: tuple[tuple[int, int], ...],
        box: tuple[int, int, int, int] | None,
        taken: float = 1.0,
    ) -> tuple[list[tuple[int, int]], AttackRunner]:
        return self._dragged(box, lambda runner: runner._clear_flank(b"", preset), taken)

    # A village filling the playfield, which is the ordinary case: measured over
    # nine battles the red line spans 530 to 575 px of the 595 there are.
    FULL_VILLAGE = (270, 115, 1330, 673)

    def test_a_lower_flank_with_no_ground_left_drags_the_village_up(self) -> None:
        """Under 30 px below the village is what lost a whole army without deploying it."""
        swipes, runner = self._cleared(DEPLOY_LINES["bottom_left"], self.FULL_VILLAGE)
        assert swipes == [(0, -83)]
        # And the coordinates everything downstream holds follow the camera.
        assert runner._panned == (0, -83)
        assert runner._middle == (800, 317)
        assert runner._onscreen(DEPLOY_LINES["bottom_left"]) == ((230, 347), (600, 577))

    def test_an_upper_flank_with_no_ground_left_drags_the_village_down(self) -> None:
        swipes, runner = self._cleared(DEPLOY_LINES["top_right"], self.FULL_VILLAGE)
        assert swipes == [(0, 100)]
        assert runner._panned == (0, 100)

    def test_a_village_the_flank_already_clears_is_left_alone(self) -> None:
        """Dragging a camera that is fine can only take room off the other side."""
        swipes, runner = self._cleared(DEPLOY_LINES["bottom_left"], (400, 200, 1200, 560))
        assert swipes == []
        assert runner._panned == (0, 0)

    def test_a_drag_the_game_swallowed_moves_no_coordinates(self) -> None:
        """A card left selected turns the same swipe into a deployment, and nothing pans."""
        _, runner = self._cleared(DEPLOY_LINES["bottom_left"], self.FULL_VILLAGE, taken=0)
        assert runner._panned == (0, 0)

    def test_only_the_part_of_the_drag_the_game_took_is_recorded(self) -> None:
        """Measured live, a drag of 98 px was taken as 100 and one of 81 as 72."""
        _, runner = self._cleared(DEPLOY_LINES["top_right"], self.FULL_VILLAGE, taken=0.6)
        assert runner._panned == (0, 60)

    def test_a_drag_nobody_could_measure_leaves_the_record_alone(self) -> None:
        """Unread is not the same as unmoved, and folding it in as nothing says it is.

        A box with nothing in it cannot say whether the game took the drag, so
        both answers are guesses. Leaving the record alone bounds the error by
        the drag the loop itself asked for; believing the old tie-break's pick
        put it 1.4x the drag out, since `_clear_flank` drags downward and every
        offset along that drift is negative — measured, (0, -110) came back as
        (0, -154) while only its upward mirror happened to answer (0, 0).
        """
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack, "village_box", return_value=self.FULL_VILLAGE),
            patch.object(attack, "view_shift", return_value=None),
            patch.object(attack.time, "sleep"),
            patch.object(type(runner.adb), "swipe", lambda *_args: None),
        ):
            runner._clear_flank(b"", DEPLOY_LINES["bottom_left"])
        assert runner._panned == (0, 0)

    def test_the_rage_goes_where_the_plan_drew_it(self) -> None:
        """It used to be slid onto the fighting, and that reading arrived too late to use.

        `_onto_army` took two frames a moment apart and found the busiest patch
        of what changed between them — three to four seconds of capturing and
        decoding, all of it after the moment the plan asked for the bottle, on a
        spell that lasts eighteen: over four battles, plans asking for 12, 15, 12
        and 12 seconds had the bottle land at 18, 22, 20 and 19. What replaces
        it is the property that made the prediction possible in the first
        place: troops walk toward defences, so the planner is asked for the
        heaviest defences on the side it chose and the bottles go there.
        """
        runner = self._runner()
        targets = ((500, 300), (700, 420))
        with (
            patch.object(attack.time, "sleep"),
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack, "card_count", return_value=1),
            patch.object(attack, "live_cards", return_value=()),
            patch.object(AdbController, "tap") as tapped,
            patch.object(AdbController, "tap_many") as placed,
        ):
            runner._cast([939], targets, b"")
        assert tapped.call_args.args[:2] == (939, attack.CARD_ROW_Y)
        assert placed.call_args.args[0] == [targets[0], targets[1]]

    def test_a_spell_cast_twice_leaves_the_later_step_the_rest(self) -> None:
        """Half the rage now and the rest later, across two cards of two bottles each.

        The first step takes exactly its points and reads nothing back; the
        last empties what is left, which is one card and one bottle of slack.
        """
        runner = self._runner()
        early = ((500, 300), (700, 300), (500, 420))
        late = ((700, 420), (900, 300), (900, 420))
        with (
            patch.object(attack.time, "sleep"),
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack, "card_count", return_value=2),
            patch.object(attack, "live_cards", return_value=()),
            patch.object(AdbController, "tap") as tapped,
            patch.object(AdbController, "tap_many") as placed,
        ):
            runner._cast_some([939, 1060], early, b"")
            assert [c.args[0] for c in placed.call_args_list] == [list(early[:2]), [early[2]]]
            tapped.reset_mock()
            placed.reset_mock()
            runner._cast([939, 1060], late, b"")
        assert [c.args[:2] for c in tapped.call_args_list] == [(1060, attack.CARD_ROW_Y)]
        assert placed.call_args.args[0] == [late[0], late[1]]

    SIX = ((500, 300), (700, 300), (900, 300), (500, 420), (700, 420), (900, 420))

    def _bursts(self, counts: dict[int, int], targets: tuple[tuple[int, int], ...]) -> list:
        """What `_cast` taps for each card, the card's slack tap included, given each card's count."""
        runner = self._runner()
        with (
            patch.object(attack.time, "sleep"),
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap"),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack, "card_count", side_effect=lambda _frame, x: counts[x]),
            patch.object(attack, "live_cards", return_value=()),
            patch.object(AdbController, "tap_many") as placed,
        ):
            runner._cast(list(counts), targets, b"")
        return [c.args[0] for c in placed.call_args_list]

    def test_two_cards_of_one_spell_cover_distinct_points(self) -> None:
        """Own rage plus donated rage, two bottles each, over six points (#693).

        The second card used to start one point after the first, so its first
        bottle landed on the first card's second point and the last points
        stayed bare.
        """
        t = self.SIX
        assert self._bursts({939: 2, 1060: 2}, t) == [[t[0], t[1], t[2]], [t[2], t[3], t[4]]]

    def test_an_uneven_split_still_covers_distinct_points(self) -> None:
        t = self.SIX
        assert self._bursts({939: 3, 1060: 1}, t) == [[t[0], t[1], t[2], t[3]], [t[3], t[4]]]

    def test_more_bottles_than_points_give_every_point_one_before_a_second(self) -> None:
        t = self.SIX[:3]
        assert self._bursts({939: 2, 1060: 2}, t) == [[t[0], t[1], t[2]], [t[2], t[0], t[1]]]

    def test_one_card_wraps_over_fewer_points_than_it_holds(self) -> None:
        t = self.SIX[:3]
        assert self._bursts({939: 5}, t) == [[t[0], t[1], t[2], t[0], t[1], t[2]]]

    def test_a_planned_bottle_landing_inside_another_is_moved_off_it(self) -> None:
        """The planner is given the footprint and overlaps its points regardless.

        These five are one live reply, and four of their ten pairs sit inside one
        another. Rage does not stack, so each of those pairs buys one bottle's
        worth of ground for two bottles. The closest of the four is (768, 495)
        against (800, 378): 121 px apart, which clears the ellipse's 240 px axis
        and sits just inside its 120 px one — the sort of call a model reading a
        screenshot cannot make, which is why the prompt saying "do not overlap"
        does not settle it and this does.

        All five still get a bottle, each within a quarter of a footprint of
        where it was asked for. Three of them used to be dropped instead, and
        the caller topped the cargo back up off a fixed grid — which buys ground
        wherever that grid happens to run rather than where the planner looked.
        """
        planned = [(448, 522), (608, 450), (560, 585), (768, 495), (800, 378)]
        placed = spaced(planned)
        assert len(placed) == len(planned)
        for spot, asked in zip(placed, planned, strict=True):
            assert abs(spot[0] - asked[0]) <= RAGE_SPAN[0] // 4
            assert abs(spot[1] - asked[1]) <= RAGE_SPAN[1] // 4
        assert not self._overlapping(placed)

    def test_the_planners_own_block_opens_out_rather_than_collapsing(self) -> None:
        """Measured on 24 live rounds out of 24, and it cost half the cargo every one.

        `prompts/attack_plan.md` asks for 15% by 13% of the screen between
        bottles and the planner draws 13% by 10%, which puts the horizontal
        neighbour at 0.75 of a footprint and the vertical one at 0.56. Dropping
        those left the diagonal pair and nothing else, and the caller filled the
        two empty slots off a fixed grid: on one village attacked from the top
        left, a bottle went to (1000, 300) behind it. Opening the block out
        keeps all four over the ground the planner picked, and nothing tops the
        cargo up from anywhere else any more.
        """
        block = [(560, 252), (768, 252), (560, 342), (768, 342)]
        placed = spaced(block)
        assert len(placed) == 4
        assert not self._overlapping(placed)
        # Still one block on the same ground, opened out to the pitch a bottle
        # really covers rather than the tighter one it was drawn at.
        assert max(x for x, _ in placed) - min(x for x, _ in placed) >= RAGE_SPAN[0]
        assert max(y for _, y in placed) - min(y for _, y in placed) >= RAGE_SPAN[1]

    def test_a_bottle_is_never_walked_more_than_a_footprint_from_where_it_was_asked(self) -> None:
        """One push moves up to a footprint, and eight of them compound.

        These four points are one tight cluster, and uncapped the last of them
        walks from (823, 396) out to (608, 212) — 1.78 footprints, 215 px left
        and 184 px up, well off the ground the planner was looking at. That is
        the same wasted bottle the nudge exists to prevent, reached from the
        other side. Swept over 20 000 random sets the worst was 1.81; capped it
        is 1.00 by construction. A point that cannot be cleared inside that is
        dropped rather than walked out there.
        """
        crowd = [(832, 449), (843, 376), (809, 357), (823, 396)]
        placed = spaced(crowd)
        assert not self._overlapping(placed)
        # The fourth has nowhere inside a footprint to go, so it is dropped
        # rather than walked out to (608, 212), which is what used to happen.
        assert len(placed) == 3
        # Bounded against the footprint itself rather than against
        # `NUDGE_REACH`, so raising that constant fails this instead of moving
        # the goalposts with it.
        for spot in placed:
            asked = min(
                crowd, key=lambda point: (spot[0] - point[0]) ** 2 + (spot[1] - point[1]) ** 2
            )
            reach = (
                ((spot[0] - asked[0]) / RAGE_SPAN[0]) ** 2
                + ((spot[1] - asked[1]) / RAGE_SPAN[1]) ** 2
            ) ** 0.5
            assert reach <= 1.0
        assert NUDGE_REACH <= 1.0

    def test_pulling_a_bottle_onto_the_playfield_is_not_charged_to_its_nudge(self) -> None:
        """The camera pan can hand `spaced` a point that is already off the map.

        `_clear_flank` moves the record by up to `FLANK_ROOM`, and `_deploy` runs
        `_onscreen` over the plan's points before this sees them, so one drawn
        near the bottom of the village arrives under the card row and is clamped
        back up. That clamp is not a push this made, and charging it to
        `NUDGE_REACH` spent almost the whole budget before the first one: the
        point below was dropped with a clash beside it while the identical point
        with no clash was returned untouched.
        """
        crowded = attack._clear_of((900, 810), [(1000, 690)])
        alone = attack._clear_of((900, 810), [])
        assert alone == (900, 700)
        assert crowded is not None
        assert not self._overlapping([crowded, (1000, 690)])

    @staticmethod
    def _overlapping(
        placed: list[tuple[int, int]],
    ) -> list[tuple[tuple[int, int], tuple[int, int]]]:
        """Every pair of bottles close enough that the second one buys nothing."""
        return [
            (one, two)
            for index, one in enumerate(placed)
            for two in placed[index + 1 :]
            if ((one[0] - two[0]) / RAGE_SPAN[0]) ** 2 + ((one[1] - two[1]) / RAGE_SPAN[1]) ** 2
            < 1
        ]

    def test_the_flat_plans_grid_is_already_spaced(self) -> None:
        """The fallback tactic's bottles must not crowd each other, or it loses half its cargo."""
        grid = [point.pixels() for step in plans.default_day().acts("rage") for point in step.at]
        assert spaced(grid) == grid
        # The first cast is a row along the flank the army walks in from, and
        # the second opens with that same row moved one bottle further in, so
        # an army carrying four bottles lays one block in front of its drop.
        inward = (grid[2][0] - grid[0][0], grid[2][1] - grid[0][1])
        assert (grid[3][0] - grid[1][0], grid[3][1] - grid[1][1]) == inward
        assert inward[0] > 0
        assert inward[1] > 0
        # One bottle and no more: a step a few pixels shorter would overlap.
        nearer = (grid[0][0] + inward[0] - 4, grid[0][1] + inward[1] - 4)
        assert self._overlapping([grid[0], nearer])
        # An upper flank has the village dragged down by about 100 px, and a
        # point that deep in the grid would be clamped onto its neighbours and
        # dropped, so every bottle still has its own ground after the drag.
        # Past 120 the deepest bottle is lifted off the boost plates.
        for drag in range(0, 121, 20):
            dragged = [attack.clear_of_controls((x, y + drag)) for x, y in grid]
            assert spaced(dragged) == dragged, drag

    def _casts(self, alive: list[list[int]]) -> int:
        """How many passes `_cast` makes, given what the row reads after each one."""
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap"),
            patch.object(type(runner.adb), "tap_many"),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack, "card_count", return_value=5),
            patch.object(attack, "live_cards", side_effect=alive) as reads,
            patch.object(attack.time, "sleep"),
        ):
            runner._cast(
                [1060], ((520, 300), (760, 300), (520, 420), (760, 420), (1000, 300)), b""
            )
            return reads.call_count

    def test_a_card_still_holding_a_bottle_is_offered_the_run_again(self) -> None:
        """x5 to x1 used to read as a success, because the corner had repainted."""
        assert self._casts([[1060], []]) == 2

    def test_a_card_that_emptied_is_not_asked_twice(self) -> None:
        assert self._casts([[]]) == 1

    def test_the_retries_stop_when_the_battle_does(self) -> None:
        """A card that will not empty and a battle that has gone look the same from here.

        Measured live on the 探礦者 sheet: the battle had ended, every attempt
        reported the bottles still in their cards, and each one tapped the panel
        again. The row is never read at all now, and the casting ends the
        tactic rather than handing it its next step to tap.
        """
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(AttackRunner, "_tap"),
            patch.object(type(runner.adb), "tap_many"),
            patch.object(attack, "in_battle", return_value=False),
            patch.object(attack, "card_count", return_value=5),
            patch.object(attack, "live_cards") as reads,
            patch.object(attack.time, "sleep"),
            pytest.raises(BattleGoneError),
        ):
            runner._cast([1060], ((520, 300), (760, 300)), b"")
        reads.assert_not_called()

    def test_a_one_off_drop_keeps_pushing_out_while_that_moves_it(self) -> None:
        """The middle of the line first, then further from the village, as it always was."""
        line = deploy_line(LINE_POINTS, *DEPLOY_LINES["top_left"])
        spots = single_spots(line)
        assert len(spots) == DEPLOY_ATTEMPTS
        assert spots[0] == line[len(line) // 2]
        pushed = [math.hypot(x - 800, y - 400) for x, y in spots if (x, y) not in line]
        assert len(pushed) >= 3
        assert pushed == sorted(pushed)

    def test_a_one_off_drop_pinned_on_the_map_edge_moves_along_the_line(self) -> None:
        """A spot already on the map's edge clamps back onto itself, so pushing is no retry.

        Measured live on a flank fitted to the village: a siege machine refused
        at (266, 199) was pushed four more times, came back within two pixels of
        itself every time, and its unit was never deployed at all.
        """
        # Along `DEPLOY_BOUND`'s own upper left edge, clear of the loot panel.
        line = deploy_line(LINE_POINTS, (700, -5), (350, 152))
        spots = single_spots(line)
        assert len(spots) == DEPLOY_ATTEMPTS
        # Every push clamps straight back, so the retries come off the line.
        assert sum(spot in line for spot in spots) >= DEPLOY_ATTEMPTS - 1
        # And no two of them are the same drop.
        for index, (x, y) in enumerate(spots):
            assert all(math.hypot(x - a, y - b) >= 20 for a, b in spots[index + 1 :])

    def test_a_refused_hero_still_gets_the_spot_the_probe_proved(self) -> None:
        """The plan's point goes ahead of the shared ladder, not over its first rung.

        `single_spots[0]` is the midpoint of the line the troops have already
        been spread along, so it is the one spot with evidence behind it.
        Replacing it with the plan's point cost a named hero both that spot and
        one of its retries.
        """
        runner = self._runner()
        line = deploy_line(LINE_POINTS)
        shared = single_spots(line, runner._middle)
        aimed: list[tuple[int, int]] = []

        def refuse(
            _self: object, taps: list[tuple[int, int]], display: object, gap: float = 0
        ) -> None:
            # Taps alternate card, spot, card, spot; only the spots matter here.
            aimed.extend(taps[1::2])

        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(AttackRunner, "_landed", return_value=([], [])),
            patch.object(attack, "live_cards", side_effect=lambda _png, slots: list(slots)),
            patch.object(AdbController, "tap_many", autospec=True, side_effect=refuse),
            patch.object(attack.time, "sleep"),
        ):
            runner._drop_singles([700], line, "hero", {700: (123, 456)})
        assert aimed[0] == (123, 456)
        # Every shared rung still follows, the probed midpoint included.
        assert aimed[1:] == shared

    def test_a_retry_skips_the_ground_the_card_was_just_refused_on(self) -> None:
        """On a flat plan the heroes aim at the line's middle, the ladder's first rung.

        Measured on two recorded rounds, that rung sat 20 px from where the cards
        had just been refused, was refused again, and cost three seconds apiece
        before the push out landed.
        """
        runner = self._runner()
        line = deploy_line(LINE_POINTS)
        shared = single_spots(line, runner._middle)
        refused = (shared[0][0] + 16, shared[0][1] - 12)
        aimed: list[tuple[int, int]] = []

        def refuse(
            _self: object, taps: list[tuple[int, int]], display: object, gap: float = 0
        ) -> None:
            aimed.extend(taps[1::2])

        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(AttackRunner, "_landed", return_value=([], [])),
            patch.object(attack, "live_cards", side_effect=lambda _png, slots: list(slots)),
            patch.object(AdbController, "tap_many", autospec=True, side_effect=refuse),
            patch.object(attack.time, "sleep"),
        ):
            runner._drop_singles([700], line, "retry", refused=[refused])
        assert shared[0] not in aimed
        assert aimed == [spot for spot in shared if math.dist(spot, refused) > REFUSED_NEAR]

    def test_a_card_already_grey_is_not_sent_again(self) -> None:
        """Its unit is on the field, or died there, under a bar no reader saw.

        Measured 2026-10-08: a queen that landed straight into a red bar read as
        refused, and four retries tapped her grey card for twelve seconds.
        """
        runner = self._runner()
        line = deploy_line(LINE_POINTS)
        sent: list[int] = []

        def tap(
            _self: object, taps: list[tuple[int, int]], display: object, gap: float = 0
        ) -> None:
            sent.extend(x for x, _ in taps[0::2])

        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(AttackRunner, "_landed", return_value=([], [])),
            patch.object(attack, "live_cards", return_value=[557]),
            patch.object(AdbController, "tap_many", autospec=True, side_effect=tap),
            patch.object(attack.time, "sleep"),
        ):
            landed, _ = runner._drop_singles([683, 557], line, "retry")
        assert landed == [683]
        assert 683 not in sent
        assert 557 in sent

    def test_a_round_of_only_spent_cards_names_no_landing_spot(self) -> None:
        """Nothing was tapped, so no point on the map was where anything landed."""
        runner = self._runner()
        with (
            patch.object(AttackRunner, "_frame", return_value=b""),
            patch.object(attack, "in_battle", return_value=True),
            patch.object(attack, "live_cards", return_value=[]),
            patch.object(AdbController, "tap_many", autospec=True) as tapped,
            self.assertLogs("ai_coc.ui.attack") as logged,
        ):
            landed, _ = runner._drop_singles([683], deploy_line(LINE_POINTS), "retry")
        assert landed == [683]
        tapped.assert_not_called()
        assert not any("landed at" in line for line in logged.output)

    def test_a_refused_line_ranks_its_own_flank_first(self) -> None:
        """The plan's own side goes first behind its line, then the flanks it did not pick."""
        plan = AttackPlan(steps=[_step("troops", (25, 30), (75, 70))], deploy_from="bottom_right")
        # That line runs across the village, so only the named flanks are left.
        assert planned_line(plan) is None
        candidates = deploy_candidates(plan)
        assert candidates[0] == DEPLOY_LINES["bottom_right"]
        assert sorted(candidates) == sorted(DEPLOY_LINES.values())

    def test_a_step_carries_every_field_even_where_it_does_not_use_them(self) -> None:
        """A field with a default is optional in the schema, and Gemini leaves those out.

        Three runs running once answered a drop line's start and no end; a
        fourth named five rage points, no freeze point and no hero at all,
        against a screen holding a freeze bottle and four hero cards. So a step
        that needs no points still says so rather than omitting the field, and a
        `wait` still names a hero it has nothing to do with.
        """
        assert set(AttackStep.model_json_schema()["required"]) == {"act", "who", "at", "seconds"}
        pause = _step("wait", seconds=4)
        assert (pause.who, pause.at, pause.seconds) == ("unknown", [], 4)

    def test_a_usable_planned_line_is_tried_before_any_flank(self) -> None:
        plan = AttackPlan(steps=[_step("troops", (62.5, 12.2), (85.6, 42.2))])
        candidates = deploy_candidates(plan)
        assert candidates[0] == planned_line(plan)
        assert len(candidates) == len(DEPLOY_LINES) + 1

    def test_card_groups_keep_troops_apart_from_heroes_and_spells(self) -> None:
        """Troops, the one-off drops and the spells, told apart by the wider gaps.

        Only the first boundary carries any weight: the loop reads group 0 as
        the troops and flattens everything after it, so where the siege machine
        falls does not matter. It lands with the heroes because the gap between
        them is really 16 px, which only ever read as a group boundary while a
        dark seam was breaking the card beside it into pieces.
        """
        groups = card_groups((FRAMES / "cards_full.png").read_bytes())
        assert [len(group) for group in groups] == [4, 5, 2]
        assert groups[0] == [171, 293, 413, 534]

    def test_the_empty_slot_the_row_ends_with_is_not_a_card(self) -> None:
        """It has no level badge, and it arrived downstream as one more hero to drop."""
        groups = card_groups((FRAMES / "cards_with_empty_slot.png").read_bytes())
        assert [len(group) for group in groups] == [3, 5, 2]
        assert 1416 not in [slot for group in groups for slot in group]

    def test_a_hero_whose_artwork_breaks_the_row_is_still_a_card(self) -> None:
        """A dark card cut in two by the brightness strip, put back together.

        The third hero's own artwork broke this row into 46 px and 63 px pieces,
        both under `CARD_MIN_WIDTH`, so the card vanished: five rounds of a live
        run reported "3 of 3 hero card(s) landed" with four heroes on the
        screen, and that hero never left its card in any of them. The five
        rounds after the fix reported 4 of 4.

        Everything outside the card row is blacked out in this frame. The
        opponent's village behind it is 2.7 MB of PNG on its own, well past what
        the repo will carry, and every reader here works inside y 700-890.
        """
        groups = card_groups((FRAMES / "cards_dark_hero.png").read_bytes())
        assert groups == [[171, 293, 413], [557, 683, 804, 925, 1046], [1181, 1302]]
        # What the loop actually reads off it: three troop cards, then the siege
        # machine and all four heroes, with only the two spells counted.
        rest = [slot for group in groups[1:] for slot in group]
        spells = counted_cards((FRAMES / "cards_dark_hero.png").read_bytes(), rest)
        assert spells == [1181, 1302]
        assert [slot for slot in rest if slot not in spells] == [557, 683, 804, 925, 1046]

    def test_a_machine_cut_into_three_pieces_is_still_a_card(self) -> None:
        """Two 1 px seams around a lit column, left by the `!` on the cart.

        The 1 px piece between them kept the other two from rejoining, so the
        machine vanished, `_deploy` sent 弓箭女皇 in its place, and its card
        stayed in hand for the whole battle. Blacked out outside the card row,
        like `cards_dark_hero.png`.
        """
        png = (FRAMES / "cards_siege_seam.png").read_bytes()
        groups = card_groups(png)
        assert groups == [[172, 293, 413], [557, 683, 804, 925, 1048], [1181, 1302]]
        rest = [slot for group in groups[1:] for slot in group]
        assert counted_cards(png, rest) == [1181, 1302]

    def test_a_machine_cut_into_four_pieces_is_still_a_card(self) -> None:
        """33, 9, 17 and 45 px, no pair of them one card wide.

        The machine vanished on all three rounds of a run, so 大守護者 went
        down as the machine and never fired its ability. Blacked out outside
        the card row, like `cards_dark_hero.png`.
        """
        png = (FRAMES / "cards_siege_four_pieces.png").read_bytes()
        groups = card_groups(png)
        assert groups == [[172, 293], [557, 683, 807], [939, 1060]]
        rest = [slot for group in groups[1:] for slot in group]
        assert counted_cards(png, rest) == [939, 1060]

    def test_the_machine_and_the_hero_beside_it_stay_apart_over_dark_ground(self) -> None:
        """Over dark ground the cart's last piece and the first hero's first piece read as one card.

        The row read one hero short and the machine at 620, between the two
        cards, where it never landed. The second frame is another army with the
        same pair at other places. Blacked out outside the card row, like
        `cards_dark_hero.png`.
        """
        for name, troops, singles, spells in [
            ("cards_dark_gaps.png", [172, 293, 413], [557, 683, 804, 927], [1060, 1181]),
            ("cards_dark_gaps_two_troops.png", [172, 293], [436, 562, 683, 807], [939, 1060]),
        ]:
            png = (FRAMES / name).read_bytes()
            groups = card_groups(png)
            assert groups[0] == troops, name
            rest = [slot for group in groups[1:] for slot in group]
            assert counted_cards(png, rest) == spells, name
            assert [slot for slot in rest if slot not in spells] == singles, name

    def test_a_level_one_card_on_a_dark_badge_is_still_a_card(self) -> None:
        """The crate card's badge is a dark plate holding a thin white 1, too little white for the other line.

        It was missing from the row in three battles, so its troops never went
        down. Blacked out outside the card row, like `cards_dark_hero.png`.
        """
        for name, crate in [
            ("cards_crate_pekka.png", 541),
            ("cards_crate_pekka_two_troops.png", 420),
        ]:
            groups = card_groups((FRAMES / name).read_bytes())
            assert [crate] in groups, name

    def test_the_crate_card_after_the_troops_is_poured_with_them(self) -> None:
        """A counted card ahead of the siege machine and heroes is a troop, not a spell.

        Read as a spell, the hog riders went down at the rage points and the
        card never emptied. Blacked out outside the card row, like
        `cards_dark_hero.png`.
        """
        for name, troops, singles, spells in [
            ("cards_crate_pekka.png", [165, 285, 406, 541], [685, 811, 932, 1055], [1188, 1309]),
            (
                "cards_crate_pekka_two_troops.png",
                [165, 285, 420],
                [564, 690, 811, 934],
                [1067, 1188],
            ),
            ("cards_crate_hog.png", [165, 285, 406, 541], [685, 811, 932, 1055], [1188, 1309]),
        ]:
            png = (FRAMES / name).read_bytes()
            assert day_cards(png, card_groups(png)) == (troops, spells, singles), name
        # With no siege machine or hero to stand ahead of, the spells follow the
        # troops, and they stay spells.
        png = (FRAMES / "cards_crate_pekka.png").read_bytes()
        groups = [[165, 285, 406], [1188, 1309]]
        assert day_cards(png, groups) == ([165, 285, 406], [1188, 1309], [])

    def test_pieces_either_side_of_the_space_between_cards_stay_apart(self) -> None:
        """Each of the gap's width, its ground and the pieces' width is needed to keep two cards apart."""
        halves = [(567, 612), (628, 674)]
        columns = bytearray([55] * 1600)
        columns[612:628] = [19] * 16
        assert scout_parser._rejoined(halves, bytes(columns)) == halves
        # A seam inside a card is narrower than the space between two cards,
        lit = [(567, 618), (628, 674)]
        assert scout_parser._rejoined(lit, bytes(columns)) == [(567, 674)]
        # artwork stays above the outline line,
        columns[612:628] = [50] * 16
        assert scout_parser._rejoined(halves, bytes(columns)) == [(567, 674)]
        # and a dark card's lit edges are narrow.
        columns[600:640] = [19] * 40
        edges = [(570, 592), (648, 680)]
        assert scout_parser._rejoined(edges, bytes(columns)) == [(570, 680)]

    def test_only_a_run_of_unoutlined_narrow_seams_one_card_wide_is_joined(self) -> None:
        """A card's outline, a wide gap or a run short of a card leaves the pieces apart."""
        columns = bytearray([55] * 1600)
        pieces = [(502, 535), (539, 548), (549, 566), (567, 612)]
        assert scout_parser._unseamed(pieces, bytes(columns)) == [(502, 612)]
        columns[536] = 23
        assert scout_parser._unseamed(pieces, bytes(columns)) == pieces
        wide = [(502, 535), (545, 556), (557, 612)]
        assert scout_parser._unseamed(wide, bytes([55] * 1600)) == wide
        short = [(502, 535), (539, 548), (549, 566)]
        assert scout_parser._unseamed(short, bytes([55] * 1600)) == short
        # The run stops at a card's width, so a piece past it stays its own.
        long = [*pieces, (615, 640)]
        assert scout_parser._unseamed(long, bytes([55] * 1600)) == [(502, 612), (615, 640)]

    def test_a_sliver_clear_of_the_seam_is_not_stepped_over(self) -> None:
        """Only a sliver inside the seam belongs to the card; one further out is ground."""
        columns = bytes(1600)
        seam = [(502, 546), (547, 548), (549, 612)]
        assert scout_parser._rejoined(seam, columns) == [(502, 612)]
        clear = [(502, 546), (550, 551), (553, 612)]
        assert scout_parser._rejoined(clear, columns) == clear

    def test_spells_are_told_apart_from_heroes_by_their_count(self) -> None:
        """Spells carry an xN in the corner; heroes and the siege machine do not."""
        frame = (FRAMES / "cards_full.png").read_bytes()
        assert counted_cards(frame, [678, 815, 925, 1046, 1167, 1302, 1423]) == [1302, 1423]

    def test_a_heros_own_white_artwork_is_not_a_count(self) -> None:
        """飛龍公爵's horns land in the count box and used to read as an `xN`.

        Which made `_dump_leftovers` treat a hero standing on the field as a
        card still holding something: measured live, four rounds of twelve taps
        poured into that hero card, 56 seconds of a battle whose army was
        already down. The reading is 0.1386, over the 0.10 the line used to sit
        at and under the 0.2067 of the faintest home village count.
        """
        assert counted_cards((FRAMES / "battle_in_progress.png").read_bytes(), [804]) == []

    def test_the_faintest_real_count_still_reads_as_one(self) -> None:
        """The other side of that line, and the frame that sets it.

        Slot 413 here reads 0.2067, the faintest count of any home village card
        on a committed frame, so this is the guard on the ratio being raised.
        The builder base reads its cards against a line of its own.
        """
        assert counted_cards((FRAMES / "cards_partly_spent.png").read_bytes(), [413]) == [413]

    def test_a_spell_card_reports_how_many_it_holds(self) -> None:
        frame = (FRAMES / "cards_full.png").read_bytes()
        assert card_count(frame, 1302) == 5
        assert card_count(frame, 1423) == 1

    def test_a_count_over_pale_artwork_is_read_through_it(self) -> None:
        """The same x12 card on four frames: the pale illustration runs into its `x`.

        Read from the right, the digits match and the widened `x` still ends
        them, so every frame reads 12; reading from the `x` read None on two and
        121 on one.
        """
        for name in ("cards_full", "cards_with_empty_slot", "cards_dark_hero", "hud_battle"):
            assert card_count((FRAMES / f"{name}.png").read_bytes(), 171) == 12, name

    def test_a_count_of_two_digits_keeps_its_x(self) -> None:
        """The count is right-aligned, so x44's `x` starts left of the slot.

        Read from `COUNT_LEFT` the `x` was cut off and the first 4 taken for
        it: the user's 44 valkyries read 4 and went down in three batches
        (2026-12-01).
        """
        assert card_count((FRAMES / "cards_valkyrie_x44.png").read_bytes(), 172) == 44

    def test_art_past_the_count_and_a_card_with_no_count_read_as_nothing(self) -> None:
        """Hero cards' art matches no digit within tolerance, or leaves no `x` before it."""
        frame = (FRAMES / "cards_valkyrie_x44.png").read_bytes()
        assert [card_count(frame, slot) for slot in (315, 441, 562, 683, 807)] == [None] * 5

    def test_freeze_is_told_apart_from_rage_by_its_cyan(self) -> None:
        assert freeze_cards((FRAMES / "cards_full.png").read_bytes(), [1302, 1423]) == [1423]

    def test_a_spell_that_is_merely_green_is_not_freeze(self) -> None:
        """Cyan is high green *and* high blue, and only the green half was asked.

        Heal's bottle is green with none of the blue, so the missing half would
        have read it as freeze and held it back for the defences — where what a
        heal is for is the troops, which is where a spell this call does not
        claim already goes. The two colours here are freeze's own measured
        (141, 224, 242) and the same green with the blue taken out of it.
        """

        def card(colour: tuple[int, int, int]) -> bytes:
            frame = Image.new("RGB", (1600, 900), (20, 20, 20))
            frame.paste(Image.new("RGB", (100, 80), colour), (1373, 786))
            buffer = io.BytesIO()
            frame.save(buffer, format="PNG")
            return buffer.getvalue()

        assert freeze_cards(card((141, 224, 242)), [1423]) == [1423]
        assert freeze_cards(card((141, 224, 60)), [1423]) == []

    def test_a_spent_card_is_not_offered_again(self) -> None:
        """A spent card turns greyscale; brightness alone does not separate the two."""
        frame = (FRAMES / "cards_partly_spent.png").read_bytes()
        slots = [171, 293, 413, 534, 678, 804, 925, 1046, 1167, 1302, 1423]
        assert live_cards(frame, slots) == [s for s in slots if s != 293]

    def test_a_quoted_env_value_loses_its_quotes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = Path(td) / ".env"
            env.write_text('GEMINI_API_KEY="AQ.secret"\n', encoding="utf-8")
            assert dotenv_value("GEMINI_API_KEY", env) == "AQ.secret"
            assert dotenv_value("ABSENT", env) == ""


class RunnerStateTests(unittest.TestCase):
    """Stopping a headless run, and saying who is driving, out of one file.

    Nothing can send a Ctrl-C to a run put in the background by whatever
    started it, and killing the process never reaches the `KeyboardInterrupt`
    handler that leaves the game somewhere the next run can start from. The same
    file answers the question nothing on this machine used to record at all:
    whether anything is driving the emulator, which a second session had to be
    told in the chat and now reads for itself.
    """

    def test_a_stop_is_asked_for_and_read_through_the_same_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            with patch.object(commands, "STATE_PATH", state), commands.claim("attack"):
                assert not commands.stop_requested()
                commands.stop()
                assert commands.stop_requested()

    def test_a_run_that_finished_leaves_behind_what_it_was(self) -> None:
        """`idle` is a record rather than an absence, which is the half a flag
        could not do: a file that existed only while a run did cannot separate
        "nothing has run here" from "one just finished", and the second is what
        a session asking for the screen actually wants to know.
        """
        with tempfile.TemporaryDirectory() as folder:
            state, log = Path(folder) / "state.json", Path(folder) / "run"
            with patch.object(commands, "STATE_PATH", state):
                with commands.claim("walls", log):
                    held = commands.read_state()
                    assert held is not None
                    assert (held.status, held.command, held.pid) == (
                        "running",
                        "walls",
                        os.getpid(),
                    )
                after = commands.read_state()
            assert after is not None
            assert (after.status, after.command, after.log) == ("idle", "walls", log)
            assert after.ended is not None

    def test_who_asked_is_on_the_claim_the_stop_and_the_finished_record(self) -> None:
        """Which agent, session and mission, so a run can be traced to whoever
        started it without reading that agent's own history.
        """
        who = Caller(agent="antigravity", session="3ef769ec", mission="打日世界資源")
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            with patch.object(commands, "STATE_PATH", state):
                with commands.claim("attack", caller=who):
                    running = commands.read_state()
                    commands.stop()
                    stopping = commands.read_state()
                after = commands.read_state()
        assert running is not None
        assert stopping is not None
        assert after is not None
        assert [s.status for s in (running, stopping, after)] == ["running", "stopping", "idle"]
        assert running.caller == stopping.caller == after.caller == who

    def test_a_claim_takes_over_a_stop_the_last_run_never_read(self) -> None:
        """Stopping means the run going now, never the next one to start. One
        left standing by a run that was killed would otherwise end the next one
        at zero rounds, reported as a stop nobody asked for.
        """
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            with patch.object(commands, "STATE_PATH", state):
                commands._write_state(RunnerState(status="stopping", pid=1, command="attack"))
                with commands.claim("attack"):
                    assert not commands.stop_requested()

    def test_a_file_deleted_by_hand_stops_the_run_that_wrote_it(self) -> None:
        """The escape hatch for somebody whose agent died mid-run and whose only
        other move is finding a pid in the task manager.

        The `idle` written on the way out is the receipt that it really stood
        down, and it still carries `started` — which the file cannot supply,
        being the very thing that was deleted.
        """
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            self.enterContext(patch.object(commands, "STATE_PATH", state))
            with commands.claim("attack"):
                state.unlink()
                assert commands.stop_requested()
            back = commands.read_state()
            assert back is not None
            assert (back.status, back.command) == ("idle", "attack")
            assert back.started is not None

    def test_a_missing_file_is_no_stop_to_a_process_that_never_wrote_one(self) -> None:
        """A fresh machine has no state file, so reading its absence as a stop
        would end every first run on it before it started.
        """
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(commands, "STATE_PATH", Path(folder) / "state.json"),
        ):
            assert not commands.stop_requested()

    def test_a_half_written_file_is_not_a_stop(self) -> None:
        """Two processes share this file and `stop` is a read-modify-write, so a
        truncated read is a moment rather than a fault. `should_stop` is polled
        from inside a battle, where standing down on one costs the army.
        """
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            with patch.object(commands, "STATE_PATH", state), commands.claim("attack"):
                state.write_text('{"status": "runn', encoding="utf-8")
                assert not commands.stop_requested()

    def test_a_torn_read_at_claim_time_still_writes_a_record(self) -> None:
        """`read_state` recovers an unreadable file as "running, and ours", which
        is what keeps a battle from standing down over a moment. Keying the
        reentrancy test on that instead of on this process's own record had
        `claim` yield without writing anything: the run drove the emulator
        unrecorded, `stop` read the last run's `idle` and said there was nothing
        to stop, and deleting the file was not a stop either — every documented
        way out gone at once, silently.
        """
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            state.write_text("", encoding="utf-8")
            self.enterContext(patch.object(commands, "STATE_PATH", state))
            with commands.claim("attack"):
                held = commands.read_state()
                assert held is not None
                assert (held.status, held.command) == ("running", "attack")
                commands.stop()
                assert commands.stop_requested()

    def test_the_scratch_file_belongs_to_one_process(self) -> None:
        """Two processes write this file by design: `ai_coc stop` exists to run
        against a loop that is writing at its own claim and release. One shared
        scratch name has them truncating each other's half-built copy, and on
        Windows the loser's `os.replace` raises `PermissionError` out of
        `_release` inside `claim`'s `finally` — past `run.answer`, so the run
        ends with no `result.json`, which is the one signal telling a clean stop
        from a killed process.
        """
        with tempfile.TemporaryDirectory() as folder:
            self.enterContext(patch.object(commands, "STATE_PATH", Path(folder) / "state.json"))
            with patch.object(commands.os, "replace"):
                commands._write_state(RunnerState(status="idle"))
            assert [path.name for path in Path(folder).iterdir() if path.is_file()] == [
                f"state.json.{os.getpid()}.tmp"
            ]

    def test_a_release_leaves_a_claim_that_is_not_its_own_alone(self) -> None:
        """A run that outlived its own record must not wipe out the one after
        it, which is what another process claiming in between looks like.
        """
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            with patch.object(commands, "STATE_PATH", state):
                with commands.claim("attack"):
                    commands._write_state(
                        RunnerState(status="running", pid=os.getpid() + 1, command="walls")
                    )
                held = commands.read_state()
            assert held is not None
            assert (held.status, held.command) == ("running", "walls")

    def test_the_barracks_wait_gives_up_the_moment_it_is_stood_down(self) -> None:
        """A minute slept through in one go reads as a stop that did nothing."""
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            with patch.object(commands, "STATE_PATH", state), commands.claim("attack"):
                commands.stop()
                started = time.monotonic()
                assert commands._rest(commands.IDLE_REST)
            assert time.monotonic() - started < commands.IDLE_REST / 2

    def test_stopping_nothing_says_so_rather_than_writing_a_request(self) -> None:
        """The other half a flag could not do: it wrote a file whether or not
        anything was listening, so a stop that landed and one that fell on an
        idle machine read the same.
        """
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(commands, "STATE_PATH", Path(folder) / "state.json"),
        ):
            assert commands.stop().emulator == "nothing_running"
            assert not commands.stop_requested()

    FARMING = Caller(agent="codex", session="s1", mission="打日世界資源")

    def _held_by(
        self, folder: str, caller: Caller = FARMING, *, yields: bool = False
    ) -> RunnerState:
        """Another process's live run holding the emulator, written to this test's file."""
        self.enterContext(patch.object(commands, "STATE_PATH", Path(folder) / "state.json"))
        held = RunnerState(
            status="running",
            pid=424242,
            pid_created=100.0,
            command="attack",
            caller=caller,
            yields=yields,
        )
        commands._write_state(held)
        return held

    def test_a_live_holder_is_asked_to_stand_down_and_waited_out(self) -> None:
        """The file is a lock: a command that needs the emulator stands the run
        holding it down through the normal stop, naming who asked, and claims
        once it has released. Killing it or deleting the file is what this ends.
        """
        me = Caller(agent="claude-code", session="s2", mission="測一個修正")
        seen: list[RunnerState | None] = []
        with tempfile.TemporaryDirectory() as folder:
            held = self._held_by(folder)

            def the_holder_releases(_seconds: float) -> None:
                seen.append(commands.read_state())
                commands._write_state(held.model_copy(update={"status": "idle"}))

            with (
                patch.object(commands, "_alive", return_value=True),
                patch.object(commands.time, "sleep", side_effect=the_holder_releases),
                commands.claim("walls", caller=me),
            ):
                mine = commands.read_state()
        assert seen[0] is not None
        assert (seen[0].status, seen[0].pid, seen[0].stop_by) == ("stopping", 424242, me)
        assert mine is not None
        assert (mine.status, mine.pid, mine.caller) == ("running", os.getpid(), me)

    def test_a_holder_whose_process_is_gone_is_taken_over_at_once(self) -> None:
        """A killed run leaves `running` behind; nothing needs deleting by hand."""
        with tempfile.TemporaryDirectory() as folder:
            self._held_by(folder)
            with (
                patch.object(commands, "_alive", return_value=False),
                patch.object(commands.time, "sleep") as slept,
                commands.claim("walls"),
            ):
                mine = commands.read_state()
        slept.assert_not_called()
        assert mine is not None
        assert (mine.status, mine.pid) == ("running", os.getpid())

    def test_a_holder_that_never_stands_down_is_ended_and_named(self) -> None:
        """Past `TAKEOVER_WAIT` a holder is not reaching a seam; it is ended here,
        and the log says whose run it was, rather than left for somebody to kill.
        """
        ended: list[bool] = []
        process = MagicMock()
        process.terminate.side_effect = lambda: ended.append(True)
        with tempfile.TemporaryDirectory() as folder:
            self._held_by(folder)
            with (
                patch.object(commands, "TAKEOVER_WAIT", 0),
                patch.object(commands, "_alive", side_effect=lambda _state: not ended),
                patch.object(commands.psutil, "Process", return_value=process),
                patch.object(commands.time, "sleep"),
                self.assertLogs(commands.logger, "WARNING") as logged,
                commands.claim("walls"),
            ):
                mine = commands.read_state()
        process.terminate.assert_called_once()
        assert "打日世界資源" in logged.output[0]
        assert mine is not None
        assert mine.pid == os.getpid()

    def test_a_holder_that_claimed_mid_wait_gets_a_wait_of_its_own(self) -> None:
        """Two commands waiting on one run: whichever claims first must not be
        ended on what was left of the other's wait.
        """
        first = RunnerState(status="running", pid=424242, command="attack", pid_created=1.0)
        second = RunnerState(status="running", pid=434343, command="walls", pid_created=2.0)
        clock = [0.0]

        def a_minute_passes(_seconds: float) -> None:
            clock[0] += 60

        with (
            patch.object(commands, "holder", side_effect=[first, second, second, None]),
            patch.object(commands, "ask_to_stand_down") as asked,
            patch.object(commands, "_end") as ended,
            patch.object(commands, "TAKEOVER_WAIT", 100),
            patch.object(commands.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(commands.time, "sleep", side_effect=a_minute_passes),
        ):
            commands.take_over(Caller())
        assert [call.args[0] for call in asked.call_args_list] == [first, second]
        ended.assert_not_called()

    def test_a_record_too_old_to_name_its_process_is_never_ended(self) -> None:
        """Without `pid_created` only the process name matched, and a Python
        process that reused the pid passes that too.
        """
        with patch.object(commands.psutil, "Process") as process, pytest.raises(RuntimeError):
            commands._end(RunnerState(status="running", pid=424242, command="attack"), 720)
        process.assert_not_called()

    def test_a_torn_read_is_read_again_before_the_emulator_counts_as_free(self) -> None:
        """`read_state` answers a torn read as "running, and ours", which at claim
        time would pass for a free emulator while another process is halfway
        through writing its own record.
        """
        live = RunnerState(status="running", pid=424242, command="attack")
        torn = RunnerState(status="running", pid=os.getpid())
        with (
            patch.object(commands, "read_state", side_effect=[torn, live]),
            patch.object(commands, "_alive", return_value=True),
            patch.object(commands.time, "sleep"),
        ):
            assert commands.holder() == live

    def test_this_process_own_record_is_not_read_again_as_a_torn_one(self) -> None:
        """An `idle` record under this pid is an honest one, not a torn read."""
        mine = RunnerState(status="idle", pid=os.getpid(), command="attack")
        with (
            patch.object(commands, "read_state", return_value=mine),
            patch.object(commands.time, "sleep") as slept,
        ):
            assert commands.holder() is None
        slept.assert_not_called()

    def test_a_pid_now_worn_by_another_process_is_not_the_holder(self) -> None:
        """Windows reuses pids and ignores their two low bits. The record's own
        process start time, and the process being Python or `ai_coc`, are what
        tell the holder from whatever sits at that number now.
        """
        process = MagicMock()
        process.name.return_value = "python.exe"
        process.create_time.return_value = 200.0
        with patch.object(commands.psutil, "Process", return_value=process):
            assert commands._alive(RunnerState(status="running", pid=424242, pid_created=200.0))
            assert not commands._alive(
                RunnerState(status="running", pid=424242, pid_created=100.0)
            )
            process.name.return_value = "chrome.exe"
            assert not commands._alive(
                RunnerState(status="running", pid=424242, pid_created=200.0)
            )
        assert not commands._alive(RunnerState(status="running", pid=os.getpid()))
        assert not commands._alive(RunnerState(status="running", pid=0))

    def test_who_stopped_a_run_is_kept_on_the_record_it_ends_with(self) -> None:
        """So the agent whose run it was can read who took the emulator and why."""
        stopper = Caller(agent="claude-code", session="s2", mission="要測東西")
        with tempfile.TemporaryDirectory() as folder:
            self.enterContext(patch.object(commands, "STATE_PATH", Path(folder) / "state.json"))
            with commands.claim("attack", caller=self.FARMING):
                commands.stop(stopper)
            after = commands.read_state()
        assert after is not None
        assert (after.status, after.caller, after.stop_by) == ("idle", self.FARMING, stopper)

    BORROWING = Caller(agent="claude-code", session="s2", mission="測一個修正")

    def _lent(self, *, ended: LoanEnd | None = None) -> Loan:
        """A record whose borrower is between commands on a loan from `FARMING`."""
        now = datetime.now().astimezone()
        loan = Loan(
            lender=self.FARMING,
            borrower=self.BORROWING,
            since=now,
            until=now + timedelta(minutes=10),
            ended=ended,
        )
        commands._write_state(
            RunnerState(status="idle", pid=434343, caller=self.BORROWING, loan=loan)
        )
        return loan

    def _released_on_sleep(self) -> list[RunnerState]:
        """Patch `sleep` so the run holding the emulator releases at the first poll."""
        seen: list[RunnerState] = []

        def the_holder_releases(_seconds: float) -> None:
            current = commands.read_state()
            assert current is not None
            seen.append(current)
            commands._write_state(current.model_copy(update={"status": "idle"}))

        self.enterContext(patch.object(commands, "_alive", return_value=True))
        self.enterContext(patch.object(commands.time, "sleep", side_effect=the_holder_releases))
        return seen

    def test_a_yielding_run_is_lent_and_its_agent_told_before_it_ends(self) -> None:
        """Agents in different runtimes cannot message each other, so the record
        says the run was lent before its holder stands down, and the lender's
        agent reads it the moment its run ends.
        """
        with tempfile.TemporaryDirectory() as folder:
            self._held_by(folder, yields=True)
            seen = self._released_on_sleep()
            with commands.claim("walls", caller=self.BORROWING):
                driving = commands.read_state()
            after = commands.read_state()
        loan = seen[0].loan
        assert loan is not None
        assert (loan.lender, loan.borrower, loan.until is not None) == (
            self.FARMING,
            self.BORROWING,
            True,
        )
        assert driving is not None
        assert driving.loan is not None
        assert driving.loan.until is None
        assert after is not None
        assert after.loan is not None
        assert (after.loan.ended, after.loan.until is not None) == (None, True)

    def test_a_run_that_does_not_yield_is_stopped_not_lent(self) -> None:
        """Nobody is lined up to start it again, so a loan would only keep
        whatever queued behind it waiting for nothing.
        """
        with tempfile.TemporaryDirectory() as folder:
            self._held_by(folder)
            seen = self._released_on_sleep()
            with commands.claim("walls", caller=self.BORROWING):
                pass
        assert (seen[0].status, seen[0].loan) == ("stopping", None)

    def test_a_borrower_with_no_session_hands_back_when_its_command_ends(self) -> None:
        """Nothing else it runs could be told apart as the same borrower, and a
        blank session is nobody's, not everybody's.
        """
        assert not commands._same(Caller(), Caller())
        with tempfile.TemporaryDirectory() as folder:
            self._held_by(folder, yields=True)
            self._released_on_sleep()
            with commands.claim("stock"):
                pass
            after = commands.read_state()
        assert after is not None
        assert after.loan is not None
        assert after.loan.ended == "returned"

    def test_a_yielding_claim_queues_behind_a_loan_and_clears_it_once_back(self) -> None:
        """Starting again, or a crossing between rounds, must not take the
        emulator back off the borrower: that is the ping-pong a loan exists to end.
        """
        statuses: list[str] = []
        self._lent()

        def handed_back(_seconds: float) -> None:
            current = commands.read_state()
            assert current is not None
            statuses.append(current.status)
            commands.giveback()

        with (
            patch.object(commands.time, "sleep", side_effect=handed_back),
            commands.claim("world", caller=self.FARMING, yields=True),
        ):
            mine = commands.read_state()
        assert statuses == ["idle"]
        assert mine is not None
        assert (mine.status, mine.yields, mine.loan) == ("running", True, None)

    def test_a_yielding_claim_stands_nobody_down_and_says_what_it_waits_for(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            self._held_by(folder, self.BORROWING)
            seen = self._released_on_sleep()
            with (
                self.assertLogs(commands.logger, "INFO") as logged,
                commands.claim("attack", caller=self.FARMING, yields=True),
            ):
                pass
        assert [state.status for state in seen] == ["running"]
        assert any("waiting for it to finish" in line for line in logged.output)

    def test_the_lender_ends_its_run_with_the_loan_on_its_record(self) -> None:
        """That record is the whole of what an agent in another runtime is told."""
        with commands.claim("attack", caller=self.FARMING, yields=True):
            mine = commands.read_state()
            assert mine is not None
            commands.ask_to_stand_down(mine, self.BORROWING)
            # The ask came from another process, which is where it is recorded.
            commands._borrowed = None
            assert commands.stop_requested()
        after = commands.read_state()
        assert after is not None
        assert after.loan is not None
        assert (after.status, after.loan.lender, after.loan.ended) == ("idle", self.FARMING, None)

    def test_a_loan_whose_borrower_died_driving_lapses_instead_of_passing_on(self) -> None:
        """Passed along as it was, the next record's process would stand in for
        the dead borrower and hold the loan open for as long as it lived.
        """
        loan = Loan(
            lender=self.FARMING, borrower=self.BORROWING, since=datetime.now().astimezone()
        )
        commands._write_state(
            RunnerState(status="running", pid=424242, caller=self.BORROWING, loan=loan)
        )
        with (
            patch.object(commands, "_alive", return_value=False),
            commands.claim("stock", caller=Caller(agent="codex", session="s3")),
        ):
            mine = commands.read_state()
        assert mine is not None
        assert mine.loan is not None
        assert mine.loan.until is not None

    def test_stopping_a_borrower_s_command_keeps_the_loan_until_a_second_stop(self) -> None:
        """A test can be stopped without ending the farming it borrowed from."""
        loan = self._lent().model_copy(update={"until": None})
        commands._write_state(
            RunnerState(status="running", pid=424242, caller=self.BORROWING, loan=loan)
        )
        with patch.object(commands, "_alive", return_value=True):
            stopped = commands.stop()
        assert (stopped.emulator, stopped.loan) == ("asked", "kept")
        after = commands.read_state()
        assert after is not None
        assert after.loan is not None
        assert (after.status, after.loan.ended) == ("stopping", None)
        self._lent()
        stopped = commands.stop()
        assert (stopped.emulator, stopped.loan, stopped.lender) == (
            "nothing_running",
            "cancelled",
            self.FARMING,
        )

    def test_a_borrower_is_never_queued_behind_the_loan(self) -> None:
        """The next command of a live test goes straight in, and so does anybody
        else's once the borrower's hold has lapsed: only the lender's background
        work waits for the loan.
        """
        self._lent()
        with patch.object(commands.time, "sleep") as slept:
            with commands.claim("stock", caller=self.BORROWING, linger=timedelta(0)):
                driving = commands.read_state()
            with commands.claim("stock", caller=Caller(agent="codex", session="s3")):
                other = commands.read_state()
        slept.assert_not_called()
        assert driving is not None
        assert driving.loan is not None
        assert driving.loan.until is None
        assert other is not None
        assert other.loan is not None
        assert other.loan.until is not None

    def test_a_stop_cancels_the_loan_and_what_queued_behind_it_never_starts(self) -> None:
        """A stop is a stop, not the lender's turn."""
        self._lent()
        with (
            patch.object(commands.time, "sleep", side_effect=lambda _seconds: commands.stop()),
            pytest.raises(commands.LoanCancelledError),
            commands.claim("attack", caller=self.FARMING, yields=True),
        ):
            pass
        after = commands.read_state()
        assert after is not None
        assert after.loan is not None
        assert after.loan.ended == "cancelled"

    def test_only_a_loan_still_standing_holds_the_emulator(self) -> None:
        """One driven on stands while its borrower lives, so a long test is not
        taken back halfway; an idle one lapses, and a returned one is over.
        """
        now = datetime.now().astimezone()
        driving = RunnerState(status="running", pid=424242, loan=Loan(since=now))
        with patch.object(commands, "_alive", return_value=True):
            assert commands._standing(driving) is not None
        with patch.object(commands, "_alive", return_value=False):
            assert commands._standing(driving) is None
        for until, ended, standing in (
            (now + timedelta(minutes=1), None, True),
            (now - timedelta(minutes=1), None, False),
            (now + timedelta(minutes=1), "returned", False),
        ):
            loan = Loan(since=now, until=until, ended=ended)
            record = RunnerState(status="idle", pid=424242, loan=loan)
            assert (commands._standing(record) is not None) == standing

    def test_giving_back_is_anyone_s_and_says_when_there_is_nothing(self) -> None:
        """A borrower whose agent died would otherwise keep the lender waiting."""
        assert commands.giveback() == GivebackReport(outcome="no_loan")
        self._lent()
        assert commands.giveback() == GivebackReport(outcome="returned", lender=self.FARMING)
        after = commands.read_state()
        assert after is not None
        assert after.loan is not None
        assert after.loan.ended == "returned"

    def test_a_headless_run_hands_the_state_to_the_runner(self) -> None:
        """The runner's `should_stop` defaults to never stopping, so a run that
        did not hand it the state file read as one that could not be stopped.
        """
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            with (
                patch.object(commands, "STATE_PATH", state),
                patch.object(commands, "_controller"),
                patch.object(commands, "current_world", return_value="day"),
                patch.object(commands, "park_camera") as parked,
                patch.object(commands, "_planner", return_value=None),
                patch.object(commands.ConfigStore, "load", return_value=AppConfig()),
                patch.object(commands, "AttackRunner") as runner,
            ):
                runner.return_value.run.return_value = AttackReport(outcome="no_opponent")
                runner.return_value.configure_mock(
                    played=None, holding=None, capacity=None, cart=None
                )
                commands.attack(AttackOptions(rounds=1), _frames(self))
            assert runner.call_args.kwargs["should_stop"] is commands.stop_requested
            # It taps no map coordinate before its battle, so it only zooms out.
            parked.assert_not_called()


class HoldTests(unittest.TestCase):
    """One session's commands held together, so no other session's command cuts between them.

    The lock was per command, and the gap between two of one session's commands
    read as a free emulator: on 2026-11-12 a test's `status` claimed between a
    takeover's `view` and its `tap`, and the `tap` then pressed a point read
    off a frame older than the test.
    """

    TAKEOVER = Caller(agent="claude-code", session="t1", mission="升級")
    TESTER = Caller(agent="claude-code", session="d1", mission="測一個修正")
    FARMING = Caller(agent="claude-code", session="t1-farm", mission="打資源")

    def _between(
        self, caller: Caller = TAKEOVER, seconds: float = 60, loan: Loan | None = None
    ) -> models.Hold:
        """`caller` between two of its commands, its hold standing `seconds` more."""
        now = datetime.now().astimezone()
        hold = models.Hold(
            holder=caller,
            since=now - timedelta(seconds=30),
            until=now + timedelta(seconds=seconds),
        )
        commands._write_state(
            RunnerState(
                status="idle", pid=434343, command="view", caller=caller, hold=hold, loan=loan
            )
        )
        return hold

    def _driving(self, caller: Caller = TAKEOVER) -> models.Hold:
        """`caller`'s own command running in another process, under its hold."""
        hold = models.Hold(holder=caller, since=datetime.now().astimezone())
        commands._write_state(
            RunnerState(
                status="running",
                pid=424242,
                pid_created=100.0,
                command="tap",
                caller=caller,
                hold=hold,
            )
        )
        self.enterContext(
            patch.object(commands, "_alive", side_effect=lambda state: state.pid == 424242)
        )
        return hold

    def test_a_session_holds_while_it_runs_and_for_a_while_after(self) -> None:
        with commands.claim("status", caller=self.TAKEOVER):
            running = commands.read_state()
        after = commands.read_state()
        assert running is not None
        assert running.hold is not None
        assert (running.hold.holder, running.hold.until) == (self.TAKEOVER, None)
        assert after is not None
        assert after.hold is not None
        assert after.ended is not None
        assert after.hold.until is not None
        assert after.hold.since == running.hold.since
        assert abs(after.hold.until - after.ended - commands.HOLD_TIME) < timedelta(seconds=1)

    def test_no_session_and_background_work_never_hold(self) -> None:
        """A blank session is nobody's, and background work is lent, not held."""
        for caller, yields in ((Caller(agent="someone"), False), (self.FARMING, True)):
            with commands.claim("attack", caller=caller, yields=yields):
                assert (commands.read_state() or RunnerState()).hold is None
            assert (commands.read_state() or RunnerState()).hold is None

    def test_another_session_stands_down_held_and_changes_nothing(self) -> None:
        """Nobody is asked to stand down and nothing is written, a blank session included."""
        hold = self._between()
        written = commands.STATE_PATH.read_text(encoding="utf-8")
        for caller in (self.TESTER, Caller()):
            with (
                patch.object(commands, "take_over") as took,
                patch.object(commands.time, "sleep") as slept,
                pytest.raises(commands.HeldError) as raised,
                commands.claim("status", caller=caller),
            ):
                pass
            took.assert_not_called()
            slept.assert_not_called()
            assert (raised.value.holder, raised.value.command, raised.value.until) == (
                self.TAKEOVER,
                "view",
                hold.until,
            )
        assert commands.STATE_PATH.read_text(encoding="utf-8") == written

    def test_a_command_running_under_its_hold_shuts_other_sessions_out_too(self) -> None:
        """Its `until` is None while it drives, so `held` says it lapses with that command."""
        self._driving()
        with (
            patch.object(commands, "take_over") as took,
            pytest.raises(commands.HeldError) as raised,
            commands.claim("status", caller=self.TESTER),
        ):
            pass
        took.assert_not_called()
        assert (raised.value.command, raised.value.until) == ("tap", None)

    def test_a_queue_waits_the_hold_out_or_stands_down_when_it_does_not_lapse(self) -> None:
        hold = self._between()

        def it_lapses(_seconds: float) -> None:
            current = commands.read_state()
            assert current is not None
            gone = datetime.now().astimezone() - timedelta(seconds=1)
            commands._write_state(
                current.model_copy(update={"hold": hold.model_copy(update={"until": gone})})
            )

        with (
            patch.object(commands.time, "sleep", side_effect=it_lapses),
            self.assertLogs(commands.logger, "INFO") as logged,
            commands.claim("status", caller=self.TESTER, queue=150),
        ):
            mine = commands.read_state()
        assert mine is not None
        assert mine.hold is not None
        assert mine.hold.holder == self.TESTER
        assert models.LockEvent(what="queued", other=self.TAKEOVER, other_command="view") in [
            getattr(record, "journal", None) for record in logged.records
        ]
        self._between()
        clock = [0.0]

        def a_minute_passes(_seconds: float) -> None:
            clock[0] += 60

        with (
            patch.object(commands.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(commands.time, "sleep", side_effect=a_minute_passes),
            pytest.raises(commands.HeldError),
            commands.claim("status", caller=self.TESTER, queue=150),
        ):
            pass
        assert clock[0] == 180

    def test_the_holder_s_own_next_command_goes_straight_in_and_keeps_since(self) -> None:
        hold = self._between()
        with patch.object(commands.time, "sleep") as slept:
            for command in ("status", "tap"):
                with commands.claim(command, caller=self.TAKEOVER):
                    mine = commands.read_state()
                assert mine is not None
                assert mine.hold == models.Hold(holder=self.TAKEOVER, since=hold.since), command
        slept.assert_not_called()

    def test_background_work_queues_behind_a_hold_until_it_is_given_back(self) -> None:
        self._between()
        with (
            patch.object(
                commands.time, "sleep", side_effect=lambda _s: commands.giveback(self.TAKEOVER)
            ),
            commands.claim("world", caller=self.FARMING, yields=True),
        ):
            mine = commands.read_state()
        assert mine is not None
        assert (mine.status, mine.yields, mine.hold) == ("running", True, None)

    def test_a_hold_stands_while_its_command_drives_and_until_its_time(self) -> None:
        now = datetime.now().astimezone()
        driving = RunnerState(status="running", pid=424242, hold=models.Hold(since=now))
        with patch.object(commands, "_alive", return_value=True):
            assert commands._hold(driving) is not None
            assert commands._hold(driving.model_copy(update={"status": "stopping"})) is None
        with patch.object(commands, "_alive", return_value=False):
            assert commands._hold(driving) is None
        for until, ended, standing in (
            (now + timedelta(minutes=1), None, True),
            (now - timedelta(minutes=1), None, False),
            (now + timedelta(minutes=1), "cancelled", False),
        ):
            hold = models.Hold(since=now, until=until, ended=ended)
            record = RunnerState(status="idle", pid=424242, hold=hold)
            assert (commands._hold(record) is not None) == standing

    def test_of_two_claims_after_a_lapse_the_one_first_inside_the_turn_wins(self) -> None:
        """Both read no hold outside the turn; the second finds the first's inside it."""
        now = datetime.now().astimezone()
        rival = models.Hold(holder=self.TAKEOVER, since=now, until=now + timedelta(seconds=60))

        def the_rival_claims_and_releases(_caller: Caller) -> None:
            commands._write_state(
                RunnerState(status="idle", pid=434343, caller=self.TAKEOVER, hold=rival)
            )

        with (
            patch.object(commands, "take_over", side_effect=the_rival_claims_and_releases),
            pytest.raises(commands.HeldError) as raised,
            commands.claim("status", caller=self.TESTER),
        ):
            pass
        assert raised.value.holder == self.TAKEOVER

    def test_a_hand_runs_only_inside_its_own_session_s_hold(self) -> None:
        """A sequence that was cut into never goes on pressing off a frame read before."""
        for command in commands.HANDS:
            with pytest.raises(commands.NoHoldError), commands.claim(command, caller=self.TESTER):
                pass
        # Typed bare by a person, with no hold anywhere, it presses as it always did.
        with commands.claim("tap", caller=Caller()):
            pass
        with commands.claim("status", caller=self.TESTER):
            pass
        for command in commands.HANDS:
            with commands.claim(command, caller=self.TESTER):
                assert (commands.read_state() or RunnerState()).command == command
        self._between()
        with (
            pytest.raises(commands.NoHoldError) as raised,
            commands.claim("tap", caller=self.TESTER),
        ):
            pass
        assert raised.value.holder == self.TAKEOVER

    def test_a_hand_with_no_hold_stands_no_farming_down_on_its_way_to_refusing(self) -> None:
        commands._write_state(
            RunnerState(
                status="running",
                pid=424242,
                pid_created=100.0,
                command="attack",
                caller=self.FARMING,
                yields=True,
            )
        )
        with (
            patch.object(commands, "_alive", return_value=True),
            patch.object(commands, "take_over") as took,
            pytest.raises(commands.NoHoldError),
            commands.claim("tap", caller=self.TESTER),
        ):
            pass
        took.assert_not_called()

    def test_a_hold_that_ends_while_a_hand_waits_for_its_turn_refuses_it(self) -> None:
        self._between(self.TESTER)
        with (
            patch.object(commands, "take_over", side_effect=lambda _caller: commands.stop()),
            pytest.raises(commands.NoHoldError),
            commands.claim("tap", caller=self.TESTER),
        ):
            pass

    def test_a_record_written_without_the_hold_refuses_the_holder_s_next_hand(self) -> None:
        """Code from before the hold drops the field when it writes, and names itself."""
        with commands.claim("status", caller=self.TAKEOVER):
            pass
        old = Caller(agent="codex", session="old", mission="舊版")
        written = json.loads(commands.STATE_PATH.read_text(encoding="utf-8"))
        del written["emulator"]["hold"]
        written["emulator"] |= {"pid": 434343, "command": "stock", "caller": old.model_dump()}
        commands.STATE_PATH.write_text(json.dumps(written), encoding="utf-8")
        with (
            pytest.raises(commands.NoHoldError) as raised,
            commands.claim("tap", caller=self.TAKEOVER),
        ):
            pass
        assert (raised.value.holder, raised.value.command) == (old, "stock")

    def test_hold_opens_renews_and_keeps_as_long_as_asked_up_to_its_ceiling(self) -> None:
        assert commands.lingering(None) == commands.HOLD_TIME
        assert commands.lingering(300) == timedelta(seconds=300)
        assert commands.lingering(3600) == commands.HOLD_MAX
        with commands.claim("status", caller=self.TESTER, linger=timedelta(0)):
            pass
        with commands.claim("hold", caller=self.TAKEOVER, linger=commands.lingering(300)):
            opened = commands.hold(300)
        after = commands.read_state()
        assert (opened.holder, opened.last, opened.last_command) == (
            self.TAKEOVER,
            self.TESTER,
            "status",
        )
        assert after is not None
        assert after.hold is not None
        assert after.hold.until is not None
        assert after.ended is not None
        assert opened.since == after.hold.since
        assert abs(after.hold.until - after.ended - timedelta(seconds=300)) < timedelta(seconds=1)
        with commands.claim("hold", caller=self.TAKEOVER):
            renewed = commands.hold()
        assert (renewed.since, renewed.last) == (opened.since, self.TAKEOVER)

    def test_hold_borrows_from_background_work_like_any_claim(self) -> None:
        commands._write_state(
            RunnerState(
                status="running",
                pid=424242,
                pid_created=100.0,
                command="attack",
                caller=self.FARMING,
                yields=True,
            )
        )

        def the_farm_stands_down(_seconds: float) -> None:
            current = commands.read_state()
            assert current is not None
            commands._write_state(current.model_copy(update={"status": "idle"}))

        with (
            patch.object(commands, "_alive", return_value=True),
            patch.object(commands.time, "sleep", side_effect=the_farm_stands_down),
            commands.claim("hold", caller=self.TESTER),
        ):
            mine = commands.read_state()
        assert mine is not None
        assert mine.loan is not None
        assert mine.hold is not None
        assert (mine.loan.lender, mine.loan.borrower, mine.hold.holder) == (
            self.FARMING,
            self.TESTER,
            self.TESTER,
        )

    def test_a_watch_keeps_the_hold_through_its_sleep_and_past_its_wake(self) -> None:
        self._between()
        wake = datetime.now().astimezone() + timedelta(seconds=0.3)
        seen: list[datetime | None] = []
        pause = time.sleep

        def looked(seconds: float) -> None:
            current = commands.read_state()
            seen.append(current.hold.until if current and current.hold else None)
            pause(min(seconds, 0.05))

        with patch.object(commands.time, "sleep", side_effect=looked):
            report = commands.watch(self.TAKEOVER, wake, "工人", hold=True)
        assert seen[0] == wake + commands.HOLD_TIME
        after = commands.read_state()
        assert after is not None
        assert after.hold is not None
        assert report.held_until is not None
        assert report.held_until == after.hold.until
        assert abs(report.held_until - report.ended - commands.HOLD_TIME) < timedelta(seconds=1)

    def test_a_watch_never_holds_past_the_ceiling(self) -> None:
        self._between()
        seen: list[datetime | None] = []

        def looked_and_stopped(_seconds: float) -> None:
            current = commands.read_state()
            seen.append(current.hold.until if current and current.hold else None)
            # Written by hand: `stop` takes this process's own watch for nobody's.
            watching = commands.read_watch()
            assert watching is not None
            commands._write_watch(watching.model_copy(update={"status": "stopping"}))

        later = datetime.now().astimezone() + timedelta(hours=1)
        with patch.object(commands.time, "sleep", side_effect=looked_and_stopped):
            commands.watch(self.TAKEOVER, later, "工人", hold=True)
        ceiling = datetime.now().astimezone() + commands.HOLD_MAX
        assert seen[0] is not None
        assert ceiling - timedelta(seconds=5) < seen[0] <= ceiling

    def test_a_watch_asked_to_hold_with_nothing_held_leaves_the_watch_alone(self) -> None:
        self._between()
        watching = commands.read_watch()
        with pytest.raises(commands.NoHoldError) as raised:
            commands.watch(
                self.TESTER, datetime.now().astimezone() + timedelta(minutes=5), "工人", hold=True
            )
        assert raised.value.holder == self.TAKEOVER
        assert commands.read_watch() == watching

    def test_giveback_ends_only_the_caller_s_own_hold(self) -> None:
        """A test's routine `giveback` used to return the takeover's loan under its open sheet."""
        self._between()
        written = commands.STATE_PATH.read_text(encoding="utf-8")
        for caller in (self.TESTER, Caller()):
            assert commands.giveback(caller) == GivebackReport(
                outcome="not_yours", holder=self.TAKEOVER
            )
        assert commands.STATE_PATH.read_text(encoding="utf-8") == written
        assert commands.giveback(self.TAKEOVER) == GivebackReport(
            outcome="released", holder=self.TAKEOVER
        )
        after = commands.read_state()
        assert after is not None
        assert after.hold is not None
        assert after.hold.ended == "returned"
        assert commands.giveback(self.TAKEOVER) == GivebackReport(outcome="no_loan")

    def test_giveback_returns_a_loan_with_the_hold_and_anyone_s_once_it_lapsed(self) -> None:
        now = datetime.now().astimezone()
        loan = Loan(
            lender=self.FARMING,
            borrower=self.TAKEOVER,
            since=now,
            until=now + timedelta(minutes=10),
        )
        self._between(loan=loan)
        assert commands.giveback(self.TAKEOVER) == GivebackReport(
            outcome="returned", lender=self.FARMING, holder=self.TAKEOVER
        )
        after = commands.read_state()
        assert after is not None
        assert after.loan is not None
        assert after.hold is not None
        assert (after.loan.ended, after.hold.ended) == ("returned", "returned")
        self._between(seconds=-1, loan=loan)
        assert commands.giveback(self.TESTER) == GivebackReport(
            outcome="returned", lender=self.FARMING
        )

    def test_a_stop_cancels_a_hold_nobody_is_driving_on(self) -> None:
        self._between()
        report = commands.stop(self.TESTER, "emulator")
        assert (report.emulator, report.hold, report.holder) == (
            "nothing_running",
            "cancelled",
            self.TAKEOVER,
        )
        after = commands.read_state()
        assert after is not None
        assert after.hold is not None
        assert after.hold.ended == "cancelled"

    def test_a_stop_while_the_holder_drives_keeps_its_hold_until_a_second_stop(self) -> None:
        """As a loan's, and meanwhile others wait on its command, which can still be ended."""
        self._driving()
        first = commands.stop(self.TESTER, "emulator")
        assert (first.emulator, first.hold) == ("asked", "kept")

        def it_releases(_caller: Caller) -> None:
            current = commands.read_state()
            assert current is not None
            commands._write_state(current.model_copy(update={"status": "idle"}))

        with (
            patch.object(commands, "take_over", side_effect=it_releases) as took,
            commands.claim("status", caller=self.TESTER, linger=timedelta(0)),
        ):
            pass
        took.assert_called_once()
        with (
            patch.object(commands, "_alive", return_value=True),
            commands.claim("status", caller=self.TAKEOVER),
        ):
            assert commands.stop(self.TESTER).hold == "kept"
        second = commands.stop(self.TESTER)
        assert (second.emulator, second.hold, second.holder) == (
            "nothing_running",
            "cancelled",
            self.TAKEOVER,
        )
        with pytest.raises(commands.NoHoldError), commands.claim("tap", caller=self.TAKEOVER):
            pass

    def test_a_test_stopped_mid_command_and_given_back_lets_the_farming_start_again(self) -> None:
        """The lender queued behind the test's hold and its loan starts once both come back."""
        now = datetime.now().astimezone()
        loan = Loan(lender=self.FARMING, borrower=self.TESTER, since=now)
        hold = models.Hold(holder=self.TESTER, since=now)
        commands._write_state(
            RunnerState(
                status="running",
                pid=424242,
                pid_created=100.0,
                command="tap",
                caller=self.TESTER,
                loan=loan,
                hold=hold,
            )
        )

        def it_releases() -> None:
            current = commands.read_state()
            assert current is not None
            later = datetime.now().astimezone()
            commands._write_state(
                current.model_copy(
                    update={
                        "status": "idle",
                        "loan": loan.model_copy(update={"until": later + commands.LOAN_TIME}),
                        "hold": hold.model_copy(update={"until": later + commands.HOLD_TIME}),
                    }
                )
            )

        steps = iter([
            lambda: commands.stop(self.TESTER, "emulator"),
            it_releases,
            lambda: commands.giveback(self.TESTER),
        ])
        with (
            patch.object(commands, "_alive", side_effect=lambda state: state.pid == 424242),
            patch.object(commands.time, "sleep", side_effect=lambda _s: next(steps)()),
            commands.claim("world", caller=self.FARMING, yields=True),
        ):
            mine = commands.read_state()
        assert mine is not None
        assert (mine.status, mine.caller, mine.yields) == ("running", self.FARMING, True)

    def test_a_claim_queued_behind_one_hold_and_then_another_stops_with_the_second(self) -> None:
        self._between()
        now = datetime.now().astimezone()
        second = models.Hold(holder=self.TESTER, since=now, until=now + timedelta(seconds=60))
        steps = iter([
            lambda: commands._write_state(
                RunnerState(status="idle", pid=434343, caller=self.TESTER, hold=second)
            ),
            commands.stop,
        ])
        with (
            patch.object(commands.time, "sleep", side_effect=lambda _s: next(steps)()),
            pytest.raises(commands.HoldCancelledError) as raised,
            commands.claim("world", caller=self.FARMING, yields=True),
        ):
            pass
        assert raised.value.holder == self.TESTER

    def test_what_queued_behind_a_hold_a_stop_cancelled_never_starts(self) -> None:
        for caller, yields, queue in ((self.FARMING, True, 0.0), (self.TESTER, False, 150.0)):
            self._between()
            with (
                patch.object(commands.time, "sleep", side_effect=lambda _s: commands.stop()),
                pytest.raises(commands.HoldCancelledError) as raised,
                commands.claim("world", caller=caller, yields=yields, queue=queue),
            ):
                pass
            assert raised.value.holder == self.TAKEOVER, caller


class PlanLogTests(unittest.TestCase):
    """What an attack series writes down about the tactic each round played."""

    def test_a_round_does_not_inherit_the_last_one_s_plan(self) -> None:
        """One runner plays every round, so `played` has to be cleared with the rest.

        Rounds that never reach the planner are ordinary — no opponent above the
        thresholds, an army under `MIN_ARMY_RATIO`, the attack menu not opening.
        Carried over, each would be filed under its own number holding the
        previous round's tactic, which is worse than the empty plan it replaces:
        a `--plan` or flat-fallback series writes identical plans round after
        round, so nothing downstream could tell a stale copy from a real one.
        """
        runner = AttackRunner(
            adb=AdbController(endpoint=AdbEndpoint(port=16384)),
            display=DisplayTarget(logical_id="1", physical_id="2"),
            thresholds=LootThresholds(),
        )
        runner._played = plans.default_day()
        with patch.object(AttackRunner, "_open_attack_menu", return_value=None):
            runner.run()
        assert runner.played is None


class StopAtOverrideTests(unittest.TestCase):
    """`--stop-at` against the file's percentage, with the split every override here has."""

    def _stop_at(self, options: AttackOptions) -> int:
        """Run one round and hand back the percentage the runner was built with."""
        return self._built(options)["stop_at"]

    def _built(self, options: AttackOptions) -> dict:
        """Run one round and hand back what the runner was built with."""
        with (
            patch.object(commands, "_controller"),
            patch.object(commands, "current_world", return_value="day"),
            # The attack only zooms out before its battle, so nothing here parks.
            patch.object(commands, "park_camera", side_effect=AssertionError("parked")),
            patch.object(commands, "_planner", return_value=None),
            patch.object(commands.ConfigStore, "load", return_value=AppConfig(stop_at=85)),
            patch.object(commands, "_rest", return_value=None),
            patch.object(commands, "AttackRunner") as runner,
        ):
            runner.return_value.run.return_value = AttackReport(outcome="took_loot", phases=1)
            runner.return_value.configure_mock(played=None, holding=None, capacity=None, cart=None)
            commands.attack(options, _frames(self))
        return runner.call_args.kwargs

    def test_zero_on_the_flag_is_not_the_same_as_leaving_it_out(self) -> None:
        """Omitting it keeps the file's percentage; zero never stands the run down.

        Zero is what a test battle against a village the farming has just
        filled needs: every storage is past the line, so the file's value would
        end the series before the code under test ever ran.
        """
        assert self._stop_at(AttackOptions()) == 85
        assert self._stop_at(AttackOptions(stop_at=0)) == 0
        assert self._stop_at(AttackOptions(stop_at=100)) == 100

    def test_the_builder_watch_reaches_the_runner(self) -> None:
        assert self._built(AttackOptions(until_idle=["lab"]))["until_idle"] == ["lab"]
        assert self._built(AttackOptions())["until_idle"] == []


class LaunchTests(unittest.TestCase):
    """Bringing the game up, tearing down only as much as was asked for.

    The adapters have done all three of these since long before anything could
    reach them, so what is worth testing is the wiring: each scope restarting
    exactly what it names and nothing else.
    """

    def setUp(self) -> None:
        """Stub the settle step, which wants a real frame.

        `launch` now waits for a village and pinches the camera back out before
        it answers. What these tests are about is the lifecycle wiring — which
        scope tears down what — so feeding that step a fake screenshot would only
        be testing the fake.
        """
        patcher = patch.object(commands, "_settle_game")
        self.settled = patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def _driving(mumu: MagicMock) -> AbstractContextManager[object]:
        """The configured instance is MuMu's first, without enumerating anything real."""
        pair = (mumu, mumu.enumerate_instances.return_value[0])
        return patch.multiple(
            commands, emulators=MagicMock(return_value=[pair]), chosen=MagicMock(return_value=pair)
        )

    @staticmethod
    def _mumu(*, running: bool = True) -> MagicMock:
        instance = MagicMock(
            index=0, adb_serial="127.0.0.1:16384", coc_running=running, android_started=True
        )
        mumu = MagicMock()
        mumu.enumerate_instances.return_value = [instance]
        mumu.ensure_coc.return_value = instance
        mumu.controller.return_value.screenshot.return_value = b"frame"
        return mumu

    def test_the_game_is_left_at_a_village_and_the_far_zoom(self) -> None:
        """A pid is not a screen anything can be aimed at.

        Every command after this one uses coordinates measured against a village
        at the far zoom limit, so `launch` is where the game is brought to that
        state — and the report says whether it got there, because a game still
        on its loading screen answers by silently missing whatever it aims at.
        """
        mumu = self._mumu()
        with self._driving(mumu):
            report = commands.launch("none", lambda: False, _frames(self))
        self.settled.assert_called_once()
        mumu.controller.assert_called_once_with("127.0.0.1:16384")
        assert report.at_village

    def test_a_village_that_never_painted_is_reported_rather_than_raised(self) -> None:
        """The process is up, so the caller may still have something to do with
        it; the one thing it must not do is assume the screen is ready.
        """
        mumu = self._mumu()
        self.settled.return_value = None
        with self._driving(mumu):
            report = commands.launch("none", lambda: False, _frames(self))
        assert not report.at_village
        assert "村莊沒有出現" in commands.launch_line(report)

    def test_a_village_that_never_painted_leaves_its_frame(self) -> None:
        """This failure is the one that needs a frame, `--debug` or not."""
        mumu = self._mumu()
        self.settled.return_value = None
        frames = _frames(self)
        with self._driving(mumu):
            commands.launch("none", lambda: False, frames)
        assert (frames.directory / "no_village.png").read_bytes() == b"frame"

    def test_its_own_controller_records_into_the_run(self) -> None:
        """`launch` builds its controller itself, so its polls reach `--debug` only this way."""
        mumu = self._mumu()
        frames = _frames(self)
        with self._driving(mumu):
            commands.launch("none", lambda: False, frames)
        assert mumu.controller.return_value.frames is frames

    def test_a_stop_ends_the_wait_and_is_named_as_one(self) -> None:
        """`ai_coc stop` used to wait out the whole three minutes, and the report
        then blamed a village that never painted.
        """
        mumu = self._mumu()
        self.settled.return_value = None
        stop = MagicMock(return_value=True)
        with self._driving(mumu):
            report = commands.launch("none", stop, _frames(self))
        assert self.settled.call_args.args[2] is stop
        assert report.outcome == "stopped"
        assert not report.at_village

    def test_the_ordinary_case_restarts_nothing(self) -> None:
        mumu = self._mumu()
        with self._driving(mumu):
            report = commands.launch("none", lambda: False, _frames(self))
        mumu.restart_instance.assert_not_called()
        mumu.restart_coc.assert_not_called()
        mumu.ensure_coc.assert_called_once_with(0)
        assert report.was_running

    def test_a_cold_machine_says_so_rather_than_claiming_it_was_already_up(self) -> None:
        """This scope does the same work either way; only the report tells them apart."""
        mumu = self._mumu(running=False)
        with self._driving(mumu):
            report = commands.launch("none", lambda: False, _frames(self))
        assert not report.was_running
        assert "開起來" in commands.launch_line(report)

    def test_restarting_the_game_leaves_the_emulator_alone(self) -> None:
        mumu = self._mumu()
        with self._driving(mumu):
            commands.launch("game", lambda: False, _frames(self))
        mumu.restart_coc.assert_called_once()
        mumu.restart_instance.assert_not_called()

    def test_restarting_the_emulator_waits_for_it_to_really_go_down(self) -> None:
        """`control restart` returns the moment it is sent, so the state read
        straight after is still the old one — and an instance still reporting
        itself started skips `ensure_coc`'s whole boot wait, which aims a launch
        at an emulator on its way down. Missing from the listing is not down
        either: `ensure_coc` raises on an index it cannot find.
        """
        up = MagicMock(
            index=0, adb_serial="127.0.0.1:16384", coc_running=True, android_started=True
        )
        down = MagicMock(
            index=0, adb_serial="127.0.0.1:16384", coc_running=True, android_started=False
        )
        mumu = MagicMock()
        mumu.enumerate_instances.return_value = [up]
        # Still up on the first look, missing from the listing on the second,
        # and only then down: the wait ends on the third and not before.
        mumu.instance.side_effect = [up, None, down]
        mumu.ensure_coc.return_value = down
        with self._driving(mumu), patch.object(commands, "SHUTDOWN_GAP", 0):
            commands.launch("emulator", lambda: False, _frames(self))
        assert mumu.instance.call_count == 3
        mumu.restart_instance.assert_called_once_with(0)
        mumu.restart_coc.assert_not_called()

    def test_no_emulator_at_all_is_an_error_rather_than_a_report(self) -> None:
        with (
            patch.object(commands, "emulators", return_value=[]),
            patch.object(commands.ConfigStore, "load", return_value=AppConfig()),
            pytest.raises(RuntimeError, match="找不到任何模擬器"),
        ):
            commands.launch("none", lambda: False, _frames(self))


class RunLogTests(unittest.TestCase):
    """One directory per run, which used to be a convention in a skill file.

    The layout came from a skill's notes on running a loop, built with
    shell redirection, so it existed only for the reader who could have built it
    anyway. A person running the CLI by hand got a rotating file and nothing
    else.
    """

    def _run(self, folder: str, command: str = "attack", *, recording: bool = False) -> RunLog:
        with patch.object(models, "LOG_DIR", Path(folder)):
            return RunLog.open(command, recording=recording)

    def test_a_directory_is_named_for_when_and_what(self) -> None:
        """A plain listing has to read as a history, or a run from three days
        ago is only findable by opening them.
        """
        with tempfile.TemporaryDirectory() as folder:
            run = self._run(folder, "walls")
            assert run.directory.parent == Path(folder)
            assert run.directory.name.endswith("-walls")
            assert run.directory.is_dir()

    def test_nothing_is_recorded_unless_it_was_asked_for(self) -> None:
        """No directory either: one that is always there says nothing about
        whether this run was worth recording.
        """
        with tempfile.TemporaryDirectory() as folder:
            run = self._run(folder)
            run.frames.record("scout", b"png")
            assert not run.frames.directory.exists()

    def test_a_run_has_one_writer_for_its_frames(self) -> None:
        """A second one would number from one again over the first one's files."""
        with tempfile.TemporaryDirectory() as folder:
            run = self._run(folder, recording=True)
            assert run.frames is run.frames
            assert run.frames.recording
            assert run.frames.directory == run.directory / "frames"

    def test_the_answer_lands_beside_the_log_that_explains_it(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            run = self._run(folder)
            run.answer('{"ok": true}')
            assert (run.directory / "result.json").read_text(encoding="utf-8") == '{"ok": true}'


def _menu_prices(name: str, *centres: int) -> list[int | None]:
    """The prices on a menu row's buttons centred here, read with the ink `panel_wall_menu` uses.

    These frames are the menu row under a selected building, where every
    threshold `_price_mask` keeps was measured; the box is where that row writes
    a price beside its button's middle.
    """
    image = Image.open(FRAMES / name).convert("RGB")
    return [
        digits_from(
            building_parser._price_mask(image.crop((centre - 66, 634, centre + 52, 666))),
            PRICE_TOLERANCE,
            floor=PRICE_ROWS,
        )
        for centre in centres
    ]


class MenuPriceTests(unittest.TestCase):
    """Live building menus, masked down to the prices on their button row.

    Nothing here is a picture of a wall, and that is the point: every level
    repaints one, so what is read is the UI the game paints on top of the village.
    """

    def test_a_price_the_village_cannot_afford_is_still_read(self) -> None:
        """The game writes it in red, and red is not a reason to stop reading it."""
        assert _menu_prices("wall_menu_unaffordable.png", 886, 1063) == [11_200_000] * 2

    def test_a_small_white_five_is_not_read_as_a_nine(self) -> None:
        """A batch of three affordable in gold only: white beside red, one price.

        Read as pure white alone, the gold price lost the grey edge of each 5 and
        came back 29 900 000, so the two buttons disagreed.
        """
        assert _menu_prices("wall_menu_white_five.png", 975, 1152) == [25_500_000] * 2

    def test_two_white_prices_cannot_agree_on_the_same_wrong_five(self) -> None:
        """Both buttons white, so both lost the same edge and read 8 900 000.

        The two prices agreeing is no check when one misread made both, which
        is what made this the dangerous half: the menu was taken for a wall at
        the wrong price.
        """
        assert _menu_prices("wall_menu_white_seven_figures.png", 975, 1152) == [8_500_000] * 2

    def test_the_plates_sheen_under_a_price_is_not_ink(self) -> None:
        """A bright neutral streak under 24 000 000 joined the 2 and the 4 into one span.

        The streak has no pure white in it, which every digit has at its core.
        """
        assert _menu_prices("wall_menu_plate_sheen.png", 975, 1152) == [24_000_000] * 2

    def test_a_row_still_lit_from_the_tap_keeps_its_plate_out_of_the_digits(self) -> None:
        """Just after 新增城牆 the plate above 16 000 000 is near neutral and touches the 6."""
        assert _menu_prices("wall_menu_lit_row.png", 975, 1152) == [16_000_000] * 2

    def test_a_menu_on_its_own_is_not_a_dialog(self) -> None:
        assert game_dialog((FRAMES / "wall_menu_plain.png").read_bytes()) is None

    def test_the_exit_prompt_is_the_spend_dialog_in_the_very_same_pixels(self) -> None:
        """Which is why the reader hands back both buttons and picks neither.

        確定退出遊戲嗎 and 升級城牆 are one panel with one green 確定, and only the
        caller knows which question it just asked. A reader that reached for 確定
        on its own would sooner or later close the game.
        """
        spend = game_dialog((FRAMES / "wall_spend_dialog.png").read_bytes())
        leaving = game_dialog((FRAMES / "wall_exit_dialog.png").read_bytes())
        assert spend is not None
        assert spend == leaving
        assert spend.confirm == (973, 562)
        assert spend.cancel == (623, 572)


class HelperHutTests(unittest.TestCase):
    """The Helper Hut's window and its dispatch dialog, off the frames of the first dispatches (2026-11-24)."""

    def test_only_the_huts_window_reads_as_one_and_says_whose_page_it_is(self) -> None:
        shown = {path.name: helper_hut(path.read_bytes()) for path in FRAMES.glob("*.png")}
        assert {name: slot for name, slot in shown.items() if slot} == {
            "helper_hut_builder.png": "apprentice",
            "helper_hut_builder_end.png": "apprentice",
            "helper_hut_sent.png": "apprentice",
            "helper_hut_lab.png": "assistant",
            # The hut stands under its stop dialog, which `_close_hut` answers first.
            "helper_stop_dialog.png": "apprentice",
            **dict.fromkeys(PROSPECTOR_WINDOWS, "prospector"),
        }

    def test_each_whole_assign_button_is_found_and_one_the_list_cuts_off_is_not(self) -> None:
        """Seven builder jobs show four whole rows and a fifth cut off, opened or scrolled to the end."""
        rows = {
            name: helper_rows((FRAMES / name).read_bytes())
            for name in (
                "helper_hut_builder.png",
                "helper_hut_builder_end.png",
                "helper_hut_lab.png",
                "helper_hut_sent.png",
            )
        }
        assert rows == {
            "helper_hut_builder.png": [373, 458, 543, 628],
            "helper_hut_builder_end.png": [407, 492, 577, 662],
            "helper_hut_lab.png": [373, 458],
            # A dispatch greys the other rows and leaves no 指派 standing.
            "helper_hut_sent.png": [],
        }

    def test_only_the_panel_with_a_helper_plate_reads_as_one(self) -> None:
        plates = {path.name for path in FRAMES.glob("*.png") if helper_plate(path.read_bytes())}
        assert plates == {"helper_panel_plate.png"}

    def test_only_the_dispatch_dialog_reads_as_one(self) -> None:
        prompts = {path.name for path in FRAMES.glob("*.png") if helper_prompt(path.read_bytes())}
        assert prompts == {"helper_dialog.png", "helper_dialog_ticked.png"}

    def test_the_stop_dialog_reads_as_the_wall_dialogs_and_nothing_else(self) -> None:
        """The game's own two-button dialog, read whatever lies behind it: over the hut on one."""
        stops = {
            path.name for path in FRAMES.glob("*.png") if helper_stop_prompt(path.read_bytes())
        }
        assert stops == {
            "helper_stop_dialog.png",
            "night_wall_dialog.png",
            "wall_exit_dialog.png",
            "wall_spend_dialog.png",
        }
        # Over the hut, whose grass and bars lie inside the span it searches.
        assert game_dialog((FRAMES / "helper_stop_dialog.png").read_bytes()) is None

    def test_the_box_reads_ticked_only_with_its_check_drawn(self) -> None:
        assert not helper_ticked((FRAMES / "helper_dialog.png").read_bytes())
        assert helper_ticked((FRAMES / "helper_dialog_ticked.png").read_bytes())

    def test_the_helpers_face_on_its_confirm_is_no_cancel(self) -> None:
        """Read as one, `tap` let a press on 確認 through and `_home` would have answered with it."""
        for name in ("helper_dialog.png", "helper_dialog_ticked.png"):
            assert game_dialog((FRAMES / name).read_bytes()) is None, name


# The Prospector's window as the first look opened it (2026-11-25), the reels
# turned by hand, and an older frame of it cooling down (`miner_panel`): left
# ore, right ore (None for a right reel greyed on the left's ore), and whether
# 轉換 is green.
PROSPECTOR_WINDOWS = {
    "prospector_window.png": ("starry", "glowy", True),
    "prospector_same_ore.png": ("glowy", None, False),
    "prospector_glowy_shiny.png": ("glowy", "shiny", True),
    "prospector_shiny_greyed.png": ("shiny", None, False),
    "miner_panel.png": ("starry", "shiny", False),
    "prospector_converted.png": ("starry", "glowy", False),
}
ORE_CAPS = {"ore_cap_shiny.png": 0, "ore_cap_glowy.png": 1, "ore_cap_starry.png": 2}


class ProspectorTests(unittest.TestCase):
    """The build panel's hero equipment tab, its ore tooltips and the Prospector's window (2026-11-25)."""

    def test_the_ores_read_only_on_the_equipment_tab(self) -> None:
        held = {path.name: ore_stock(path.read_bytes()) for path in FRAMES.glob("*.png")}
        assert {name: stock for name, stock in held.items() if stock} == {
            **{
                name: OreStock(shiny=20716, glowy=1317, starry=944)
                for name in ("ore_tab.png", "ore_cap_starry.png")
            },
            # After the first conversion, starry 2 into glowy 120.
            "ore_tab_after.png": OreStock(shiny=20716, glowy=1437, starry=942),
        }

    def test_each_ores_cap_reads_only_off_its_own_tooltip(self) -> None:
        """Glowy's bottom edge lies where starry's top would, so its frame reads no starry cap."""
        for path in FRAMES.glob("*.png"):
            png = path.read_bytes()
            caps = [ore_capacity(png, row) for row in range(3)]
            want = [None] * 3
            if path.name in ORE_CAPS:
                want[ORE_CAPS[path.name]] = (50_000, 5_000, 1_000)[ORE_CAPS[path.name]]
            assert caps == want, path.name
        assert {name: ore_tooltip((FRAMES / name).read_bytes()) for name in ORE_CAPS} == ORE_CAPS

    def test_the_plate_reads_beside_the_equipment_tab(self) -> None:
        assert prospector_plate((FRAMES / "ore_tab.png").read_bytes())
        assert not prospector_plate((FRAMES / "prospector_window.png").read_bytes())
        assert not prospector_plate((FRAMES / "hud_day.png").read_bytes())

    def test_each_reel_reads_its_centred_ore_and_a_greyed_one_reads_none(self) -> None:
        for name, (left, right, _) in PROSPECTOR_WINDOWS.items():
            png = (FRAMES / name).read_bytes()
            assert (reel_ore(png, 0), reel_ore(png, 1)) == (left, right), name

    def test_convert_is_offered_only_on_two_different_ores_with_the_prospector_free(self) -> None:
        for name, (*_, offered) in PROSPECTOR_WINDOWS.items():
            assert convert_offered((FRAMES / name).read_bytes()) == offered, name


class HomeTests(unittest.TestCase):
    """Getting back to a village, and how long an unreadable frame is worth waiting on."""

    def setUp(self) -> None:
        # The frames here are stand-ins, so the covers `_home` checks that no
        # case below is about read as absent; the cases about them patch them.
        for name in (
            "build_panel_open",
            "in_battle",
            "reward_chest",
            "star_claim",
            "topup_ad",
            "home_search",
        ):
            patcher = patch.object(shared, name, return_value=False)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _backs(
        self,
        run: shared.GameRunner,
        reads: list[VillageStock | None],
        loading: list[bool] | None = None,
    ) -> int:
        """Walk `_home` over these `read_stock` answers; how many times it pressed back.

        `loading` is what each frame reads as before the storages are asked; a
        frame that is the loading screen never reaches them.
        """
        with (
            patch.object(shared.time, "sleep"),
            patch.object(run, "_frame", return_value=b""),
            patch.object(shared, "idle_disconnected", return_value=False),
            patch.object(
                shared, "loading_screen", side_effect=loading or [False] * shared.HOME_TRIES
            ),
            patch.object(shared, "game_dialog", return_value=None),
            patch.object(shared, "read_stock", side_effect=reads),
            # Asked one frame earlier than the storages and about a different
            # thing: which of the two villages this is. A frame whose storages
            # read is a village, and one whose storages do not can be a village
            # too — that pair is what the case below this class is about. Here
            # the two are kept in step, because these cases are about `back`.
            patch.object(
                shared, "current_world", side_effect=["day" if seen else None for seen in reads]
            ),
            # Put back already, so the camera step does not consume an answer
            # from either list. It wants a real emulator and has its own case.
            patch.object(shared.GameRunner, "_settle_zoom"),
            patch.object(AdbController, "back") as back,
        ):
            run._settled = True
            run._home()
        return back.call_count

    def _runner(self) -> shared.GameRunner:
        return shared.GameRunner(
            adb=AdbController(endpoint=AdbEndpoint(port=16384)),
            display=DisplayTarget(logical_id="1", physical_id="2"),
        )

    def test_a_game_that_may_still_be_starting_is_waited_on(self) -> None:
        """Nothing is pressed at a launch: there is no village there to press back on."""
        held = VillageStock(gold=1, elixir=1, dark=1)
        assert self._backs(self._runner(), [None] * 4 + [held]) == 0

    def test_a_battle_is_not_taken_for_the_village_its_bars_are_drawn_on(self) -> None:
        """Since the overhaul a battle draws the same storage bars in the same place.

        Read as the village, every tap after it would land on the battlefield
        with a card selected. Off a battle frame the storages are not asked, so
        this presses `back` and reads the next frame, which is the village.
        """
        held = VillageStock(gold=1, elixir=1, dark=1)
        run = self._runner()
        with (
            patch.object(shared.time, "sleep"),
            patch.object(run, "_frame", return_value=b""),
            patch.object(shared, "idle_disconnected", return_value=False),
            patch.object(shared, "loading_screen", return_value=False),
            patch.object(shared, "game_dialog", return_value=None),
            patch.object(shared, "current_world", side_effect=[None, "day"]),
            patch.object(shared, "in_battle", side_effect=[True]),
            patch.object(shared, "read_stock", return_value=held) as stock,
            patch.object(shared.GameRunner, "_settle_zoom"),
            patch.object(AdbController, "back") as back,
        ):
            run._settled = True
            run._seen_village = True
            assert run._home() == held
        assert back.call_count == 1
        assert stock.call_count == 1

    def test_a_panel_is_backed_out_of_at_once_once_a_village_has_read(self) -> None:
        """The launch patience is not owed to a panel a tap opened.

        Measured over three live runs of the old wall loop, the blanket patience
        put 26, 26 and 34 seconds between the tap that opened a building panel
        and the first `back` — 50 to 80 seconds of a 150 second run, waiting out
        a launch that had finished before the run started.
        """
        held = VillageStock(gold=1, elixir=1, dark=1)
        run = self._runner()
        assert self._backs(run, [held]) == 0
        assert self._backs(run, [None, None, None, held]) == 3

    def test_a_loading_screen_is_waited_on_even_after_a_village_has_read(self) -> None:
        """A session the server dropped mid-run reloads from here, and `back` at it is aimed at nothing."""
        held = VillageStock(gold=1, elixir=1, dark=1)
        run = self._runner()
        assert self._backs(run, [held]) == 0
        assert self._backs(run, [held], loading=[True, True, False]) == 0

    def test_a_camera_that_hides_the_storages_is_put_back_rather_than_pressed_at(self) -> None:
        """The storages are one of the things a drifted camera breaks, so it cannot gate the fix.

        The bars are translucent where they are not full, so a bright enough
        background bleeds through and fills the gaps between the digits.
        Measured on the home village at a zoomed-in camera, one of seven pan
        positions put the map's shoreline behind an elixir bar standing at 45%
        and the 779 of 10 779 278 came through as one 55 px span: too wide to
        be a glyph, so the row answered NOT_A_GLYPH and `read_stock` answered
        None on a frame whose three numbers were perfectly legible to the eye.
        `current_world` answered day on that very frame, which is what this
        leans on — it reads the plate row along the top, and that is UI at a
        fixed place.

        Hung off a successful read, the pinch is the one step that would have
        fixed that camera and the only step that never runs on it: `_home`
        answers None with `back`, a clear village answers `back` with the exit
        prompt, the dialog gets 取消, and the run spends every attempt going
        round that circle.
        """
        held = VillageStock(gold=1, elixir=1, dark=1)
        run = self._runner()
        put_back: list[bool] = []
        with (
            patch.object(shared.time, "sleep"),
            patch.object(run, "_frame", return_value=b""),
            patch.object(shared, "idle_disconnected", return_value=False),
            patch.object(shared, "loading_screen", return_value=False),
            patch.object(shared, "game_dialog", return_value=None),
            patch.object(shared, "current_world", return_value="day"),
            patch.object(
                shared, "read_stock", side_effect=lambda _png: held if put_back else None
            ),
            patch.object(
                shared.GameRunner, "_settle_zoom", side_effect=lambda _world: put_back.append(True)
            ) as settle,
            patch.object(AdbController, "back") as back,
        ):
            assert run._home() == held
        assert settle.call_count == 1
        assert back.call_count == 0

    def test_a_village_current_world_misses_still_settles_the_zoom(self) -> None:
        """Widening the test, not swapping it: the storages catch what the buttons drop.

        A storage tooltip left open hangs over the corner's + buttons, which
        `current_world` answers None for. Gated on `current_world` alone, such
        a frame hands its caller a stock
        with the camera never put back — and every caller reads a returned
        stock as the measured coordinates being valid now.

        The settle still runs and still runs once. What it does on this branch
        is the scale alone, which is the next test.
        """
        held = VillageStock(gold=1, elixir=1, dark=1)
        run = self._runner()
        with (
            patch.object(shared.time, "sleep"),
            patch.object(run, "_frame", return_value=b""),
            patch.object(shared, "idle_disconnected", return_value=False),
            patch.object(shared, "loading_screen", return_value=False),
            patch.object(shared, "game_dialog", return_value=None),
            patch.object(shared, "current_world", return_value=None),
            patch.object(shared, "read_stock", return_value=held),
            patch.object(shared.GameRunner, "_settle_zoom") as settle,
            patch.object(AdbController, "back") as back,
        ):
            assert run._home() == held
            # Still once a run: the second call is the same loop going on.
            assert run._home() == held
        assert settle.call_count == 1
        assert back.call_count == 0
        assert settle.call_args.args == (None,)

    def test_a_village_nobody_could_place_is_zoomed_out_but_not_parked(self) -> None:
        """The two maps clamp in opposite corners, so a park has to be told which.

        This is the one branch that gets here without a world: the plate row
        answered None and `read_stock` is the only village test left — and that
        is the reader which provably cannot tell the two villages apart, since
        the builder base's gems bar travels as a dark elixir row. Picking a side
        would run that village's camera away from the one corner its boat and
        its 聖水車 are moored at.

        The pinch still goes, because it needs no village: zooming out past the
        far limit does nothing, which is what makes it safe to send blind.
        """
        held = VillageStock(gold=1, elixir=1, dark=1)
        run = self._runner()
        with (
            patch.object(shared.time, "sleep"),
            patch.object(run, "_frame", return_value=b""),
            patch.object(shared, "idle_disconnected", return_value=False),
            patch.object(shared, "loading_screen", return_value=False),
            patch.object(shared, "game_dialog", return_value=None),
            patch.object(shared, "current_world", return_value=None),
            patch.object(shared, "read_stock", return_value=held),
            patch.object(shared, "park_camera") as parked,
            patch.object(AdbController, "zoom") as zoomed,
            patch.object(AdbController, "back") as back,
        ):
            assert run._home() == held
        parked.assert_not_called()
        assert zoomed.call_count == 1
        assert back.call_count == 0

    def test_the_gems_bar_is_why_the_storages_cannot_name_the_village(self) -> None:
        """The premise, off real pixels rather than prose.

        The builder base carries one + button, so covering it leaves a frame
        `current_world` will not read — while `read_stock` answers straight
        through it, the gems bar arriving as a dark elixir row. The home village
        needs to lose both of its buttons to get there, which is what makes the
        builder base the exposed one.

        Painted here rather than committed: it is a synthetic frame, and
        `tests/frames/` holds real screens whose pixel values are the
        measurement.
        """
        hidden = _covered((FRAMES / "hud_night.png").read_bytes(), NIGHT_GEMS_PLUS)
        assert current_world(hidden) is None
        held = read_stock(hidden)
        assert held is not None
        assert held.dark == 5_708

    def _walked(self, run: shared.GameRunner, seen: list[str]) -> tuple[bool, int]:
        """Walk `_home` over these worlds, the storages reading whenever it looks.

        Hands back whether a village came back, and how many taps and swipes
        the walk made: a crossing is a drag to the map corner and a tap on the
        boat, so either one says this sailed.
        """
        with (
            patch.object(shared.time, "sleep"),
            patch.object(run, "_frame", return_value=b""),
            patch.object(shared, "idle_disconnected", return_value=False),
            patch.object(shared, "loading_screen", return_value=False),
            patch.object(shared, "game_dialog", return_value=None),
            patch.object(shared, "current_world", side_effect=seen * shared.HOME_TRIES),
            patch.object(
                shared, "read_stock", return_value=VillageStock(gold=1, elixir=1, dark=1)
            ),
            patch.object(shared.GameRunner, "_settle_zoom"),
            patch.object(AdbController, "swipe") as swiped,
            patch.object(AdbController, "tap") as tapped,
        ):
            run._settled = True
            found = run._home() is not None
        return found, swiped.call_count + tapped.call_count

    def test_the_builder_base_is_reported_rather_than_sailed_from(self) -> None:
        """No command sails on its own; crossing is `ai_coc world --day` / `--night`.

        This used to cross, which moved the game to the other village under five
        commands without any of them saying so. Now the run ends on a name its
        report can carry, and the game stays where it was.
        """
        run = self._runner()
        found, moved = self._walked(run, ["night"])
        assert not found
        assert moved == 0
        assert run._lost() == "on_night"

    def test_one_builder_base_reading_is_not_enough_to_end_a_run(self) -> None:
        """A single frame read as the other village costs a capture, not the run."""
        run = self._runner()
        found, moved = self._walked(run, ["night", "day"])
        assert found
        assert moved == 0
        assert run._lost() == "no_village"

    def test_every_home_village_command_names_the_builder_base(self) -> None:
        """Both entry points share `_home`, and each carries the reason into its own report."""
        where = {
            "adb": AdbController(endpoint=AdbEndpoint(port=16384)),
            "display": DisplayTarget(logical_id="1", physical_id="2"),
        }
        entries = [UpkeepRunner(**where).collect, ClanRunner(**where).donate]
        with (
            patch.object(shared.time, "sleep"),
            patch.object(shared.ScreenRunner, "_frame", return_value=b""),
            patch.object(shared, "idle_disconnected", return_value=False),
            patch.object(shared, "loading_screen", return_value=False),
            patch.object(shared, "game_dialog", return_value=None),
            patch.object(shared, "current_world", return_value="night"),
        ):
            for entry in entries:
                assert entry().outcome == "on_night", entry

    def test_a_restart_puts_the_launch_patience_back(self) -> None:
        """The one branch that stops `back` being pressed at a game that is cold again.

        A loop that waits minutes on barracks meets the idle-disconnect dialog
        sooner or later, and the answer to it is a restart — so the frames right
        after one are a launch, whatever this runner had already seen.
        """
        held = VillageStock(gold=1, elixir=1, dark=1)
        run = self._runner()
        assert self._backs(run, [held]) == 0
        with (
            patch.object(shared.time, "sleep"),
            patch.object(run, "_frame", return_value=b""),
            # Dropped on the first frame, then a launch nothing may press at.
            # The restart puts the camera back on the list of things this run
            # has not done yet, so the village that finally reads is a frame
            # later than the one that named it.
            patch.object(
                shared, "idle_disconnected", side_effect=[True, False, False, False, False]
            ),
            patch.object(shared, "session_taken", return_value=False),
            patch.object(shared, "loading_screen", return_value=False),
            patch.object(shared, "game_dialog", return_value=None),
            patch.object(shared, "read_stock", side_effect=[None, None, held]),
            patch.object(shared, "current_world", side_effect=[None, None, "day", "day"]),
            patch.object(shared, "relogin", return_value=run.display),
            patch.object(shared.GameRunner, "_settle_zoom") as settle,
            patch.object(AdbController, "back") as back,
        ):
            run._home()
        assert back.call_count == 0
        # The camera is on that list too: a restarted game does not come back
        # at the zoom everything was measured at, and the run above had
        # already settled it once.
        assert settle.call_count == 1

    def test_another_devices_session_is_left_to_it(self) -> None:
        """The restart that answers the other dropped sessions would log the player out."""
        run = self._runner()
        with (
            patch.object(run, "_frame", return_value=b""),
            patch.object(shared, "idle_disconnected", return_value=True),
            patch.object(shared, "session_taken", return_value=True),
            patch.object(shared, "relogin") as restarted,
            patch.object(AdbController, "back") as back,
            patch.object(AdbController, "tap") as tapped,
            pytest.raises(SessionTakenError),
        ):
            run._home()
        restarted.assert_not_called()
        back.assert_not_called()
        tapped.assert_not_called()


class HomeHudTests(unittest.TestCase):
    """The village's own overlay, masked down to what is read off it."""

    def test_the_boat_marker_is_found_on_every_frame_that_carries_one_and_no_other(self) -> None:
        """The same marker on the jungle and on a bought dark stone scenery.

        Every other patch of its water's blue on a committed frame covers at
        most 0.02 of the square above it with the plate's colour, against 0.15
        for the marker on all of these.
        """
        carrying = {
            "day_shield_first_number_fused.png",
            "day_shield_rim_bare.png",
            "day_village_shield.png",
            "home_builders_busy.png",
            "home_marker_over_bars.png",
            "home_marker_past_dark_edge.png",
            "home_markers_pale_plate.png",
            "stock_plate_scrap_leading.png",
            "stock_plates_behind_bars.png",
            "stock_plates_behind_bars_bought.png",
            "stock_white_behind_dark_bar.png",
            "wall_menu_elixir_only.png",
            "hud_day_lab_panel.png",
            "helper_panel_plate.png",
            "hud_day_shield_split.png",
            "hud_tip_day_gold_pale.png",
            "hud_tip_day_elixir_pale.png",
            "hud_tip_day_dark_pale.png",
            "hud_day_shield_minutes.png",
            "daily_stars_none.png",
            "daily_stars_four.png",
            "world_day_boat_marker.png",
            "world_day_occluded.png",
            "world_day_shield_only.png",
            "ore_tab.png",
            "ore_tab_after.png",
            "ore_cap_shiny.png",
            "ore_cap_glowy.png",
            "ore_cap_starry.png",
        }
        found = {
            frame.name
            for frame in FRAMES.glob("*.png")
            if Image.open(frame).size == (1600, 900) and boat_marker(frame.read_bytes())
        }
        assert found == carrying

    def test_the_marker_is_tapped_in_its_middle(self) -> None:
        """Measured live: a tap here, on the bought scenery one pinch in, sailed."""
        assert boat_marker((FRAMES / "world_day_boat_marker.png").read_bytes()) == (579, 441)

    def test_a_bought_scenery_far_zoom_draws_no_marker(self) -> None:
        """The boat is on screen and the game draws nothing over it, nor over any collector."""
        frame = (FRAMES / "world_day_marker_hidden.png").read_bytes()
        assert boat_marker(frame) is None

    def test_collector_markers_are_found_by_size_not_by_what_they_stand_on(self) -> None:
        """Colour alone answers the storage bars, the shop button and a spell factory.

        A collector is repainted at every level and sits wherever the player put
        it, so nothing here looks at one — only at the marker floated above it,
        which is the same pixels on every village.
        """
        markers = collect_bubbles((FRAMES / "home_markers.png").read_bytes())
        assert len(markers) == 8
        assert {marker.resource for marker in markers} == {"gold", "elixir"}
        # Every one on the collectors, none on the storage bars carrying the very
        # same icons a few hundred pixels to the right.
        assert all(940 <= x <= 1420 and 180 <= y <= 470 for x, y in (m.point for m in markers))

    def test_a_dark_marker_on_the_pale_plate_is_found_too(self) -> None:
        """The plate a dark marker worth tapping sits on, the one every other bubble uses here.

        Its icon is nearly black and cannot be found the way gold and elixir
        are, so it is found by that plate. On this frame a dark icon standing on
        it matches 0.42 to 0.51 of its own ring against at most 0.03 for the
        twelve other dark shapes the village offers.
        """
        markers = collect_bubbles((FRAMES / "home_markers_pale_plate.png").read_bytes())
        assert [marker.resource for marker in markers].count("dark") == 3
        assert len(markers) == 5

    def test_a_marker_on_the_orange_plate_is_over_a_full_storage(self) -> None:
        """A tap there collects nothing, so it is left alone, whatever the resource.

        This frame's three dark markers and this one's seven gold ones are all
        orange; the elixir markers beside them are pale, and are what is left.
        """
        markers = collect_bubbles((FRAMES / "home_markers.png").read_bytes())
        assert "dark" not in {marker.resource for marker in markers}
        markers = collect_bubbles((FRAMES / "home_builders_busy.png").read_bytes())
        assert {marker.resource for marker in markers} == {"elixir"}
        assert len(markers) == 5

    def test_dark_markers_are_found_when_every_other_marker_is_orange(self) -> None:
        """Full gold and elixir storages leave no pale plate on the frame to learn from.

        The pale plate is written down as well, so the three dark markers on it
        are found; every gold and elixir marker here is orange, and each used
        to come back with a dark one beside it, read off its own orange plate.
        """
        markers = collect_bubbles((FRAMES / "home_markers_lit_orange.png").read_bytes())
        assert [(marker.resource, marker.point) for marker in markers] == [
            ("dark", (364, 386)),
            ("dark", (338, 446)),
            ("dark", (338, 545)),
        ]

    def test_a_boulder_in_the_foliage_is_not_a_dark_marker(self) -> None:
        """The floor the share line sits above, on the frame that sets it.

        A grey boulder in dark foliage: the pale stone is close enough to the
        pale plate and the shadow beside it is the icon-shaped patch, which
        together score 0.192 — the highest anything that is not a marker reaches
        over every committed frame, against 0.570 for the poorest real one. A
        first pass put the line at 0.20 and cleared this by 0.008, having
        measured only the two frames the change was written from.
        """
        markers = collect_bubbles((FRAMES / "home_marker_over_bars.png").read_bytes())
        assert not [marker for marker in markers if marker.resource == "dark"]

    def test_the_counters_are_split_on_their_slash(self) -> None:
        """Idle over total, bottom right on both villages; the slash matches no digit.

        The builder base's lone 1 lands 23 from its template, which the old
        plates' tolerance of 19 would have dropped, reading 0/1 as 0.
        """
        day = (FRAMES / "hud_day.png").read_bytes()
        night = (FRAMES / "hud_night.png").read_bytes()
        assert (plate_count(day, "builder"), plate_count(day, "lab")) == ((0, 6), (0, 2))
        assert (plate_count(night, "builder"), plate_count(night, "lab")) == ((0, 3), (0, 1))
        assert free_builders(day) == (0, 6)

    def test_a_frame_with_no_village_on_it_has_no_builders(self) -> None:
        """The build panel covers the counters, and a battle draws none."""
        for name in ("wall_spend_dialog.png", "hud_scout.png", "hud_day_build_panel.png"):
            assert free_builders((FRAMES / name).read_bytes()) is None, name

    def test_the_build_panel_is_found_by_its_x_and_its_title_bar(self) -> None:
        panels = {
            "hud_day_build_panel.png",
            "hud_day_build_panel_apprentice.png",
            "hud_day_lab_panel.png",
            "helper_panel_plate.png",
            "hud_night_build_panel.png",
            "night_menu_finishing.png",
            "night_wall_menu.png",
            "night_wall_batch.png",
            "night_wall_menu_one_row.png",
            "night_wall_batch_one_row.png",
            "night_wall_row.png",
            "home_wall_batch.png",
            "home_wall_batch_warm_edges.png",
            "home_wall_batch_gold_only.png",
            "ore_tab.png",
            "ore_tab_after.png",
            "ore_cap_shiny.png",
            "ore_cap_glowy.png",
            "ore_cap_starry.png",
        }
        for path in sorted(FRAMES.glob("*.png")):
            try:
                found = build_panel_open(path.read_bytes())
            except ValueError:
                continue  # a fixture masked to another size, not a screen
            assert found == (path.name in panels), path.name

    def test_the_shield_bar_saying_no_shield_is_read_as_none_up(self) -> None:
        """無 falls into three or four spans depending on what shows through the bar."""
        for name in ("hud_day.png", "hud_day_shield_split.png"):
            assert shield_state((FRAMES / name).read_bytes()) == ShieldState(), name

    def test_a_shield_that_is_up_reads_its_countdown(self) -> None:
        """5小時 36分鐘, in the bars' font, where the panel's unit templates
        cannot tell 小時 from 分鐘.
        """
        shield = shield_state((FRAMES / "hud_day_shield_up.png").read_bytes())
        assert shield == ShieldState(remaining=5 * 3600 + 36 * 60)

    def test_a_unit_whose_edge_the_background_hides_is_still_read(self) -> None:
        """45分鐘 59秒 over blue, which takes the foot of 分, and 6小時 32分鐘."""
        for name, remaining in (
            ("hud_day_shield_minutes.png", 45 * 60 + 59),
            ("daily_stars_four.png", 6 * 3600 + 32 * 60),
        ):
            shield = shield_state((FRAMES / name).read_bytes())
            assert shield == ShieldState(remaining=remaining), name

    def test_a_two_digit_hour_is_read_whole(self) -> None:
        """The countdown is right-aligned, so 14小時 reaches further left than 5小時.

        Built from the fixture: its 5 is painted over with the bar beside it, and
        a 1 and a 4 cut from `hud_day.png`'s gold bar are laid where the game
        would draw them, ending 2 px before 小 as the 5 did.
        """
        shield = Image.open(FRAMES / "hud_day_shield_up.png").convert("RGB")
        gold = Image.open(FRAMES / "hud_day.png").convert("RGB")
        strip = shield.crop((1376, 280, 1382, 312))
        for x in (1371, 1377, 1383, 1389, 1394):
            shield.paste(strip, (x, 280))
        for (left, right), x in (((1407, 1414), 1373), ((1463, 1479), 1382)):
            digit = gold.crop((left, 30, right, 62))
            shield.paste(
                digit, (x, 280), digit.convert("L").point(lambda v: 255 if v > 150 else 0)
            )
        out = io.BytesIO()
        shield.save(out, format="PNG")
        assert shield_state(out.getvalue()) == ShieldState(remaining=14 * 3600 + 36 * 60)

    def test_the_shield_bar_is_only_read_where_its_button_is(self) -> None:
        """The builder base has none, and a cover over the corner is no evidence of 無."""
        for name in ("hud_night.png", "hud_day_build_panel.png", "hud_scout.png"):
            assert shield_state((FRAMES / name).read_bytes()) is None, name

    def test_the_days_stars_are_counted_off_their_row_and_off_nothing_else(self) -> None:
        """A frame without the row is None, never 0: the older home villages, the
        dark plate with grey stars before the restyle, and the builder base's `0/9`.
        """
        rows = {
            "hud_day_shield_minutes.png": 5,
            "daily_stars_none.png": 0,
            "daily_stars_four.png": 4,
            "hud_tip_day_elixir_pale.png": 5,
            "hud_tip_day_gold_pale.png": 5,
        }
        for path in sorted(FRAMES.glob("*.png")):
            try:
                found = daily_stars(path.read_bytes())
            except ValueError:
                continue  # a fixture masked to another size, not a screen
            assert found == rows.get(path.name), path.name

    def _stars(self, frame: Image.Image) -> int | None:
        out = io.BytesIO()
        frame.save(out, format="PNG")
        return daily_stars(out.getvalue())

    def test_a_row_part_won_is_counted_star_by_star(self) -> None:
        """One to three have never been recorded, so they are built from the two
        real rows, a won cell laid over the empty one at a time.
        """
        won = Image.open(FRAMES / "daily_stars_four.png").convert("RGB")
        row = Image.open(FRAMES / "daily_stars_none.png").convert("RGB")
        for count, (left, right) in enumerate(((28, 58), (58, 90), (90, 120)), 1):
            row.paste(won.crop((left, 676, right, 716)), (left, 676))
            assert self._stars(row) == count

    def test_a_row_with_something_over_one_star_is_not_counted(self) -> None:
        row = Image.open(FRAMES / "daily_stars_four.png").convert("RGB")
        row.paste((200, 40, 40), (160, 680, 176, 700))
        assert self._stars(row) is None


class StarsResetTests(unittest.TestCase):
    """下次獎勵倒計時 on the home village's attack menu, there only once all five stars are won."""

    MENU = FRAMES / "attack_menu_stars_reset.png"

    def _menu(self, *patches: tuple[Image.Image, tuple[int, int]]) -> int | None:
        menu = Image.open(self.MENU).convert("RGB")
        for patched, at in patches:
            menu.paste(patched, at)
        out = io.BytesIO()
        menu.save(out, format="PNG")
        return stars_reset_in(out.getvalue())

    def test_every_recorded_countdown_reads(self) -> None:
        """Each file is the menu's own row, named for what it says."""
        rows = sorted((FRAMES / "stars_reset").glob("*.png"))
        assert set("0123456789") == set("".join(path.stem for path in rows)) - {"h", "m"}
        for path in rows:
            hours, minutes = path.stem.rstrip("m").split("h")
            row = Image.open(path).convert("RGB")
            assert self._menu((row, RESET_BOX[:2])) == int(hours) * 3600 + int(minutes) * 60, path

    def test_under_an_hour_it_reads_the_minutes(self) -> None:
        """Not recorded: 22小時 taken off 22小時 19分鐘, as the units' ladder writes it."""
        left, top, right, bottom = RESET_BOX
        menu = Image.open(self.MENU).convert("RGB")
        minutes = menu.crop((left + 70, top, right, bottom))
        blank = Image.new("RGB", (right - left, bottom - top), (70, 45, 38))
        blank.paste(minutes, (3, 0))
        assert self._menu((blank, (left, top))) == 19 * 60

    def test_a_countdown_with_something_over_it_is_not_guessed(self) -> None:
        left, top = RESET_BOX[:2]
        assert (
            self._menu((Image.new("RGB", (8, 6), (255, 255, 255)), (left + 80, top + 8))) is None
        )

    def test_no_other_frame_reads_as_one(self) -> None:
        for path in sorted(FRAMES.glob("*.png")):
            try:
                found = stars_reset_in(path.read_bytes())
            except ValueError:
                continue  # a fixture masked to another size, not a screen
            assert (found is not None) == (path == self.MENU), path.name


class BuildingUpgradeTests(unittest.TestCase):
    """Menus for the buildings that are not walls."""

    def test_an_eight_figure_price_is_drawn_too_short_for_the_loot_panel_floor(self) -> None:
        """A price is shrunk to fit its button, so how tall a digit is depends on
        how many of them there are: five figures are drawn 16 px tall, seven 13
        to 14, and eight 12 — of which the digits with no ascender are 11. At the
        loot panel's floor those drop out one at a time and whatever survives is
        reported as the price, which had 英雄殿堂's own 10 400 000 reading as 14
        and left the old upgrade loop unable to see any eight-figure upgrade at all.
        """
        assert _menu_prices("hero_hall_menu.png", 975) == [10_400_000]

    def test_a_price_the_reader_only_half_resolved_is_not_a_shorter_price(self) -> None:
        """`PRICE_TOLERANCE` was defined and never passed, so a row this reader
        got partway through came back as whatever survived rather than as
        nothing — which is how 10 400 000 was reported as 14. A truncated price
        is the dangerous kind of wrong: one that keeps seven of its eight digits
        still clears `MIN_PRICE` and gets spent against.
        """
        # Ink shaped like no digit at all. Without a tolerance the reader still
        # names its nearest template and hands the number back; the real ones
        # this rejects are patches of village that read as a stray 1.
        mask = [
            [(x + y) % 2 == 0 and 4 <= x < 18 and 6 <= y < 24 for x in range(40)]
            for y in range(30)
        ]
        assert digits_from(mask) == 0
        assert digits_from(mask, PRICE_TOLERANCE) is None

    def test_the_upgrade_sheet_is_told_from_grass_by_the_storage_bars(self) -> None:
        """A building confirms on a full-screen sheet whose 確認 is green — and so
        is a village, all over. What separates them is that the sheet covers the
        storage bars and a village does not.
        """
        assert upgrade_sheet((FRAMES / "hud_day.png").read_bytes()) is None
        # From before the 2026-10 overhaul, so read with the bars where they were.
        _at_legacy_geometry(self)
        assert upgrade_sheet((FRAMES / "upgrade_sheet.png").read_bytes()) == (1121, 783)
        assert upgrade_sheet((FRAMES / "home_markers.png").read_bytes()) is None
        assert upgrade_sheet((FRAMES / "menu_with_gem_plate.png").read_bytes()) is None

    def test_a_heros_sheet_confirms_where_a_buildings_does(self) -> None:
        """A hero's sheet is a different screen, so that its 確認 lands inside the
        span `upgrade_sheet` searches is a measurement rather than a given.
        """
        sheet = (FRAMES / "hero_upgrade_sheet.png").read_bytes()
        assert upgrade_sheet(sheet) == (1121, 783)


class PinchTests(unittest.TestCase):
    """The two-finger gesture, which `input` cannot express at all."""

    def _events(self) -> list[tuple[int, int, int]]:
        return pinch_events(
            ((500, 450), (760, 450)),
            ((1100, 450), (840, 450)),
            TouchNode(swapped=True, pressure=False),
            steps=2,
        )

    def test_the_gesture_carries_btn_touch(self) -> None:
        """Without it the whole thing is accepted, reported, and ignored — which
        is what a first attempt looked like, several times over, on all three of
        the device nodes MuMu publishes.
        """
        events = self._events()
        assert (EV_KEY, BTN_TOUCH, 1) in events
        assert (EV_KEY, BTN_TOUCH, 0) in events

    def test_a_point_on_ldplayers_node_goes_down_as_it_is(self) -> None:
        """LDPlayer's node reports x to 1600 and y to 900, the screen's own axes."""
        events = pinch_events(
            ((500, 450), (760, 450)),
            ((1100, 450), (840, 450)),
            TouchNode(swapped=False, pressure=True),
            steps=2,
        )
        assert (EV_ABS, ABS_MT_POSITION_X, 500) in events
        assert (EV_ABS, ABS_MT_POSITION_Y, 450) in events

    def test_a_point_goes_down_with_its_axes_swapped(self) -> None:
        """The device reports x to 900 and y to 1600 against a 1600x900 screen,
        so a screen point goes down as (y, x). Measured by tapping (430, 990)
        through this path and watching the building at screen (990, 430) open.
        """
        events = self._events()
        # The first finger starts at screen (500, 450): x carries 450, y carries 500.
        assert (EV_ABS, ABS_MT_POSITION_X, 450) in events
        assert (EV_ABS, ABS_MT_POSITION_Y, 500) in events

    def test_every_finger_is_lifted_by_id(self) -> None:
        """A tracking id left live holds the touch down, and the next gesture
        then reads as one finger moving rather than two.
        """
        assert self._events().count((EV_ABS, ABS_MT_TRACKING_ID, -1)) == 2

    def test_the_move_is_broken_into_steps(self) -> None:
        """One jump from start to end reads as a teleport and the game keeps the
        scale it started at.
        """
        assert self._events().count((EV_SYN, SYN_REPORT, 0)) == 4


class ClanTests(unittest.TestCase):
    """The clan chat, and the panel a donation request opens."""

    def test_a_friendly_challenge_is_not_a_donation_request(self) -> None:
        """偵察 is the same green at a larger size — measured 5154 px against
        增援's 4754 — so "the biggest green" opens somebody's village instead.
        The challenge is the one with 進攻 in red on its row.
        """
        frame = (FRAMES / "clan_request_and_challenge.png").read_bytes()
        assert reinforce_button(frame) == (477, 440)

    def test_a_village_is_not_a_chat_full_of_green_buttons(self) -> None:
        assert reinforce_button((FRAMES / "home_markers.png").read_bytes()) is None

    def test_the_donation_panel_is_read_from_its_own_top(self) -> None:
        """It floats: it is drawn against the request card that opened it, so the
        same panel sat 57 px further down on one live run than the other. Fixed
        rows would have read the cards off the gap above them.
        """
        low = (FRAMES / "clan_donate_low.png").read_bytes()
        high = (FRAMES / "clan_donate_high.png").read_bytes()
        assert panel_top(low) == 166
        assert panel_top(high) == 109
        assert len(donatable_cards(low)) == 10
        assert len(donatable_cards(high)) == 14

    def test_a_greyed_card_is_not_offered(self) -> None:
        """Four of the fourteen are greyscale on one frame and none on the other,
        which is what a card the village cannot give looks like.
        """
        assert len(donatable_cards((FRAMES / "clan_donate_low.png").read_bytes())) == 10
        assert donatable_cards((FRAMES / "home_markers.png").read_bytes()) == []


class UpgradeSheetOfferTests(unittest.TestCase):
    """What `confirm` reads before it presses, on the sheets the build panel opens."""

    def test_each_sheet_reads_the_price_and_the_resource_on_its_button(self) -> None:
        for name, price, resource in (
            ("sheet_hero_dark.png", 10800, "dark"),
            ("sheet_pet_dark.png", 32000, "dark"),
            ("sheet_building_elixir.png", 14400000, "elixir"),
            ("sheet_building_gold.png", 6800000, "gold"),
            ("hero_upgrade_sheet.png", 56000, "dark"),
            # A squad's research, a green banner standing above its button.
            ("sheet_squad_elixir.png", 25600000, "elixir"),
            # Its 1 28 from its template.
            ("sheet_hero_dark_100000.png", 100000, "dark"),
            # A half-price event's lime digits.
            ("sheet_hero_dark_lime.png", 26100, "dark"),
            ("night_sheet_gold.png", 2000000, "gold"),
            ("night_sheet_elixir.png", 4000, "elixir"),
            ("night_sheet_red.png", 2560000, "elixir"),
            ("night_sheet_wall.png", 800000, "elixir"),
            # Its leading 1 drawn 2 px left of where the price box began.
            ("night_sheet_1200000.png", 1200000, "elixir"),
            # A builder base hero's, its button bottom right.
            ("night_sheet_hero.png", 2240000, "elixir"),
            # Shrunk before it was read, its digits came 28 off their templates.
            ("night_sheet_hero_2400000.png", 2400000, "elixir"),
            # Shrunk, its sixth digit came nearer 8 than 0 and it read 3 120 080.
            ("night_sheet_hero_3120000.png", 3120000, "elixir"),
            # Its leading 3 drawn 5 px left of where the price box began.
            ("night_sheet_hero_3520000.png", 3520000, "elixir"),
            # A builder base research's, its button further left and up than a hero's.
            ("night_sheet_lab.png", 3440000, "elixir"),
            # The same sheet a pixel off, its digits 30 from their templates when shrunk.
            ("night_sheet_lab_2.png", 3440000, "elixir"),
            # A research sheet drawn 4 px lower, its X's highlight over the old box.
            ("night_sheet_lab_low.png", 1360000, "elixir"),
        ):
            offer = sheet_offer((FRAMES / name).read_bytes())
            assert offer is not None, name
            assert (offer.price, offer.resource) == (price, resource), name
            # The resource button, not a magic item's 確認 beside it.
            assert offer.point in {
                (1121, 783),
                (1121, 788),
                (805, 789),
                (805, 790),
                (1226, 794),
                (1226, 796),
                (1228, 794),
                (1229, 797),
                (1196, 782),
                (1199, 783),
            }, name
            assert offer.affordable == (name != "night_sheet_red.png"), name

    def test_a_running_upgrades_gem_button_is_no_offer(self) -> None:
        """立即完成 sits in 確認's place; reading it as a price is the tap `confirm` refuses."""
        png = (FRAMES / "sheet_running_gems.png").read_bytes()
        assert sheet_open(png)
        assert sheet_offer(png) is None

    def test_only_the_sheets_read_as_one_and_only_their_buttons_as_offers(self) -> None:
        """`upgrade_sheet` alone answers on 40 of these frames; the X is what narrows it."""
        sheets = {
            "hero_upgrade_sheet.png",
            "sheet_building_elixir.png",
            "sheet_building_gold.png",
            "sheet_hero_dark.png",
            "sheet_hero_dark_100000.png",
            "sheet_hero_dark_lime.png",
            "sheet_pet_dark.png",
            "sheet_running_gems.png",
            "sheet_running_book.png",
            "sheet_running_research.png",
            "sheet_running_after_confirm.png",
            "sheet_squad_elixir.png",
            "sheet_squad_running.png",
            "night_sheet_gold.png",
            "night_sheet_elixir.png",
            "night_sheet_red.png",
            "night_sheet_wall.png",
            "night_sheet_1200000.png",
            "night_sheet_hero.png",
            "night_sheet_hero_2400000.png",
            "night_sheet_hero_3120000.png",
            "night_sheet_hero_3520000.png",
            "night_sheet_lab.png",
            "night_sheet_lab_2.png",
            "night_sheet_lab_low.png",
        }
        opened = {path.name for path in FRAMES.glob("*.png") if sheet_open(path.read_bytes())}
        # The Helper Hut's stop dialog stands over the hut, whose X is a sheet's
        # and whose green its 確認, and so does the Prospector's window while
        # 轉換 is green: `tap` takes only that X, and nothing prices it.
        assert opened == sheets | {
            "helper_stop_dialog.png",
            "prospector_window.png",
            "prospector_glowy_shiny.png",
        }
        offered = {path.name for path in FRAMES.glob("*.png") if sheet_offer(path.read_bytes())}
        assert offered == sheets - {
            "sheet_running_gems.png",
            "sheet_running_book.png",
            "sheet_running_research.png",
            "sheet_running_after_confirm.png",
            "sheet_squad_running.png",
        }

    def test_the_button_is_the_green_its_price_lies_on_not_a_bigger_banner(self) -> None:
        """A squad's sheet draws a green banner above 確認, wider than the button."""
        offer = sheet_offer((FRAMES / "sheet_squad_elixir.png").read_bytes())
        assert offer is not None
        # The button's green spans y 734 to 833; the banner's ends at y 719.
        assert 734 <= offer.point[1] <= 833

    def test_green_that_lies_only_off_the_price_is_a_sheet_with_no_offer(self) -> None:
        """Its button greyed, a squad's sheet still shows its banner: a sheet, with nothing priced."""
        image = Image.open(FRAMES / "sheet_squad_elixir.png").convert("RGB")
        box = (990, 728, 1252, 842)
        button = image.crop(box)
        button.putdata([
            (150, 150, 150) if r <= 210 and g >= 150 and b <= 140 else (r, g, b)
            for r, g, b in button.getdata()
        ])
        image.paste(button, box)
        out = io.BytesIO()
        image.save(out, format="PNG")
        assert sheet_open(out.getvalue()) == "day"
        assert sheet_offer(out.getvalue()) is None

    def test_only_a_running_upgrades_sheet_reads_as_one(self) -> None:
        """Told by the gem on its button, never by a price failing to read (#527)."""
        running = {path.name for path in FRAMES.glob("*.png") if sheet_running(path.read_bytes())}
        # The last is what a home research's 確認 left standing.
        assert running == {
            "sheet_running_gems.png",
            "sheet_running_book.png",
            "sheet_running_research.png",
            "sheet_running_after_confirm.png",
            "sheet_squad_running.png",
        }

    def test_a_resource_sheet_whose_price_does_not_read_is_not_running(self) -> None:
        """Taking it for one would report a purchase nothing made."""
        image = Image.open(FRAMES / "sheet_hero_dark.png").convert("RGB")
        image.paste((166, 215, 75), (1000, 765, 1190, 803))
        out = io.BytesIO()
        image.save(out, format="PNG")
        assert sheet_open(out.getvalue()) == "day"
        assert sheet_offer(out.getvalue()) is None
        assert not sheet_running(out.getvalue())

    def test_only_the_labs_running_research_window_reads_as_one(self) -> None:
        """Its greyed-out troop tile once passed for the research sheet's button (#492)."""
        running = {
            path.name for path in FRAMES.glob("*.png") if research_running(path.read_bytes())
        }
        # The second opened from the lab itself, over the village rather than the panel.
        assert running == {"night_lab_researching.png", "night_lab_researching_village.png"}

    def test_a_builder_base_button_no_layout_knows_is_a_sheet_with_no_offer(self) -> None:
        """An unrecorded sheet still keeps a plain tap off its button, and nothing is priced."""
        image = Image.open(FRAMES / "night_sheet_hero.png").convert("RGB")
        image.paste((200, 200, 200), (1340, 740, 1360, 850))
        out = io.BytesIO()
        image.save(out, format="PNG")
        assert sheet_open(out.getvalue()) == "night"
        assert sheet_offer(out.getvalue()) is None

    def test_an_icon_that_is_no_resource_is_no_offer(self) -> None:
        """Painting the drop out leaves a priced button with nothing to say what it costs."""
        image = Image.open(FRAMES / "sheet_hero_dark.png").convert("RGB")
        image.paste((180, 230, 80), (1190, 770, 1245, 830))
        out = io.BytesIO()
        image.save(out, format="PNG")
        assert sheet_offer(out.getvalue()) is None


class PanelWallMenuTests(unittest.TestCase):
    """The wall menu a 城牆 row opens beside the build panel, which `confirm --pay` presses."""

    def test_a_single_wall_and_a_batch_read_both_price_buttons(self) -> None:
        """In two rows, and in the one row the menu stands in 80 px higher."""
        for name, price, gold_affordable, points in (
            ("night_wall_menu.png", 800000, True, ((497, 790), (671, 790))),
            # 1 600 000 against 845 208 gold held: the game writes that one red.
            ("night_wall_batch.png", 1600000, False, ((497, 790), (671, 790))),
            ("night_wall_menu_one_row.png", 800000, True, ((759, 710), (933, 710))),
            ("night_wall_batch_one_row.png", 800000, True, ((672, 710), (846, 710))),
            # The home village's, a batch of eleven, and the same menu eleven seconds
            # later, whose white digits read too thin before their warm edges counted.
            ("home_wall_batch.png", 26400000, True, ((497, 790), (671, 790))),
            ("home_wall_batch_warm_edges.png", 26400000, True, ((497, 790), (671, 790))),
        ):
            menu = panel_wall_menu((FRAMES / name).read_bytes())
            assert menu is not None, name
            assert (menu.gold.price, menu.elixir.price) == (price, price), name
            assert (menu.gold.point, menu.elixir.point) == points, name
            assert (menu.gold.resource, menu.elixir.resource) == ("gold", "elixir"), name
            assert menu.gold.affordable == gold_affordable, name
            assert menu.elixir.affordable, name

    def test_a_price_as_wide_as_its_button_is_read_from_its_first_digit(self) -> None:
        """16 000 000 begins at the button's edge, and only the gold can pay it: the elixir is red."""
        menu = panel_wall_menu((FRAMES / "home_wall_batch_gold_only.png").read_bytes())
        assert menu is not None
        assert (menu.gold.price, menu.elixir.price) == (16000000, 16000000)
        assert (menu.gold.affordable, menu.elixir.affordable) == (True, False)
        assert (menu.gold.point, menu.elixir.point) == ((497, 790), (671, 790))

    def test_no_other_frame_reads_as_one(self) -> None:
        """The row-move mode 整排選取 opens, the batch's dialog and the wall's sheet included."""
        menus = {
            "night_wall_menu.png",
            "night_wall_batch.png",
            "night_wall_menu_one_row.png",
            "night_wall_batch_one_row.png",
            "home_wall_batch.png",
            "home_wall_batch_warm_edges.png",
            "home_wall_batch_gold_only.png",
        }
        for path in sorted(FRAMES.glob("*.png")):
            try:
                found = panel_wall_menu(path.read_bytes())
            except ValueError:
                continue  # a fixture masked to another size, not a screen
            assert (found is not None) == (path.name in menus), path.name

    def test_the_panel_has_to_be_open(self) -> None:
        png = (FRAMES / "night_wall_menu.png").read_bytes()
        with patch.object(building_parser, "build_panel_open", return_value=False):
            assert panel_wall_menu(png) is None

    def test_buttons_off_the_menus_grid_are_no_menu(self) -> None:
        png = (FRAMES / "night_wall_menu.png").read_bytes()
        with patch.object(building_parser, "PANEL_WALL_MIDDLE", 595):
            assert panel_wall_menu(png) is None

    def test_buttons_priced_apart_are_no_menu(self) -> None:
        def priced(_image: object, centre: int, resource: str, rise: int) -> SheetOffer:
            return SheetOffer(
                price=800000 if resource == "gold" else 1600000,
                resource=resource,
                point=(centre, 790 + rise),
            )

        png = (FRAMES / "night_wall_menu.png").read_bytes()
        with patch.object(building_parser, "_panel_wall_button", side_effect=priced):
            assert panel_wall_menu(png) is None

    def test_a_blue_plate_under_a_price_button_is_no_menu(self) -> None:
        """A magic item's button: painted blue at the plate the reader samples, the pair is refused."""
        image = Image.open(FRAMES / "night_wall_menu.png").convert("RGB")
        image.paste((40, 90, 240), (497 - 62, 760, 497 - 42, 780))
        out = io.BytesIO()
        image.save(out, format="PNG")
        assert panel_wall_menu(out.getvalue()) is None

    def test_a_blue_plate_is_looked_for_at_the_one_rows_height(self) -> None:
        image = Image.open(FRAMES / "night_wall_menu_one_row.png").convert("RGB")
        image.paste((40, 90, 240), (759 - 62, 680, 759 - 42, 700))
        out = io.BytesIO()
        image.save(out, format="PNG")
        assert panel_wall_menu(out.getvalue()) is None

    def test_tap_reads_the_menus_own_buttons_in_either_layout(self) -> None:
        """新增城牆 in one row and 移除城牆 in two were refused off the ordinary row's grid (#439)."""
        for name, point in (
            ("night_wall_batch_one_row.png", (497, 710)),
            ("night_wall_batch_one_row.png", (322, 710)),
            ("night_wall_batch.png", (495, 640)),
            ("night_wall_menu.png", (585, 640)),
        ):
            png = (FRAMES / name).read_bytes()
            assert not building_parser.menu_spends_gems(png, point), (name, point)

    def test_a_blue_plate_in_the_menu_is_still_refused(self) -> None:
        """Painted at the plate corner of a button in each layout's row, its price buttons untouched."""
        for name, box, point in (
            ("night_wall_batch_one_row.png", (498 - 62, 680, 498 - 42, 700), (497, 710)),
            ("night_wall_menu.png", (585 - 62, 605, 585 - 42, 625), (585, 640)),
        ):
            image = Image.open(FRAMES / name).convert("RGB")
            image.paste((40, 90, 240), box)
            out = io.BytesIO()
            image.save(out, format="PNG")
            assert panel_wall_menu(out.getvalue()) is not None, name
            assert building_parser.menu_spends_gems(out.getvalue(), point), name


class RewardChestTests(unittest.TestCase):
    """The chest the game raises after some battles, read by its tools or its untouched 跳過."""

    def test_the_unused_hammers_are_counted(self) -> None:
        for name, left in (
            ("reward_chest_four.png", 4),
            ("reward_chest_one.png", 1),
            ("reward_chest_prize.png", 1),
        ):
            assert reward_chest((FRAMES / name).read_bytes()) == left, name

    def test_the_unused_rolling_pins_are_counted_and_a_reward_is_one(self) -> None:
        """跳過 came 30 s late over the star bonus's box, so the pins do not wait for it."""
        for name, left in (
            ("reward_chest_pins.png", 4),
            ("reward_chest_pins_tapped.png", 3),
            ("reward_chest_pins_prize.png", 1),
            ("reward_chest_pins_prize_skip.png", 1),
        ):
            assert reward_chest((FRAMES / name).read_bytes()) == left, name

    def test_the_unused_swords_are_counted_and_their_reward_is_one(self) -> None:
        """This chest shows no 跳過, so nothing else says it is up."""
        for name, left in (
            ("reward_chest_swords.png", 3),
            ("reward_chest_swords_one.png", 1),
            ("reward_chest_swords_prize.png", 1),
        ):
            assert reward_chest((FRAMES / name).read_bytes()) == left, name

    def test_a_blade_with_no_hilt_is_no_sword(self) -> None:
        image = Image.open(FRAMES / "reward_chest_swords_one.png").convert("RGB")
        image.paste((40, 27, 14), (890, 787, 930, 820))
        out = io.BytesIO()
        image.save(out, format="PNG")
        assert reward_chest(out.getvalue()) == 0

    def test_the_same_text_off_its_place_is_no_skip_button(self) -> None:
        image = Image.open(FRAMES / "reward_chest_pins.png").convert("RGB")
        text = image.crop((1468, 802, 1514, 828))
        image.paste(image.crop((1420, 802, 1466, 828)), (1468, 802))
        image.paste(text, (1478, 802))
        out = io.BytesIO()
        image.save(out, format="PNG")
        assert not chest_skip(out.getvalue())

    def test_the_same_text_on_a_bright_ground_is_no_skip_button(self) -> None:
        image = Image.open(FRAMES / "reward_chest_pins.png").convert("RGB")
        pixels = image.load()
        for x in range(1455, 1530):
            for y in range(795, 838):
                if min(pixels[x, y]) < 200:
                    pixels[x, y] = (150, 120, 60)
        out = io.BytesIO()
        image.save(out, format="PNG")
        assert not chest_skip(out.getvalue())

    def test_the_screen_changes_when_the_chest_opens_and_not_at_a_tap(self) -> None:
        for before, after, changed in (
            ("reward_chest_four.png", "reward_chest_one.png", False),
            ("reward_chest_one.png", "reward_chest_prize.png", True),
            ("reward_chest_pins.png", "reward_chest_pins_tapped.png", False),
            ("reward_chest_pins_tapped.png", "reward_chest_pins_prize.png", True),
            ("reward_chest_swords.png", "reward_chest_swords_one.png", False),
            ("reward_chest_swords_one.png", "reward_chest_swords_prize.png", True),
        ):
            found = screen_changed((FRAMES / before).read_bytes(), (FRAMES / after).read_bytes())
            assert found == changed, (before, after)

    def test_no_other_frame_reads_as_one(self) -> None:
        """The 4x speed button and the loading screen's badge carry white there, with no handle."""
        chests = {
            "reward_chest_four.png",
            "reward_chest_one.png",
            "reward_chest_prize.png",
            "reward_chest_pins.png",
            "reward_chest_pins_tapped.png",
            "reward_chest_pins_prize.png",
            "reward_chest_pins_prize_skip.png",
            "reward_chest_swords.png",
            "reward_chest_swords_one.png",
            "reward_chest_swords_prize.png",
        }
        for path in sorted(FRAMES.glob("*.png")):
            try:
                found = reward_chest(path.read_bytes())
            except ValueError:
                continue  # a fixture masked to another size, not a screen
            assert bool(found) == (path.name in chests), path.name

    def test_a_head_with_no_handle_under_it_is_no_hammer(self) -> None:
        image = Image.open(FRAMES / "reward_chest_one.png").convert("RGB")
        image.paste((40, 27, 14), (870, 750, 900, 780))
        out = io.BytesIO()
        image.save(out, format="PNG")
        assert reward_chest(out.getvalue()) == 0


class SelectionRowTests(unittest.TestCase):
    """The button row a selected building or wall leaves along the bottom, which `view` will not drag across."""

    def test_only_a_village_with_something_selected_reads_as_one(self) -> None:
        """These village frames with a selection; every other village frame committed without."""
        selected = {
            "view_wall_selected.png",
            "night_clock_selected.png",
            "night_menu_beside_progress_bar.png",
            "night_clock_boosting.png",
            "view_wall_batch_selected.png",
            "menu_upgrading.png",
            "hero_hall_menu_maxed.png",
        }
        villages = 0
        for path in sorted(FRAMES.glob("*.png")):
            png = path.read_bytes()
            try:
                if current_world(png) is None:
                    continue
            except ValueError:
                continue  # a fixture masked to another size, not a screen
            villages += 1
            assert selection_row(png) == (path.name in selected), path.name
        assert villages > len(selected)


def _painted(name: str, colour: tuple[int, int, int], box: tuple[int, int, int, int]) -> bytes:
    """This frame with one box painted over in one colour."""
    image = Image.open(FRAMES / name).convert("RGB")
    image.paste(colour, box)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


class ClockTowerBoostTests(unittest.TestCase):
    """The builder base clock tower's ready marker and the free boost under it."""

    def test_the_ready_marker_floats_over_the_tower(self) -> None:
        assert clock_tower_marker((FRAMES / "night_clock_ready.png").read_bytes()) == (816, 426)

    def test_the_marker_goes_while_the_tower_is_selected(self) -> None:
        assert clock_tower_marker((FRAMES / "night_clock_selected.png").read_bytes()) is None

    def test_neither_half_of_the_marker_alone_is_taken_for_it(self) -> None:
        """A pale patch on khaki without the rim, and the rim without the khaki."""
        for name in (
            "welcome_back.png",  # crossed swords on a beige report
            "clan_donate_low.png",  # a clan chat portrait
            "hud_night.png",  # the small clock on a boosted building's timer
        ):
            with self.subTest(name):
                assert clock_tower_marker((FRAMES / name).read_bytes()) is None

    def test_the_free_boost_is_the_unpriced_button_carrying_the_clock(self) -> None:
        assert free_boost((FRAMES / "night_clock_selected.png").read_bytes()) == (976, 700)

    def test_a_boosting_tower_offers_no_free_boost(self) -> None:
        """Once started, the button turns into the boost's countdown on no plate."""
        assert free_boost((FRAMES / "night_clock_boosting.png").read_bytes()) is None

    def test_a_priced_boost_is_never_offered(self) -> None:
        """The boost out of turn costs gems; a price along its top is enough to refuse it."""
        image = Image.open(FRAMES / "night_clock_selected.png").convert("RGB")
        image.paste(image.crop((730, 630, 870, 653)), (906, 630))
        out = io.BytesIO()
        image.save(out, format="PNG")
        assert free_boost(out.getvalue()) is None

    def test_a_boost_on_a_gem_plate_is_never_offered(self) -> None:
        png = _painted("night_clock_selected.png", (40, 90, 230), (918, 622, 938, 642))
        assert free_boost(png) is None

    def test_the_boost_sheet_is_its_lime_button_under_a_red_x(self) -> None:
        assert boost_sheet((FRAMES / "night_clock_boost_sheet.png").read_bytes()) == (804, 614)

    def test_no_other_committed_frame_reads_as_any_of_them(self) -> None:
        own = {
            clock_tower_marker: "night_clock_ready.png",
            free_boost: "night_clock_selected.png",
            boost_sheet: "night_clock_boost_sheet.png",
        }
        for path in sorted(FRAMES.glob("*.png")):
            if Image.open(path).size != (1600, 900):
                continue
            png = path.read_bytes()
            for reader, name in own.items():
                if path.name != name:
                    with self.subTest(path.name, reader=reader.__name__):
                        assert reader(png) is None


if __name__ == "__main__":
    unittest.main()
