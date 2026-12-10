import copy
from contextlib import nullcontext
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gameplay import ACTOR_SELECTION_ENABLED, COIN_FLIP_RESULT_SCREEN, COIN_FLIP_SCREEN, GameView, state_fingerprint
from pukey_mcp import ProbeError, Win32, play


def widget(name, kind="Button", **fields):
    return {"name": name, "kind": kind, "Visibility": 0, "bIsEnabled": True, **fields}


class FixtureView(GameView):
    def __init__(self, widgets=(), active=None, focus=None, unlocked=None):
        self.pid = 1
        self.objects = {index: item for index, item in enumerate(widgets, 1)}
        self.objects[100] = widget("Menu", active, CurrentComponent=focus)
        self.objects[200] = dict(ActiveWidget=100 if active else None)
        self.selection = 300
        self.selecting = False
        self.fields = {"turn": 2}
        self.cup_board = []
        self.visible_widgets = {}
        self.instances = {"UINavPCComponent": 200, "BCS_ActorSelectionSubsystem": self.selection,
                          "BCS_MainGameSubsystem": 600}
        self.field = lambda address, name: self.objects.get(address, {}).get(name)
        self.engine = SimpleNamespace(
            class_name=lambda address: self.field(address, "kind"),
            object_name=lambda address: self.field(address, "name"),
            fields=lambda _: {"UnlockedSkillItems": SimpleNamespace(kind="ArrayProperty")}
            if unlocked is not None else {},
            array_field=lambda _, name, limit: tuple(unlocked) if name == "UnlockedSkillItems" and unlocked else (),
            number=self.read_flag,
        )
        self.menu_widgets = tuple(range(1, len(widgets) + 1))

    def read_flag(self, address, kind="Q"):
        if address == self.selection + ACTOR_SELECTION_ENABLED and kind == "B":
            return int(self.selecting)
        if address == 400 + 0xC8:
            return 401
        raise AssertionError((address, kind))

    def viewport(self):
        return self.visible_widgets

    def widget_tree(self, root):
        return ((address, self.field(address, "bIsEnabled")) for address in self.menu_widgets
                if self.visible(address))

    def status_fields(self, main):
        return dict(self.fields)

    def cups(self, main, focused_actor):
        return self.cup_board


def cup_state(phase="select_cup", focus=2):
    cups = [dict(id=i, focused=i == focus, enabled=phase == "select_cup", revealed=False, claimed=False,
                 side=side, label=None) for i, side in enumerate(("left", "center", "right"), 1)]
    actions = ["left", "right", "confirm"]
    if phase == "select_cup":
        actions.append("choose")
    state = dict(pid=1, fields={"turn": 2}, phase=phase, actions=actions, cups=cups)
    state["state_id"] = state_fingerprint(state)
    return state


def coin_view():
    view = FixtureView([widget("Button")])
    view.objects.update({
        500: widget("Coin", COIN_FLIP_SCREEN, Button=1, Visibility=4, WidgetTree=510),
        510: dict(RootWidget=511),
        511: widget("Canvas", "CanvasPanel", Visibility=4, Slots=(512,)),
        512: dict(Content=1),
    })
    view.engine.array_field = lambda address, name, limit: view.field(address, name) or ()
    view.widget_tree = GameView.widget_tree.__get__(view)
    view.visible_widgets = {COIN_FLIP_SCREEN: 500}
    return view


class MenuAndPhaseTests(unittest.TestCase):
    def test_help_and_status_proxies_merge_without_merging_matching_cards(self):
        widgets = [widget("查验", Text="查验"), widget("查验", Text="查验"),
                   widget("StatusCheckButton"), widget("HelpButton_DrunkTrick"),
                   widget("StatusCheckNav"), widget("HelpNav_DrunkTrick"),
                   widget("HelpButton"), widget("HelpNav_Coin"),
                   widget("WB_Guide_Button"), widget("HelpNav_ActiveFamTrick")]
        view = FixtureView(widgets, "WB_MainGame_BeforeStart_V2_C", focus=5)
        options = view.menu(100)["options"]
        self.assertEqual([op["label"] for op in options],
                         ["查验", "查验", "查看状态", "醉酒招数说明", "灵魂点数说明", "梵诡说明"])
        self.assertEqual([op["id"] for op in options if op["focused"]], [3])

    def test_catalog_labels_known_cards_and_keeps_the_locked_slot_numbers(self):
        widgets = [widget("WB_TrickList_Card_C", "WB_TrickList_Card_C", NavButton=i + 10) for i in range(1, 11)]
        widgets.extend(widget("NavButton") for _ in range(10))
        view = FixtureView(widgets, "WB_TrickList_C", focus=6, unlocked=(501, 506))
        view.objects[501] = widget("Trick", "BCS_SkillItemDataAsset", SkillItemID=1, ItemName="查验")
        view.objects[506] = widget("Trick", "BCS_SkillItemDataAsset", SkillItemID=6, ItemName="碎杯破局")
        options = view.menu(100)["options"]
        self.assertEqual(len(options), 10)
        self.assertEqual(options[0]["label"], "查验")
        self.assertEqual(options[3], dict(id=4, label="未解锁酒诡 4", enabled=False, focused=False))
        self.assertEqual(options[5], dict(id=6, label="碎杯破局", enabled=True, focused=True))

    def test_target_input_flag_separates_skill_targets_and_animations(self):
        view = FixtureView()
        view.cup_board = cup_state("skill_target")["cups"]
        view.selecting = True
        self.assertEqual(view.snapshot()["phase"], "skill_target")
        view.cup_board[1]["claimed"] = True
        self.assertEqual(view.snapshot()["actions"], [])
        view.selecting = False
        self.assertEqual(view.snapshot()["phase"], "transition")
        self.assertEqual(view.snapshot()["actions"], [])

        view.instances["CBS_ScriptInstance"] = 400
        view.objects[401] = widget("Command", "BCS_ChobiCommand_WaitSelectGlass")
        view.cup_board = cup_state()["cups"]
        self.assertEqual(view.snapshot()["actions"], [])
        view.selecting = True
        self.assertEqual(view.snapshot()["phase"], "select_cup")

    def test_comic_number_is_present_only_for_visible_skip_control(self):
        view = FixtureView([widget("Label", Text="跳过")])
        view.objects[500] = widget("Comic", "WB_ComicEvent_C")
        view.visible_widgets = {"WB_ComicEvent_C": 500}
        state = view.snapshot()
        self.assertEqual(state["menu"]["options"], [dict(id=1, label="跳过", enabled=True, focused=False)])
        self.assertEqual(state["actions"], ["confirm", "choose"])
        view.objects[1]["Visibility"] = 2
        self.assertEqual(view.snapshot()["actions"], ["confirm"])

    def test_coin_action_only_appears_before_the_result_and_when_button_accepts_input(self):
        view = coin_view()
        ready = view.snapshot()
        self.assertEqual(ready["phase"], "coin_flip")
        self.assertEqual(ready["actions"], ["choose"])
        self.assertEqual(ready["menu"]["options"], [dict(id=1, label="抛硬币", enabled=True, focused=False)])
        with patch.dict(view.objects[1], {"RenderOpacity": 0.0}):
            self.assertEqual(view.snapshot()["actions"], ["choose"])
        for field, value in (("Visibility", 3), ("bIsEnabled", False)):
            with self.subTest(field=field), patch.dict(view.objects[1], {field: value}):
                self.assertEqual(view.snapshot()["phase"], "transition")
                self.assertEqual(view.snapshot()["actions"], [])
        view.objects[501] = widget("Result", COIN_FLIP_RESULT_SCREEN)
        view.visible_widgets[COIN_FLIP_RESULT_SCREEN] = 501
        view.objects[200]["ActiveWidget"] = 501
        self.assertEqual(view.snapshot()["phase"], "transition")
        self.assertEqual(view.snapshot()["actions"], [])

    def test_live_coin_button_with_spinning_image_accepts_input(self):
        view = coin_view()
        view.objects[1].update(Visibility=3, Slots=(513,))
        view.objects.update({
            513: dict(Content=514),
            514: widget("WB_PaperFlipbook_C", "WB_PaperFlipbook_C", Visibility=4, WidgetTree=515),
            515: dict(RootWidget=516),
            516: widget("Image_Flipbook", "Image"),
        })

        self.assertEqual(view.snapshot()["phase"], "coin_flip")
        for widget_id, field, value in (
            (1, "bIsEnabled", False), (511, "Visibility", 3), (516, "Visibility", 2),
        ):
            with self.subTest(widget=widget_id, field=field), patch.dict(view.objects[widget_id], {field: value}):
                self.assertEqual(view.snapshot()["actions"], [])

    def test_glass_values_apply_multiplier_only_to_revealed_drinks(self):
        view = FixtureView()
        view.objects.update({600: dict(GlassPlacementHandler=700),
                             800: dict(bIsOpenedToPlayer=True, DrinkData=900),
                             850: dict(bIsOpenedToPlayer=False, DrinkData=901),
                             900: dict(DrinkName="玛门君度", Alcohol=5),
                             901: dict(DrinkName="水", Alcohol=-3)})
        view.location = lambda actor: (actor, 0, 0)
        view.engine.array_field = lambda board, field, length: (800, 850)
        view.engine.fields = lambda actor: {"EffectToDrink": SimpleNamespace(kind="StructProperty", size=4, offset=28)}
        view.engine.number = Mock(return_value=2.0)

        revealed, hidden = GameView.cups(view, 600, 800)
        self.assertEqual(revealed["alcohol"], 10)
        self.assertEqual(revealed["base_alcohol"], 5)
        self.assertNotIn("alcohol", hidden)
        self.assertNotIn("base_alcohol", hidden)
        view.engine.number.assert_called_once_with(828, "f")

        for base, multiplier, expected in ((-3, 2.0, -6), (-3, 0.5, -1), (5, 1.0, 5), (50, 2.0, 99)):
            with self.subTest(base=base, multiplier=multiplier):
                view.engine.number.return_value = multiplier
                self.assertEqual(view.glass_alcohol(800, base), expected)


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.state = cup_state()
        self.keys = []
        self.api = SimpleNamespace(key=self.key)
        self.fail_return = False
        self.ignore_confirm = False
        self.require_refocus = False
        self.clock = 0
        sleep = patch("pukey_mcp.time.sleep", side_effect=self.sleep)
        monotonic = patch("pukey_mcp.time.monotonic", side_effect=lambda: self.clock)
        for patcher in (sleep, monotonic):
            patcher.start()
            self.addCleanup(patcher.stop)

    def sleep(self, seconds):
        self.clock += seconds

    def key(self, window, pid, key):
        self.keys.append(key)
        if key in ("left", "right"):
            focus = next(cup["id"] for cup in self.state["cups"] if cup["focused"])
            if not (self.fail_return and key == "right"):
                self.state = cup_state(self.state["phase"], focus + (1 if key == "right" else -1))
        elif key == "confirm" and not self.ignore_confirm:
            if not self.require_refocus or self.keys[:-1]:
                self.state = dict(self.state, phase="transition", actions=[])
        self.state["state_id"] = state_fingerprint(self.state)

    def act(self, **action):
        return play(self.api, 1, 1, lambda: copy.deepcopy(self.state),
                    {"state_id": self.state["state_id"], **action})

    def test_default_cup_is_refocused_before_confirm(self):
        self.require_refocus = True
        result = self.act(action="choose", target=2)
        self.assertEqual(self.keys, ["left", "right", "confirm"])
        self.assertEqual(result["state"]["phase"], "transition")

    def test_skill_confirm_never_accepts_a_different_target(self):
        self.state = cup_state("skill_target")
        self.fail_return = True
        result = self.act(action="confirm")
        self.assertEqual(result["status"], "target_not_focused")
        self.assertEqual(self.keys, ["left", "right"])

    def test_ignored_confirm_is_reported_without_a_second_press(self):
        self.state = cup_state("skill_target")
        self.ignore_confirm = True
        result = self.act(action="confirm")
        self.assertEqual(result["status"], "confirm_not_observed")
        self.assertEqual(self.keys, ["left", "right", "confirm"])

    def test_numbered_cup_bypasses_refocus_if_navigation_already_moved(self):
        self.assertEqual(self.act(action="choose", target=3)["status"], "ok")
        self.assertEqual(self.keys, ["right", "confirm"])

    def test_comic_choose_opens_game_confirmation_without_accepting_it(self):
        view = FixtureView([widget("Label", Text="跳过")])
        view.objects[500] = widget("Comic", "WB_ComicEvent_C")
        view.visible_widgets = {"WB_ComicEvent_C": 500}
        self.state = view.snapshot()

        def click_skip(window, pid, still_available):
            self.assertTrue(still_available())
            self.state = dict(self.state, phase="menu", menu={"screen": "WB_Setting_Confirm_C"})
            self.state["state_id"] = state_fingerprint(self.state)

        self.api.click_comic_skip = Mock(side_effect=click_skip)
        self.assertEqual(self.act(action="choose", target=1)["state"]["menu"]["screen"], "WB_Setting_Confirm_C")
        self.api.click_comic_skip.assert_called_once()
        self.assertEqual(self.keys, [])

    def test_coin_choice_clicks_once_and_waits_without_pressing_confirm(self):
        view = coin_view()
        self.state = view.snapshot()

        def click_flip(window, pid, still_available):
            self.assertTrue(still_available())
            view.objects[1]["Visibility"] = 3
            self.state = view.snapshot()
            self.assertFalse(still_available())

        self.api.click_coin_flip = Mock(side_effect=click_flip)
        result = self.act(action="choose", target=1)
        self.assertEqual(result["state"]["phase"], "transition")
        self.api.click_coin_flip.assert_called_once()
        self.assertEqual(self.keys, [])

    def test_unobserved_coin_flip_does_not_retry(self):
        self.state = coin_view().snapshot()
        self.api.click_coin_flip = Mock()
        result = self.act(action="choose", target=1)
        self.assertEqual(result["status"], "coin_flip_not_observed")
        self.api.click_coin_flip.assert_called_once()
        self.assertEqual(self.keys, [])


class SkipMouseTests(unittest.TestCase):
    def test_unverified_window_layout_or_stale_view_never_sends_a_click(self):
        api = Win32.__new__(Win32)
        api.foreground_window = lambda *args: nullcontext()
        api.foreground = lambda: 1
        api.window_from_point = lambda point: 1
        api.client_to_screen = lambda *args: True
        api.mouse_event = Mock()
        api.get_cursor_pos = lambda *args: True
        api.set_cursor_pos = Mock(return_value=True)

        def set_rect(width, height):
            def get_client_rect(window, rect):
                rect._obj.right, rect._obj.bottom = width, height
                return True
            api.get_client_rect = get_client_rect

        set_rect(1024, 768)
        with self.assertRaises(ProbeError) as layout:
            api.click_comic_skip(1, 1, lambda: True)
        self.assertEqual(layout.exception.result["status"], "skip_layout_unknown")
        api.set_cursor_pos.assert_not_called()

        set_rect(1920, 1080)
        with patch("pukey_mcp.time.sleep"), self.assertRaises(ProbeError) as stale:
            api.click_comic_skip(1, 1, lambda: False)
        self.assertEqual(stale.exception.result["status"], "stale_state")
        api.mouse_event.assert_not_called()


if __name__ == "__main__":
    unittest.main()
