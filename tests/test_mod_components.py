"""Component lookup of a mod and grouping of the components into WeiDU batches."""

from core.InstallationExecutor import InstallationExecutor
from core.Mod import ComponentType, Mod, MucComponent
from core.Rules import DependencyRule
from core.weidu_types import ComponentInfo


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
    requirement = DependencyRule.from_dict({"source": ["a:4"], "target": ["b:0"]})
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
