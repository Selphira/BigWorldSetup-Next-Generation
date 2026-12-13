"""Component lookup of a mod and grouping of the components into WeiDU batches."""

from core.ComponentReference import ComponentReference, ReferenceIndexes
from core.InstallationExecutor import InstallationExecutor
from core.Mod import ComponentType, Mod, MucComponent, SubComponent
from core.ModManager import ModManager
from core.weidu_types import ComponentInfo
from tests.conftest import dependency_rule


def _mod(mod_id: str, components: dict, translations: dict | None = None) -> Mod:
    return Mod(
        {
            "id": mod_id,
            "tp2": mod_id,
            "links": {},
            "components": components,
            "translations": {"components": translations or {}},
        }
    )


def test_muc_option_is_labelled_by_its_first_parent_and_resolved_once() -> None:
    mod = _mod(
        "demo",
        {
            "first": {"type": "muc", "components": ["a", "shared"], "category": "Kits"},
            "second": {"type": "muc", "components": ["shared", "b"]},
            "a": {"category": "Root"},
        },
        {"first": "First", "second": "Second", "shared": "Shared", "b": "B"},
    )

    shared = mod.get_component("shared")

    assert shared.text == "First -> Shared"
    assert shared.comp_type == ComponentType.MUC
    assert shared.category == "Kits"
    assert mod.get_component("shared") is shared
    assert mod.get_component("b").text == "Second -> B"
    assert mod.get_component("a").category == "Root"
    assert mod.get_component("unknown") is None


def test_shared_muc_option_belongs_to_its_first_parent_only(caplog) -> None:
    mod = _mod(
        "demo",
        {
            "first": {"type": "muc", "components": ["a", "shared"]},
            "second": {"type": "muc", "components": ["shared", "b"]},
        },
    )

    first, second = mod.get_component("first"), mod.get_component("second")

    assert first.components["shared"] is mod.get_component("shared")
    assert second.options == ["b"] and list(second.components) == ["b"]
    assert mod.get_selectable_keys() == ["a", "shared", "b"]
    assert "Option shared of demo:second already declared" in caplog.text


def test_catalogue_index_holds_the_options_returned_by_the_mod() -> None:
    data = {
        "id": "demo",
        "tp2": "demo",
        "links": {},
        "components": {
            "first": {"type": "muc", "components": ["shared"]},
            "second": {"type": "muc", "components": ["shared", "b"]},
        },
        "translations": {"components": {"first": "First", "shared": "Shared"}},
    }
    mods: dict[str, Mod] = {}
    indexes = ReferenceIndexes()

    ModManager._register_components(data, mods, indexes)

    shared = ComponentReference("demo", "shared")
    assert indexes.resolve(shared) is mods["demo"].get_component("shared")
    assert indexes.resolve(shared).text == "First -> Shared"
    assert indexes.get_parent(shared) == ComponentReference("demo", "first")
    assert indexes.get_children(ComponentReference("demo", "second")) == [
        ComponentReference("demo", "b")
    ]


def test_sub_texts_and_answers_come_from_the_mod_translations() -> None:
    mod = _mod(
        "demo",
        {"0": {"type": "sub", "prompts": {"q": {"options": ["x", "y"], "default": "x"}}}},
        {"0.q": "Question", "0.q.x": "Answer X"},
    )

    component = mod.get_component("0")

    assert isinstance(component, SubComponent)
    assert component.get_prompt_text("q") == "Question"
    assert component.get_prompt_option_text("q", "x") == "Answer X"
    assert component.get_prompt_option_text("q", "y") == ""
    assert mod.get_selectable_keys() == ["0", "0.q.x", "0.q.y"]


def test_root_components_keep_their_type_and_order() -> None:
    mod = _mod(
        "demo", {"0": {}, "1": {"type": "muc", "components": ["2"]}, "3": {"type": "dwn"}}
    )

    components = mod.get_components()

    assert [component.key for component in components] == ["0", "1", "3"]
    assert isinstance(components[1], MucComponent)
    assert components[2].is_dwn()
    assert mod.get_selectable_keys() == ["0", "2", "3"]


def _info(mod: Mod, key: str, index: int, **fields) -> ComponentInfo:
    return ComponentInfo(
        f"{mod.id}:{key}", mod, mod.get_component(key), mod.tp2, index, **fields
    )


def test_batches_group_consecutive_components_of_a_mod_only() -> None:
    a = _mod("a", {"0": {}, "1": {}, "2": {"type": "dwn"}, "3": {}, "4": {}})
    b = _mod("b", {"0": {}})
    pause = ComponentInfo("pause", None, None, "pause", 9)
    requirement = dependency_rule(["a:4"], ["b:0"])
    dependent = _info(a, "4", 8, requirements=(requirement,))
    components = [
        _info(a, "0", 0),
        _info(a, "1", 1),
        _info(a, "2", 2),
        _info(a, "3", 3),
        _info(b, "0", 4),
        _info(a, "0", 5, subcomponent_answers=["x"]),
        _info(a, "1", 6),
        pause,
        _info(a, "3", 7),
        dependent,
    ]

    batches = InstallationExecutor.group_batches(components, batch=True)

    assert [[comp.sequence_idx for comp in batch] for batch in batches] == [
        [0, 1],
        [2],
        [3],
        [4],
        [5],
        [6],
        [9],
        [7],
        [8],
    ]
    assert InstallationExecutor.group_batches(components, batch=False) == [
        [comp] for comp in components
    ]


def test_non_weidu_mod_is_installed_by_the_tp2_named_after_it() -> None:
    mod = Mod({"id": "BWS-NWD-7", "tp2": "", "weidu": False, "links": {}})

    assert (mod.weidu, mod.tp2) == (False, "bws-nwd-7")
    assert _mod("demo", {}).weidu
