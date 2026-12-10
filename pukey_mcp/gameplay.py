"""Translate Unreal gameplay and UI state into text controls."""

import hashlib
import json
import math
import re
from struct import pack, unpack


ACTIONS = ("confirm", "choose", "up", "down", "left", "right", "back",
           "interact", "move", "look", "next_tab", "previous_tab", "menu")
DIRECTIONS = ("up", "down", "left", "right")
NAV_ACTIONS = (*DIRECTIONS, "confirm", "choose", "back", "next_tab", "previous_tab")
CUP_PHASES = ("select_cup", "skill_target")
# UBCS_ActorSelectionSubsystem::IsSelectionEnabled in the verified Steam build.
ACTOR_SELECTION_ENABLED = 0xFA
SUBSYSTEMS = {
    "BCS_PlayerProgressSubsystem", "BCS_MainGameSubsystem", "BCS_DialogueSubsystem",
    "BCS_ActorSelectionSubsystem", "BCS_SearchModeSubsystem", "GameViewportSubsystem",
    "UINavPCComponent", "CBS_ScriptInstance",
}
MENU_PHASES = {
    "WB_Title_C": "title",
    "WB_Boot_C": "intro",
    "WB_DifficultySelect_C": "difficulty",
    "WB_Choise_C": "choice",
    "WB_ChoiseSimple_C": "choice",
    "WB_MainGame_BeforeStart_V2_C": "trick_selection",
    "WB_MainGame_SelectSkillCard_C": "trick_selection",
    "WB_MainGame_SelectSkillItem_C": "trick_selection",
    "WB_LevelUpOk_C": "level_up",
    "WB_GameOver_C": "results",
    "WB_SoulResult_C": "results",
    "WB_RewardAcceptDialogue_C": "results",
    "WB_Ending_C": "ending",
    "WB_Ending_Kari_C": "ending",
    "WB_Credits_C": "credits",
    "WB_LanguageSelect_C": "language",
    "WB_ItemGet_C": "reward",
    "WB_TutorialDialog_C": "tutorial",
}
WIDGET_LABELS = {
    "HelpNav_DrinkDeck": "酒组说明", "HelpNav_Round": "轮次说明", "HelpNav_Coin": "灵魂点数说明",
    "HelpNav_DrunkTrick": "醉酒招数说明", "HelpNav_ActiveFamTrick": "梵诡说明",
    "HelpNav_ActiveFamTrick2": "第二个梵诡说明", "StatusCheckNav": "查看状态",
    "HandCheckButton": "查看手牌", "StatusCheckButton": "查看状态", "OkButton": "OK",
    "HelpButton_DrunkTrick": "醉酒招数说明", "HelpButton_FamTrick": "梵诡说明",
    "BackButton": "返回", "SkipButton": "跳过",
}
# UMG exposes these controls as both a visible button and a keyboard-navigation proxy.
MENU_CONTROL_PROXIES = {
    "StatusCheckButton": "StatusCheckNav",
    "HelpButton_DrunkTrick": "HelpNav_DrunkTrick",
    "HelpButton_FamTrick": "HelpNav_ActiveFamTrick",
    "HelpButton_ActiveFamTrick2": "HelpNav_ActiveFamTrick2",
}
TRICK_MENU_CONTROL_PROXIES = {
    **MENU_CONTROL_PROXIES,
    "WB_Guide_Button": "HelpNav_ActiveFamTrick",
    "HelpButton": "HelpNav_Coin",
}
HAND_PREVIEW_LABEL = WIDGET_LABELS["HandCheckButton"]
BOTTLE_FOCUS_PREFIX = "酒瓶 "
SKIP_LABELS = ("跳过", "跳過", "Skip")
COIN_FLIP_SCREEN = "WB_CoinFlip_C"
COIN_FLIP_RESULT_SCREEN = "WB_CoinFlipResult_C"


def distinct(values):
    return list(dict.fromkeys(value for value in values if value))


class GameView:
    def __init__(self, engine, pid):
        self.engine = engine
        self.pid = pid
        self.instances = {}
        for obj in engine.objects():
            kind = engine.class_name(obj.address)
            if kind in SUBSYSTEMS and not (engine.object_name(obj.address) or "").startswith("Default__"):
                if kind == "CBS_ScriptInstance" and not engine.number(obj.address + 0xC8):
                    continue
                self.instances[kind] = obj.address
        self.field = engine.field

    def instance(self, kind):
        return self.instances.get(kind, 0)

    def vector(self, address, name):
        prop = self.engine.fields(address).get(name)
        if not prop or prop.size != 24 or prop.kind != "StructProperty":
            return None
        values = unpack("<3d", self.engine.read(address + prop.offset, 24))
        return tuple(round(value, 2) for value in values) if all(
            math.isfinite(value) and abs(value) < 10_000_000 for value in values
        ) else None

    def location(self, actor):
        return self.vector(self.field(actor, "RootComponent"), "RelativeLocation")

    def viewport(self):
        viewport = self.instance("GameViewportSubsystem")
        if not viewport:
            return {}
        # TMap entries pair a weak UWidget pointer with its viewport slot and z-order.
        array_address = viewport + 0x60
        start, count, capacity = unpack("<QII", self.engine.read(array_address, 16))
        if not 0 < count <= capacity <= 512:
            return {}
        entries = []
        for pos in range(count):
            row = start + pos * 0x78
            widget = self.engine.weak_object(row)
            if widget and self.field(widget, "Visibility") in (0, 3, 4):
                entries.append((self.engine.number(row + 0x48, "i"), widget))
        return {self.engine.class_name(widget): widget for _, widget in sorted(entries)}

    def visible(self, widget):
        return self.field(widget, "Visibility") in (0, 3, 4) and self.field(widget, "RenderOpacity") != 0

    def widget_tree(self, root, *, pointer_button=None):
        stack = [(root, True)]
        seen = set()
        while stack and len(seen) < 750:
            widget, parent_enabled = stack.pop()
            if widget in seen:
                continue
            if pointer_button is not None:
                visibility = self.field(widget, "Visibility")
                if visibility not in (0, 4) and not (widget == pointer_button and visibility == 3):
                    continue
            elif not self.visible(widget):
                continue
            seen.add(widget)
            enabled = parent_enabled and self.field(widget, "bIsEnabled") is not False
            yield widget, enabled
            tree = self.field(widget, "WidgetTree")
            child = self.field(tree, "RootWidget")
            if child:
                stack.append((child, enabled))
            slots = self.engine.array_field(widget, "Slots", 128)
            selected = self.field(widget, "ActiveWidgetIndex")
            if selected is not None:
                slots = slots[selected:selected + 1] if selected >= 0 else ()
            stack.extend((self.field(slot, "Content"), enabled) for slot in reversed(slots))

    def text_lines(self, widget, limit=24):
        values = (self.field(child, "Text") for child, _ in self.widget_tree(widget))
        return distinct(values)[:limit]

    def control_label(self, control):
        name = self.engine.object_name(control)
        for field in ("NavText", "Label", "TextBlock", "Text_Title", "Text_DifficultyName"):
            if text := self.field(self.field(control, field), "Text"):
                return text
        for field in ("Title", "DisplayName", "CardName", "SkillName", "Text"):
            if isinstance(text := self.field(control, field), str) and text:
                return text
        if item := self.field(control, "SkillData"):
            if title := self.field(item, "ItemName"):
                return title
        if name in WIDGET_LABELS:
            return WIDGET_LABELS[name]
        text = self.text_lines(control, 5)
        return " · ".join(text) if text else name

    def unlocked_trick_titles(self):
        progress = self.instance("BCS_PlayerProgressSubsystem")
        prop = self.engine.fields(progress).get("UnlockedSkillItems")
        if not prop or prop.kind != "ArrayProperty":
            return None
        return {
            self.field(card, "SkillItemID"): self.field(card, "ItemName")
            for card in self.engine.array_field(progress, "UnlockedSkillItems", 128)
            if self.engine.class_name(card) == "BCS_SkillItemDataAsset"
        }

    def menu_controls(self, active, focus, kind):
        controls = {}
        seen_buttons = set()
        proxies = TRICK_MENU_CONTROL_PROXIES if kind == "WB_MainGame_BeforeStart_V2_C" else MENU_CONTROL_PROXIES
        proxy_roles = proxies.values()
        focus_name = self.engine.object_name(focus)
        focus_role = proxies.get(focus_name, focus_name)
        catalog = kind == "WB_TrickList_C"
        unlocked = self.unlocked_trick_titles() if catalog else None
        catalog_slot = 0
        for widget, enabled in self.widget_tree(active):
            widget_class = self.engine.class_name(widget)
            is_catalog_card = catalog and widget_class == "WB_TrickList_Card_C"
            if is_catalog_card:
                catalog_slot += 1
            nav = self.field(widget, "NavButton") or self.field(widget, "OpenButton")
            button = nav or (widget if widget_class in ("Button", "UINavButtonBase") else None)
            if not button or button in seen_buttons or not self.visible(button):
                continue
            seen_buttons.add(button)
            enabled = enabled and self.field(button, "bIsEnabled") is not False
            name = self.engine.object_name(widget)
            role = proxies.get(name, name)
            focused = bool(focus and focus in (widget, button))
            label = self.control_label(widget)
            if is_catalog_card:
                item = self.field(widget, "SkillData") or self.field(widget, "SkillItemData")
                item_id = self.field(item, "SkillItemID") or catalog_slot
                if self.field(widget, "bIsFaceDown") is True or (unlocked is not None and item_id not in unlocked):
                    label = f"未解锁酒诡 {catalog_slot}"
                    enabled = False
                else:
                    title = unlocked.get(item_id) if unlocked is not None else self.field(item, "ItemName")
                    label = title or f"酒诡 {catalog_slot}"
            if role in proxy_roles:
                label = WIDGET_LABELS[role]
                focused = focused or role == focus_role
                if role in controls:
                    _, old_enabled, old_focused = controls[role]
                    enabled = enabled and old_enabled
                    focused = focused or old_focused
                controls[role] = label, enabled, focused
            elif label not in ("NavButton", "OpenButton"):
                controls[button] = label, enabled, focused
        return [dict(label=label, enabled=enabled, focused=focused)
                for label, enabled, focused in controls.values()]

    def menu(self, active):
        kind = self.engine.class_name(active)
        focus = self.field(active, "CurrentComponent") or self.field(active, "HoveredComponent")
        focus_label = None
        choices = []
        if kind == "WB_Choise_C":
            for side in ("Left", "Right"):
                button = self.field(active, "NavButton" + side)
                if button and self.visible(button):
                    label = self.field(active, "Text_" + side)
                    switcher = self.field(active, f"WidgetSwitcher_Text_{side}")
                    cost = None
                    if self.field(switcher, "ActiveWidgetIndex") == 1:
                        cost = self.field(self.field(active, f"TextBox_UseCoin_{side}_01"), "Text")
                    if not label:
                        label = self.control_label(button)
                    choice = dict(label=label, enabled=self.field(button, "bIsEnabled") is not False,
                                  focused=focus == button, side=side.lower())
                    if cost and cost.isdecimal():
                        choice["cost"] = int(cost)
                    choices.append(choice)

            hand_check = self.field(active, "HandCheckButton")
            open_button = self.field(hand_check, "OpenButton")
            if hand_check and open_button and self.visible(hand_check) and self.visible(open_button):
                # Keyboard focus lands on the transparent navigation proxy for the visible button.
                hand_nav = self.field(active, "HandCheckNav")
                if focus and focus in (hand_nav, open_button, self.field(hand_nav, "NavButton")):
                    focus = hand_check
                enabled = all(
                    self.field(widget, "bIsEnabled") is not False for widget in (hand_check, open_button)
                )
                choices.append(dict(label=HAND_PREVIEW_LABEL, enabled=enabled, focused=focus == hand_check))

            if focus:
                bottles = self.engine.array_field(active, "BottleNavButtons")
                if focus in bottles:
                    focus_label = f"{BOTTLE_FOCUS_PREFIX}{bottles.index(focus) + 1}"
        else:
            choices = self.menu_controls(active, focus, kind)
        choices = [dict(id=index, **choice) for index, choice in enumerate(choices[:40], 1)]
        focused_choice = next((choice for choice in choices if choice["focused"]), None)
        if focused_choice:
            focus_label = focused_choice["label"]
        elif focus and not focus_label:
            focus_label = self.control_label(focus)
        return {
            "screen": kind,
            "focus": focus_label,
            "options": choices,
            "text": self.text_lines(active),
        }

    def comic_menu(self, comic):
        options = []
        for widget, enabled in self.widget_tree(comic):
            label = self.field(widget, "Text")
            if label in SKIP_LABELS:
                options.append({"id": 1, "label": label, "enabled": enabled, "focused": False})
                break
        return {"screen": self.engine.class_name(comic), "focus": None,
                "options": options, "text": self.text_lines(comic, 12)}

    def coin_flip_ready(self, coin):
        button = self.field(coin, "Button")
        visibility = self.field(button, "Visibility")
        if visibility not in (0, 3) or not any(
            widget == button and enabled for widget, enabled in self.widget_tree(coin, pointer_button=button)
        ):
            return False
        if visibility == 0:
            return True
        # On this screen the game accepts presses over the spinning image even
        # though the UMG button reports HitTestInvisible.
        return any(
            enabled and self.engine.object_name(widget) == "Image_Flipbook"
            and self.field(widget, "Visibility") == 0 and self.visible(widget)
            for widget, enabled in self.widget_tree(button, pointer_button=button)
        )

    def status_fields(self, main):
        progress = self.instance("BCS_PlayerProgressSubsystem")
        fields = {key: self.field(progress, prop) for key, prop in (
            ("level", "CurrentGameLevel"), ("round", "CurrentRound"), ("souls", "CurrentCoins"),
            ("player_level", "CurrentPlayerLevel"), ("player_xp", "CurrentTotalXP"),
        )}
        turn = self.field(main, "CurrentTurn")
        if isinstance(turn, int):
            fields["turn"] = turn + 1
        for key, slot in (("player", "Player"), ("femme", "Bartender")):
            drinker = self.field(main, slot)
            status = self.field(drinker, "DrinkerStatus")
            fields[f"{key}_drunk"] = self.field(status, "AlcoholCurrent")
            fields[f"{key}_limit"] = self.field(status, "AlcoholMax")
            fields[f"{key}_busted"] = self.field(status, "bBusted")
        return {key: value for key, value in fields.items() if value is not None}

    def glass_alcohol(self, actor, base_alcohol):
        effect = self.engine.fields(actor).get("EffectToDrink")
        if base_alcohol is None or not effect or effect.kind != "StructProperty" or effect.size != 4:
            return base_alcohol
        # FBCS_GlassEffectToDrink holds a single float multiplier. The game truncates the product and clamps it to ±99.
        multiplier = self.engine.number(actor + effect.offset, "f")
        if not math.isfinite(multiplier):
            return None
        product = max(-99, min(99, base_alcohol * multiplier))
        return int(unpack("<f", pack("<f", product))[0])

    def cups(self, main, focused_actor):
        board = self.field(main, "GlassPlacementHandler")
        cups = self.engine.array_field(board, "GlassesOnBoard", 16)
        located = [(location[0], actor) for actor in cups if (location := self.location(actor))]
        result = []
        for index, (_, actor) in enumerate(sorted(located), 1):
            label = self.field(actor, "GlassLabel")
            opened = self.field(actor, "bIsOpenedToPlayer") is True
            claimed = bool(self.field(actor, "SelectedBy"))
            cup = {
                "id": index, "side": ("left", "center", "right")[index - 1] if len(located) == 3 else None,
                "label": label or None, "revealed": opened, "focused": actor == focused_actor,
                "enabled": self.field(actor, "bSelectableByScript") is not False and not claimed,
                "claimed": claimed,
            }
            if opened:
                drink = self.field(actor, "DrinkData")
                base_alcohol = self.field(drink, "Alcohol")
                alcohol = self.glass_alcohol(actor, base_alcohol)
                cup.update(drink=self.field(drink, "DrinkName"), alcohol=alcohol)
                if alcohol != base_alcohol:
                    cup["base_alcohol"] = base_alcohol
            result.append(cup)
        return result

    def drinks(self, main):
        return [
            {"name": self.field(drink, "DrinkName"), "alcohol": self.field(drink, "Alcohol"),
             "effect": self.field(drink, "Description") or None}
            for drink in self.engine.array_field(main, "DrinkDeck", 16) if self.engine.obj(drink)
        ]

    def tricks(self, main):
        widget = self.field(self.field(main, "MainGameDirector"), "HandCardsWidget")
        cards = self.engine.array_field(widget, "ActivatableSkillDatas", 32)
        return [
            {"name": self.field(card, "ItemName") or self.engine.object_name(card),
             "id": self.field(card, "SkillItemID")} for card in cards
            if self.engine.class_name(card) == "BCS_SkillItemDataAsset"
        ]

    def search_state(self, search, viewport, controller, main):
        pawn = self.field(search, "SearchModePlayer")
        player_location = self.location(pawn)
        rotation = self.vector(controller, "ControlRotation")
        hint = self.text_lines(viewport.get("WB_InteractInputButton_C"), 5)
        hint = " ".join(line for line in hint if line not in ("E", "Ｅ", "[E]"))
        out = {
            "remaining": self.field(search, "CurrentCanSearchCount"),
            "position_cm": player_location,
            "view_pitch_yaw_roll": rotation,
            "interaction": hint or None,
        }
        if not player_location:
            return out
        targets = []
        actors = list(self.engine.array_field(search, "InteractObjects", 128))
        if femme := self.field(main, "Bartender"):
            actors.append(femme)
        for actor in actors:
            if self.field(actor, "bHidden") is True or not (location := self.location(actor)):
                continue
            distance = math.dist(player_location[:2], location[:2])
            if distance > 1000 or abs(location[2] - player_location[2]) > 260:
                continue
            label = "梵（交谈）" if actor == femme else self.field(actor, "InteractActionText")
            if not label:
                continue
            bearing = math.degrees(math.atan2(location[1] - player_location[1], location[0] - player_location[0]))
            delta = round((bearing - (rotation[1] if rotation else 0) + 180) % 360 - 180, 1)
            targets.append({"label": label, "distance_cm": round(distance), "turn_right_degrees": delta})
        out["nearby"] = sorted(targets, key=lambda target: target["distance_cm"])[:8]
        return out

    def snapshot(self):
        main = self.instance("BCS_MainGameSubsystem")
        dialogue = self.instance("BCS_DialogueSubsystem")
        selection = self.instance("BCS_ActorSelectionSubsystem")
        search = self.instance("BCS_SearchModeSubsystem")
        nav = self.instance("UINavPCComponent")
        viewport = self.viewport()
        active = self.field(nav, "ActiveSubWidget") or self.field(nav, "ActiveWidget")
        if not active:
            for kind, widget in reversed(viewport.items()):
                if kind in MENU_PHASES and kind != "WB_MainGame_BeforeStart_V2_C":
                    active = widget
                    break
        kind = self.engine.class_name(active)
        focused_actor = self.field(selection, "SelectedActor")
        cups = self.cups(main, focused_actor)
        selection_enabled = bool(selection and self.engine.number(selection + ACTOR_SELECTION_ENABLED, "B") == 1)
        script = self.instance("CBS_ScriptInstance")
        current_command = self.engine.class_name(self.engine.number(script + 0xC8)) if script else None
        line = self.field(dialogue, "CurrentDialogueText") if self.field(dialogue, "bDialogueVisible") else None
        search_open = search and self.engine.number(search + 0x58, "B") == 1
        out = {"status": "ok", "source": "process_memory", "pid": self.pid, "fields": self.status_fields(main)}
        if line:
            out["dialogue"] = {"text": line, "id": self.field(dialogue, "DialogueRequestId")}
        if current_command:
            out["script"] = current_command
        comic = viewport.get("WB_ComicEvent_C")
        coin = viewport.get(COIN_FLIP_SCREEN)
        coin_result = viewport.get(COIN_FLIP_RESULT_SCREEN)
        active_visible = active and self.visible(active)
        if self.visible(coin_result) and (not active_visible or active in (coin, coin_result)):
            out["phase"] = "transition"
            out["actions"] = []
        elif coin and self.visible(coin) and (active == coin or not active_visible):
            if self.coin_flip_ready(coin):
                out["phase"] = "coin_flip"
                out["menu"] = {"screen": COIN_FLIP_SCREEN, "focus": None,
                               "options": [{"id": 1, "label": "抛硬币", "enabled": True, "focused": False}],
                               "text": []}
                out["actions"] = ["choose"]
            else:
                out["phase"] = "transition"
                out["actions"] = []
        elif comic and (active == comic or not active_visible):
            out["phase"] = "comic"
            out["menu"] = self.comic_menu(comic)
            out["text"] = out["menu"]["text"]
            out["actions"] = ["confirm"]
            if any(option["enabled"] for option in out["menu"]["options"]):
                out["actions"].append("choose")
        elif active_visible:
            out["phase"] = MENU_PHASES.get(kind, "menu")
            out["menu"] = self.menu(active)
            out["actions"] = list(NAV_ACTIONS) if out["menu"]["options"] else ["confirm", "back"]
            if out["phase"] == "trick_selection" and not out["menu"]["options"]:
                out["phase"] = "transition"
                out["actions"] = []
            if kind == "WB_Choise_C":
                if rule := viewport.get("WB_MainGame_SuggestFamRule_C"):
                    out["phase"] = "rule_choice"
                    out["rule"] = self.text_lines(rule, 8)
                elif bonus := viewport.get("WB_MainGame_DrinkDeckBonus_C"):
                    out["phase"] = "drink_choice"
                    out["drinks"] = self.drinks(main)
                    out["bonus"] = self.text_lines(bonus, 8)
        elif current_command == "BCS_ChobiCommand_WaitSelectGlass":
            out["phase"] = "transition"
            out["actions"] = []
            if selection_enabled and any(cup["enabled"] for cup in cups):
                out["phase"] = "select_cup"
                out["cups"] = cups
                out["actions"] = ["choose", "left", "right", "confirm", "menu"]
        elif line and current_command in ("BCS_ChobiCommand_Dialogue", "BCS_ChobiCommand_ChoiceDialogue"):
            out["phase"] = "dialogue"
            out["actions"] = ["confirm"]
        elif search_open:
            out["phase"] = "search"
            controller = self.engine.obj(nav).outer if self.engine.obj(nav) else 0
            out["search"] = self.search_state(search, viewport, controller, main)
            out["actions"] = ["move", "look", "menu"]
            if out["search"]["interaction"]:
                out["actions"].append("interact")
        elif not current_command and len(cups) > 1:
            # Skill targeting can be active even when the normal drink-selection flags are false.
            target_open = selection_enabled and not any(cup["claimed"] for cup in cups)
            out["phase"] = "skill_target" if target_open else "transition"
            out["actions"] = ["left", "right", "confirm"] if target_open else []
        elif line:
            out["phase"] = "dialogue"
            out["actions"] = ["confirm"]
        else:
            out["phase"] = "transition"
            out["actions"] = []
        if main:
            tricks = self.tricks(main)
            out["usable_tricks"] = tricks
            out["fields"]["usable_trick_count"] = len(tricks)
        if cups and "cups" not in out:
            out["cups"] = cups
        if not main and not active and not line:
            out["phase"] = "loading"
        out["state_id"] = state_fingerprint(out)
        return out


def state_fingerprint(state):
    # Exclude animated text and continuously changing movement coordinates.
    menu = state.get("menu", {})
    stable = (
        state["pid"], state["phase"], state["fields"], state.get("dialogue", {}).get("id"),
        state.get("script"), menu.get("screen"), menu.get("focus"), menu.get("options"), state.get("cups"),
        state.get("drinks"), state.get("rule"), state.get("usable_tricks"), state.get("search", {}).get("interaction"),
    )
    raw = json.dumps(stable, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:20]


def choose_direction(state, target, direction):
    phase = state["phase"]
    menu = state.get("menu", {})
    options = state.get("cups", ()) if phase == "select_cup" else menu.get("options", ())
    selection = next((option for option in options if option["id"] == target), None)
    if not selection or not selection["enabled"]:
        return None
    if selection["focused"]:
        return "confirm"
    if direction:
        return direction
    if phase == "drink_choice":
        focus_label = menu.get("focus") or ""
        on_bottle = focus_label.startswith(BOTTLE_FOCUS_PREFIX)
        if selection["label"] == HAND_PREVIEW_LABEL:
            if on_bottle:
                return "right"
            if focus_label in (WIDGET_LABELS["HelpNav_Coin"], WIDGET_LABELS["HelpNav_Round"]):
                return "down"
            return "up"
        if on_bottle or focus_label in (HAND_PREVIEW_LABEL, WIDGET_LABELS["HelpNav_DrinkDeck"]):
            return "down"
    focused = next((option["id"] for option in options if option["focused"]), None)
    if focused is None:
        return "right" if phase == "select_cup" else None
    if selection.get("side") or phase in ("select_cup", "difficulty", "trick_selection"):
        return "right" if target > focused else "left"
    return "down" if target > focused else "up"
